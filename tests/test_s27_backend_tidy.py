"""S27 backend tidy: HEAD /, the three read indexes, and a read-only CLI read.

One regression test per shipped item of code review #5 (backlog row B21): the
root answered HEAD with 405, three hot reads had no index, and the Hermes CLI
wrote the schema on its read path.

B21's fourth item — promoting the Lighthouse `categories:performance` assertion
from warn to error — is deliberately NOT here. The runner-measured score at
origin/main is below the 0.78 floor the assertion already names (0.65-0.77 over
ten recent runs), so promoting it would fail CI on unchanged work, and the floor
may not be lowered to buy the promotion. See the S27 handoff for the numbers.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import STATIC_DIR, app

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "health_os_cli.py"


# --------------------------------------------------------------------------
# 1. `HEAD /` answers like `GET /` (old review #10 residue)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("query", ["", "?release=arbitrary"])
def test_head_root_is_the_get_response_without_a_body(query):
    """An uptime monitor that probes HEAD / read 405 and alarmed."""
    client = TestClient(app)
    get = client.get("/" + query)
    head = client.head("/" + query)
    assert get.status_code == head.status_code == 200
    assert head.content == b""
    assert head.headers["content-length"] == str(len(get.content))
    assert len(get.content) == (STATIC_DIR / "index.html").stat().st_size
    for header in ("etag", "cache-control", "content-type", "content-security-policy"):
        assert head.headers[header] == get.headers[header], header
    assert "allow" not in head.headers


def test_head_root_honours_the_same_validator_as_get():
    client = TestClient(app)
    etag = client.get("/").headers["etag"]
    not_modified = client.head("/", headers={"If-None-Match": etag})
    assert not_modified.status_code == 304
    assert not_modified.content == b""
    assert "content-length" not in not_modified.headers
    assert client.head("/", headers={"If-None-Match": '"stale"'}).status_code == 200


def test_head_root_publishes_no_new_api_surface():
    """HEAD delegates to the one GET handler and stays out of the schema."""
    document = app.openapi()
    assert sorted(document["paths"]["/"]) == ["get"]


# --------------------------------------------------------------------------
# 2. The three indexes the review named (additive, idempotent)
# --------------------------------------------------------------------------

EXPECTED_INDEXES = {
    "idx_body_metrics_date": "body_metrics",
    "idx_workouts_date": "workouts",
    "idx_workout_sets_workout": "workout_sets",
}

# Each read is the query the app actually issues, and the index it must use.
INDEXED_READS = [
    ("SELECT * FROM body_metrics WHERE date = '2026-11-04'", "idx_body_metrics_date"),
    ("SELECT * FROM body_metrics ORDER BY date DESC, id DESC LIMIT 1", "idx_body_metrics_date"),
    ("SELECT * FROM workouts WHERE date = '2026-11-04'", "idx_workouts_date"),
    ("SELECT * FROM workouts ORDER BY date DESC, id DESC LIMIT 1", "idx_workouts_date"),
    ("SELECT * FROM workout_sets WHERE workout_id = 1", "idx_workout_sets_workout"),
]


def _fresh_database(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()
    return db.DB_PATH


def test_the_three_named_indexes_exist_on_a_fresh_database(tmp_path, monkeypatch):
    path = _fresh_database(tmp_path, monkeypatch)
    with sqlite3.connect(path) as conn:
        found = dict(
            conn.execute(
                "SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' AND name IN (?, ?, ?)",
                tuple(EXPECTED_INDEXES),
            ).fetchall()
        )
    assert found == EXPECTED_INDEXES


@pytest.mark.parametrize("sql,index", INDEXED_READS)
def test_each_hot_read_uses_its_index_instead_of_scanning(tmp_path, monkeypatch, sql, index):
    path = _fresh_database(tmp_path, monkeypatch)
    with sqlite3.connect(path) as conn:
        plan = " ".join(str(row[-1]) for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}"))
    # Either a SEARCH (the equality reads) or an ordered index SCAN (the
    # newest-first reads); what must not survive is an unindexed table scan or
    # a temporary B-tree sort.
    assert f"USING INDEX {index}" in plan, plan
    assert "B-TREE" not in plan, plan


def test_the_indexes_are_additive_and_idempotent(tmp_path, monkeypatch):
    """A database that predates them gains them without being rewritten."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()
    with sqlite3.connect(db.DB_PATH) as conn:
        before = conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
        for name in EXPECTED_INDEXES:
            conn.execute(f"DROP INDEX {name}")
    # Second startup recreates exactly the missing indexes and nothing else.
    db.init_db()
    db.init_db()
    with sqlite3.connect(db.DB_PATH) as conn:
        after = conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
        names = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name IN (?, ?, ?)",
            tuple(EXPECTED_INDEXES),
        )]
    assert after == before
    assert sorted(names) == sorted(EXPECTED_INDEXES)


def test_the_new_indexes_are_declared_in_the_single_schema_owner():
    from app.db_schema import SCHEMA

    for name, table in EXPECTED_INDEXES.items():
        assert f"CREATE INDEX IF NOT EXISTS {name}" in SCHEMA
        assert SCHEMA.count(f"CREATE INDEX IF NOT EXISTS {name}") == 1
        assert f"ON {table}(" in SCHEMA
    # Never a DROP or a rewrite of an existing object.
    assert "DROP INDEX" not in SCHEMA and "DROP TABLE" not in SCHEMA


# --------------------------------------------------------------------------
# 3. The Hermes CLI read path writes no schema (old review #8 residue)
# --------------------------------------------------------------------------


def _run_cli(db_path: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HEALTH_OS_DB": db_path}
    return subprocess.run([sys.executable, str(CLI), *args], text=True, capture_output=True, env=env, check=False)


def test_status_on_a_database_that_does_not_exist_creates_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "health.db"
        result = _run_cli(str(db_path), "status")
        assert result.returncode == 0, result.stderr
        assert "Latest weight: not logged" in result.stdout
        assert "Nutrition: not logged" in result.stdout
        assert "Latest workout: not logged" in result.stdout
        # Answering a question must not bring the owner's database into being.
        assert not db_path.exists()
        assert sorted(p.name for p in Path(tmp).iterdir()) == []


def test_status_writes_no_ddl_onto_an_existing_database():
    """`status` used to run the CLI's embedded schema copy on every read."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "health.db"
        with sqlite3.connect(db_path) as conn:
            # A real database is the web app's, not the CLI's copy: here it holds
            # only one of the tables `status` reads.
            conn.execute("CREATE TABLE body_metrics (id INTEGER PRIMARY KEY, date TEXT, weight_kg REAL)")
            conn.execute("INSERT INTO body_metrics(date, weight_kg) VALUES ('2026-11-04', 83.2)")
        with sqlite3.connect(db_path) as conn:
            before = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()

        result = _run_cli(str(db_path), "status")

        assert result.returncode == 0, result.stderr
        assert "Latest weight: 83.2 kg on 2026-11-04" in result.stdout
        # The two tables this database does not have read as "not logged"
        # instead of being created by the read.
        assert "Nutrition: not logged" in result.stdout
        assert "Latest workout: not logged" in result.stdout
        with sqlite3.connect(db_path) as conn:
            after = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        assert after == before


def test_the_read_connection_refuses_writes_and_the_write_path_still_creates_the_schema():
    sys.path.insert(0, str(ROOT / "scripts"))
    import health_os_cli

    with tempfile.TemporaryDirectory() as tmp:
        health_os_cli.DB_PATH = Path(tmp) / "health.db"
        assert health_os_cli.connect_read_only() is None

        with health_os_cli.connect() as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'workouts'"
            ).fetchone()[0] == 1
        conn.close()

        reader = health_os_cli.connect_read_only()
        assert reader is not None
        try:
            assert reader.execute("PRAGMA query_only").fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                reader.execute("CREATE TABLE should_not_exist (id INTEGER)")
            with pytest.raises(sqlite3.OperationalError):
                reader.execute("INSERT INTO workouts(date, title) VALUES ('2026-11-04', 'nope')")
        finally:
            reader.close()


def test_only_the_write_path_runs_the_embedded_schema_copy():
    source = CLI.read_text()
    assert source.count("executescript(") == 1
    write_path = source.split("def connect(")[1].split("\ndef ")[0]
    assert "executescript(SCHEMA)" in write_path
    status = source.split("def cmd_status(")[1].split("\ndef ")[0]
    assert "connect_read_only()" in status and "connect()" not in status
