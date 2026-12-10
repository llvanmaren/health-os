"""Focused tests for GET /api/foods/cnf/search (issue #22 phase 2).

Uses the shared synthetic temporary SQLite database bootstrapped by
tests/conftest.py; CNF reference rows are seeded directly (not through the
full archive importer, which is covered by tests/test_cnf_reference_import.py).
"""
from __future__ import annotations

import threading

from fastapi.testclient import TestClient

from app import cnf, main
from app.db import connect
from app.main import app

client = TestClient(app)

SHA_A = "a" * 64
SHA_B = "b" * 64


def login() -> dict[str, str]:
    client.cookies.clear()
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def clear_cnf_rows() -> None:
    with connect() as conn:
        conn.execute("DELETE FROM cnf_reference_imports")
        conn.execute("DELETE FROM cnf_reference_foods")
        conn.execute("DELETE FROM cnf_add_operations")
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods")


def _table_counts(conn) -> dict[str, int]:
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    return {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables}


def seed_manifest(conn, *, archive_sha256: str = SHA_A, source_version: str = "2026") -> None:
    conn.execute(
        "INSERT INTO cnf_reference_imports("
        "source_version, archive_sha256, archive_size_bytes, food_count, alias_count, portion_count, "
        "excluded_orphan_portion_count, source_food_name_rows, source_food_source_rows, "
        "source_measure_name_rows, source_measure_type_rows, source_measure_weight_conversion_rows, "
        "source_nutrient_amount_rows, source_nutrient_name_rows, source_nutrient_source_rows, "
        "source_cnf_food_group_rows"
        ") VALUES (?, ?, 100, 1, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1)",
        (source_version, archive_sha256),
    )


DEFAULT_NUTRIENTS = {
    "calories_kcal": 52.0, "protein_g": 0.3, "carbs_g": 14.0, "fat_g": 0.2,
    "fiber_g": 2.4, "sugar_g": 10.0, "saturated_fat_g": 0.0, "sodium_mg": 1.0,
}


def seed_food(
    conn,
    *,
    food_id: int,
    food_code: int,
    name_en: str,
    name_fr: str = "Nom français",
    alt_en: str = "",
    alt_fr: str = "",
    nutrients: dict | None = None,
    portions: list[tuple[int, str, str, float]] | None = (),
    date: str = "2020-01-01",
) -> None:
    values = dict(DEFAULT_NUTRIENTS)
    if nutrients:
        values.update(nutrients)
    conn.execute(
        "INSERT INTO cnf_reference_foods("
        "id, food_code, name_en, name_fr, alternate_name_en, alternate_name_fr, "
        "food_source_code, food_group_code, usda_ndb_code, source_updated_date, "
        "calories_kcal, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg"
        ") VALUES (?, ?, ?, ?, ?, ?, 1, 1, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            food_id, food_code, name_en, name_fr, alt_en, alt_fr, date,
            values["calories_kcal"], values["protein_g"], values["carbs_g"], values["fat_g"],
            values["fiber_g"], values["sugar_g"], values["saturated_fat_g"], values["sodium_mg"],
        ),
    )
    for measure_code, label_en, label_fr, gram_weight in portions or ():
        conn.execute(
            "INSERT INTO cnf_reference_portions(food_id, measure_code, label_en, label_fr, gram_weight, "
            "source_updated_date) VALUES (?, ?, ?, ?, ?, ?)",
            (food_id, measure_code, label_en, label_fr, gram_weight, date),
        )
    alias_rows = [("en", "primary", name_en), ("fr", "primary", name_fr)]
    if alt_en:
        alias_rows.append(("en", "alternate", alt_en))
    if alt_fr:
        alias_rows.append(("fr", "alternate", alt_fr))
    for language, kind, text in alias_rows:
        conn.execute(
            "INSERT INTO cnf_reference_aliases(food_id, language, alias_kind, display_text, search_text) "
            "VALUES (?, ?, ?, ?, ?)",
            (food_id, language, kind, text, cnf.normalize_search_query(text)),
        )


# --- Auth / private cache ----------------------------------------------------


def test_search_requires_auth_and_is_private_no_store():
    client.cookies.clear()
    denied = client.get("/api/foods/cnf/search", params={"q": "apple"})
    assert denied.status_code == 401
    assert denied.headers["cache-control"] == "no-store, private"

    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Apple, raw")
    ok = client.get("/api/foods/cnf/search", params={"q": "apple"})
    assert ok.status_code == 200
    assert ok.headers["cache-control"] == "no-store, private"


# --- No-write proof -----------------------------------------------------------


def test_search_never_writes_or_bumps_recency(monkeypatch):
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Apple, raw", portions=[(100, "1 medium", "1 moyenne", 182)])

    monkeypatch.setattr(main, "init_db", lambda: (_ for _ in ()).throw(AssertionError("init_db called")))
    with connect() as conn:
        before = _table_counts(conn)
    response = client.get("/api/foods/cnf/search", params={"q": "apple"})
    assert response.status_code == 200
    assert response.json()["foods"][0]["reference_food_id"] == 1
    with connect() as conn:
        after = _table_counts(conn)
    assert before == after


# --- Absent import / empty result --------------------------------------------


def test_absent_import_returns_available_false_not_imported():
    login()
    clear_cnf_rows()
    response = client.get("/api/foods/cnf/search", params={"q": "apple"})
    assert response.status_code == 200
    body = response.json()
    assert body == {"available": False, "reason": "not_imported", "query": "apple", "foods": []}


def test_query_too_short_is_reported_explicitly_not_a_scan():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Apple, raw")
    response = client.get("/api/foods/cnf/search", params={"q": "a"})
    assert response.status_code == 200
    assert response.json() == {"available": False, "reason": "query_too_short", "query": "a", "foods": []}


def test_substantive_query_with_no_matches_is_a_genuine_empty_result():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Apple, raw")
    response = client.get("/api/foods/cnf/search", params={"q": "zucchini"})
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["foods"] == []


# --- Bilingual / accent / case ------------------------------------------------


def test_bilingual_accent_and_case_insensitive_search():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Souffle", name_fr="Soufflé au fromage")
    for query in ("SOUFFLÉ", "souffle", "soufflÉ", "SOUFFLE"):
        response = client.get("/api/foods/cnf/search", params={"q": query})
        foods = response.json()["foods"]
        assert len(foods) == 1, query
        assert foods[0]["reference_food_id"] == 1


# --- Wildcard literal escaping -------------------------------------------------


def test_percent_and_underscore_in_query_are_treated_as_literal():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="100% Juice")
        seed_food(conn, food_id=2, food_code=20, name_en="100X Juice")
    response = client.get("/api/foods/cnf/search", params={"q": "100%"})
    ids = {food["reference_food_id"] for food in response.json()["foods"]}
    assert ids == {1}


# --- Ranking / ties / limits ---------------------------------------------------


def test_deterministic_ranking_exact_prefix_token_prefix_substring():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Apple")
        seed_food(conn, food_id=2, food_code=20, name_en="Apple pie")
        seed_food(conn, food_id=3, food_code=30, name_en="Apple juice")
        seed_food(conn, food_id=4, food_code=40, name_en="Green apple")
        seed_food(conn, food_id=5, food_code=50, name_en="Crab apple")
        seed_food(conn, food_id=6, food_code=60, name_en="Pineapple")
    response = client.get("/api/foods/cnf/search", params={"q": "apple", "limit": 50})
    ordered_ids = [food["reference_food_id"] for food in response.json()["foods"]]
    assert ordered_ids == [1, 3, 2, 5, 4, 6]


def test_limit_bounds_result_count_without_changing_order():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Apple")
        seed_food(conn, food_id=2, food_code=20, name_en="Apple juice")
        seed_food(conn, food_id=3, food_code=30, name_en="Apple pie")
    response = client.get("/api/foods/cnf/search", params={"q": "apple", "limit": 2})
    ordered_ids = [food["reference_food_id"] for food in response.json()["foods"]]
    assert ordered_ids == [1, 2]


def test_limit_is_bounded_and_rejects_out_of_range():
    login()
    clear_cnf_rows()
    too_big = client.get("/api/foods/cnf/search", params={"q": "apple", "limit": 999})
    assert too_big.status_code == 422
    too_small = client.get("/api/foods/cnf/search", params={"q": "apple", "limit": 0})
    assert too_small.status_code == 422


# --- Nullable nutrients / portions / attribution -------------------------------


def test_nullable_nutrients_stay_null_and_drive_addable():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(
            conn, food_id=1, food_code=10, name_en="Incomplete food",
            nutrients={"fiber_g": None, "sugar_g": None},
            portions=[(100, "1 unit", "1 unité", 50)],
        )
    response = client.get("/api/foods/cnf/search", params={"q": "incomplete"})
    candidate = response.json()["foods"][0]
    assert candidate["nutrients"]["fiber_g"] is None
    assert candidate["nutrients"]["sugar_g"] is None
    assert candidate["nutrients"]["protein_g"] == 0.3
    assert candidate["addable"] is False
    assert "missing_fiber_g" in candidate["missing_requirements"]
    assert "missing_sugar_g" in candidate["missing_requirements"]


def test_no_portions_makes_a_complete_nutrient_food_non_addable():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="No portions food", portions=[])
    response = client.get("/api/foods/cnf/search", params={"q": "portions"})
    candidate = response.json()["foods"][0]
    assert candidate["addable"] is False
    assert "no_portions" in candidate["missing_requirements"]


def test_complete_food_with_portions_is_addable():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(
            conn, food_id=1, food_code=10, name_en="Complete food",
            portions=[(100, "1 unit", "1 unité", 50), (200, "1 cup", "1 tasse", 240)],
        )
    response = client.get("/api/foods/cnf/search", params={"q": "complete"})
    candidate = response.json()["foods"][0]
    assert candidate["addable"] is True
    assert candidate["missing_requirements"] == []
    assert len(candidate["portions"]) == 2
    assert {p["label_en"] for p in candidate["portions"]} == {"1 unit", "1 cup"}


def test_attribution_source_and_licence_urls_are_present():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Attributed food")
    candidate = client.get("/api/foods/cnf/search", params={"q": "attributed"}).json()["foods"][0]
    assert candidate["attribution"] == "Contains information licensed under the Open Government Licence – Canada."
    assert candidate["attribution"] == cnf.ATTRIBUTION
    assert candidate["source_url"] == cnf.SOURCE_URL
    assert candidate["licence_url"] == cnf.LICENCE_URL


# --- Fingerprint stability / change -------------------------------------------


def test_fingerprint_is_stable_across_repeated_search_calls():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Stable food", portions=[(100, "1 unit", "1 unité", 50)])
    first = client.get("/api/foods/cnf/search", params={"q": "stable"}).json()["foods"][0]
    second = client.get("/api/foods/cnf/search", params={"q": "stable"}).json()["foods"][0]
    assert first["review_fingerprint"] == second["review_fingerprint"]


def test_fingerprint_changes_when_generation_changes():
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn, archive_sha256=SHA_A)
        seed_food(conn, food_id=1, food_code=10, name_en="Changing food", portions=[(100, "1 unit", "1 unité", 50)])
    before = client.get("/api/foods/cnf/search", params={"q": "changing"}).json()["foods"][0]

    with connect() as conn:
        conn.execute("DELETE FROM cnf_reference_foods")
        conn.execute("DELETE FROM cnf_reference_imports")
        seed_manifest(conn, archive_sha256=SHA_B)
        seed_food(
            conn, food_id=1, food_code=10, name_en="Changing food",
            nutrients={"protein_g": 99.0}, portions=[(100, "1 unit", "1 unité", 50)],
        )
    after = client.get("/api/foods/cnf/search", params={"q": "changing"}).json()["foods"][0]
    assert before["review_fingerprint"] != after["review_fingerprint"]


# --- Concurrent search vs. transactional re-import -----------------------------


def test_search_sees_a_complete_generation_never_a_mix(monkeypatch):
    login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn, archive_sha256=SHA_A)
        seed_food(conn, food_id=1, food_code=10, name_en="Racer food", nutrients={"protein_g": 1.0})

    swap_done = threading.Event()

    def swap_generation() -> None:
        with connect() as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("DELETE FROM cnf_reference_foods")
            writer.execute("DELETE FROM cnf_reference_imports")
            seed_manifest(writer, archive_sha256=SHA_B)
            seed_food(writer, food_id=1, food_code=10, name_en="Racer food", nutrients={"protein_g": 2.0})
            writer.commit()
        swap_done.set()

    original_latest_manifest = cnf._latest_manifest
    call_count = {"n": 0}

    def instrumented_latest_manifest(conn):
        call_count["n"] += 1
        result = original_latest_manifest(conn)
        if call_count["n"] == 1:
            # Simulate a concurrent full-generation swap landing exactly
            # between this read-only transaction's first and later reads.
            thread = threading.Thread(target=swap_generation)
            thread.start()
            thread.join()
            assert swap_done.is_set()
        return result

    monkeypatch.setattr(cnf, "_latest_manifest", instrumented_latest_manifest)
    response = client.get("/api/foods/cnf/search", params={"q": "racer"})
    monkeypatch.setattr(cnf, "_latest_manifest", original_latest_manifest)

    body = response.json()
    assert body["available"] is True
    # The whole response must be internally consistent with exactly one
    # generation: generation A's archive checksum with generation A's protein
    # value, never A's checksum with B's data or vice versa.
    candidate = body["foods"][0]
    if body["archive_sha256"] == SHA_A:
        assert candidate["nutrients"]["protein_g"] == 1.0
    else:
        assert body["archive_sha256"] == SHA_B
        assert candidate["nutrients"]["protein_g"] == 2.0
