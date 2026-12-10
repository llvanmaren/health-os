"""Synthetic T1/T2 layout rehearsals for issue #247.

These tests intentionally do not import rehearsal code into ``app`` and never open a
configured/runtime database.  Every SQLite path is below pytest's temporary directory.
The rollback probes extract the exact accepted v104 application bytes from Git rather
than treating the current checkout as an equivalent binary.
"""
from __future__ import annotations

import contextvars
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
V104 = "256265c272bf4dbf4c9ce64c5482920e07b16d8b"
PASSWORD_HASH = (
    "pbkdf2_sha256$120000$testsalt$"
    "c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7"
)


def _connect(path: Path, *, foreign_keys: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(path, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")
    return conn


def _extract_v104(destination: Path) -> Path:
    """Extract only tracked v104 runtime/CLI bytes into a temporary directory."""
    assert subprocess.check_output(
        ["git", "rev-parse", V104], cwd=ROOT, text=True
    ).strip() == V104
    archive = subprocess.check_output(
        ["git", "archive", V104, "app", "scripts/health_os_cli.py"], cwd=ROOT
    )
    destination.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(destination, filter="data")
    return destination


def _schema_inventory(conn: sqlite3.Connection, kind: str) -> list[tuple[str, str]]:
    return [
        (row[0], row[1] or "")
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type=? AND name NOT LIKE 'sqlite_%' ORDER BY name",
            (kind,),
        )
    ]


def _table_bytes(conn: sqlite3.Connection, table: str) -> list[tuple[object, ...]]:
    """Compare values plus SQLite storage classes, including BLOB bytes."""
    columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
    if not columns:
        return []
    values = ",".join(f'"{column}"' for column in columns)
    types = ",".join(f'typeof("{column}")' for column in columns)
    return [tuple(row) for row in conn.execute(f'SELECT {values},{types} FROM "{table}" ORDER BY rowid')]


T1_TABLE_SQL = {
    "nutrition_days": """
        CREATE TABLE nutrition_days_new (
          account_id INTEGER NOT NULL,
          date TEXT NOT NULL,
          calories INTEGER NOT NULL DEFAULT 0,
          protein_g REAL NOT NULL DEFAULT 0,
          carbs_g REAL NOT NULL DEFAULT 0,
          fat_g REAL NOT NULL DEFAULT 0,
          fiber_g REAL NOT NULL DEFAULT 0,
          notes TEXT NOT NULL DEFAULT '',
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(account_id, date)
        )
    """,
    "nutrition_day_revisions": """
        CREATE TABLE nutrition_day_revisions_new (
          account_id INTEGER NOT NULL,
          entry_date TEXT NOT NULL,
          revision INTEGER NOT NULL CHECK(revision >= 0),
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(account_id, entry_date)
        )
    """,
    "nutrition_knowledge": """
        CREATE TABLE nutrition_knowledge_new (
          account_id INTEGER NOT NULL,
          entity_kind TEXT NOT NULL CHECK(entity_kind IN ('entry','meal_template_item','day_summary')),
          entity_key TEXT NOT NULL CHECK(length(entity_key) BETWEEN 1 AND 64),
          knowledge_json TEXT NOT NULL CHECK(length(knowledge_json) BETWEEN 2 AND 16384),
          PRIMARY KEY(account_id, entity_kind, entity_key)
        )
    """,
    "app_settings": """
        CREATE TABLE app_settings_new (
          account_id INTEGER NOT NULL,
          key TEXT NOT NULL,
          value TEXT NOT NULL,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(account_id, key)
        )
    """,
}

REVISION_TRIGGERS = """
CREATE TRIGGER trg_nutrition_days_revision_insert
AFTER INSERT ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(account_id,entry_date,revision)
  VALUES (NEW.account_id,NEW.date,0)
  ON CONFLICT(account_id,entry_date) DO UPDATE SET
    revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;
CREATE TRIGGER trg_nutrition_days_revision_update
AFTER UPDATE ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(account_id,entry_date,revision)
  VALUES (OLD.account_id,OLD.date,1)
  ON CONFLICT(account_id,entry_date) DO UPDATE SET
    revision=revision+1,updated_at=CURRENT_TIMESTAMP;
  INSERT INTO nutrition_day_revisions(account_id,entry_date,revision)
  SELECT NEW.account_id,NEW.date,1
  WHERE (NEW.account_id,NEW.date) IS NOT (OLD.account_id,OLD.date)
  ON CONFLICT(account_id,entry_date) DO UPDATE SET
    revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;
CREATE TRIGGER trg_nutrition_days_revision_delete
AFTER DELETE ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(account_id,entry_date,revision)
  VALUES (OLD.account_id,OLD.date,1)
  ON CONFLICT(account_id,entry_date) DO UPDATE SET
    revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;
"""


def _execute_script_transactionally(conn: sqlite3.Connection, script: str) -> None:
    """Execute complete SQL statements without ``executescript``'s implicit COMMIT."""
    pending = ""
    for line in script.splitlines():
        pending += line + "\n"
        if sqlite3.complete_statement(pending):
            statement = pending.strip()
            if statement:
                conn.execute(statement)
            pending = ""
    assert not pending.strip(), "incomplete SQL statement in transactional script"


def _legacy_t1_source(path: Path) -> sqlite3.Connection:
    conn = _connect(path)
    conn.executescript(
        """
        CREATE TABLE nutrition_days (
          date TEXT PRIMARY KEY, calories INTEGER NOT NULL DEFAULT 0,
          protein_g REAL NOT NULL DEFAULT 0, carbs_g REAL NOT NULL DEFAULT 0,
          fat_g REAL NOT NULL DEFAULT 0, fiber_g REAL NOT NULL DEFAULT 0,
          notes TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE nutrition_day_revisions (
          entry_date TEXT PRIMARY KEY, revision INTEGER NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE nutrition_knowledge (
          entity_kind TEXT NOT NULL, entity_key TEXT NOT NULL,
          knowledge_json TEXT NOT NULL, PRIMARY KEY(entity_kind,entity_key)
        );
        CREATE TABLE app_settings (
          key TEXT PRIMARY KEY, value TEXT NOT NULL,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX ix_nutrition_days_updated_at ON nutrition_days(updated_at);
        CREATE TRIGGER trg_nutrition_days_revision_insert AFTER INSERT ON nutrition_days BEGIN
          INSERT INTO nutrition_day_revisions(entry_date,revision) VALUES(NEW.date,0)
          ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1;
        END;
        """
    )
    conn.execute(
        "INSERT INTO nutrition_days(date,calories,notes) VALUES('2026-09-16',2100,'owner synthetic')"
    )
    conn.execute(
        "INSERT INTO nutrition_knowledge VALUES('day_summary','2026-09-16',?)",
        (json.dumps({"synthetic": "owner"}),),
    )
    conn.execute("INSERT INTO app_settings(key,value) VALUES('goals','owner-goals')")
    conn.commit()
    return conn


def _rebuild_t1_family(
    conn: sqlite3.Connection,
    owner_account_id: int,
    *,
    fail_before_commit: bool = False,
) -> list[str]:
    """Perform and report SQLite's table-rebuild discipline, without runtime code."""
    steps: list[str] = []
    conn.execute("PRAGMA foreign_keys=OFF")
    steps.append("foreign_keys_off")
    conn.execute("BEGIN IMMEDIATE")
    steps.append("begin")
    saved = {
        table: conn.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger','view') ORDER BY type,name",
            (table,),
        ).fetchall()
        for table in T1_TABLE_SQL
    }
    steps.append("record_schema_objects")
    for table, ddl in T1_TABLE_SQL.items():
        conn.execute(ddl)
        steps.append(f"create:{table}")
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        conn.execute(
            f"INSERT INTO {table}_new(account_id,{','.join(columns)}) "
            f"SELECT ?,{','.join(columns)} FROM {table}",
            (owner_account_id,),
        )
        steps.append(f"copy:{table}")
        conn.execute(f"DROP TABLE {table}")
        steps.append(f"drop:{table}")
        conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
        steps.append(f"rename:{table}")
    conn.execute("CREATE INDEX ix_nutrition_days_updated_at ON nutrition_days(updated_at)")
    _execute_script_transactionally(conn, REVISION_TRIGGERS)
    steps.append("recreate_indexes_triggers")
    assert conn.in_transaction, "schema rebuild escaped its explicit transaction"
    assert saved["nutrition_days"]  # anti-trivial: there really were objects to replace.
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    steps.append("foreign_key_check")
    if fail_before_commit:
        raise RuntimeError("synthetic failure before migration commit")
    conn.commit()
    steps.append("commit")
    conn.execute("PRAGMA foreign_keys=ON")
    steps.append("foreign_keys_on")
    return steps


def _seed_second_t1_account(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO nutrition_days(account_id,date,calories,notes) VALUES(2,'2026-09-16',3100,'second synthetic')"
    )
    conn.execute(
        "INSERT INTO nutrition_knowledge VALUES(2,'day_summary','2026-09-16',?)",
        (json.dumps({"synthetic": "second"}),),
    )
    conn.execute("INSERT INTO app_settings(account_id,key,value) VALUES(2,'goals','second-goals')")
    conn.commit()


def test_t1_exact_rebuild_preserves_owner_and_separates_natural_keys(tmp_path: Path) -> None:
    conn = _legacy_t1_source(tmp_path / "t1.db")
    steps = _rebuild_t1_family(conn, 1)
    assert steps == [
        "foreign_keys_off", "begin", "record_schema_objects",
        "create:nutrition_days", "copy:nutrition_days", "drop:nutrition_days", "rename:nutrition_days",
        "create:nutrition_day_revisions", "copy:nutrition_day_revisions", "drop:nutrition_day_revisions", "rename:nutrition_day_revisions",
        "create:nutrition_knowledge", "copy:nutrition_knowledge", "drop:nutrition_knowledge", "rename:nutrition_knowledge",
        "create:app_settings", "copy:app_settings", "drop:app_settings", "rename:app_settings",
        "recreate_indexes_triggers", "foreign_key_check", "commit", "foreign_keys_on",
    ]
    _seed_second_t1_account(conn)
    assert [tuple(row) for row in conn.execute(
        "SELECT account_id,date,calories,notes FROM nutrition_days ORDER BY account_id"
    )] == [
        (1, "2026-09-16", 2100, "owner synthetic"),
        (2, "2026-09-16", 3100, "second synthetic"),
    ]
    assert [tuple(row) for row in conn.execute(
        "SELECT account_id,entry_date,revision FROM nutrition_day_revisions ORDER BY account_id"
    )] == [(1, "2026-09-16", 0), (2, "2026-09-16", 0)]
    # Inversion: the old natural uniqueness cannot represent the same day twice.
    inverted = sqlite3.connect(":memory:")
    inverted.execute("CREATE TABLE days(date TEXT PRIMARY KEY, account_id INTEGER)")
    inverted.execute("INSERT INTO days VALUES('2026-09-16',1)")
    with pytest.raises(sqlite3.IntegrityError):
        inverted.execute("INSERT INTO days VALUES('2026-09-16',2)")


def test_t1_rebuild_failure_rolls_back_schema_and_rows(tmp_path: Path) -> None:
    conn = _legacy_t1_source(tmp_path / "t1-rollback.db")
    with pytest.raises(RuntimeError, match="synthetic failure"):
        _rebuild_t1_family(conn, 1, fail_before_commit=True)
    conn.rollback()
    conn.execute("PRAGMA foreign_keys=ON")

    assert [row[1] for row in conn.execute("PRAGMA table_info(nutrition_days)")] == [
        "date", "calories", "protein_g", "carbs_g", "fat_g", "fiber_g", "notes", "updated_at"
    ]
    assert [tuple(row) for row in conn.execute("SELECT date,calories,notes FROM nutrition_days")] == [
        ("2026-09-16", 2100, "owner synthetic")
    ]
    assert conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name='trg_nutrition_days_revision_insert'"
    ).fetchone()[0] == 1


def test_t1_exact_v104_app_and_cli_observe_unsafe_rollback(tmp_path: Path) -> None:
    tree = _extract_v104(tmp_path / "v104")
    path = tmp_path / "t1.db"
    conn = _legacy_t1_source(path)
    _rebuild_t1_family(conn, 1)
    _seed_second_t1_account(conn)
    # The exact v104 history branch has no account predicate. Execute that exact branch
    # shape and prove it returns both synthetic accounts, rather than merely source-grepping.
    history_sql = """
        SELECT nd.date,nd.calories,nd.notes FROM nutrition_days AS nd
        WHERE NOT EXISTS (SELECT 1 FROM nutrition_entries AS entries WHERE entries.date=nd.date)
        ORDER BY date DESC
    """
    conn.execute("CREATE TABLE nutrition_entries(date TEXT NOT NULL)")
    rows = [tuple(row) for row in conn.execute(history_sql)]
    assert rows == [
        ("2026-09-16", 2100, "owner synthetic"),
        ("2026-09-16", 3100, "second synthetic"),
    ]
    exact_history = (tree / "app/routers/nutrition_history.py").read_text()
    assert "FROM nutrition_days AS nd" in exact_history
    assert "nd.account_id" not in exact_history
    conn.close()

    app_probe = """
import sqlite3
from datetime import date
from app import main
path = __import__('os').environ['HEALTH_OS_DB']
def connect():
    c=sqlite3.connect(path); c.row_factory=sqlite3.Row; return c
main.connect=connect
payload=main.NutritionDay(date=date(2026,9,16),calories=1,protein_g=1,carbs_g=1,fat_g=1,fiber_g=1,notes='v104')
try:
    main.upsert_nutrition(date(2026,9,16),payload,{})
except sqlite3.OperationalError as exc:
    assert 'ON CONFLICT clause does not match' in str(exc)
else:
    raise AssertionError('v104 stale ON CONFLICT(date) unexpectedly wrote T1')
print('v104-app-stale-conflict-confirmed')
"""
    app = subprocess.run(
        [sys.executable, "-c", app_probe], cwd=tree,
        env=os.environ | {"HEALTH_OS_DB": str(path)}, text=True,
        capture_output=True, check=True,
    )
    assert app.stdout.strip() == "v104-app-stale-conflict-confirmed"

    cli = subprocess.run(
        [sys.executable, str(tree / "scripts/health_os_cli.py"), "--db", str(path),
         "log-nutrition", "--date", "2026-09-16", "--calories", "1",
         "--protein", "1", "--carbs", "1", "--fat", "1"],
        cwd=tree, text=True, capture_output=True, check=False,
    )
    assert cli.returncode != 0
    assert "ON CONFLICT clause does not match" in cli.stderr

    remaining_conflicts_probe = """
import json, os, sqlite3
from app import auth, db_schema, nutrition_knowledge
path=os.environ['HEALTH_OS_DB']
observed={}
def capture(name, operation):
    try:
        operation()
    except sqlite3.OperationalError as exc:
        assert 'ON CONFLICT clause does not match' in str(exc), (name, str(exc))
        observed[name]=str(exc)
    else:
        raise AssertionError(name + ' unexpectedly wrote through its stale conflict target')
def knowledge():
    with sqlite3.connect(path) as conn:
        nutrition_knowledge.store(conn, 'day_summary', '2026-09-16',
                                  nutrition_knowledge.from_explicit_values({'calories': 1}))
def settings():
    auth.connect=lambda: sqlite3.connect(path)
    auth.set_configured_password_hash(os.environ['PASSWORD_HASH'])
def revision_trigger():
    with sqlite3.connect(path) as conn:
        conn.execute('DROP TRIGGER trg_nutrition_days_revision_insert')
        start=db_schema.SCHEMA.index('CREATE TRIGGER IF NOT EXISTS trg_nutrition_days_revision_insert')
        end=db_schema.SCHEMA.index('CREATE TRIGGER IF NOT EXISTS trg_nutrition_days_revision_update')
        conn.execute(db_schema.SCHEMA[start:end].strip())
        conn.execute("INSERT INTO nutrition_days(account_id,date,calories) VALUES(1,'2026-09-17',1)")
capture('entity_kind,entity_key', knowledge)
capture('key', settings)
capture('entry_date', revision_trigger)
print(json.dumps(sorted(observed)))
"""
    remaining = subprocess.run(
        [sys.executable, "-c", remaining_conflicts_probe],
        cwd=tree,
        env=os.environ | {"HEALTH_OS_DB": str(path), "PASSWORD_HASH": PASSWORD_HASH},
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(remaining.stdout) == ["entity_kind,entity_key", "entry_date", "key"]

    # Anti-trivial inversion: each legacy unique target accepts the exact v104 target
    # shape, demonstrating that the T1 composite keys (not malformed probe SQL) reject it.
    inverse = _connect(tmp_path / "legacy.db")
    inverse.executescript(
        "CREATE TABLE nutrition_days(date TEXT PRIMARY KEY, calories INTEGER, protein_g REAL, carbs_g REAL, fat_g REAL, fiber_g REAL, notes TEXT, updated_at TEXT);"
        "CREATE TABLE nutrition_day_revisions(entry_date TEXT PRIMARY KEY, revision INTEGER, created_at TEXT, updated_at TEXT);"
        "CREATE TABLE nutrition_knowledge(entity_kind TEXT,entity_key TEXT,knowledge_json TEXT,PRIMARY KEY(entity_kind,entity_key));"
        "CREATE TABLE app_settings(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT);"
    )
    inverse.execute("INSERT INTO nutrition_days VALUES('2026-09-16',0,0,0,0,0,'owner','now')")
    inverse.execute(
        "INSERT INTO nutrition_days(date,calories) VALUES('2026-09-16',1) "
        "ON CONFLICT(date) DO UPDATE SET calories=excluded.calories"
    )
    inverse.execute(
        "INSERT INTO nutrition_day_revisions(entry_date,revision) VALUES('2026-09-16',1) "
        "ON CONFLICT(entry_date) DO UPDATE SET revision=excluded.revision"
    )
    inverse.execute(
        "INSERT INTO nutrition_knowledge VALUES('day_summary','2026-09-16','{}') "
        "ON CONFLICT(entity_kind,entity_key) DO UPDATE SET knowledge_json=excluded.knowledge_json"
    )
    inverse.execute(
        "INSERT INTO app_settings(key,value) VALUES('goals','owner') "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
    )
    assert inverse.execute("SELECT calories FROM nutrition_days").fetchone()[0] == 1
    assert inverse.execute("SELECT revision FROM nutrition_day_revisions").fetchone()[0] == 1
    assert inverse.execute("SELECT knowledge_json FROM nutrition_knowledge").fetchone()[0] == "{}"
    assert inverse.execute("SELECT value FROM app_settings").fetchone()[0] == "owner"


TENANCY_INVENTORY = json.loads((ROOT / "tests/tenancy_inventory.json").read_text())
# Immutable pre-personal-food inventory: keep the historical eleven obligations
# byte-for-byte semantically intact; v104 runtime extraction remains unchanged.
LAYOUT_PREDECESSOR = "6b3545b6173e7f46a16193ab7142306fe8e73f01"
PREDECESSOR_INVENTORY = json.loads(subprocess.check_output(
    ["git", "show", f"{LAYOUT_PREDECESSOR}:tests/tenancy_inventory.json"],
    cwd=ROOT, text=True,
))
HISTORICAL_ACCOUNT_OBLIGATIONS = {
    name: obligation
    for name, obligation in PREDECESSOR_INVENTORY["foreign_keys"].items()
    if obligation["scope"] == "account_owned_health_data"
}
# Explicit bounded additions, not a new certification of the runtime schema.
# These scalar FKs currently lack account enforcement. The synthetic guards below
# demonstrate future T1 obligations only, not current production protections.
PERSONAL_ACCOUNT_OBLIGATIONS = json.loads(r'''
{
  "checklist_completions(item_id)->checklist_items(id)": {
    "child": "checklist_completions",
    "child_columns": [
      "item_id"
    ],
    "match": "NONE",
    "on_delete": "CASCADE",
    "on_update": "NO ACTION",
    "parent": "checklist_items",
    "parent_columns": [
      "id"
    ],
    "scope": "account_owned_health_data",
    "self_edge": false,
    "storage_lineage_guards": [],
    "t1_obligation": "Composite FOREIGN KEY(account_id, item_id) REFERENCES checklist_items(account_id, id) with UNIQUE(account_id, id) on the parent, plus BEFORE INSERT and BEFORE UPDATE triggers that abort cross-account links when foreign_keys is OFF."
  },
  "nutrition_entry_recipe_provenance(entry_id)->nutrition_entries(id)": {
    "child": "nutrition_entry_recipe_provenance",
    "child_columns": [
      "entry_id"
    ],
    "match": "NONE",
    "on_delete": "CASCADE",
    "on_update": "NO ACTION",
    "parent": "nutrition_entries",
    "parent_columns": [
      "id"
    ],
    "scope": "account_owned_health_data",
    "self_edge": false,
    "storage_lineage_guards": [],
    "t1_obligation": "Current scalar FK does not enforce account ownership. T1 requires owner-consistent parent linkage on insert/update and protection with foreign_keys OFF; preserve CASCADE deletion behavior."
  },
  "personal_food_revisions(version_id)->personal_food_versions(id)": {
    "child": "personal_food_revisions",
    "child_columns": [
      "version_id"
    ],
    "match": "NONE",
    "on_delete": "NO ACTION",
    "on_update": "NO ACTION",
    "parent": "personal_food_versions",
    "parent_columns": [
      "id"
    ],
    "scope": "account_owned_health_data",
    "self_edge": false,
    "storage_lineage_guards": [],
    "t1_obligation": "Current scalar FK does not enforce account ownership. T1 requires owner-consistent parent linkage on insert/update and protection with foreign_keys OFF; preserve NO ACTION deletion behavior."
  },
  "personal_food_versions(food_id)->foods(id)": {
    "child": "personal_food_versions",
    "child_columns": [
      "food_id"
    ],
    "match": "NONE",
    "on_delete": "NO ACTION",
    "on_update": "NO ACTION",
    "parent": "foods",
    "parent_columns": [
      "id"
    ],
    "scope": "account_owned_health_data",
    "self_edge": false,
    "storage_lineage_guards": [
      "personal_food_versions:unique(food_id)",
      "personal_food_versions_identity_immutable"
    ],
    "t1_obligation": "Current scalar FK does not enforce account ownership. T1 requires owner-consistent parent linkage on insert/update and protection with foreign_keys OFF; preserve NO ACTION deletion behavior."
  },
  "personal_food_versions(source_snapshot_id)->usda_source_snapshots(id)": {
    "child": "personal_food_versions",
    "child_columns": [
      "source_snapshot_id"
    ],
    "match": "NONE",
    "on_delete": "NO ACTION",
    "on_update": "NO ACTION",
    "parent": "usda_source_snapshots",
    "parent_columns": [
      "id"
    ],
    "scope": "account_owned_health_data",
    "self_edge": false,
    "storage_lineage_guards": [
      "personal_food_versions_identity_immutable"
    ],
    "t1_obligation": "Current scalar FK does not enforce account ownership. T1 requires owner-consistent parent linkage on insert/update and protection with foreign_keys OFF; preserve NO ACTION deletion behavior. Source snapshot owner and FDC matching are application-validated, not composite-FK enforced; identity guard only prevents subsequent link changes."
  },
  "recipe_ingredient_provenance(ingredient_id)->recipe_ingredients(id)": {
    "child": "recipe_ingredient_provenance",
    "child_columns": [
      "ingredient_id"
    ],
    "match": "NONE",
    "on_delete": "CASCADE",
    "on_update": "NO ACTION",
    "parent": "recipe_ingredients",
    "parent_columns": [
      "id"
    ],
    "scope": "account_owned_health_data",
    "self_edge": false,
    "storage_lineage_guards": [],
    "t1_obligation": "Current scalar FK does not enforce account ownership. T1 requires owner-consistent parent linkage on insert/update and protection with foreign_keys OFF; preserve CASCADE deletion behavior."
  }
}
''')


def _partition_account_edges(inventory: dict[str, Any]) -> tuple[tuple, tuple]:
    edges = {
        name: obligation for name, obligation in inventory["foreign_keys"].items()
        if obligation["scope"] == "account_owned_health_data"
    }
    expected = HISTORICAL_ACCOUNT_OBLIGATIONS | PERSONAL_ACCOUNT_OBLIGATIONS
    assert edges.keys() == expected.keys(), "bounded account edge set drift"
    for name, obligation in expected.items():
        assert edges[name] == obligation, f"account edge obligation drift: {name}"
    return (
        tuple((name, edges[name]) for name in HISTORICAL_ACCOUNT_OBLIGATIONS),
        tuple((name, edges[name]) for name in PERSONAL_ACCOUNT_OBLIGATIONS),
    )


DECLARED_ACCOUNT_EDGES, PERSONAL_ACCOUNT_EDGES = _partition_account_edges(TENANCY_INVENTORY)
# +1 (S19): a checklist tick names the item it ticked.
assert len(PERSONAL_ACCOUNT_EDGES) == 6
SHARED_REFERENCE_EDGES = (
    ("cnf_reference_foods", "cnf_reference_aliases"),
    ("cnf_reference_foods", "cnf_reference_portions"),
)
# Immutable 55-case predecessor plus explicitly frozen owner-only feature delta.
# Pin complete column metadata as well as paths: never bless a new inventory wholesale.
PERSONAL_JSON_COLUMNS = json.loads(r'''
{
  "coaching_suggestion_decisions.evidence_json": {
    "dereferenced_by": [],
    "discovery": "static_source",
    "id_paths": [],
    "natural_key_paths": [],
    "no_reference_reason": "The week's own already-published numbers, frozen as read; the shape admits no ids, targets, or mutation fields.",
    "non_reference_paths": [],
    "t1_guard": "none_required"
  },
  "nutrition_entry_correction_state.basis_json": {
    "dereferenced_by": [
      {
        "file": "app/entry_corrections.py",
        "function": "clone_metadata",
        "token": "INSERT INTO nutrition_entry_portions(entry_id,snapshot_json) VALUES (?,?)"
      }
    ],
    "discovery": "static_source",
    "id_paths": [
      {
        "key_origin": {
          "columns_of": "nutrition_entries"
        },
        "path": "$.entry.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "columns_of": "nutrition_entries"
        },
        "path": "$.entry.id",
        "targets": [
          {
            "column": "nutrition_entries.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "fields = ('id', 'name', 'brand'"
        },
        "path": "$.portion.food.id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "encoding": "portion_json holds serialized JSON text inside the JSON document",
        "key_origin": {
          "file": "app/entry_corrections.py",
          "token": "\"portion_json\": portion[0] if portion else None"
        },
        "path": "$.portion_json -> $.food.id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion.food.personal_version.version_id",
        "targets": [
          {
            "column": "personal_food_versions.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion.food.personal_version.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion.food.personal_version.source_snapshot_id",
        "targets": [
          {
            "column": "usda_source_snapshots.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion_json -> $.food.personal_version.version_id",
        "targets": [
          {
            "column": "personal_food_versions.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion_json -> $.food.personal_version.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion_json -> $.food.personal_version.source_snapshot_id",
        "targets": [
          {
            "column": "usda_source_snapshots.id"
          }
        ]
      }
    ],
    "natural_key_paths": [
      {
        "path": "$.portion.food.personal_version.revision",
        "targets": [
          {
            "column": "personal_food_revisions.revision"
          }
        ]
      },
      {
        "path": "$.portion_json -> $.food.personal_version.revision",
        "targets": [
          {
            "column": "personal_food_revisions.revision"
          }
        ]
      }
    ],
    "non_reference_paths": [
      {
        "path": "$.portion.food.source_id",
        "reason": "Upstream provider identifier of the snapshotted food, not a local row reference."
      },
      {
        "path": "$.portion_json -> $.food.source_id",
        "reason": "Upstream provider identifier of the snapshotted food, not a local row reference."
      },
      {
        "path": "$.portion.food.personal_version.fdc_id",
        "reason": "External USDA provider identity, not a local row reference."
      },
      {
        "path": "$.portion_json -> $.food.personal_version.fdc_id",
        "reason": "External USDA provider identity, not a local row reference."
      }
    ],
    "t1_guard": "json_member_ownership_trigger"
  },
  "nutrition_entry_corrections.before_json": {
    "dereferenced_by": [],
    "discovery": "static_source",
    "id_paths": [
      {
        "key_origin": {
          "columns_of": "nutrition_entries"
        },
        "path": "$.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "columns_of": "nutrition_entries"
        },
        "path": "$.id",
        "targets": [
          {
            "column": "nutrition_entries.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "fields = ('id', 'name', 'brand'"
        },
        "path": "$.portion.food.id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion.food.personal_version.version_id",
        "targets": [
          {
            "column": "personal_food_versions.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion.food.personal_version.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.portion.food.personal_version.source_snapshot_id",
        "targets": [
          {
            "column": "usda_source_snapshots.id"
          }
        ]
      }
    ],
    "natural_key_paths": [
      {
        "path": "$.portion.food.personal_version.revision",
        "targets": [
          {
            "column": "personal_food_revisions.revision"
          }
        ]
      }
    ],
    "non_reference_paths": [
      {
        "path": "$.portion.food.source_id",
        "reason": "Upstream provider identifier of the snapshotted food, not a local row reference."
      },
      {
        "path": "$.portion.food.personal_version.fdc_id",
        "reason": "External USDA provider identity, not a local row reference."
      }
    ],
    "t1_guard": "json_member_ownership_trigger"
  },
  "nutrition_entry_portions.snapshot_json": {
    "dereferenced_by": [
      {
        "file": "app/entry_corrections.py",
        "function": "load_state",
        "token": "json.loads(portion[0])"
      }
    ],
    "discovery": "static_source",
    "id_paths": [
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "fields = ('id', 'name', 'brand'"
        },
        "path": "$.food.id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.food.personal_version.version_id",
        "targets": [
          {
            "column": "personal_food_versions.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.food.personal_version.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.food.personal_version.source_snapshot_id",
        "targets": [
          {
            "column": "usda_source_snapshots.id"
          }
        ]
      }
    ],
    "natural_key_paths": [
      {
        "path": "$.food.personal_version.revision",
        "targets": [
          {
            "column": "personal_food_revisions.revision"
          }
        ]
      }
    ],
    "non_reference_paths": [
      {
        "path": "$.food.source_id",
        "reason": "Upstream provider identifier of the snapshotted food, not a local row reference."
      },
      {
        "path": "$.food.personal_version.fdc_id",
        "reason": "External USDA provider identity, not a local row reference."
      }
    ],
    "t1_guard": "json_member_ownership_trigger"
  },
  "nutrition_entry_recipe_provenance.snapshot_json": {
    "dereferenced_by": [
      {
        "file": "app/entry_corrections.py",
        "function": "clone_metadata",
        "token": "snapshot_json FROM nutrition_entry_recipe_provenance WHERE entry_id=?"
      }
    ],
    "discovery": "static_source",
    "id_paths": [
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.recipe.ingredients[*].personal_version.version_id",
        "targets": [
          {
            "column": "personal_food_versions.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.recipe.ingredients[*].personal_version.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.recipe.ingredients[*].personal_version.source_snapshot_id",
        "targets": [
          {
            "column": "usda_source_snapshots.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/recipes.py",
          "token": "snapshot = {'schema_version': 1, 'recipe': {'id': recipe['id']"
        },
        "path": "$.recipe.id",
        "targets": [
          {
            "column": "recipes.id"
          }
        ]
      },
      {
        "key_origin": {
          "columns_of": "recipe_ingredients"
        },
        "path": "$.recipe.ingredients[*].id",
        "targets": [
          {
            "column": "recipe_ingredients.id"
          }
        ]
      },
      {
        "key_origin": {
          "columns_of": "recipe_ingredients"
        },
        "path": "$.recipe.ingredients[*].recipe_id",
        "targets": [
          {
            "column": "recipes.id"
          }
        ]
      },
      {
        "key_origin": {
          "columns_of": "recipe_ingredients"
        },
        "path": "$.recipe.ingredients[*].food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      }
    ],
    "natural_key_paths": [
      {
        "path": "$.recipe.ingredients[*].personal_version.revision",
        "targets": [
          {
            "column": "personal_food_revisions.revision"
          }
        ]
      }
    ],
    "non_reference_paths": [
      {
        "path": "$.recipe.ingredients[*].personal_version.fdc_id",
        "reason": "External USDA provider identity, not a local row reference."
      }
    ],
    "t1_guard": "json_member_ownership_trigger"
  },
  "personal_food_revisions.payload_json": {
    "dereferenced_by": [],
    "discovery": "static_source",
    "id_paths": [],
    "natural_key_paths": [],
    "no_reference_reason": "Validated editable name/brand, nutrients and serving quantities/label only; no row identifiers.",
    "non_reference_paths": [],
    "t1_guard": "none_required"
  },
  "personal_food_save_operations.result_json": {
    "dereferenced_by": [
      {
        "file": "app/personal_foods.py",
        "function": "validate_receipt",
        "token": "json.loads(receipt['result_json'])"
      }
    ],
    "discovery": "static_source",
    "id_paths": [
      {
        "key_origin": {
          "file": "app/personal_foods.py",
          "token": "accepted = {'version_id': version_id, 'food_id': food_id"
        },
        "path": "$.version_id",
        "targets": [
          {
            "column": "personal_food_versions.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/personal_foods.py",
          "token": "accepted = {'version_id': version_id, 'food_id': food_id"
        },
        "path": "$.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/personal_foods.py",
          "token": "accepted = {'version_id': version_id, 'food_id': food_id"
        },
        "path": "$.source_snapshot_id",
        "targets": [
          {
            "column": "usda_source_snapshots.id"
          }
        ]
      }
    ],
    "natural_key_paths": [
      {
        "path": "$.revision",
        "targets": [
          {
            "column": "personal_food_revisions.revision"
          }
        ]
      }
    ],
    "non_reference_paths": [],
    "t1_guard": "json_member_ownership_trigger"
  },
  "recipe_ingredient_provenance.snapshot_json": {
    "dereferenced_by": [
      {
        "file": "app/recipes.py",
        "function": "load_ingredients",
        "token": "json.loads(provenance[0])"
      }
    ],
    "discovery": "static_source",
    "id_paths": [
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.version_id",
        "targets": [
          {
            "column": "personal_food_versions.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.food_id",
        "targets": [
          {
            "column": "foods.id"
          }
        ]
      },
      {
        "key_origin": {
          "file": "app/foods.py",
          "token": "food['personal_version'] = {'version_id': version['id']"
        },
        "path": "$.source_snapshot_id",
        "targets": [
          {
            "column": "usda_source_snapshots.id"
          }
        ]
      }
    ],
    "natural_key_paths": [
      {
        "path": "$.revision",
        "targets": [
          {
            "column": "personal_food_revisions.revision"
          }
        ]
      }
    ],
    "non_reference_paths": [
      {
        "path": "$.fdc_id",
        "reason": "External USDA provider identity, not a local row reference."
      }
    ],
    "t1_guard": "json_member_ownership_trigger"
  },
  "usda_source_snapshots.envelope_json": {
    "dereferenced_by": [],
    "discovery": "static_source",
    "id_paths": [],
    "natural_key_paths": [],
    "no_reference_reason": "Owner-bound USDA source envelope: projected acquisition observations, conversion/portion choices and normalized editable food; source.fdc_id is external, not a local row id.",
    "non_reference_paths": [
      {
        "path": "$.source.fdc_id",
        "reason": "External USDA provider identity, not a local row reference."
      }
    ],
    "t1_guard": "none_required"
  }
}
''')


def _json_cases(columns: dict[str, Any]) -> tuple:
    return tuple(
        (column_name, path_kind, path, target)
        for column_name, column in columns.items()
        for path_kind in ("id_paths", "natural_key_paths")
        for path in column.get(path_kind, ())
        for target in path["targets"]
    )


def _partition_json_columns(inventory: dict[str, Any]) -> tuple[tuple, tuple]:
    historical = PREDECESSOR_INVENTORY["json_columns"]
    expected = historical | PERSONAL_JSON_COLUMNS
    actual = inventory["json_columns"]
    assert actual.keys() == expected.keys(), "bounded JSON column set drift"
    for column, metadata in expected.items():
        assert actual[column] == metadata, f"bounded JSON column obligation drift: {column}"
    # Every original path/target and non-reference exclusion remains intact, even
    # inside the three extended historical columns. Full equality above pins additions.
    for column, metadata in historical.items():
        for kind in ("id_paths", "natural_key_paths", "non_reference_paths"):
            for path in metadata.get(kind, ()):
                assert path in actual[column].get(kind, ()), f"historical JSON path drift: {column}"
        for key, value in metadata.items():
            if key not in {"id_paths", "natural_key_paths", "non_reference_paths"}:
                assert actual[column][key] == value, f"historical JSON metadata drift: {column}"
    predecessor = _json_cases(historical)
    additions = tuple(case for case in _json_cases(actual) if case not in predecessor)
    assert len(predecessor) == 55
    assert len(additions) == 32
    return predecessor, additions


assert TENANCY_INVENTORY["logical_references"] == PREDECESSOR_INVENTORY["logical_references"]
LOGICAL_RELATIONSHIPS = tuple(PREDECESSOR_INVENTORY["logical_references"].items())
JSON_REFERENCE_CASES, PERSONAL_JSON_REFERENCE_CASES = _partition_json_columns(TENANCY_INVENTORY)
assert len(DECLARED_ACCOUNT_EDGES) == 11
assert len(LOGICAL_RELATIONSHIPS) == 35
assert len(JSON_REFERENCE_CASES) == 55
assert len(PERSONAL_JSON_REFERENCE_CASES) == 32


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _declared_edge_db(
    obligation: dict[str, Any], *, foreign_keys: bool, trigger: bool = True
) -> tuple[sqlite3.Connection, str, str]:
    """Build the inventory-named parent/child shape for one declared edge."""
    parent = str(obligation["parent"])
    child = str(obligation["child"])
    reference = str(obligation["child_columns"][0])
    parent_q, child_q, reference_q = map(_quote, (parent, child, reference))
    conn = sqlite3.connect(":memory:")
    conn.execute(f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")
    if parent == child:
        conn.execute(
            f"CREATE TABLE {parent_q}(account_id INTEGER NOT NULL,id INTEGER NOT NULL,"
            f"{reference_q} INTEGER,UNIQUE(account_id,id),"
            f"FOREIGN KEY(account_id,{reference_q}) REFERENCES {parent_q}(account_id,id))"
        )
        conn.execute(f"INSERT INTO {parent_q}(account_id,id) VALUES(1,10),(2,20)")
        conn.execute(
            f"INSERT INTO {child_q}(account_id,id,{reference_q}) VALUES(1,11,10)"
        )
    else:
        conn.execute(
            f"CREATE TABLE {parent_q}(account_id INTEGER NOT NULL,id INTEGER NOT NULL,"
            "UNIQUE(account_id,id))"
        )
        conn.execute(
            f"CREATE TABLE {child_q}(account_id INTEGER NOT NULL,id INTEGER NOT NULL,"
            f"{reference_q} INTEGER,UNIQUE(account_id,id),"
            f"FOREIGN KEY(account_id,{reference_q}) REFERENCES {parent_q}(account_id,id))"
        )
        conn.execute(f"INSERT INTO {parent_q} VALUES(1,10),(2,20)")
        conn.execute(f"INSERT INTO {child_q} VALUES(1,1,10)")
    if trigger:
        for action in ("INSERT", "UPDATE"):
            conn.execute(
                f"CREATE TRIGGER edge_{action.lower()} BEFORE {action} ON {child_q} "
                f"WHEN NEW.{reference_q} IS NOT NULL AND NOT EXISTS(SELECT 1 FROM {parent_q} "
                f"WHERE account_id=NEW.account_id AND id=NEW.{reference_q}) "
                "BEGIN SELECT RAISE(ABORT,'cross-account edge'); END"
            )
    return conn, child_q, reference_q


@pytest.mark.parametrize(
    ("edge_name", "obligation"),
    DECLARED_ACCOUNT_EDGES,
    ids=[name for name, _ in DECLARED_ACCOUNT_EDGES],
)
@pytest.mark.parametrize("foreign_keys", [True, False], ids=["fk-on", "fk-off"])
def test_t1_declared_account_edges_have_pragma_independent_backstops(
    edge_name: str, obligation: dict[str, Any], foreign_keys: bool
) -> None:
    assert edge_name == (
        f"{obligation['child']}({obligation['child_columns'][0]})->"
        f"{obligation['parent']}({obligation['parent_columns'][0]})"
    )
    conn, child, reference = _declared_edge_db(
        obligation, foreign_keys=foreign_keys
    )
    with pytest.raises(sqlite3.IntegrityError, match="cross-account edge"):
        conn.execute(
            f"INSERT INTO {child}(account_id,id,{reference}) VALUES(1,99,20)"
        )
    with pytest.raises(sqlite3.IntegrityError, match="cross-account edge"):
        conn.execute(
            f"UPDATE {child} SET {reference}=20 "
            f"WHERE account_id=1 AND {reference}=10"
        )
    conn.execute(f"INSERT INTO {child}(account_id,id,{reference}) VALUES(2,99,20)")
    assert conn.execute(
        f"SELECT {reference} FROM {child} WHERE account_id=2 AND id=99"
    ).fetchone()[0] == 20

    inverse, inverse_child, inverse_reference = _declared_edge_db(
        obligation, foreign_keys=False, trigger=False
    )
    inverse.execute(
        f"INSERT INTO {inverse_child}(account_id,id,{inverse_reference}) VALUES(1,99,20)"
    )
    assert inverse.execute(
        f"SELECT account_id,{inverse_reference} FROM {inverse_child} WHERE id=99"
    ).fetchone() == (1, 20)


@pytest.mark.parametrize("edge_name", [name for name, _ in DECLARED_ACCOUNT_EDGES + PERSONAL_ACCOUNT_EDGES])
@pytest.mark.parametrize("mutation", ["missing", "rename", "scope", "parent", "child_columns", "on_delete", "guard", "obligation"])
def test_bounded_successor_rejects_edge_contract_drift(edge_name: str, mutation: str) -> None:
    altered = json.loads(json.dumps(TENANCY_INVENTORY))
    edge = altered["foreign_keys"][edge_name]
    if mutation == "missing":
        del altered["foreign_keys"][edge_name]
    elif mutation == "rename":
        altered["foreign_keys"][edge_name + "-unexpected"] = altered["foreign_keys"].pop(edge_name)
    elif mutation == "scope":
        edge["scope"] = "shared_reference_metadata"
    elif mutation == "guard":
        edge["storage_lineage_guards"] = ["invented-protection"]
    elif mutation == "obligation":
        edge["t1_obligation"] = "Already multi-account certified"
    elif mutation == "child_columns":
        edge["child_columns"] = ["wrong_link"]
    elif mutation == "on_delete":
        edge["on_delete"] = "SET NULL"
    else:
        edge["parent"] = "wrong_parent"
    with pytest.raises(AssertionError, match="(set|obligation) drift"):
        _partition_account_edges(altered)


def test_bounded_successor_rejects_unapproved_sixth_addition() -> None:
    altered = json.loads(json.dumps(TENANCY_INVENTORY))
    altered["foreign_keys"]["unexpected(id)->foods(id)"] = dict(PERSONAL_ACCOUNT_EDGES[0][1])
    with pytest.raises(AssertionError, match="set drift"):
        _partition_account_edges(altered)


@pytest.mark.parametrize(("edge_name", "obligation"), PERSONAL_ACCOUNT_EDGES,
                         ids=[name for name, _ in PERSONAL_ACCOUNT_EDGES])
@pytest.mark.parametrize("foreign_keys", [True, False], ids=["fk-on", "fk-off"])
def test_personal_successor_synthetic_t1_obligations_only(
    edge_name: str, obligation: dict[str, Any], foreign_keys: bool
) -> None:
    # Reuse every original INSERT/UPDATE, same-account positive, and unguarded
    # inversion assertion. These are synthetic future-layout guards, not app tests.
    test_t1_declared_account_edges_have_pragma_independent_backstops(
        edge_name, obligation, foreign_keys
    )


def test_t1_shared_reference_edges_are_global_and_cannot_encode_account_ownership() -> None:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE cnf_reference_foods(id INTEGER PRIMARY KEY,payload BLOB NOT NULL);
        CREATE TABLE cnf_reference_aliases(food_id INTEGER REFERENCES cnf_reference_foods(id),alias TEXT);
        CREATE TABLE cnf_reference_portions(food_id INTEGER REFERENCES cnf_reference_foods(id),grams REAL);
        INSERT INTO cnf_reference_foods VALUES(7,x'000102');
        INSERT INTO cnf_reference_aliases VALUES(7,'synthetic alias');
        INSERT INTO cnf_reference_portions VALUES(7,42.5);
        """
    )
    for table in ("cnf_reference_foods", "cnf_reference_aliases", "cnf_reference_portions"):
        assert "account_id" not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    assert SHARED_REFERENCE_EDGES == (
        ("cnf_reference_foods", "cnf_reference_aliases"),
        ("cnf_reference_foods", "cnf_reference_portions"),
    )
    # Inversion: adding an account column would make identical reference bytes diverge by tenant.
    conn.execute("ALTER TABLE cnf_reference_aliases ADD COLUMN account_id INTEGER")
    assert "account_id" in {row[1] for row in conn.execute("PRAGMA table_info(cnf_reference_aliases)")}


def _logical_guard_db(
    relationship: dict[str, Any], target: dict[str, str], *, foreign_keys: bool
) -> tuple[sqlite3.Connection, str, str, str | None]:
    table = _quote(relationship["table"])
    column = _quote(relationship["column"])
    target_type = target["column"]
    condition = target.get("when")
    entity_kind = condition.split("'", 2)[1] if condition else None
    extra = ",entity_kind TEXT" if entity_kind is not None else ""
    conn = sqlite3.connect(":memory:")
    conn.execute(f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")
    conn.execute(
        "CREATE TABLE ownership_registry("
        "target_type TEXT,account_id INTEGER,target_key TEXT,"
        "UNIQUE(target_type,account_id,target_key))"
    )
    conn.execute(f"CREATE TABLE {table}(account_id INTEGER,id INTEGER,{column} TEXT{extra})")
    conn.executemany(
        "INSERT INTO ownership_registry VALUES(?,?,?)",
        ((target_type, 1, "owner-target"), (target_type, 2, "second-target")),
    )
    kind_guard = ""
    if entity_kind is not None:
        kind_guard = f" AND NEW.entity_kind={json.dumps(entity_kind)}"
    for action in ("INSERT", "UPDATE"):
        conn.execute(
            f"CREATE TRIGGER logical_{action.lower()} BEFORE {action} ON {table} "
            f"WHEN NEW.{column} IS NOT NULL{kind_guard} AND NOT EXISTS("
            "SELECT 1 FROM ownership_registry WHERE target_type="
            f"{json.dumps(target_type)} AND account_id=NEW.account_id "
            f"AND target_key=CAST(NEW.{column} AS TEXT)) "
            "BEGIN SELECT RAISE(ABORT,'cross-account logical reference'); END"
        )
    return conn, table, column, entity_kind


@pytest.mark.parametrize(
    ("relationship_name", "relationship"),
    LOGICAL_RELATIONSHIPS,
    ids=[name for name, _ in LOGICAL_RELATIONSHIPS],
)
@pytest.mark.parametrize("foreign_keys", [True, False], ids=["fk-on", "fk-off"])
def test_t1_every_logical_reference_has_a_storage_account_guard(
    relationship_name: str, relationship: dict[str, Any], foreign_keys: bool
) -> None:
    assert relationship_name == f"{relationship['table']}.{relationship['column']}"
    assert relationship["influences_account_scope"] is True
    assert relationship["t1_guard"] in {
        "ownership_registry_trigger",
        "composite_fk_plus_trigger_backstop",
        "account_scoped_natural_key",
        "polymorphic_ownership_trigger",
    }
    for target in relationship["targets"]:
        conn, table, column, entity_kind = _logical_guard_db(
            relationship, target, foreign_keys=foreign_keys
        )
        columns = f"account_id,id,{column}"
        owner_values: tuple[object, ...] = (1, 1, "owner-target")
        foreign_values: tuple[object, ...] = (1, 2, "second-target")
        if entity_kind is not None:
            columns += ",entity_kind"
            owner_values += (entity_kind,)
            foreign_values += (entity_kind,)
        placeholders = ",".join("?" for _ in owner_values)
        conn.execute(f"INSERT INTO {table}({columns}) VALUES({placeholders})", owner_values)
        with pytest.raises(sqlite3.IntegrityError, match="cross-account logical reference"):
            conn.execute(
                f"INSERT INTO {table}({columns}) VALUES({placeholders})", foreign_values
            )
        with pytest.raises(sqlite3.IntegrityError, match="cross-account logical reference"):
            conn.execute(f"UPDATE {table} SET {column}='second-target' WHERE id=1")
        conn.execute("DROP TRIGGER logical_insert")
        conn.execute(
            f"INSERT INTO {table}({columns}) VALUES({placeholders})", foreign_values
        )
        assert conn.execute(f"SELECT {column} FROM {table} WHERE id=2").fetchone()[0] == "second-target"


def _json_reference_select(json_expression: str, path: str, condition: str | None) -> str:
    """Return a JSON1 query over one inventory path and optional discriminator."""
    if " -> " in path:
        outer, inner = path.split(" -> ", 1)
        inner_path = "'" + inner.replace("'", "''") + "'"
        outer_path = "'" + outer.replace("'", "''") + "'"
        return (
            "SELECT CAST(json_extract(json_extract("
            f"{json_expression},{outer_path}),{inner_path}) AS TEXT) AS target_key"
        )
    if "[*]" not in path:
        path_sql = "'" + path.replace("'", "''") + "'"
        return f"SELECT CAST(json_extract({json_expression},{path_sql}) AS TEXT) AS target_key"

    array_path, member_path = path.split("[*]", 1)
    array_path = array_path or "$"
    array_path_sql = "'" + array_path.replace("'", "''") + "'"
    member_expression = "member.value"
    if member_path:
        member_path_sql = "'$" + member_path.replace("'", "''") + "'"
        member_expression = f"json_extract(member.value,{member_path_sql})"
    where = ""
    if condition:
        condition_path, expected = condition.split(" = ", 1)
        condition_array, condition_member = condition_path.split("[*]", 1)
        assert condition_array == array_path
        condition_path_sql = "'$" + condition_member.replace("'", "''") + "'"
        expected_sql = "'" + expected.strip("'").replace("'", "''") + "'"
        where = f" WHERE json_extract(member.value,{condition_path_sql})={expected_sql}"
    return (
        f"SELECT CAST({member_expression} AS TEXT) AS target_key "
        f"FROM json_each({json_expression},{array_path_sql}) AS member{where}"
    )


def _json_path_document(path: str, value: object) -> object:
    if " -> " in path:
        outer, inner = path.split(" -> ", 1)
        return _json_path_document(outer, json.dumps(_json_path_document(inner, value)))
    tokens = [token for token in path.removeprefix("$").split(".") if token]

    def build(parts: list[str]) -> object:
        if not parts:
            return value
        token = parts[0]
        if token == "[*]":
            return [build(parts[1:])]
        if token.endswith("[*]"):
            return {token[:-3]: [build(parts[1:])]}
        return {token: build(parts[1:])}

    return build(tokens)


def _merge_json(left: object, right: object) -> object:
    if isinstance(left, dict) and isinstance(right, dict):
        return {key: _merge_json(left[key], value) if key in left else value for key, value in right.items()} | {
            key: value for key, value in left.items() if key not in right
        }
    if isinstance(left, list) and isinstance(right, list):
        return [_merge_json(left[0], right[0])]
    return right


def _condition_document(condition: str) -> object:
    condition_path, expected = condition.split(" = ", 1)
    return _json_path_document(condition_path, expected.strip("'"))


@pytest.mark.parametrize(
    ("column_name", "path_kind", "path", "target"),
    JSON_REFERENCE_CASES,
    ids=[
        f"{column}:{path['path']}->{target['column']}"
        for column, _, path, target in JSON_REFERENCE_CASES
    ],
)
@pytest.mark.parametrize("foreign_keys", [True, False], ids=["fk-on", "fk-off"])
def test_t1_every_json_reference_path_has_a_storage_account_guard(
    column_name: str,
    path_kind: str,
    path: dict[str, Any],
    target: dict[str, str],
    foreign_keys: bool,
) -> None:
    table_name, json_column_name = column_name.split(".", 1)
    table, json_column = _quote(table_name), _quote(json_column_name)
    json_path, target_type = path["path"], target["column"]
    condition = target.get("when")

    def payload(reference: str) -> str:
        document = _json_path_document(json_path, reference)
        if condition:
            document = _merge_json(document, _condition_document(condition))
        return json.dumps(document, separators=(",", ":"))

    ownership = {
        (target_type, 1, "owner-target"),
        (target_type, 2, "second-target"),
    }

    conn = sqlite3.connect(":memory:")
    conn.execute(f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")
    conn.execute(
        "CREATE TABLE ownership_registry("
        "target_type TEXT,account_id INTEGER,target_key TEXT,"
        "UNIQUE(target_type,account_id,target_key))"
    )
    conn.executemany(
        "INSERT INTO ownership_registry VALUES(?,?,?)", sorted(ownership)
    )
    conn.execute(
        f"CREATE TABLE {table}(account_id INTEGER,id INTEGER,{json_column} TEXT)"
    )
    target_type_sql = "'" + target_type.replace("'", "''") + "'"
    for action in ("INSERT", "UPDATE"):
        references = _json_reference_select(f"NEW.{json_column}", json_path, condition)
        conn.execute(
            f"CREATE TRIGGER json_{action.lower()} BEFORE {action} ON {table} "
            "WHEN EXISTS(SELECT 1 FROM ("
            f"{references}) AS referenced WHERE referenced.target_key IS NOT NULL "
            "AND NOT EXISTS(SELECT 1 FROM ownership_registry AS owned "
            f"WHERE owned.target_type={target_type_sql} "
            "AND owned.account_id=NEW.account_id "
            "AND owned.target_key=referenced.target_key)) "
            "BEGIN SELECT RAISE(ABORT,'cross-account JSON reference'); END"
        )
    conn.execute(f"INSERT INTO {table} VALUES(1,1,?)", (payload("owner-target"),))
    with pytest.raises(sqlite3.IntegrityError, match="cross-account JSON reference"):
        conn.execute(f"INSERT INTO {table} VALUES(1,2,?)", (payload("second-target"),))
    with pytest.raises(sqlite3.IntegrityError, match="cross-account JSON reference"):
        conn.execute(
            f"UPDATE {table} SET {json_column}=? WHERE id=1", (payload("second-target"),)
        )
    conn.execute("DROP TRIGGER json_insert")
    conn.execute(f"INSERT INTO {table} VALUES(1,2,?)", (payload("second-target"),))
    assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 2
    assert path_kind in {"id_paths", "natural_key_paths"}


def _initialize_exact_v104(tree: Path, path: Path, marker: str) -> None:
    script = """
import os, sqlite3
from pathlib import Path
from app import db
db.DB_PATH=Path(os.environ['HEALTH_OS_DB'])
db.init_db()
with db.connect() as conn:
    conn.execute("INSERT INTO nutrition_days(date,calories,notes) VALUES('2026-09-16',?,?)", (int(os.environ['MARKER_CALORIES']),os.environ['MARKER']))
    conn.execute("INSERT INTO app_settings(key,value) VALUES('admin_password_hash',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (os.environ['PASSWORD_HASH'],))
    columns=[row['name'] for row in conn.execute("PRAGMA table_info(cnf_reference_imports)") if row['name'] not in {'id','created_at'}]
    values=[]
    for column in columns:
        if column == 'source_version': values.append(os.environ['MARKER'])
        elif column == 'archive_sha256': values.append('0'*64)
        else: values.append(1)
    conn.execute(f"INSERT INTO cnf_reference_imports({','.join(columns)}) VALUES({','.join('?' for _ in columns)})", values)
"""
    calories = "2100" if marker == "owner-synthetic" else "3100"
    subprocess.run(
        [sys.executable, "-c", script], cwd=tree, check=True, text=True,
        env=os.environ | {
            "HEALTH_OS_DB": str(path), "MARKER": marker,
            "MARKER_CALORIES": calories, "PASSWORD_HASH": PASSWORD_HASH,
        }, capture_output=True,
    )


def _make_global_identity(path: Path, shards: dict[str, Path]) -> None:
    conn = _connect(path)
    conn.executescript(
        """
        CREATE TABLE accounts(id INTEGER PRIMARY KEY,username TEXT UNIQUE NOT NULL,db_path TEXT UNIQUE NOT NULL);
        CREATE TABLE account_credentials(account_id INTEGER PRIMARY KEY,password_hash TEXT NOT NULL,
          FOREIGN KEY(account_id) REFERENCES accounts(id));
        CREATE TABLE auth_sessions(session_hash TEXT PRIMARY KEY,account_id INTEGER NOT NULL,
          FOREIGN KEY(account_id) REFERENCES accounts(id));
        """
    )
    for account_id, (username, shard) in enumerate(shards.items(), 1):
        conn.execute("INSERT INTO accounts VALUES(?,?,?)", (account_id, username, str(shard)))
        conn.execute("INSERT INTO account_credentials VALUES(?,?)", (account_id, PASSWORD_HASH))
    conn.commit()
    conn.close()


def _assert_healthy_v104_file(path: Path) -> None:
    conn = _connect(path)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


@pytest.mark.parametrize("reference_mode", ["copied", "attached-read-only"])
def test_t2_split_preserves_v104_owner_file_and_isolates_rollback(
    tmp_path: Path, reference_mode: str
) -> None:
    tree = _extract_v104(tmp_path / f"v104-{reference_mode}")
    staging = tmp_path / "staging"
    staging.mkdir()
    owner_source = staging / "owner-v104.db"
    second_source = staging / "second-v104.db"
    _initialize_exact_v104(tree, owner_source, "owner-synthetic")
    _initialize_exact_v104(tree, second_source, "second-synthetic")

    shards = tmp_path / "accounts"
    shards.mkdir()
    owner = shards / "1.db"
    second = shards / "2.db"
    shutil.copy2(owner_source, owner)
    shutil.copy2(second_source, second)
    _make_global_identity(tmp_path / "identity.db", {"owner": owner, "second": second})

    before_owner = owner.read_bytes()
    before_second = second.read_bytes()
    source = _connect(owner_source)
    split = _connect(owner)
    for table in ("nutrition_days", "nutrition_day_revisions", "cnf_reference_imports"):
        assert _table_bytes(split, table) == _table_bytes(source, table)
    assert _schema_inventory(split, "trigger") == _schema_inventory(source, "trigger")
    assert _schema_inventory(split, "index") == _schema_inventory(source, "index")
    source.close()
    split.close()
    assert owner.read_bytes() == before_owner

    if reference_mode == "copied":
        conn = _connect(owner)
        assert conn.execute("SELECT source_version FROM cnf_reference_imports").fetchone()[0] == "owner-synthetic"
        conn.close()
    else:
        reference = tmp_path / "references.db"
        ref = _connect(reference)
        ref.execute("CREATE TABLE cnf_reference_imports(source_version TEXT PRIMARY KEY,payload BLOB)")
        ref.execute("INSERT INTO cnf_reference_imports VALUES('shared-synthetic',x'000102ff')")
        ref.commit()
        ref.close()
        conn = _connect(owner)
        uri = f"file:{reference}?mode=ro&immutable=1"
        conn.execute("ATTACH DATABASE ? AS reference_data", (uri,))
        assert tuple(conn.execute(
            "SELECT source_version,payload FROM reference_data.cnf_reference_imports"
        ).fetchone()) == ("shared-synthetic", b"\x00\x01\x02\xff")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM reference_data.cnf_reference_imports")
        conn.close()

    _assert_healthy_v104_file(owner)
    _assert_healthy_v104_file(second)
    second_digest = hashlib.sha256(second.read_bytes()).hexdigest()
    assert second.read_bytes() == before_second
    assert not Path(f"{second}-wal").exists() and not Path(f"{second}-shm").exists()

    smoke = """
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app) as client:
    good=client.post('/api/auth/login',json={'username':'owner','password':'correct horse battery staple'})
    assert good.status_code==200,good.text
    history=client.get('/api/history')
    assert history.status_code==200,history.text
    days=history.json()['nutrition_days']
    assert any(day['notes']=='owner-synthetic' for day in days)
    bad=client.post('/api/auth/login',json={'username':'second','password':'correct horse battery staple'})
    assert bad.status_code==401,bad.text
print('v104-owner-smoke-and-second-denial-passed')
"""
    result = subprocess.run(
        [sys.executable, "-c", smoke], cwd=tree, text=True, capture_output=True, check=True,
        env=os.environ | {
            "HEALTH_OS_DB": str(owner), "HEALTH_OS_ADMIN_USERNAME": "owner",
            "HEALTH_OS_ADMIN_PASSWORD_HASH": PASSWORD_HASH, "HEALTH_OS_COOKIE_SECURE": "false",
        },
    )
    assert result.stdout.strip() == "v104-owner-smoke-and-second-denial-passed"
    assert hashlib.sha256(second.read_bytes()).hexdigest() == second_digest
    assert not Path(f"{second}-wal").exists() and not Path(f"{second}-shm").exists()

    # Anti-trivial inversion: pointing exact v104 at the second shard exposes its marker.
    inverse = subprocess.run(
        [sys.executable, "-c", "import sqlite3,os; c=sqlite3.connect(os.environ['HEALTH_OS_DB']); print(c.execute(\"SELECT notes FROM nutrition_days\").fetchone()[0])"],
        cwd=tree, text=True, capture_output=True, check=True,
        env=os.environ | {"HEALTH_OS_DB": str(second)},
    )
    assert inverse.stdout.strip() == "second-synthetic"


_current_account: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "synthetic_current_account", default=None
)


class RoutedConnections:
    def __init__(self, paths: dict[str, Path]) -> None:
        self.paths = paths

    def connect(self) -> sqlite3.Connection:
        account = _current_account.get()
        if account is None or account not in self.paths:
            raise RuntimeError("account context required")
        return _connect(self.paths[account])


def test_t2_account_context_reaches_sync_dependency_and_handler_and_fails_closed(
    tmp_path: Path,
) -> None:
    paths = {"owner": tmp_path / "owner.db", "second": tmp_path / "second.db"}
    for account, path in paths.items():
        conn = _connect(path)
        conn.execute("CREATE TABLE marker(value TEXT)")
        conn.execute("INSERT INTO marker VALUES(?)", (f"{account}-synthetic",))
        conn.commit()
        conn.close()
    router = RoutedConnections(paths)
    app = FastAPI()

    @app.middleware("http")
    async def synthetic_authenticated_context(request: Request, call_next):
        token = None
        account = request.cookies.get("synthetic_session")
        if account in paths:
            token = _current_account.set(account)
        try:
            return await call_next(request)
        finally:
            if token is not None:
                _current_account.reset(token)

    def sync_dependency() -> str:
        with router.connect() as conn:
            return str(conn.execute("SELECT value FROM marker").fetchone()[0])

    @app.get("/probe")
    def sync_handler(marker: str = Depends(sync_dependency)) -> dict[str, str]:
        # Both this sync dependency and handler execute in FastAPI's threadpool.
        with router.connect() as conn:
            handler_marker = str(conn.execute("SELECT value FROM marker").fetchone()[0])
        return {"dependency": marker, "handler": handler_marker}

    @app.exception_handler(RuntimeError)
    async def runtime_error(_request: Request, exc: RuntimeError):
        return __import__("fastapi").responses.JSONResponse(status_code=503, content={"detail": str(exc)})

    with TestClient(app) as client:
        client.cookies.set("synthetic_session", "owner")
        owner = client.get("/probe")
        client.cookies.set("synthetic_session", "second")
        second = client.get("/probe")
        client.cookies.clear()
        missing = client.get("/probe")
    assert owner.json() == {"dependency": "owner-synthetic", "handler": "owner-synthetic"}
    assert second.json() == {"dependency": "second-synthetic", "handler": "second-synthetic"}
    assert missing.status_code == 503
    assert missing.json() == {"detail": "account context required"}

    # Anti-trivial inversion: a default-path fallback returns owner data with no context.
    def unsafe_connect() -> sqlite3.Connection:
        account = _current_account.get() or "owner"
        return _connect(paths[account])

    with unsafe_connect() as conn:
        assert conn.execute("SELECT value FROM marker").fetchone()[0] == "owner-synthetic"


@pytest.mark.parametrize("column_name", list(PERSONAL_JSON_COLUMNS))
@pytest.mark.parametrize("mutation", ["missing", "rename", "guard", "origin", "target", "path", "exclusion", "unexpected_path"])
def test_personal_json_successor_rejects_contract_drift(column_name: str, mutation: str) -> None:
    altered = json.loads(json.dumps(TENANCY_INVENTORY))
    columns = altered["json_columns"]
    column = columns[column_name]
    if mutation == "missing":
        del columns[column_name]
    elif mutation == "rename":
        columns[column_name + "_unexpected"] = columns.pop(column_name)
    elif mutation == "guard":
        column["t1_guard"] = "already_multi_account_certified"
    elif mutation == "exclusion":
        column["non_reference_paths"].append({"path": "$.local_id", "reason": "invented exclusion"})
    elif mutation == "unexpected_path":
        column["id_paths"].append({"path": "$.unexpected", "targets": [{"column": "foods.id"}]})
    elif column["id_paths"]:
        path = column["id_paths"][-1]
        if mutation == "origin":
            path["key_origin"] = {"file": "app/wrong.py", "token": "invented"}
        elif mutation == "target":
            path["targets"][0]["column"] = "wrong_table.id"
        else:
            path["path"] += ".unexpected"
    else:
        column["no_reference_reason"] = "invented reference-free claim"
    with pytest.raises(AssertionError, match="bounded JSON column (set|obligation) drift"):
        _partition_json_columns(altered)


def test_personal_json_successor_rejects_unapproved_column() -> None:
    altered = json.loads(json.dumps(TENANCY_INVENTORY))
    altered["json_columns"]["unexpected.payload_json"] = dict(PERSONAL_JSON_COLUMNS["personal_food_revisions.payload_json"])
    with pytest.raises(AssertionError, match="set drift"):
        _partition_json_columns(altered)


@pytest.mark.parametrize(
    ("column_name", "path_kind", "path", "target"), PERSONAL_JSON_REFERENCE_CASES,
    ids=[f"{column}:{path['path']}->{target['column']}" for column, _, path, target in PERSONAL_JSON_REFERENCE_CASES],
)
@pytest.mark.parametrize("foreign_keys", [True, False], ids=["fk-on", "fk-off"])
def test_personal_json_successor_synthetic_t1_obligations_only(
    column_name: str, path_kind: str, path: dict[str, Any], target: dict[str, str], foreign_keys: bool
) -> None:
    # Preserve INSERT/UPDATE rejection, owner-positive and trigger-removal inversion.
    # Hypothetical future ownership guards do not certify current scalar runtime FKs.
    test_t1_every_json_reference_path_has_a_storage_account_guard(
        column_name, path_kind, path, target, foreign_keys
    )


@pytest.mark.parametrize(
    ("column_name", "path_kind", "path", "target"),
    JSON_REFERENCE_CASES + PERSONAL_JSON_REFERENCE_CASES,
    ids=[f"{column}:{path['path']}->{target['column']}" for column, _, path, target in JSON_REFERENCE_CASES + PERSONAL_JSON_REFERENCE_CASES],
)
@pytest.mark.parametrize("mutation", ["missing", "rename", "target", "origin", "unexpected_target"])
def test_every_historical_and_personal_json_path_rejects_mutation(
    column_name: str, path_kind: str, path: dict[str, Any], target: dict[str, str], mutation: str
) -> None:
    altered = json.loads(json.dumps(TENANCY_INVENTORY))
    paths = altered["json_columns"][column_name][path_kind]
    index = paths.index(path)
    changed = paths[index]
    if mutation == "missing":
        paths.pop(index)
    elif mutation == "rename":
        changed["path"] += ".unexpected"
    elif mutation == "target":
        changed["targets"][changed["targets"].index(target)]["column"] = "wrong_table.id"
    elif mutation == "origin":
        changed["key_origin"] = {"file": "app/wrong.py", "token": "invented"}
    else:
        changed["targets"].append({"column": "wrong_table.id"})
    with pytest.raises(AssertionError, match="bounded JSON column obligation drift"):
        _partition_json_columns(altered)
