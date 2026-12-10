"""Phase 2 schema/migration checks: additive foods columns, the CNF-only
unique index, and cnf_add_operations. All exercised against synthetic
temporary SQLite databases only.
"""
from __future__ import annotations

import sqlite3

import pytest


def test_existing_foods_migrate_source_version_and_source_updated_at(tmp_path, monkeypatch):
    from app import db

    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE foods (id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'user', "
            "source_id TEXT NOT NULL DEFAULT '', barcode TEXT NOT NULL DEFAULT '', "
            "name TEXT NOT NULL, last_used_at TEXT)"
        )
        conn.execute("INSERT INTO foods(id, name) VALUES (1, 'Legacy food')")
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    with db.connect() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(foods)")}
        row = conn.execute(
            "SELECT source_version, source_updated_at FROM foods WHERE id = 1"
        ).fetchone()
    assert {"source_version", "source_updated_at"} <= columns
    assert dict(row) == {"source_version": None, "source_updated_at": None}


def test_cnf_source_identity_unique_index_scopes_only_cnf_rows(tmp_path, monkeypatch):
    from app import db

    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health_os.db")
    db.init_db()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO foods(source, source_id, name) VALUES ('cnf', '10', 'Apple')"
        )
        conn.execute(
            "INSERT INTO foods(source, source_id, source_version, name) "
            "VALUES ('cnf', '10', '2026', 'Apple v2026')"
        )
        conn.commit()
        # A second identical (source_id, source_version) pair for source='cnf'
        # must collide...
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO foods(source, source_id, source_version, name) "
                "VALUES ('cnf', '10', '2026', 'Apple duplicate')"
            )
        conn.rollback()
        # ...but user/USDA rows sharing the same source_id are never constrained.
        conn.execute("INSERT INTO foods(source, source_id, name) VALUES ('user', '10', 'My apple')")
        conn.execute("INSERT INTO foods(source, source_id, name) VALUES ('usda', '10', 'USDA apple')")
        conn.execute("INSERT INTO foods(source, source_id, name) VALUES ('usda', '10', 'USDA apple again')")
        count = conn.execute("SELECT COUNT(*) FROM foods").fetchone()[0]
    assert count == 5


def test_cnf_add_operations_table_is_additive_and_bounded(tmp_path, monkeypatch):
    from app import db

    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health_os.db")
    db.init_db()
    with db.connect() as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "cnf_add_operations" in tables

        conn.execute(
            "INSERT INTO cnf_add_operations"
            "(idempotency_key, fingerprint, result_food_id, result_entry_id, target_date, target_meal) "
            "VALUES ('cnf-add-aaaaaaaa', ?, 1, 1, '2026-01-01', 'Lunch')",
            ("a" * 64,),
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO cnf_add_operations"
                "(idempotency_key, fingerprint, result_food_id, result_entry_id, target_date, target_meal) "
                "VALUES ('short', ?, 1, 1, '2026-01-01', 'Lunch')",
                ("a" * 64,),
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO cnf_add_operations"
                "(idempotency_key, fingerprint, result_food_id, result_entry_id, target_date, target_meal) "
                "VALUES ('cnf-add-bbbbbbbb', 'not-64-hex', 1, 1, '2026-01-01', 'Lunch')"
            )
        conn.rollback()

    # Deleting the produced food/entry never cascades: no FKs on this ledger.
    with db.connect() as conn:
        conn.execute("DELETE FROM foods")
        conn.execute("DELETE FROM nutrition_entries")
        row = conn.execute(
            "SELECT result_food_id, result_entry_id FROM cnf_add_operations WHERE idempotency_key = 'cnf-add-aaaaaaaa'"
        ).fetchone()
    assert dict(row) == {"result_food_id": 1, "result_entry_id": 1}


def test_cnf_add_operations_carries_no_names_or_notes():
    from app import db_schema

    table_start = db_schema.SCHEMA.index("CREATE TABLE IF NOT EXISTS cnf_add_operations")
    table_end = db_schema.SCHEMA.index(");", table_start)
    table_sql = db_schema.SCHEMA[table_start:table_end].lower()
    for forbidden in ("name", "note", "nutrient", "calorie", "protein"):
        assert forbidden not in table_sql
