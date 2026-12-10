from __future__ import annotations

import json
import sqlite3

import pytest

from app import nutrition_knowledge as nk


def memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        PRAGMA foreign_keys=ON;
        CREATE TABLE nutrition_entries(id INTEGER PRIMARY KEY, calories REAL NOT NULL DEFAULT 0,
          protein_g REAL NOT NULL DEFAULT 0, carbs_g REAL NOT NULL DEFAULT 0, fat_g REAL NOT NULL DEFAULT 0,
          fiber_g REAL NOT NULL DEFAULT 0, sugar_g REAL NOT NULL DEFAULT 0,
          saturated_fat_g REAL NOT NULL DEFAULT 0, sodium_mg REAL NOT NULL DEFAULT 0);
        CREATE TABLE meal_template_items(id INTEGER PRIMARY KEY);
        """ + nk.SCHEMA
    )
    return conn


def test_known_zero_is_distinct_from_unknown_and_storage_subtotal() -> None:
    knowledge = nk.from_explicit_values({"calories": 120, "sugar_g": 0})
    assert tuple(knowledge) == nk.NUTRIENT_KEYS
    assert knowledge["sugar_g"] == {
        "known_total": 0.0, "known_count": 1, "unknown_count": 0,
        "unverified_count": 0, "value": 0.0,
    }
    assert knowledge["fiber_g"]["known_total"] is None
    assert knowledge["fiber_g"]["value"] is None
    assert knowledge["fiber_g"]["unknown_count"] == 1
    assert nk.compatibility_subtotals(knowledge)["fiber_g"] == 0


def test_mixed_observations_preserve_known_subtotal_but_not_complete_value() -> None:
    known = nk.from_explicit_values({"calories": 100, "sugar_g": 0})
    missing = nk.from_explicit_values({"protein_g": 5})
    mixed = nk.aggregate([known, missing])
    assert mixed["calories"]["known_total"] == 100
    assert mixed["calories"]["known_count"] == 1
    assert mixed["calories"]["unknown_count"] == 1
    assert mixed["calories"]["value"] is None
    assert mixed["sugar_g"]["known_total"] == 0
    assert mixed["sugar_g"]["value"] is None
    scaled = nk.scale(mixed, 2)
    assert scaled["calories"]["known_total"] == 200
    assert scaled["calories"]["unknown_count"] == 1


def test_empty_and_invalid_metadata_fail_closed() -> None:
    empty = nk.aggregate([])
    assert all(v == {"known_total": None, "known_count": 0, "unknown_count": 0,
                            "unverified_count": 0, "value": None} for v in empty.values())
    with pytest.raises(ValueError):
        nk.from_explicit_values({"calories": float("nan")})
    with pytest.raises(ValueError):
        nk.from_explicit_values({"calories": -1})
    conn = memory_db()
    conn.execute("INSERT INTO nutrition_entries(id, calories) VALUES (1, 91)")
    conn.execute("INSERT INTO nutrition_knowledge VALUES ('entry','1','{}')")
    loaded = nk.load(conn, "entry", "1", recorded_values={"calories": 91})
    assert loaded["calories"]["value"] is None
    assert loaded["calories"]["unverified_count"] == 1


def test_legacy_row_without_sidecar_is_unverified_not_zero_or_complete() -> None:
    conn = memory_db()
    conn.execute("INSERT INTO nutrition_entries(id, calories, sugar_g) VALUES (4, 91, 0)")
    row = dict(conn.execute("SELECT * FROM nutrition_entries WHERE id=4").fetchone())
    loaded = nk.load(conn, "entry", "4", recorded_values=row)
    assert loaded["calories"]["known_total"] is None
    assert loaded["calories"]["value"] is None
    assert loaded["calories"]["unverified_count"] == 1
    assert loaded["sugar_g"]["value"] is None


def test_store_clone_and_delete_restore_snapshot_preserve_exact_knowledge() -> None:
    conn = memory_db()
    for entry_id in (1, 2, 3):
        conn.execute("INSERT INTO nutrition_entries(id) VALUES (?)", (entry_id,))
    original = nk.aggregate([
        nk.from_explicit_values({"calories": 100, "sugar_g": 0}),
        nk.from_explicit_values({"protein_g": 3}),
    ])
    nk.store(conn, "entry", "1", original)
    nk.clone(conn, "entry", "1", "entry", "2")
    snapshot = nk.snapshot(conn, "entry", "2", recorded_values={})
    conn.execute("DELETE FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key='2'")
    nk.restore_snapshot(conn, "entry", "2", snapshot)
    nk.clone(conn, "entry", "2", "entry", "3")
    assert nk.load(conn, "entry", "3", recorded_values={}) == original


def test_read_path_never_writes_or_backfills() -> None:
    conn = memory_db()
    conn.execute("INSERT INTO nutrition_entries(id, calories) VALUES (7, 40)")
    before = conn.total_changes
    assert nk.load(conn, "entry", "7", recorded_values={"calories": 40})["calories"]["value"] is None
    assert conn.total_changes == before
    assert conn.execute("SELECT count(*) FROM nutrition_knowledge").fetchone()[0] == 0


def test_bounded_canonical_json_and_exact_eight_keys() -> None:
    conn = memory_db()
    conn.execute("INSERT INTO nutrition_entries(id) VALUES (8)")
    value = nk.from_explicit_values({"calories": 1})
    nk.store(conn, "entry", "8", value)
    raw = conn.execute("SELECT knowledge_json FROM nutrition_knowledge").fetchone()[0]
    assert len(raw) <= nk.MAX_JSON_LENGTH
    assert json.loads(raw)["version"] == 1
    assert set(json.loads(raw)["nutrients"]) == set(nk.NUTRIENT_KEYS)


def test_read_without_sidecar_schema_fails_closed_without_writing() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE nutrition_entries(id INTEGER PRIMARY KEY, calories REAL NOT NULL)")
    conn.execute("INSERT INTO nutrition_entries VALUES (1, 42)")
    before = conn.total_changes
    loaded = nk.load(conn, "entry", 1, recorded_values={"calories": 42})
    assert loaded["calories"]["value"] is None
    assert loaded["calories"]["unverified_count"] == 1
    assert conn.total_changes == before
    assert conn.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='nutrition_knowledge'"
    ).fetchone()[0] == 0


def test_malformed_sidecar_shapes_and_nonfinite_values_fail_closed() -> None:
    conn = memory_db()
    conn.execute("INSERT INTO nutrition_entries(id) VALUES (9)")
    malformed = [
        '{"version":1,"nutrients":{}}',
        '{"version":1,"nutrients":{"calories":{"value":0}}}',
        '{"version":1,"nutrients":{"calories":{"known_total":NaN}}}',
    ]
    for raw in malformed:
        conn.execute(
            "INSERT INTO nutrition_knowledge VALUES ('entry','9',?) "
            "ON CONFLICT(entity_kind,entity_key) DO UPDATE SET knowledge_json=excluded.knowledge_json",
            (raw,),
        )
        assert nk.load(conn, "entry", 9)["calories"]["unverified_count"] == 1
