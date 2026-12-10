"""Synthetic pantry/diary integration contracts."""
import sqlite3
import pytest
from app import foods, pantry, entry_corrections as edits

@pytest.fixture
def db(tmp_path, monkeypatch):
    # Fully migrated synthetic DB (raw SCHEMA lacks additive migration columns).
    from app import db as app_db
    monkeypatch.setattr(app_db, "DB_PATH", tmp_path / "pantry.db")
    app_db.init_db()
    conn = app_db.connect()
    yield conn
    conn.close()

def setup(conn, unit="g", stock=100, linked=True):
    food = foods.insert_food(conn, dict(name="Greek yogurt", source="user", protein_g=15,
        serving_quantity_g=50))
    item = pantry.create_item(conn, name=food["name"], category="", unit=unit,
        current_quantity=stock, reorder_threshold=20, target_quantity=100,
        quality_notes="", food_id=food["id"] if linked else None)
    conn.commit()
    return food, item

def log(conn, food, quantity=2, unit="serving", grams=100):
    return foods.log_food_entry(conn, entry_date="2045-01-02", meal="Lunch", food=food,
        grams=grams, serving_desc="synthetic portion", quantity=quantity, unit=unit)

def stock(conn, item):
    return pantry.get_item(conn, item["id"])["current_quantity"]

@pytest.mark.parametrize("unit,quantity,grams,expected", [("g", 1, 50, 50),
    ("serving", 2, 100, 98), ("item", 2, 100, 98), ("package", 2, 100, 98),
    ("ml", 2, 100, 100), ("kg", 2, 100, 100), ("g", 4, 200, 0)])
def test_deduction(db, unit, quantity, grams, expected):
    food, item = setup(db, unit)
    log(db, food, quantity=quantity, grams=grams)
    assert stock(db, item) == expected

@pytest.mark.parametrize("ambiguous", [False, True])
def test_no_unique_link(db, ambiguous):
    food, item = setup(db, linked=ambiguous)
    if ambiguous:
        pantry.create_item(db, name="second", category="", unit="g", current_quantity=100,
            reorder_threshold=0, target_quantity=100, quality_notes="", food_id=food["id"])
    log(db, food)
    assert stock(db, item) == 100

def test_replay_and_low_stock(db):
    food, item = setup(db)
    entry = log(db, food)
    pantry.deduct_entry(db, entry, grams=100, quantity=2, unit="serving")
    assert stock(db, item) == 0
    assert db.execute("SELECT count(*) FROM pantry_adjustments").fetchone()[0] == 1
    assert pantry.build_pantry_view(db)["low_stock"][0]["id"] == item["id"]

def change(conn, entry, action, revision):
    payload = edits.ChangeRequest(action=action, expected_revision=revision,
        date="2045-01-02", meal="Lunch", notes="")
    review = edits.preview_change(conn, entry, payload)
    conn.commit()
    commit = edits.CommitChange(**payload.model_dump(), review_fingerprint=review["review_fingerprint"],
        idempotency_key=f"pantry-test-{revision}-{action}")
    with conn:
        edits.commit_change(conn, entry, commit)
    with conn:
        edits.commit_change(conn, entry, commit)

def test_delete_restore_clamped_and_repeated(db):
    food, item = setup(db, stock=30)
    entry = log(db, food)
    db.commit()
    assert stock(db, item) == 0
    for revision in (0, 2):
        change(db, entry, "delete", revision)
        assert stock(db, item) == 30
        change(db, entry, "restore", revision + 1)
        assert stock(db, item) == 0

def test_rollback(db):
    food, item = setup(db)
    log(db, food)
    db.rollback()
    assert stock(db, item) == 100
    assert db.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 0

def test_protein_options(db):
    assert pantry.protein_options(db) == []
    food, item = setup(db)
    other = foods.insert_food(db, dict(name="Chicken", source="user", protein_g=25))
    pantry.create_item(db, name="Chicken thighs", category="", unit="g", current_quantity=50,
        reorder_threshold=0, target_quantity=100, quality_notes="", food_id=other["id"])
    assert [x["name"] for x in pantry.protein_options(db)] == ["Chicken thighs", "Greek yogurt"]
    assert len(pantry.protein_options(db, limit=1)) == 1
    db.execute("UPDATE pantry_items SET current_quantity=0")
    assert pantry.protein_options(db) == []

def test_missing_tables():
    with sqlite3.connect(":memory:") as conn:
        assert pantry.protein_options(conn) == []
