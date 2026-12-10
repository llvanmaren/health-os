"""Issue #24 one-tap reuse: catalog foods remember the last-logged portion.

Logging a food stores the amount + unit the user actually chose on the catalog
row so the review sheet can pre-fill the same portion next time (tap -> Add).
These tests cover persistence, latest-wins, unit canonicalization, inline custom
foods, additive migration, and the shell wiring. No network is ever touched.
"""
import os
import sqlite3
import tempfile

TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEST_DB.close()
os.environ.setdefault("HEALTH_OS_DB", TEST_DB.name)
os.environ.setdefault("HEALTH_OS_ADMIN_USERNAME", "owner")
os.environ.setdefault(
    "HEALTH_OS_ADMIN_PASSWORD_HASH",
    "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7",
)
os.environ.setdefault("HEALTH_OS_COOKIE_SECURE", "false")

from fastapi.testclient import TestClient

from app.foods import canonical_unit
from app.main import app

client = TestClient(app)


def auth_headers() -> dict[str, str]:
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def clear_catalog() -> None:
    from app.db import connect

    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods")


def create_food(headers: dict[str, str], **overrides) -> dict:
    payload = {
        "name": "Almonds",
        "calories_kcal": 579,
        "protein_g": 21,
        "carbs_g": 22,
        "fat_g": 50,
        "serving_quantity_g": 28,
        "serving_label": "1 oz (28 g)",
    }
    payload.update(overrides)
    response = client.post("/api/foods", json=payload, headers=headers)
    assert response.status_code == 200
    return response.json()["food"]


def find_in_search(food_id: int) -> dict | None:
    for food in client.get("/api/foods/search").json()["foods"]:
        if food["id"] == food_id:
            return food
    return None


def test_new_food_has_no_remembered_portion():
    headers = auth_headers()
    clear_catalog()
    food = create_food(headers)
    assert food["last_quantity"] is None
    assert food["last_unit"] == ""


def test_logging_remembers_grams_portion_for_prefill():
    headers = auth_headers()
    clear_catalog()
    food = create_food(headers, serving_quantity_g=None, serving_label="")
    response = client.post(
        "/api/nutrition/2026-07-14/log-food",
        json={"meal": "Snacks", "quantity": 40, "unit": "g", "food_id": food["id"]},
        headers=headers,
    )
    assert response.status_code == 200
    stored = response.json()["food"]
    assert stored["last_quantity"] == 40
    assert stored["last_unit"] == "g"
    # The remembered portion must also surface through search so the finder and
    # review sheet can pre-fill it on the next tap.
    assert find_in_search(food["id"])["last_quantity"] == 40


def test_logging_remembers_serving_portion_and_latest_wins():
    headers = auth_headers()
    clear_catalog()
    food = create_food(headers)  # labelled 28 g serving
    first = client.post(
        "/api/nutrition/2026-07-14/log-food",
        json={"meal": "Breakfast", "quantity": 2, "unit": "serving", "food_id": food["id"]},
        headers=headers,
    )
    assert first.json()["food"]["last_quantity"] == 2
    assert first.json()["food"]["last_unit"] == "serving"
    # Re-logging with a different portion overwrites the remembered one.
    second = client.post(
        "/api/nutrition/2026-07-14/log-food",
        json={"meal": "Lunch", "quantity": 15, "unit": "g", "food_id": food["id"]},
        headers=headers,
    )
    assert second.json()["food"]["last_quantity"] == 15
    assert second.json()["food"]["last_unit"] == "g"


def test_logging_inline_custom_food_remembers_its_portion():
    headers = auth_headers()
    clear_catalog()
    body = {
        "meal": "Dinner",
        "quantity": 120,
        "unit": "g",
        "food": {"name": "Homemade soup", "calories_kcal": 40},
    }
    response = client.post("/api/nutrition/2026-07-14/log-food", json=body, headers=headers)
    assert response.status_code == 200
    stored = response.json()["food"]
    assert stored["id"] is not None
    assert stored["last_quantity"] == 120
    assert stored["last_unit"] == "g"


def test_canonical_unit_collapses_spellings():
    assert canonical_unit("serving") == "serving"
    assert canonical_unit("servings") == "serving"
    assert canonical_unit("Portion") == "serving"
    assert canonical_unit("g") == "g"
    assert canonical_unit("grams") == "g"
    assert canonical_unit(None) == "g"
    assert canonical_unit("") == "g"


def test_legacy_catalog_migrates_last_portion_columns_additively(tmp_path, monkeypatch):
    from app import db

    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE foods (id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
            "barcode TEXT NOT NULL DEFAULT '', last_used_at TEXT)"
        )
        conn.execute("INSERT INTO foods(id, name) VALUES (1, 'Legacy food')")
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    with db.connect() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(foods)")}
        row = conn.execute(
            "SELECT name, last_quantity, last_unit FROM foods WHERE id = 1"
        ).fetchone()
    assert {"last_quantity", "last_unit"} <= columns
    assert dict(row) == {"name": "Legacy food", "last_quantity": None, "last_unit": ""}


def test_review_sheet_prefills_remembered_portion_in_shell():
    html = client.get("/").text + "\n" + client.get("/static/app.js").text
    assert "prefilledFromHistory" in html
    assert "food.last_quantity" in html
    assert "Prefilled your usual portion" in html
