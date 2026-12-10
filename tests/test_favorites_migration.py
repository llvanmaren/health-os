import sqlite3


def test_existing_food_catalog_migrates_favorite_additively(tmp_path, monkeypatch):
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
        row = conn.execute("SELECT name, is_favorite FROM foods WHERE id = 1").fetchone()
        indexes = {row["name"] for row in conn.execute("PRAGMA index_list(foods)")}
    assert "is_favorite" in columns
    assert dict(row) == {"name": "Legacy food", "is_favorite": 0}
    assert "idx_foods_favorite" in indexes