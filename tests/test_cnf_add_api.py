"""Focused tests for POST /api/nutrition/{entry_date}/log-cnf-food
(issue #22 phase 2).

Uses the shared synthetic temporary SQLite database bootstrapped by
tests/conftest.py; CNF reference rows are seeded directly (not through the
full archive importer, which is covered by tests/test_cnf_reference_import.py).
"""
from __future__ import annotations

import copy
import threading

from fastapi.testclient import TestClient

from app import cnf, main
from app.db import connect
from app.main import app

client = TestClient(app)

ENTRY_DATE = "2026-01-15"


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


def seed_manifest(conn, *, archive_sha256: str = "a" * 64, source_version: str = "2026") -> None:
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
    name_en: str = "Apple, raw",
    name_fr: str = "Pomme, crue",
    nutrients: dict | None = None,
    portions: list[tuple[int, str, str, float]] | None = ((100, "1 medium (182 g)", "1 moyenne (182 g)", 182.0),),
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
        ") VALUES (?, ?, ?, ?, '', '', 1, 1, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            food_id, food_code, name_en, name_fr, date,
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
    conn.execute(
        "INSERT INTO cnf_reference_aliases(food_id, language, alias_kind, display_text, search_text) "
        "VALUES (?, 'en', 'primary', ?, ?)",
        (food_id, name_en, cnf.normalize_search_query(name_en)),
    )
    conn.execute(
        "INSERT INTO cnf_reference_aliases(food_id, language, alias_kind, display_text, search_text) "
        "VALUES (?, 'fr', 'primary', ?, ?)",
        (food_id, name_fr, cnf.normalize_search_query(name_fr)),
    )


def seed_default_food(portions=((100, "1 medium (182 g)", "1 moyenne (182 g)", 182.0),), **overrides) -> None:
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, portions=portions, **overrides)


def get_candidate(query: str = "apple") -> dict:
    response = client.get("/api/foods/cnf/search", params={"q": query})
    foods = response.json()["foods"]
    assert foods, response.json()
    return foods[0]


def add_payload(candidate: dict, *, key: str = "cnf-add-0000001", quantity: float = 1, portion_id: int | None = None, meal: str = "Lunch") -> dict:
    return {
        "schema_version": 1,
        "idempotency_key": key,
        "reference_food_id": candidate["reference_food_id"],
        "review_fingerprint": candidate["review_fingerprint"],
        "portion_id": portion_id if portion_id is not None else candidate["portions"][0]["portion_id"],
        "meal": meal,
        "quantity": quantity,
        "unit": "serving",
        "notes": "",
    }


def post_add(payload: dict, headers: dict | None = None):
    return client.post(f"/api/nutrition/{ENTRY_DATE}/log-cnf-food", json=payload, headers=headers or {})


# --- Auth / CSRF --------------------------------------------------------------


def test_add_requires_auth_and_csrf_with_private_errors():
    login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()

    client.cookies.clear()
    denied = post_add(add_payload(candidate))
    assert denied.status_code == 401
    assert denied.headers["cache-control"] == "no-store, private"

    login()
    csrf_denied = post_add(add_payload(candidate))
    assert csrf_denied.status_code == 403
    assert csrf_denied.headers["cache-control"] == "no-store, private"


# --- Extra/spoof fields + bounds ----------------------------------------------


def test_extra_or_spoofed_fields_are_rejected():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()

    for extra_field, extra_value in (
        ("name", "Hacked"), ("calories_kcal", 1), ("source", "user"),
        ("food", {}), ("created_at", "2020-01-01"), ("verified", True),
    ):
        payload = add_payload(candidate)
        payload[extra_field] = extra_value
        response = post_add(payload, headers)
        assert response.status_code == 422, extra_field


def test_validation_bounds_are_enforced():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()

    cases = [
        {"idempotency_key": "short"},
        {"quantity": 0},
        {"quantity": -1},
        {"quantity": 10001},
        {"unit": "g"},
        {"unit": "servings"},
        {"meal": "Midnight snack"},
        {"review_fingerprint": "A" * 64},  # uppercase rejected
        {"review_fingerprint": "z" * 64},  # non-hex rejected
        {"review_fingerprint": "a" * 63},  # wrong length
        {"reference_food_id": 0},
        {"portion_id": 0},
        {"schema_version": 2},
    ]
    for mutation in cases:
        payload = add_payload(candidate)
        payload.update(mutation)
        response = post_add(payload, headers)
        assert response.status_code == 422, mutation

    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == 0


# --- Nonexistent / wrong-food portion / stale / incomplete ---------------------


def test_nonexistent_reference_food_is_404():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()
    payload = add_payload(candidate)
    payload["reference_food_id"] = 999999
    response = post_add(payload, headers)
    assert response.status_code == 404


def test_nonexistent_portion_is_404():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()
    payload = add_payload(candidate)
    payload["portion_id"] = 999999
    response = post_add(payload, headers)
    assert response.status_code == 404


def test_portion_belonging_to_a_different_food_is_404():
    headers = login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, name_en="Apple, raw", portions=[(100, "1 medium", "1 moyenne", 182)])
        seed_food(conn, food_id=2, food_code=20, name_en="Bread, white", portions=[(200, "1 slice", "1 tranche", 30)])
    apple = get_candidate("apple")
    bread = get_candidate("bread")
    payload = add_payload(apple, portion_id=bread["portions"][0]["portion_id"])
    response = post_add(payload, headers)
    assert response.status_code == 404


def test_stale_fingerprint_after_generation_change_is_409():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()

    # A new generation replaces the food with different nutrients under the
    # same reference_food_id/portion_id; the previously reviewed fingerprint
    # no longer matches the current server-owned snapshot.
    with connect() as conn:
        conn.execute("DELETE FROM cnf_reference_foods")
        conn.execute("DELETE FROM cnf_reference_imports")
        seed_manifest(conn, archive_sha256="b" * 64)
        seed_food(conn, food_id=1, food_code=10, nutrients={"protein_g": 99.0})

    response = post_add(add_payload(candidate), headers)
    assert response.status_code == 409
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 0


def test_incomplete_candidate_is_409_even_with_correct_fingerprint():
    headers = login()
    clear_cnf_rows()
    with connect() as conn:
        seed_manifest(conn)
        seed_food(conn, food_id=1, food_code=10, nutrients={"fiber_g": None})
    candidate = get_candidate()
    assert candidate["addable"] is False
    response = post_add(add_payload(candidate), headers)
    assert response.status_code == 409
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 0


# --- Exact math / provenance / no-pre-confirmation-mutation --------------------


def test_exact_serving_math_and_cnf_provenance():
    headers = login()
    clear_cnf_rows()
    seed_default_food(nutrients={
        "calories_kcal": 100.0, "protein_g": 10.0, "carbs_g": 20.0, "fat_g": 5.0,
        "fiber_g": 2.0, "sugar_g": 8.0, "saturated_fat_g": 1.0, "sodium_mg": 50.0,
    }, portions=[(100, "1 medium (182 g)", "1 moyenne (182 g)", 182.0)])
    candidate = get_candidate()

    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 0  # search never mutates

    response = post_add(add_payload(candidate, quantity=2), headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["duplicate"] is False
    assert body["food"]["source"] == "cnf"
    assert body["food"]["verified"] is True
    assert body["food"]["source_version"] == "2026"
    assert body["food"]["source_updated_at"] == "2020-01-01"

    catalog_food = client.get("/api/foods/search", params={"q": "apple"}).json()["foods"][0]
    assert catalog_food["source_version"] == "2026"
    assert catalog_food["source_updated_at"] == "2020-01-01"

    grams = 2 * 182.0
    factor = grams / 100.0
    with connect() as conn:
        entry = conn.execute(
            "SELECT calories, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg, food_id, source "
            "FROM nutrition_entries WHERE id = ?",
            (body["id"],),
        ).fetchone()
    assert entry["calories"] == round(100.0 * factor)
    assert entry["protein_g"] == round(10.0 * factor, 1)
    assert entry["carbs_g"] == round(20.0 * factor, 1)
    assert entry["fat_g"] == round(5.0 * factor, 1)
    assert entry["fiber_g"] == round(2.0 * factor, 1)
    assert entry["sugar_g"] == round(8.0 * factor, 1)
    assert entry["saturated_fat_g"] == round(1.0 * factor, 1)
    assert entry["sodium_mg"] == round(50.0 * factor, 1)
    assert entry["source"] == "cnf"


# --- Exact replay / conflicting reuse / no double usage bump -------------------


def test_exact_replay_returns_original_ids_without_new_rows():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()
    payload = add_payload(candidate, key="cnf-add-replay-01")

    first = post_add(payload, headers)
    assert first.status_code == 200
    assert first.json()["duplicate"] is False

    second = post_add(payload, headers)
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["food_id"] == first.json()["food_id"]

    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM cnf_add_operations").fetchone()[0] == 1


def test_conflicting_key_reuse_is_409_and_writes_nothing():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()
    key = "cnf-add-conflict-01"

    first = post_add(add_payload(candidate, key=key, quantity=1), headers)
    assert first.status_code == 200

    conflicting = post_add(add_payload(candidate, key=key, quantity=2), headers)
    assert conflicting.status_code == 409

    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM cnf_add_operations").fetchone()[0] == 1


def test_replay_does_not_bump_usage_count_again():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()
    payload = add_payload(candidate, key="cnf-add-usage-01")

    first = post_add(payload, headers)
    food_id = first.json()["food_id"]
    with connect() as conn:
        use_count_after_first = conn.execute("SELECT use_count FROM foods WHERE id = ?", (food_id,)).fetchone()[0]

    post_add(payload, headers)
    with connect() as conn:
        use_count_after_replay = conn.execute("SELECT use_count FROM foods WHERE id = ?", (food_id,)).fetchone()[0]
    assert use_count_after_first == 1
    assert use_count_after_replay == 1


def test_replay_after_deletion_preserves_original_ids():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()
    payload = add_payload(candidate, key="cnf-add-deleted-01")

    first = post_add(payload, headers)
    entry_id = first.json()["id"]
    food_id = first.json()["food_id"]
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries WHERE id = ?", (entry_id,))
        conn.execute("DELETE FROM foods WHERE id = ?", (food_id,))

    replay = post_add(payload, headers)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    assert replay.json()["id"] == entry_id
    assert replay.json()["food_id"] == food_id
    assert replay.json()["food"] is None


def test_different_key_reuses_same_promoted_catalog_row():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()

    first = post_add(add_payload(candidate, key="cnf-add-reuse-a", meal="Breakfast"), headers)
    second = post_add(add_payload(candidate, key="cnf-add-reuse-b", meal="Dinner"), headers)
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["food_id"] == second.json()["food_id"]
    assert first.json()["id"] != second.json()["id"]

    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods WHERE source = 'cnf'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == 2


# --- Concurrency -----------------------------------------------------------


def test_concurrent_same_key_creates_exactly_one_entry_and_receipt():
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()
    payload = add_payload(candidate, key="cnf-add-concurrent-01")

    barrier = threading.Barrier(2)
    results: list[tuple[int, dict]] = []

    def submit() -> None:
        local = TestClient(app)
        local.cookies.update(client.cookies)
        barrier.wait()
        response = local.post(
            f"/api/nutrition/{ENTRY_DATE}/log-cnf-food", json=copy.deepcopy(payload), headers=headers
        )
        results.append((response.status_code, response.json()))

    threads = [threading.Thread(target=submit) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(status for status, _ in results) == [200, 200]
    assert sorted(result["duplicate"] for _, result in results) == [False, True]
    assert len({result["id"] for _, result in results}) == 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM cnf_add_operations").fetchone()[0] == 1


# --- Injected late failure ------------------------------------------------


def test_late_failure_rolls_back_food_entry_and_receipt(monkeypatch):
    headers = login()
    clear_cnf_rows()
    seed_default_food()
    candidate = get_candidate()

    original = main.nutrition_entries_payload
    monkeypatch.setattr(
        main, "nutrition_entries_payload", lambda *_: (_ for _ in ()).throw(RuntimeError("late synthetic failure"))
    )
    response = post_add(add_payload(candidate, key="cnf-add-late-failure-01"), headers)
    assert response.status_code == 500
    assert "late synthetic failure" not in response.text
    monkeypatch.setattr(main, "nutrition_entries_payload", original)

    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cnf_add_operations").fetchone()[0] == 0
