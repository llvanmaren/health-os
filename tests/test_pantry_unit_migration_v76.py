"""Pre-v76 -> v76 Pantry unit CHECK widening (issue #169).

The v75 tables hard-coded the seven canonical units in a CHECK, which SQLite
cannot alter in place. The widening therefore rebuilds exactly those two tables.
That is the riskiest thing in this slice, so it is pinned hard: every id,
timestamp, quantity, threshold, target, note, checked state, foreign-key link,
AUTOINCREMENT counter, and receipt byte must survive unchanged, adjustments and
immutable receipts must not be rebuilt at all, and a unit the contract cannot
explain must abort the whole migration rather than be guessed at.
"""
from __future__ import annotations

import sqlite3

import pytest

from app import db

# The exact v75 definitions, reproduced so the fixture really is a pre-v76
# database rather than whatever the current SCHEMA happens to say.
PRE_V76_SCHEMA = """
CREATE TABLE pantry_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  food_id INTEGER,
  name TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT '',
  unit TEXT NOT NULL,
  current_quantity REAL NOT NULL DEFAULT 0,
  reorder_threshold REAL NOT NULL DEFAULT 0,
  target_quantity REAL NOT NULL DEFAULT 0,
  quality_notes TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(name) BETWEEN 1 AND 120),
  CHECK (length(category) <= 60),
  CHECK (length(quality_notes) <= 500),
  CHECK (unit IN ('g', 'kg', 'ml', 'l', 'item', 'serving', 'package')),
  CHECK (active IN (0, 1)),
  CHECK (current_quantity >= 0 AND current_quantity <= 1000000000),
  CHECK (reorder_threshold >= 0 AND reorder_threshold <= 1000000000),
  CHECK (target_quantity >= 0 AND target_quantity <= 1000000000),
  CHECK (target_quantity >= reorder_threshold)
);

CREATE TABLE shopping_list_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  quantity REAL NOT NULL DEFAULT 1,
  unit TEXT NOT NULL DEFAULT '',
  quality_notes TEXT NOT NULL DEFAULT '',
  checked INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(name) BETWEEN 1 AND 120),
  CHECK (length(quality_notes) <= 500),
  CHECK (unit IN ('', 'g', 'kg', 'ml', 'l', 'item', 'serving', 'package')),
  CHECK (checked IN (0, 1)),
  CHECK (quantity > 0 AND quantity <= 1000000000)
);

CREATE INDEX idx_pantry_items_active ON pantry_items(active);
CREATE INDEX idx_pantry_items_food ON pantry_items(food_id);
CREATE INDEX idx_pantry_items_low_stock
  ON pantry_items(active, current_quantity, reorder_threshold);
CREATE INDEX idx_shopping_list_items_checked
  ON shopping_list_items(checked, created_at);

CREATE TABLE pantry_adjustments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  pantry_item_id INTEGER NOT NULL REFERENCES pantry_items(id),
  operation TEXT NOT NULL,
  amount REAL NOT NULL,
  previous_quantity REAL NOT NULL,
  new_quantity REAL NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (length(fingerprint) = 64),
  CHECK (operation IN ('restock', 'use', 'set')),
  CHECK (length(notes) <= 500),
  CHECK (amount >= 0 AND amount <= 1000000000),
  CHECK (previous_quantity >= 0 AND previous_quantity <= 1000000000),
  CHECK (new_quantity >= 0 AND new_quantity <= 1000000000)
);

CREATE TABLE shopping_purchase_receipts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  shopping_item_id INTEGER NOT NULL,
  action TEXT NOT NULL,
  pantry_item_id INTEGER,
  pantry_adjustment_id INTEGER,
  source_snapshot_json TEXT NOT NULL,
  result_snapshot_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (length(fingerprint) = 64),
  CHECK (shopping_item_id > 0),
  CHECK (action IN ('restock_existing', 'add_new', 'mark_only')),
  CHECK (length(source_snapshot_json) BETWEEN 2 AND 4000),
  CHECK (length(result_snapshot_json) BETWEEN 2 AND 8000),
  CHECK (
    (action = 'restock_existing' AND pantry_item_id IS NOT NULL AND pantry_adjustment_id IS NOT NULL)
    OR (action = 'add_new' AND pantry_item_id IS NOT NULL AND pantry_adjustment_id IS NULL)
    OR (action = 'mark_only' AND pantry_item_id IS NULL AND pantry_adjustment_id IS NULL)
  )
);
"""

CANONICAL_UNITS = ("g", "kg", "ml", "l", "item", "serving", "package")
FINGERPRINT = "a" * 64
SOURCE_JSON = '{"id":3,"name":"Yogurt","quality_notes":"plain","quantity":2,"unit":"package"}'
RESULT_JSON = (
    '{"pantry_adjustment":null,"pantry_item":{"active":true,"category":"Dairy","current_quantity":5,'
    '"food_id":null,"id":5,"name":"Yogurt","quality_notes":"plain","reorder_threshold":1,'
    '"target_quantity":6,"unit":"package"},"shopping":{"checked":true,"id":3,"name":"Yogurt",'
    '"quality_notes":"plain","quantity":2,"unit":"package"}}'
)

TABLES = ("pantry_items", "shopping_list_items", "pantry_adjustments", "shopping_purchase_receipts")


def _seed(path, *, extra_pantry_units=(), extra_shopping_units=()):
    """A pre-v76 database covering every canonical unit and legacy blank."""
    conn = sqlite3.connect(path)
    conn.executescript(PRE_V76_SCHEMA)
    for index, unit in enumerate(CANONICAL_UNITS, start=1):
        conn.execute(
            "INSERT INTO pantry_items(id, food_id, name, category, unit, current_quantity, "
            "reorder_threshold, target_quantity, quality_notes, active, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (index, index if index % 2 else None, f"Legacy {unit}", f"Cat {index}", unit,
             10.5 * index, 1.25 * index, 100.5 * index, f"notes {index}", index % 2,
             f"2026-08-0{index} 01:02:03", f"2026-08-1{index} 04:05:06"),
        )
    # Archived + active rows, odd ids, and a gap so id allocation is observable.
    for index, unit in enumerate(("", *CANONICAL_UNITS), start=1):
        conn.execute(
            "INSERT INTO shopping_list_items(id, name, quantity, unit, quality_notes, checked, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (index * 2, f"Legacy shopping {unit or 'blank'}", 3.75 * index, unit,
             f"shopping notes {index}", index % 2,
             f"2026-07-0{index} 07:08:09", f"2026-07-1{index} 10:11:12"),
        )
    conn.execute(
        "INSERT INTO pantry_adjustments(id, request_id, fingerprint, pantry_item_id, operation, "
        "amount, previous_quantity, new_quantity, notes, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (1, "legacy-adjust-0001", FINGERPRINT, 1, "restock", 5.5, 10.5, 16.0, "legacy restock",
         "2026-08-20 11:12:13"),
    )
    conn.execute(
        "INSERT INTO pantry_adjustments(id, request_id, fingerprint, pantry_item_id, operation, "
        "amount, previous_quantity, new_quantity, notes, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (2, "legacy-adjust-0002", FINGERPRINT, 3, "use", 1.5, 31.5, 30.0, "legacy use",
         "2026-08-21 11:12:13"),
    )
    conn.execute(
        "INSERT INTO shopping_purchase_receipts(id, request_id, fingerprint, shopping_item_id, "
        "action, pantry_item_id, pantry_adjustment_id, source_snapshot_json, result_snapshot_json, "
        "created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (1, "legacy-receipt-0001", FINGERPRINT, 6, "restock_existing", 1, 1,
         SOURCE_JSON, RESULT_JSON, "2026-08-22 13:14:15"),
    )
    conn.execute(
        "INSERT INTO shopping_purchase_receipts(id, request_id, fingerprint, shopping_item_id, "
        "action, pantry_item_id, pantry_adjustment_id, source_snapshot_json, result_snapshot_json, "
        "created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (2, "legacy-receipt-0002", FINGERPRINT, 8, "mark_only", None, None,
         SOURCE_JSON, RESULT_JSON, "2026-08-23 13:14:15"),
    )
    # Deliberately leave a gap above the highest id so a reused id is detectable.
    conn.execute("UPDATE sqlite_sequence SET seq = 40 WHERE name = 'pantry_items'")
    conn.execute("UPDATE sqlite_sequence SET seq = 60 WHERE name = 'shopping_list_items'")
    for unit in extra_pantry_units:
        conn.execute(
            "INSERT INTO pantry_items(name, unit, current_quantity, reorder_threshold, "
            "target_quantity) VALUES (?,?,?,?,?)",
            (f"Unexpected {unit!r}", unit, 1, 0, 1),
        )
    for unit in extra_shopping_units:
        conn.execute(
            "INSERT INTO shopping_list_items(name, quantity, unit) VALUES (?,?,?)",
            (f"Unexpected {unit!r}", 1, unit),
        )
    conn.commit()
    conn.close()


def _snapshot(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    state = {
        table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]
        for table in TABLES
    }
    state["sqlite_sequence"] = {
        row["name"]: row["seq"] for row in conn.execute("SELECT name, seq FROM sqlite_sequence")
    }
    conn.close()
    return state


# --- The happy path: identical bytes, wider constraint -----------------------

def test_pre_v76_fixture_migrates_with_identical_rows_and_receipt_bytes(monkeypatch, tmp_path):
    path = tmp_path / "pre-v76.db"
    _seed(path)
    before = _snapshot(path)
    assert len(before["pantry_items"]) == 7
    assert len(before["shopping_list_items"]) == 8
    assert {row["unit"] for row in before["pantry_items"]} == set(CANONICAL_UNITS)
    assert "" in {row["unit"] for row in before["shopping_list_items"]}
    assert {row["checked"] for row in before["shopping_list_items"]} == {0, 1}

    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()

    after = _snapshot(path)
    for table in TABLES:
        assert after[table] == before[table], f"{table} was not preserved byte-for-byte"
    # Receipt JSON is compared as raw text, not as re-serialized objects.
    for row in after["shopping_purchase_receipts"]:
        assert row["source_snapshot_json"] == SOURCE_JSON
        assert row["result_snapshot_json"] == RESULT_JSON
    assert after["sqlite_sequence"]["pantry_items"] == 40
    assert after["sqlite_sequence"]["shopping_list_items"] == 60


def test_migrated_database_passes_foreign_key_and_integrity_checks(monkeypatch, tmp_path):
    path = tmp_path / "integrity.db"
    _seed(path)
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # The adjustment ledger still resolves to real pantry rows.
    orphans = conn.execute(
        "SELECT COUNT(*) FROM pantry_adjustments a "
        "LEFT JOIN pantry_items i ON i.id = a.pantry_item_id WHERE i.id IS NULL"
    ).fetchone()[0]
    assert orphans == 0
    conn.close()


def test_migration_widens_the_check_and_leaves_untouched_tables_alone(monkeypatch, tmp_path):
    path = tmp_path / "widened.db"
    _seed(path)
    before_sql = {}
    conn = sqlite3.connect(path)
    for table in TABLES:
        before_sql[table] = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()[0]
    conn.close()

    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()

    conn = sqlite3.connect(path)
    after_sql = {
        table: conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()[0]
        for table in TABLES
    }
    # Only the two unit-bearing tables are rebuilt.
    assert after_sql["pantry_adjustments"] == before_sql["pantry_adjustments"]
    assert after_sql["shopping_purchase_receipts"] == before_sql["shopping_purchase_receipts"]
    assert "custom:_%" in after_sql["pantry_items"]
    assert "custom:_%" in after_sql["shopping_list_items"]
    # No scaffolding table is left behind.
    leftovers = conn.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE '%_v76_rebuild'"
    ).fetchall()
    assert leftovers == []
    # Indexes are restored.
    indexes = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
    )}
    assert {"idx_pantry_items_active", "idx_pantry_items_food",
            "idx_pantry_items_low_stock", "idx_shopping_list_items_checked"} <= indexes
    conn.close()


def test_migrated_database_accepts_custom_units_and_still_rejects_junk(monkeypatch, tmp_path):
    path = tmp_path / "accepts.db"
    _seed(path)
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO pantry_items(name, unit, current_quantity, reorder_threshold, target_quantity) "
        "VALUES ('New custom', 'custom:Scoop', 1, 0, 1)"
    )
    conn.execute("INSERT INTO shopping_list_items(name, quantity, unit) VALUES ('New custom', 1, 'custom:Scoop')")
    for bad in ("oz", "custom:", "custom: leading", "custom:trailing ", "custom:" + "x" * 41):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO pantry_items(name, unit, current_quantity, reorder_threshold, "
                "target_quantity) VALUES ('Bad', ?, 1, 0, 1)", (bad,),
            )
    conn.rollback()
    conn.close()


def test_migration_is_idempotent_and_does_not_rebuild_twice(monkeypatch, tmp_path):
    path = tmp_path / "idempotent.db"
    _seed(path)
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    once = _snapshot(path)
    db.init_db()
    db.init_db()
    assert _snapshot(path) == once


def test_a_fresh_database_needs_no_rebuild(monkeypatch, tmp_path):
    path = tmp_path / "fresh.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    conn = sqlite3.connect(path)
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='pantry_items'"
    ).fetchone()[0]
    conn.close()
    assert "custom:_%" in sql


# --- Fail closed on anything the contract cannot explain ---------------------

@pytest.mark.parametrize(
    "pantry_units,shopping_units",
    [
        (("oz",), ()),
        (("cup",), ()),
        ((), ("scoop",)),
        (("custom:",), ()),
        (("custom: padded",), ()),
        (("custom:" + "x" * 41,), ()),
        (("custom:line\nbreak",), ()),
        ((), ("custom:zero\u200bwidth",)),
        ((), ("custom:trailing ",)),
    ],
)
def test_unexpected_legacy_units_abort_the_migration_atomically(
    monkeypatch, tmp_path, pantry_units, shopping_units
):
    path = tmp_path / "malformed.db"
    _seed(path)
    # Preserve the exact v75 schema and bypass CHECK enforcement only for this
    # connection, modeling corrupted/hand-edited rows without changing DDL.
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA ignore_check_constraints = ON")
    for unit in pantry_units:
        conn.execute(
            "INSERT INTO pantry_items(name, unit, current_quantity, reorder_threshold, "
            "target_quantity) VALUES ('Unexpected', ?, 1, 0, 1)", (unit,),
        )
    for unit in shopping_units:
        conn.execute("INSERT INTO shopping_list_items(name, quantity, unit) VALUES ('Unexpected', 1, ?)", (unit,))
    conn.commit()
    conn.close()

    before = _snapshot(path)
    monkeypatch.setattr(db, "DB_PATH", path)
    with pytest.raises(db.PantryUnitMigrationError) as excinfo:
        db.init_db()
    assert "cannot interpret" in str(excinfo.value)

    after = _snapshot(path)
    for table in TABLES:
        assert after[table] == before[table], f"{table} changed during an aborted migration"
    conn = sqlite3.connect(path)
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='pantry_items'"
    ).fetchone()[0]
    leftovers = conn.execute("SELECT name FROM sqlite_master WHERE name LIKE '%_v76_rebuild'").fetchall()
    # Ignore the deliberately injected CHECK violation while verifying the file
    # itself remains structurally intact after refusal.
    conn.execute("PRAGMA ignore_check_constraints = ON")
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
    assert "custom:_%" not in sql
    assert leftovers == []


def _schema_snapshot(path):
    conn = sqlite3.connect(path)
    rows = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    conn.close()
    return rows


def _assert_schema_refusal_is_atomic(monkeypatch, path):
    before = _schema_snapshot(path)
    monkeypatch.setattr(db, "DB_PATH", path)
    with pytest.raises(db.PantryUnitMigrationError, match="schema"):
        db.init_db()
    assert _schema_snapshot(path) == before
    conn = sqlite3.connect(path)
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE '%_v76_rebuild'"
    ).fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()


def _rewrite_table_sql(path, table, old, new):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA writable_schema = ON")
    cursor = conn.execute(
        "UPDATE sqlite_master SET sql = replace(sql, ?, ?) "
        "WHERE type='table' AND name=?",
        (old, new, table),
    )
    assert cursor.rowcount == 1
    conn.commit()
    conn.close()


def _create_schema_variant(path, old, new):
    conn = sqlite3.connect(path)
    conn.executescript(PRE_V76_SCHEMA.replace(old, new, 1))
    conn.close()


def test_missing_unit_table_column_aborts_before_any_write(monkeypatch, tmp_path):
    path = tmp_path / "missing-column.db"
    _create_schema_variant(
        path, "  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n", ""
    )
    _assert_schema_refusal_is_atomic(monkeypatch, path)


def test_reordered_unit_table_columns_abort_before_any_write(monkeypatch, tmp_path):
    path = tmp_path / "reordered-columns.db"
    _create_schema_variant(
        path,
        "  name TEXT NOT NULL,\n  quantity REAL NOT NULL DEFAULT 1,",
        "  quantity REAL NOT NULL DEFAULT 1,\n  name TEXT NOT NULL,",
    )
    _assert_schema_refusal_is_atomic(monkeypatch, path)


def test_altered_unit_table_column_aborts_before_any_write(monkeypatch, tmp_path):
    path = tmp_path / "altered-column.db"
    _seed(path)
    _rewrite_table_sql(
        path,
        "pantry_items",
        "category TEXT NOT NULL DEFAULT '',",
        "category TEXT NOT NULL DEFAULT 'unexpected',",
    )
    _assert_schema_refusal_is_atomic(monkeypatch, path)


def test_extra_unit_table_column_aborts_before_any_write(monkeypatch, tmp_path):
    path = tmp_path / "extra-column.db"
    _seed(path)
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE pantry_items ADD COLUMN surprise TEXT")
    conn.close()
    _assert_schema_refusal_is_atomic(monkeypatch, path)


def test_unexpected_unit_table_index_aborts_before_any_write(monkeypatch, tmp_path):
    path = tmp_path / "extra-index.db"
    _seed(path)
    conn = sqlite3.connect(path)
    conn.execute("CREATE INDEX idx_unexpected_pantry_name ON pantry_items(name)")
    conn.close()
    _assert_schema_refusal_is_atomic(monkeypatch, path)


def test_unexpected_unit_table_trigger_aborts_before_any_write(monkeypatch, tmp_path):
    path = tmp_path / "extra-trigger.db"
    _seed(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TRIGGER trg_unexpected_pantry AFTER UPDATE ON pantry_items "
        "BEGIN SELECT 1; END"
    )
    conn.close()
    _assert_schema_refusal_is_atomic(monkeypatch, path)


def test_marker_containing_wrong_schema_is_not_mistaken_for_v76(monkeypatch, tmp_path):
    path = tmp_path / "marker-wrong.db"
    _seed(path)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute(
        "UPDATE sqlite_master SET sql = replace(sql, "
        "\"CHECK (unit IN ('g', 'kg', 'ml', 'l', 'item', 'serving', 'package'))\", "
        "\"CHECK (unit IN ('g', 'kg', 'ml', 'l', 'item', 'serving', 'package') "
        "OR unit LIKE 'custom:_%')\") WHERE type='table' AND name='pantry_items'"
    )
    conn.commit()
    conn.close()
    _assert_schema_refusal_is_atomic(monkeypatch, path)


def test_v75_schema_and_rows_are_revalidated_after_write_lock(monkeypatch, tmp_path):
    path = tmp_path / "locked-recheck.db"
    _seed(path)
    monkeypatch.setattr(db, "DB_PATH", path)
    original = db._unit_schema_state
    transaction_states = []

    def observe(conn):
        transaction_states.append(conn.in_transaction)
        return original(conn)

    monkeypatch.setattr(db, "_unit_schema_state", observe)
    db.init_db()

    assert transaction_states == [False, True]
    conn = sqlite3.connect(path)
    assert "custom:_%" in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='pantry_items'"
    ).fetchone()[0]
    conn.close()


def test_a_null_legacy_unit_also_aborts(monkeypatch, tmp_path):
    path = tmp_path / "null-unit.db"
    _seed(path)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute(
        "UPDATE sqlite_master SET sql = replace(replace(sql, 'unit TEXT NOT NULL,', 'unit TEXT,'), "
        "\"CHECK (unit IN ('g', 'kg', 'ml', 'l', 'item', 'serving', 'package'))\", 'CHECK (1)') "
        "WHERE type='table' AND name='pantry_items'"
    )
    conn.commit()
    conn.close()
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO pantry_items(name, unit, current_quantity, reorder_threshold, target_quantity) "
        "VALUES ('Null unit', NULL, 1, 0, 1)"
    )
    conn.commit()
    conn.close()

    before = _snapshot(path)
    monkeypatch.setattr(db, "DB_PATH", path)
    with pytest.raises(db.PantryUnitMigrationError):
        db.init_db()
    assert _snapshot(path)["pantry_items"] == before["pantry_items"]
