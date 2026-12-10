import copy
import threading

import pytest
from fastapi.testclient import TestClient

from app import label_capture, main
from app.db import connect
from app.main import app


client = TestClient(app)


def login() -> dict[str, str]:
    client.cookies.clear()
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def payload(key: str = "label-api-operation-0001") -> dict:
    return {
        "schema_version": 1,
        "idempotency_key": key,
        "meal": "Breakfast",
        "quantity": 1,
        "unit": "serving",
        "notes": "reviewed manually",
        "label": {
            "name": "Synthetic Swiss bar",
            "brand": "Fixture",
            "barcode": "7612345678901",
            "serving_label": "1 bar (40 g)",
            "serving_quantity_g": "40,0",
            "per_100g": {
                "energy_kj": "2'092",
                "protein_g": "10,0",
                "carbs_g": "60",
                "fat_g": "20",
                "fiber_g": "5",
                "sugar_g": "30",
                "saturated_fat_g": "8",
                "salt_g": "0,5",
            },
        },
    }


def clear_label_rows() -> None:
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_label_operations")
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods")


def test_capabilities_is_read_only_private_and_no_media_routes(monkeypatch):
    headers = login()
    monkeypatch.setattr(main, "init_db", lambda: (_ for _ in ()).throw(AssertionError("init_db called")))
    response = client.get("/api/nutrition-label/capabilities")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"

    for path in ("/api/nutrition-label/upload", "/api/nutrition-label/extract"):
        missing = client.post(path, headers=headers, files={"file": ("label.jpg", b"x", "image/jpeg")})
        assert missing.status_code == 404
        assert missing.headers["cache-control"] == "no-store, private"


def test_label_add_requires_auth_and_csrf_with_private_errors():
    client.cookies.clear()
    denied = client.post("/api/nutrition/2026-08-30/label-add", json=payload())
    assert denied.status_code == 401
    assert denied.headers["cache-control"] == "no-store, private"

    login()
    csrf_denied = client.post("/api/nutrition/2026-08-30/label-add", json=payload())
    assert csrf_denied.status_code == 403
    assert csrf_denied.headers["cache-control"] == "no-store, private"


def test_add_enforces_text_and_barcode_bounds_without_writes():
    headers = login()
    clear_label_rows()
    mutations = [
        ("name", ""),
        ("name", "n" * 121),
        ("brand", "b" * 121),
        ("barcode", "1234567"),
        ("barcode", "123456789012345"),
        ("barcode", "76123x5678901"),
        ("serving_label", "s" * 81),
    ]
    for index, (field, value) in enumerate(mutations):
        candidate = payload(f"label-bounds-operation-{index:04d}")
        candidate["label"][field] = value
        response = client.post("/api/nutrition/2026-08-30/label-add", json=candidate, headers=headers)
        assert response.status_code == 422, (field, response.text)
        assert response.headers["cache-control"] == "no-store, private"
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM nutrition_label_operations").fetchone()[0] == 0


def test_add_forces_user_verified_provenance_and_ledger_stores_only_canonical_receipt():
    headers = login()
    clear_label_rows()
    candidate = payload("label-provenance-operation-0001")
    candidate["label"].update({"source": "external-provider", "verified": False, "provider": "forged"})
    response = client.post("/api/nutrition/2026-08-30/label-add", json=candidate, headers=headers)
    assert response.status_code == 200
    assert response.json()["food"]["source"] == "user"
    assert response.json()["food"]["verified"] is True
    with connect() as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(nutrition_label_operations)")]
        assert columns == [
            "idempotency_key", "fingerprint", "result_food_id", "result_entry_id",
            "target_date", "target_meal", "created_at",
        ]


def test_replay_after_created_entry_deleted_preserves_original_ids_without_recreating():
    headers = login()
    clear_label_rows()
    candidate = payload("label-deleted-entry-operation-0001")
    first = client.post("/api/nutrition/2026-08-30/label-add", json=candidate, headers=headers)
    assert first.status_code == 200
    food_id = first.json()["food"]["id"]
    entry_id = first.json()["id"]
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries WHERE id = ?", (entry_id,))
    replay = client.post("/api/nutrition/2026-08-30/label-add", json=candidate, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    assert replay.json()["id"] == entry_id
    assert replay.json()["food"]["id"] == food_id
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 1


def test_replay_after_created_food_and_entry_deleted_returns_explicit_original_receipt_ids():
    headers = login()
    clear_label_rows()
    candidate = payload("label-deleted-food-entry-operation-0001")
    first = client.post("/api/nutrition/2026-08-30/label-add", json=candidate, headers=headers)
    assert first.status_code == 200
    food_id = first.json()["food"]["id"]
    entry_id = first.json()["id"]
    assert first.json()["food_id"] == food_id
    assert first.json()["entry_id"] == entry_id
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries WHERE id = ?", (entry_id,))
        conn.execute("DELETE FROM foods WHERE id = ?", (food_id,))
    replay = client.post("/api/nutrition/2026-08-30/label-add", json=candidate, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    assert replay.json()["food"] is None
    assert replay.json()["food_id"] == food_id
    assert replay.json()["entry_id"] == entry_id
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 0


def test_late_failure_rolls_back_food_entry_and_receipt(monkeypatch):
    headers = login()
    clear_label_rows()
    original = main.nutrition_entries_payload
    monkeypatch.setattr(main, "nutrition_entries_payload", lambda *_: (_ for _ in ()).throw(RuntimeError("late synthetic failure")))
    response = client.post(
        "/api/nutrition/2026-08-30/label-add",
        json=payload("label-late-failure-operation-0001"),
        headers=headers,
    )
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store, private"
    assert "late synthetic failure" not in response.text
    monkeypatch.setattr(main, "nutrition_entries_payload", original)
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM nutrition_label_operations").fetchone()[0] == 0


def test_concurrent_same_key_creates_exactly_one_food_entry_and_receipt():
    headers = login()
    clear_label_rows()
    candidate = payload("label-concurrent-operation-0001")
    barrier = threading.Barrier(3)
    results: list[tuple[int, dict]] = []

    def submit() -> None:
        local = TestClient(app)
        local.cookies.update(client.cookies)
        barrier.wait()
        response = local.post("/api/nutrition/2026-08-30/label-add", json=copy.deepcopy(candidate), headers=headers)
        results.append((response.status_code, response.json()))

    threads = [threading.Thread(target=submit) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join()

    assert sorted(status for status, _ in results) == [200, 200]
    assert sorted(result["duplicate"] for _, result in results) == [False, True]
    assert len({result["id"] for _, result in results}) == 1
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM nutrition_label_operations").fetchone()[0] == 1


def test_structured_normalization_supports_aliases_basis_energy_and_salt():
    normalized = label_capture.normalize_label(
        {
            "name": "Mehrsprachig",
            "serving_quantity_g": "25",
            "per_serving": {
                "energy_kj": "523",
                "eiweiss_g": "2,5",
                "kohlenhydrate_g": "15",
                "fett_g": "5",
                "nahrungsfasern_g": "1,25",
                "davon_zucker_g": "7,5",
                "gesaettigte_fettsaeuren_g": "2",
                "salz_g": "0,125",
            },
        },
        require_complete=True,
    )
    assert normalized["per_100g"] == {
        "calories_kcal": 500.0,
        "protein_g": 10.0,
        "carbs_g": 60.0,
        "fat_g": 20.0,
        "fiber_g": 5.0,
        "sugar_g": 30.0,
        "saturated_fat_g": 8.0,
        "sodium_mg": 200.0,
    }


def test_label_add_accepts_typographic_swiss_grouping_apostrophe():
    headers = login()
    clear_label_rows()
    candidate = payload("label-typographic-grouping-0001")
    candidate["label"]["per_100g"]["energy_kj"] = "2’092"
    response = client.post("/api/nutrition/2026-08-30/label-add", json=candidate, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["food"]["calories_kcal"] == 500.0


@pytest.mark.parametrize(
    "change, message",
    [
        (("per_100g", "energy_kcal", "300"), "kcal and kJ"),
        (("per_serving", "protein_g", "8"), "per-serving and per-100g"),
        (("per_100g", "sodium_mg", "500"), "sodium and salt"),
        (("per_100g", "sugar_g", "70"), "sugar cannot exceed"),
        (("per_100g", "saturated_fat_g", "25"), "saturated fat cannot exceed"),
    ],
)
def test_structured_normalization_rejects_contradictions(change, message):
    candidate = payload()["label"]
    candidate["per_serving"] = {
        "energy_kcal": "200", "protein_g": "4", "carbs_g": "24", "fat_g": "8",
        "fiber_g": "2", "sugar_g": "12", "saturated_fat_g": "3,2", "sodium_mg": "80",
    }
    section, field, value = change
    candidate[section][field] = value
    if field in {"sugar_g", "saturated_fat_g"}:
        candidate.pop("per_serving")
    with pytest.raises(ValueError, match=message):
        label_capture.normalize_label(candidate, require_complete=True)


def test_unknown_stays_none_and_malformed_negative_nonfinite_fail_closed():
    normalized = label_capture.normalize_label({"name": "unknown", "per_100g": {}})
    assert all(value is None for value in normalized["per_100g"].values())
    for value in ("-1", "NaN", "Infinity", "1,2,3", object()):
        with pytest.raises(ValueError):
            label_capture.normalize_label({"name": "bad", "per_100g": {"protein_g": value}})
