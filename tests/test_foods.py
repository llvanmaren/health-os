import json
import os
import tempfile
import threading

TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEST_DB.close()
os.environ.setdefault("HEALTH_OS_DB", TEST_DB.name)
os.environ.setdefault("HEALTH_OS_ADMIN_USERNAME", "owner")
os.environ.setdefault(
    "HEALTH_OS_ADMIN_PASSWORD_HASH",
    "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7",
)
os.environ.setdefault("HEALTH_OS_COOKIE_SECURE", "false")

import pytest
from fastapi.testclient import TestClient

from app import db, foods, off
from app.main import app
from app.clock import server_today
from app.nutrition_math import (
    ServingError,
    clean_per_100g,
    nutrients_for_entry,
    resolve_grams,
    scale_nutrients,
)
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

client = TestClient(app)


def auth_headers() -> dict[str, str]:
    response = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def clear_catalog():
    from app.db import connect

    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods")


# --- realistic Open Food Facts payloads (no live network is ever touched) ------

OFF_NUTELLA = {
    "status": "success",
    "code": "3017620422003",
    "product": {
        "code": "3017620422003",
        "product_name": "Nutella",
        "brands": "Ferrero,Nutella",
        "quantity": "400 g",
        "serving_size": "15 g",
        "serving_quantity": 15,
        "nutriments": {
            "energy-kcal_100g": 539,
            "proteins_100g": 6.3,
            "carbohydrates_100g": 57.5,
            "fat_100g": 30.9,
            "fiber_100g": 0,
            "sugars_100g": 56.3,
            "saturated-fat_100g": 10.6,
            "sodium_100g": 0.0428,  # grams -> 42.8 mg
        },
    },
}

OFF_NOT_FOUND = {"status": "failure", "code": "0000000000000", "product": None, "result": {"id": "product_not_found"}}


def make_fetcher(payload, calls=None):
    def _fetch(barcode):
        if calls is not None:
            calls.append(barcode)
        return payload
    return _fetch


# --- pure serving math ---------------------------------------------------------

def test_scale_nutrients_grams():
    per_100g = {"calories_kcal": 165, "protein_g": 31, "carbs_g": 0, "fat_g": 3.6}
    scaled = scale_nutrients(per_100g, 200)
    assert scaled["calories_kcal"] == 330
    assert scaled["protein_g"] == 62.0
    assert scaled["fat_g"] == 7.2
    assert scaled["carbs_g"] == 0.0


def test_scale_nutrients_missing_stays_none():
    scaled = scale_nutrients({"calories_kcal": 100}, 50)
    assert scaled["calories_kcal"] == 50
    assert scaled["protein_g"] is None
    assert scaled["sodium_mg"] is None


def test_clean_per_100g_rejects_negative_and_non_numeric():
    cleaned = clean_per_100g({"calories_kcal": -5, "protein_g": "abc", "fat_g": float("nan"), "carbs_g": 10})
    assert cleaned["calories_kcal"] is None
    assert cleaned["protein_g"] is None
    assert cleaned["fat_g"] is None
    assert cleaned["carbs_g"] == 10.0


def test_resolve_grams_units():
    assert resolve_grams(200, "g", None) == 200
    assert resolve_grams(2, "serving", 30) == 60
    with pytest.raises(ServingError):
        resolve_grams(1, "serving", None)  # no serving weight known
    with pytest.raises(ServingError):
        resolve_grams(0, "g", None)  # non-positive
    with pytest.raises(ServingError):
        resolve_grams(5, "handful", None)  # unsupported unit


def test_nutrients_for_entry_coalesces_none_to_zero():
    entry = nutrients_for_entry({"calories_kcal": 200}, 100)
    assert entry["calories"] == 200
    assert entry["protein_g"] == 0
    assert entry["sodium_mg"] == 0
    assert isinstance(entry["calories"], int)


# --- Open Food Facts normalization --------------------------------------------

def test_normalize_off_full_product():
    food = off.normalize_off_product(OFF_NUTELLA, "3017620422003")
    assert food["source"] == "off"
    assert food["name"] == "Nutella"
    assert food["brand"] == "Ferrero"
    assert food["barcode"] == "3017620422003"
    assert food["calories_kcal"] == 539.0
    assert food["sugar_g"] == 56.3
    assert food["saturated_fat_g"] == 10.6
    assert food["sodium_mg"] == 42.8
    assert food["serving_quantity_g"] == 15.0
    assert food["serving_label"] == "15 g"
    assert food["verified"] == 0


def test_normalize_off_salt_converts_to_sodium():
    payload = {"status": "success", "product": {"code": "1", "product_name": "Salty", "nutriments": {"salt_100g": 1.25}}}
    food = off.normalize_off_product(payload, "1")
    assert food["sodium_mg"] == 500.0  # 1.25 g salt / 2.5 * 1000


def test_normalize_off_derives_per_100g_from_serving():
    payload = {
        "status": "success",
        "product": {
            "code": "2",
            "product_name": "Per Serving Only",
            "serving_quantity": 50,
            "nutriments": {"energy-kcal_serving": 100, "proteins_serving": 5},
        },
    }
    food = off.normalize_off_product(payload, "2")
    assert food["calories_kcal"] == 200.0
    assert food["protein_g"] == 10.0


def test_normalize_off_kj_only_converts_to_kcal():
    payload = {"status": "success", "product": {"code": "3", "product_name": "KJ Food", "nutriments": {"energy_100g": 2000}}}
    food = off.normalize_off_product(payload, "3")
    assert food["calories_kcal"] == 478.0  # 2000 kJ / 4.184
    assert food["protein_g"] is None


def test_normalize_off_name_fallback_and_not_found():
    fallback = off.normalize_off_product(
        {"status": "success", "product": {"code": "4", "brands": "Acme", "quantity": "1 kg"}}, "4"
    )
    assert fallback["name"] == "Acme 1 kg"
    with pytest.raises(off.OffNotFound):
        off.normalize_off_product(OFF_NOT_FOUND, "0000000000000")


def test_lookup_off_food_uses_injected_fetcher():
    food = off.lookup_off_food("3017620422003", fetcher=make_fetcher(OFF_NUTELLA))
    assert food["name"] == "Nutella"


# --- catalog + API -------------------------------------------------------------

def test_mobile_shell_surfaces_food_capture_actions():
    response = client.get("/")
    assert response.status_code == 200
    # Nutrition leads with one coherent capture entry; Search/Scan/Photo/Manual are
    # now modes inside the food finder rather than separate top-level tiles.
    assert 'class="capture-label">Add food<' in response.text
    for mode, title in [("search", "Search"), ("scan", "Scan"), ("label", "Photo"), ("manual", "Manual")]:
        active = " active" if mode == "search" else ""
        selected = "true" if mode == "search" else "false"
        assert f'<button id="finder-mode-{mode}" type="button" class="mode-tab{active}" role="tab" aria-selected="{selected}">{title}</button>' in response.text
    assert 'id="finder-mode-manual"' in response.text
    assert 'id="food-review-modal"' in response.text


def test_foods_search_requires_auth():
    client.cookies.clear()
    response = client.get("/api/foods/search")
    assert response.status_code == 401


def test_create_and_search_food():
    headers = auth_headers()
    clear_catalog()
    response = client.post(
        "/api/foods",
        json={"name": "Chicken breast", "brand": "Migros", "calories_kcal": 165, "protein_g": 31, "fat_g": 3.6},
        headers=headers,
    )
    assert response.status_code == 200
    food = response.json()["food"]
    assert food["source"] == "user"
    assert food["verified"] is True

    results = client.get("/api/foods/search?q=chicken").json()["foods"]
    assert any(item["name"] == "Chicken breast" for item in results)
    # Barcode/brand also match.
    assert client.get("/api/foods/search?q=migros").json()["foods"]


def test_update_catalog_food_in_place_preserves_provenance_and_diary_snapshot(monkeypatch):
    headers = auth_headers()
    clear_catalog()
    monkeypatch.setattr(off, "fetch_off_product", make_fetcher(OFF_NUTELLA))
    preview = client.get("/api/foods/barcode/3017620422003", headers=headers).json()
    assert preview["cached"] is False
    logged = client.post(
        "/api/nutrition/2026-07-04/log-off-food",
        json={"meal": "Breakfast", "quantity": 100, "unit": "g", "food": preview["food"]},
        headers=headers,
    )
    assert logged.status_code == 200
    original = logged.json()["food"]
    original_entry = logged.json()["diary"]["meals"]["Breakfast"]["entries"][0]
    correction = {
        "name": "Nutella corrected", "brand": "Ferrero local", "barcode": "3017620422003",
        "calories_kcal": 500, "protein_g": 7, "carbs_g": 55, "fat_g": 29,
        "fiber_g": 2, "sugar_g": 50, "saturated_fat_g": 9, "sodium_mg": 40,
        "serving_quantity_g": 20, "serving_label": "1 tbsp (20 g)",
        "source": "off", "source_id": "spoofed", "verified": False,
    }
    response = client.put(f"/api/foods/{original['id']}", json=correction, headers=headers)
    assert response.status_code == 200
    corrected = response.json()["food"]
    assert corrected["id"] == original["id"]
    assert corrected["barcode"] == original["barcode"]
    assert corrected["source"] == "user"
    assert corrected["verified"] is True
    assert corrected["source_id"] == original["source_id"]
    assert corrected["fetched_at"] == original["fetched_at"]
    assert corrected["serving_quantity_g"] == 20
    assert corrected["serving_label"] == "1 tbsp (20 g)"
    scanned = client.get("/api/foods/barcode/3017620422003", headers=headers).json()
    assert scanned["cached"] is True
    assert scanned["food"]["id"] == original["id"]
    assert scanned["food"]["calories_kcal"] == 500
    diary = client.get("/api/nutrition/2026-07-04/entries").json()
    entry = diary["meals"]["Breakfast"]["entries"][0]
    assert entry["id"] == original_entry["id"]
    assert entry["food_name"] == "Nutella"
    assert entry["calories"] == 539


def test_update_food_requires_auth_csrf_and_existing_catalog_row():
    headers = auth_headers()
    clear_catalog()
    payload = {"name": "Correction", "calories_kcal": 1}
    assert client.put("/api/foods/999999", json=payload, headers=headers).status_code == 404
    assert client.put("/api/foods/999999", json=payload).status_code == 403
    client.cookies.clear()
    assert client.put("/api/foods/999999", json=payload).status_code == 401


@pytest.mark.parametrize("field,value", [
    ("calories_kcal", -1), ("protein_g", -0.1), ("serving_quantity_g", 0),
    ("sodium_mg", float("inf")), ("fat_g", float("nan")),
])
def test_update_food_rejects_nonfinite_and_negative_numbers(field, value):
    headers = auth_headers()
    clear_catalog()
    food = client.post("/api/foods", json={"name": "Valid", "calories_kcal": 10}, headers=headers).json()["food"]
    if value != value:
        body = '{"name":"Invalid","fat_g":NaN}'
    elif value == float("inf"):
        body = '{"name":"Invalid","sodium_mg":Infinity}'
    else:
        body = json.dumps({"name": "Invalid", field: value})
    response = client.put(
        f"/api/foods/{food['id']}", content=body,
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert client.get("/api/foods/search?q=Valid").json()["foods"][0]["name"] == "Valid"


def test_food_edit_ui_and_cache_bust_are_wired():
    html = client.get("/").text + "\n" + client.get("/static/app.js").text
    assert 'id="review-edit-food"' in html
    assert 'id="review-save-edit"' in html
    assert 'id="review-cancel-edit"' in html
    assert 'id="review-serving-label-input"' in html
    assert "method: 'PUT'" in html
    assert "updateReviewTotals();" in html
    submit = html.split("async function submitReview", 1)[1].split("// >>> ENTRY_CORRECTION", 1)[0]
    assert "reviewFood.source === 'off'" in submit
    assert "/api/nutrition/${date}/log-off-food" in submit
    assert "payload.food = { ...reviewFood }" in submit
    assert f"/static/styles.css?v={SHELL_VERSION}" in html
    sw = client.get("/service-worker.js").text
    assert f"personal-health-os-v{SHELL_VERSION}" in sw
    assert f"/static/styles.css?v={SHELL_VERSION}" in sw


def test_favorite_toggle_requires_csrf_and_preserves_provenance():
    headers = auth_headers()
    clear_catalog()
    food = client.post(
        "/api/foods", json={"name": "Pinned oats", "calories_kcal": 380}, headers=headers
    ).json()["food"]
    assert food["is_favorite"] is False
    assert client.put(f"/api/foods/{food['id']}/favorite", json={"is_favorite": True}).status_code == 403
    response = client.put(
        f"/api/foods/{food['id']}/favorite", json={"is_favorite": True}, headers=headers
    )
    assert response.status_code == 200
    assert response.json()["food"]["is_favorite"] is True
    assert response.json()["food"]["source"] == food["source"]
    assert client.put("/api/foods/999999/favorite", json={"is_favorite": True}, headers=headers).status_code == 404


def test_search_ranks_favorite_then_selected_meal_recent_without_losing_source():
    from app.db import connect

    headers = auth_headers()
    clear_catalog()
    favorite = client.post("/api/foods", json={"name": "Favorite", "calories_kcal": 1}, headers=headers).json()["food"]
    lunch = client.post("/api/foods", json={"name": "Lunch recent", "calories_kcal": 1}, headers=headers).json()["food"]
    dinner = client.post("/api/foods", json={"name": "Dinner recent", "calories_kcal": 1}, headers=headers).json()["food"]
    client.put(f"/api/foods/{favorite['id']}/favorite", json={"is_favorite": True}, headers=headers)
    with connect() as conn:
        for food, meal, created in ((lunch, "Lunch", "2026-07-10 12:00:00"), (dinner, "Dinner", "2026-07-11 18:00:00")):
            conn.execute(
                "INSERT INTO nutrition_entries(date, meal, food_name, food_id, source, created_at) VALUES ('2026-07-11', ?, ?, ?, 'user', ?)",
                (meal, food["name"], food["id"], created),
            )
    results = client.get("/api/foods/search?meal=Lunch").json()["foods"]
    assert [item["name"] for item in results[:2]] == ["Favorite", "Lunch recent"]
    assert results[1]["meal_last_used_at"] == "2026-07-10 12:00:00"
    assert all(item["source"] == "user" for item in results)
    assert client.get("/api/foods/search?meal=Brunch").status_code == 422


def test_finder_has_phone_first_sections_and_reuse_confirmation():
    html = client.get("/").text + "\n" + client.get("/static/app.js").text
    assert 'id="finder-meal"' in html
    # S43: the group header uses the app's spelling ("Favourites", as the star's label does).
    assert 'food-result-section"><h3>Favourites' in html
    assert 'data-favorite-index' in html
    assert 'method: \'PUT\'' in html
    assert "openReview(food, { custom: false, meal:" in html
    assert 'id="review-quantity"' in html and 'id="review-unit"' in html
    assert 'id="review-meal"' in html and 'id="review-add-button"' in html


def test_search_empty_query_returns_recent_used_first():
    headers = auth_headers()
    clear_catalog()
    client.post("/api/foods", json={"name": "Rarely Used", "calories_kcal": 100}, headers=headers)
    used = client.post("/api/foods", json={"name": "Frequently Used", "calories_kcal": 100}, headers=headers).json()["food"]
    # Log the second food so it becomes "recent".
    client.post(
        "/api/nutrition/2026-07-01/log-food",
        json={"meal": "Lunch", "quantity": 100, "unit": "g", "food_id": used["id"]},
        headers=headers,
    )
    recents = client.get("/api/foods/search").json()["foods"]
    assert recents[0]["name"] == "Frequently Used"


def test_barcode_lookup_is_read_only_until_explicit_cache_mutation(monkeypatch):
    headers = auth_headers()
    clear_catalog()
    calls: list[str] = []
    monkeypatch.setattr(off, "fetch_off_product", make_fetcher(OFF_NUTELLA, calls))

    first = client.get("/api/foods/barcode/3017620422003", headers=headers)
    assert first.status_code == 200
    assert first.json()["cached"] is False
    assert first.json()["food"]["name"] == "Nutella"
    assert first.json()["food"].get("id") is None
    assert client.get("/api/foods/search?q=nutella").json()["foods"] == []

    second = client.get("/api/foods/barcode/3017620422003", headers=headers)
    assert second.status_code == 200
    assert second.json()["cached"] is False
    assert calls == ["3017620422003", "3017620422003"]

    reviewed = second.json()["food"]
    atomic_payload = {
        "meal": "Breakfast",
        "quantity": 100,
        "unit": "g",
        "food": reviewed,
    }
    assert client.post(
        "/api/nutrition/2026-07-06/log-off-food", json=atomic_payload
    ).status_code == 403
    mismatched = {**reviewed, "source_id": "12345678"}
    assert client.post(
        "/api/nutrition/2026-07-06/log-off-food",
        json={**atomic_payload, "food": mismatched},
        headers=headers,
    ).status_code == 422
    saved = client.post(
        "/api/nutrition/2026-07-06/log-off-food",
        json=atomic_payload,
        headers=headers,
    )
    assert saved.status_code == 200
    assert saved.json()["food"]["id"] is not None
    assert saved.json()["food"]["name"] == reviewed["name"]
    assert saved.json()["food"]["calories_kcal"] == reviewed["calories_kcal"]

    third = client.get("/api/foods/barcode/3017620422003", headers=headers)
    assert third.status_code == 200
    assert third.json()["cached"] is True
    # The explicit mutation persists the reviewed snapshot; it does not re-fetch.
    assert calls == ["3017620422003", "3017620422003"]
    assert len(client.get("/api/foods/search?q=nutella").json()["foods"]) == 1
    entry = saved.json()["diary"]["meals"]["Breakfast"]["entries"][0]
    assert entry["food_name"] == reviewed["name"]
    assert entry["calories"] == reviewed["calories_kcal"]


def test_reviewed_off_candidate_is_persisted_and_logged_atomically(monkeypatch):
    headers = auth_headers()
    clear_catalog()
    monkeypatch.setattr(off, "fetch_off_product", make_fetcher(OFF_NUTELLA))
    reviewed = client.get(
        "/api/foods/barcode/3017620422003", headers=headers
    ).json()["food"]

    response = client.post(
        "/api/nutrition/2026-07-06/log-off-food",
        json={
            "meal": "Breakfast",
            "quantity": 100,
            "unit": "g",
            "food": reviewed,
        },
        headers=headers,
    )

    assert response.status_code == 200
    entry = response.json()["diary"]["meals"]["Breakfast"]["entries"][0]
    assert entry["food_name"] == reviewed["name"]
    assert entry["calories"] == reviewed["calories_kcal"]
    assert entry["source"] == "off"


def test_atomic_off_log_keeps_reviewed_snapshot_during_competing_catalog_update(monkeypatch):
    headers = auth_headers()
    clear_catalog()
    monkeypatch.setattr(off, "fetch_off_product", make_fetcher(OFF_NUTELLA))
    reviewed = client.get(
        "/api/foods/barcode/3017620422003", headers=headers
    ).json()["food"]
    original_upsert = foods.upsert_off_food
    writer_attempted = threading.Event()
    writer_threads: list[threading.Thread] = []

    def racing_upsert(connection, normalized):
        stored = original_upsert(connection, normalized)
        changed = {**normalized, "name": "Changed B", "calories_kcal": 999}

        def competing_writer():
            writer_attempted.set()
            with db.connect() as competing_connection:
                original_upsert(competing_connection, changed)

        thread = threading.Thread(target=competing_writer)
        thread.start()
        writer_threads.append(thread)
        assert writer_attempted.wait(timeout=1)
        return stored

    monkeypatch.setattr(foods, "upsert_off_food", racing_upsert)
    response = client.post(
        "/api/nutrition/2026-07-07/log-off-food",
        json={
            "meal": "Breakfast",
            "quantity": 100,
            "unit": "g",
            "food": reviewed,
        },
        headers=headers,
    )
    for thread in writer_threads:
        thread.join(timeout=2)
        assert not thread.is_alive()

    assert response.status_code == 200
    entry = response.json()["diary"]["meals"]["Breakfast"]["entries"][0]
    assert entry["food_name"] == reviewed["name"]
    assert entry["calories"] == reviewed["calories_kcal"]
    catalog = client.get("/api/foods/search?q=changed").json()["foods"]
    assert catalog[0]["name"] == "Changed B"
    assert catalog[0]["calories_kcal"] == 999


def test_barcode_lookup_not_found_returns_404(monkeypatch):
    headers = auth_headers()
    clear_catalog()
    monkeypatch.setattr(off, "fetch_off_product", make_fetcher(OFF_NOT_FOUND))
    response = client.get("/api/foods/barcode/0000000000000", headers=headers)
    assert response.status_code == 404
    assert "custom food" in response.json()["detail"]


def test_barcode_lookup_unavailable_returns_502(monkeypatch):
    headers = auth_headers()
    clear_catalog()

    def _boom(barcode):
        raise off.OffUnavailable("timeout")

    monkeypatch.setattr(off, "fetch_off_product", _boom)
    response = client.get("/api/foods/barcode/3017620422003", headers=headers)
    assert response.status_code == 502


def test_barcode_invalid_returns_400():
    headers = auth_headers()
    response = client.get("/api/foods/barcode/12345", headers=headers)
    assert response.status_code == 400


def test_log_food_by_id_scales_and_updates_diary():
    headers = auth_headers()
    clear_catalog()
    food = client.post(
        "/api/foods",
        json={"name": "Chicken breast", "calories_kcal": 165, "protein_g": 31, "carbs_g": 0, "fat_g": 3.6},
        headers=headers,
    ).json()["food"]

    response = client.post(
        "/api/nutrition/2026-07-02/log-food",
        json={"meal": "Dinner", "quantity": 200, "unit": "g", "food_id": food["id"]},
        headers=headers,
    )
    assert response.status_code == 200
    diary = response.json()["diary"]
    assert diary["totals"]["calories"] == 330
    assert diary["totals"]["protein_g"] == 62.0
    assert diary["meals"]["Dinner"]["entries"][0]["serving"] == "200 g"
    assert diary["meals"]["Dinner"]["entries"][0]["source"] == "user"


def test_log_food_by_serving_unit():
    headers = auth_headers()
    clear_catalog()
    food = client.post(
        "/api/foods",
        json={"name": "Cereal", "calories_kcal": 400, "serving_quantity_g": 30, "serving_label": "1 cup (30 g)"},
        headers=headers,
    ).json()["food"]
    response = client.post(
        "/api/nutrition/2026-07-02/log-food",
        json={"meal": "Breakfast", "quantity": 2, "unit": "serving", "food_id": food["id"]},
        headers=headers,
    )
    assert response.status_code == 200
    entry = response.json()["diary"]["meals"]["Breakfast"]["entries"][0]
    assert entry["calories"] == 240  # 400 * 60/100
    assert "60 g" in entry["serving"]


def test_log_food_inline_custom_food_persists_for_reuse():
    headers = auth_headers()
    clear_catalog()
    # Unknown barcode fallback: user reviews a custom food inline.
    response = client.post(
        "/api/nutrition/2026-07-03/log-food",
        json={
            "meal": "Snacks",
            "quantity": 50,
            "unit": "g",
            "food": {"name": "Homemade granola", "barcode": "9999999999999", "calories_kcal": 450, "protein_g": 10},
        },
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["diary"]["totals"]["calories"] == 225

    # The custom food is now searchable and resolves future scans locally.
    assert client.get("/api/foods/search?q=granola").json()["foods"]
    cached = client.get("/api/foods/barcode/9999999999999", headers=headers)
    assert cached.status_code == 200
    assert cached.json()["cached"] is True
    assert cached.json()["food"]["source"] == "user"


def test_log_food_requires_csrf():
    auth_headers()  # authenticated session cookie, but no CSRF header
    response = client.post(
        "/api/nutrition/2026-07-02/log-food",
        json={"meal": "Dinner", "quantity": 100, "unit": "g", "food_id": 1},
    )
    assert response.status_code == 403


def test_log_food_requires_exactly_one_food_reference():
    headers = auth_headers()
    both = client.post(
        "/api/nutrition/2026-07-02/log-food",
        json={"meal": "Dinner", "quantity": 100, "unit": "g", "food_id": 1, "food": {"name": "X", "calories_kcal": 1}},
        headers=headers,
    )
    assert both.status_code == 422
    neither = client.post(
        "/api/nutrition/2026-07-02/log-food",
        json={"meal": "Dinner", "quantity": 100, "unit": "g"},
        headers=headers,
    )
    assert neither.status_code == 422


def test_log_food_flows_into_status_totals():
    from datetime import date

    headers = auth_headers()
    clear_catalog()
    food = client.post(
        "/api/foods",
        json={"name": "Protein shake", "calories_kcal": 100, "protein_g": 20},
        headers=headers,
    ).json()["food"]
    today = server_today().isoformat()
    client.post(
        f"/api/nutrition/{today}/log-food",
        json={"meal": "Snacks", "quantity": 300, "unit": "g", "food_id": food["id"]},
        headers=headers,
    )
    status = client.get("/api/status").json()
    assert status["nutrition"]["source"] == "entries"
    assert status["nutrition"]["calories"] == 300
    assert status["nutrition"]["protein_g"] == 60.0
