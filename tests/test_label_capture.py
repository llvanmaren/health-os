from fastapi.testclient import TestClient

from app import label_capture
from app.db import connect
from app.main import app


client = TestClient(app)


def _login() -> dict[str, str]:
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def test_label_extraction_status_is_authenticated_private_and_truthfully_disabled():
    client.cookies.clear()
    denied = client.get("/api/nutrition-label/capabilities")
    assert denied.status_code == 401
    assert denied.headers["cache-control"] == "no-store, private"

    _login()
    response = client.get("/api/nutrition-label/capabilities")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    # Issue #143 added a reviewed OpenAI extractor, so this verdict is now
    # derived from the server-side vision gate rather than hard-coded. With no
    # key/flag/model/cap configured — the state of this test environment and of
    # production until Luka installs a key — it must still read as disabled.
    body = response.json()
    assert body["state"] == "disabled"
    assert body["provider"] is None
    assert body["accepts_upload"] is False
    assert body["reason"] == "owner_configuration_required"
    assert body["alternatives"] == ["barcode", "search", "manual"]
    assert body["vision"]["state"] == "disabled"
    assert body["vision"]["reason"] == "not_enabled"
    assert body["vision"]["accepts_upload"] is False
    assert "api_key" not in response.text


def _label_add_payload(key: str = "label-test-operation-0001") -> dict:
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
            "barcode": "",
            "serving_label": "1 bar (40 g)",
            "serving_quantity_g": 40,
            "per_100g": {
                "calories_kcal": 500,
                "protein_g": 10,
                "carbs_g": 60,
                "fat_g": 20,
                "fiber_g": 5,
                "sugar_g": 30,
                "saturated_fat_g": 8,
                "sodium_mg": 200,
            },
        },
    }


def test_label_add_is_atomic_and_exact_replay_is_idempotent():
    headers = _login()
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_label_operations")
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods")

    first = client.post(
        "/api/nutrition/2026-08-30/label-add",
        json=_label_add_payload(),
        headers=headers,
    )
    replay = client.post(
        "/api/nutrition/2026-08-30/label-add",
        json=_label_add_payload(),
        headers=headers,
    )

    assert first.status_code == 200
    assert replay.status_code == 200
    assert first.json()["duplicate"] is False
    assert replay.json()["duplicate"] is True
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["food"]["id"] == first.json()["food"]["id"]
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM foods").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 1


def test_label_add_rejects_changed_key_reuse_and_incomplete_nutrients_without_writes():
    headers = _login()
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_label_operations")
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods")
    first = client.post(
        "/api/nutrition/2026-08-30/label-add",
        json=_label_add_payload("label-test-operation-" + "0002"),
        headers=headers,
    )
    assert first.status_code == 200
    changed = _label_add_payload("label-test-operation-" + "0002")
    changed["label"]["per_100g"]["protein_g"] = 11
    conflict = client.post("/api/nutrition/2026-08-30/label-add", json=changed, headers=headers)
    assert conflict.status_code == 409
    assert conflict.headers["cache-control"] == "no-store, private"

    incomplete = _label_add_payload("label-test-operation-0003")
    incomplete["label"]["per_100g"].pop("fiber_g")
    rejected = client.post("/api/nutrition/2026-08-30/label-add", json=incomplete, headers=headers)
    assert rejected.status_code == 422
    assert rejected.headers["cache-control"] == "no-store, private"
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE date = '2026-08-30'").fetchone()[0] == 1


def test_disabled_capability_boundary_has_no_media_accepting_seam():
    assert not hasattr(label_capture, "DISABLED_EXTRACTOR")
    assert not hasattr(label_capture, "LabelExtractor")
    assert label_capture.DISABLED_CAPABILITIES.as_dict()["accepts_upload"] is False


def test_structured_normalization_supports_swiss_numbers_energy_servings_and_salt():
    normalized = label_capture.normalize_label({
        "name": "Fixture",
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
        "per_serving": {
            "calories_kcal": "200",
            "protein_g": "4",
            "carbs_g": "24",
            "fat_g": "8",
            "fiber_g": "2",
            "sugar_g": "12",
            "saturated_fat_g": "3,2",
            "sodium_mg": "80",
        },
    }, require_complete=True)
    assert normalized["per_100g"]["calories_kcal"] == 500
    assert normalized["per_100g"]["sodium_mg"] == 200
