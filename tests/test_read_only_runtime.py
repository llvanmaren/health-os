from __future__ import annotations

import gc
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import auth, db, main


_PRIVATE_GET_CASES = (
    "/api/auth/status",
    "/api/goals",
    "/api/workout-templates",
    "/api/exercises",
    "/api/nutrition/2026-01-01/entries",
    "/api/nutrition/entries/1/repeat/preview",
    "/api/meal-templates",
    "/api/meal-templates/1/preview?target_meal=Breakfast",
    "/api/recipes",
    "/api/recipes/1",
    "/api/recipes/1/preview",
    "/api/nutrition-label/capabilities",
    "/api/nutrition/meal-photo-capability",
    "/api/foods/search",
    "/api/foods/barcode/invalid",
    "/api/foods/usda/search",
    "/api/workouts/targets?date=2026-01-01",
    "/api/workouts/1",
    "/api/workouts/1/review",
    "/api/history",
    "/api/activity-calendar?date=2026-01-01",
    "/api/status?date=2026-01-01",
    "/api/coaching/profile?date=2026-01-01",
    "/api/readiness?date=2026-01-01",
    "/api/coaching/recommendations/1",
    "/api/coaching/recommendations/1/followthrough?local_date=2026-01-01",
    "/api/coaching/weekly-eligibility?date=2026-01-01",
    "/api/coaching/context?date=2026-01-01&phase=morning",
    "/api/today/plan?date=2026-01-01",
    "/api/coaching/weekly-recommendation?date=2026-01-01",
    "/api/coaching/current-split-audit?local_date=2026-01-01",
    "/api/coaching/four-week-training-proposal?local_date=2026-01-01",
    "/api/coaching/weekly-review?local_date=2026-01-01",
)


def _dependency_calls(route: APIRoute) -> set[object]:
    calls: set[object] = set()
    pending = list(route.dependant.dependencies)
    while pending:
        dependency = pending.pop()
        calls.add(dependency.call)
        pending.extend(dependency.dependencies)
    return calls


def test_every_private_get_uses_the_read_only_auth_dependency():
    routes = [
        route
        for route in main.app.routes
        if isinstance(route, APIRoute)
        and "GET" in route.methods
        and route.path.startswith("/api/")
        and route.path != "/api/health"
    ]
    assert routes
    for route in routes:
        calls = _dependency_calls(route)
        assert auth.require_user_read_only in calls, route.path
        assert auth.require_user not in calls, route.path


def test_authenticated_get_inventory_never_uses_writable_connect_or_init_db(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()

    with TestClient(main.app, raise_server_exceptions=False) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200

        def forbidden(*_args, **_kwargs):
            raise AssertionError("authenticated GET reached writable setup or connection")

        monkeypatch.setattr(main, "connect", forbidden)
        monkeypatch.setattr(main, "init_db", forbidden)
        monkeypatch.setattr(auth, "init_db", forbidden)

        for path in _PRIVATE_GET_CASES:
            response = client.get(path)
            assert response.status_code != 500, (path, response.text)
            assert response.headers.get("cache-control") == "no-store, private", path


def test_repeated_authenticated_reads_do_not_initialize_schema(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()
    with TestClient(main.app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200

        def forbidden() -> None:
            raise AssertionError("read attempted schema initialization")

        monkeypatch.setattr(main, "init_db", forbidden)
        monkeypatch.setattr(auth, "init_db", forbidden)
        for _ in range(3):
            assert client.get("/api/auth/status").status_code == 200
            assert client.get("/api/status?date=2026-01-01").status_code == 200


def test_initialization_enables_wal_and_readers_are_query_only(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()

    with db.connect() as writer:
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert writer.execute("PRAGMA busy_timeout").fetchone()[0] >= 5_000

    with db.connect_read_only() as reader:
        assert reader.execute("PRAGMA query_only").fetchone()[0] == 1
        assert reader.execute("PRAGMA busy_timeout").fetchone()[0] >= 5_000
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute("CREATE TABLE forbidden(value INTEGER)")


def test_wal_allows_write_during_read_and_coherent_online_backup(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()
    with db.connect() as connection:
        connection.executescript(
            """
            CREATE TABLE backup_batches(id INTEGER PRIMARY KEY, payload BLOB NOT NULL);
            CREATE TABLE backup_items(
                batch_id INTEGER PRIMARY KEY REFERENCES backup_batches(id),
                marker TEXT NOT NULL
            );
            """
        )
        for batch_id in range(1, 65):
            connection.execute(
                "INSERT INTO backup_batches(id, payload) VALUES (?, zeroblob(65536))",
                (batch_id,),
            )
            connection.execute(
                "INSERT INTO backup_items(batch_id, marker) VALUES (?, ?)",
                (batch_id, f"batch-{batch_id}"),
            )

    reader = db.connect_read_only()
    reader.execute("BEGIN")
    assert reader.execute("SELECT count(*) FROM backup_batches").fetchone()[0] == 64
    with db.connect() as writer:
        writer.execute("INSERT INTO backup_batches(id, payload) VALUES (65, zeroblob(65536))")
        writer.execute("INSERT INTO backup_items(batch_id, marker) VALUES (65, 'batch-65')")
    assert reader.execute("SELECT count(*) FROM backup_batches").fetchone()[0] == 64
    reader.rollback()
    reader.close()

    destination = tmp_path / "online-backup.db"
    backup_started = threading.Event()
    writer_finished = threading.Event()
    backup_errors: list[BaseException] = []

    def write_during_backup() -> None:
        assert backup_started.wait(timeout=5)
        try:
            with db.connect() as writer:
                writer.execute("INSERT INTO backup_batches(id, payload) VALUES (66, zeroblob(65536))")
                writer.execute("INSERT INTO backup_items(batch_id, marker) VALUES (66, 'batch-66')")
        finally:
            writer_finished.set()

    thread = threading.Thread(target=write_during_backup)
    thread.start()
    first_progress = True

    def progress(_status: int, _remaining: int, _total: int) -> None:
        nonlocal first_progress
        if first_progress:
            first_progress = False
            backup_started.set()
            if not writer_finished.wait(timeout=5):
                backup_errors.append(TimeoutError("writer could not commit during WAL backup"))

    source_uri = db.DB_PATH.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(source_uri, uri=True, timeout=5.0) as source, sqlite3.connect(destination) as target:
        source.backup(target, pages=1, progress=progress, sleep=0.001)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert not backup_errors

    with sqlite3.connect(destination) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert restored.execute("PRAGMA foreign_key_check").fetchall() == []
        batches = restored.execute("SELECT count(*) FROM backup_batches").fetchone()[0]
        items = restored.execute("SELECT count(*) FROM backup_items").fetchone()[0]
    assert batches == items
    assert batches in {65, 66}


def test_wal_rollback_to_delete_mode_is_rehearsable(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()
    # Production rollback is performed with the service stopped. Pytest's
    # assertion rewriting can retain completed frames (and their SQLite locals),
    # so collect them before emulating that no-open-connection boundary.
    gc.collect()
    rollback = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sqlite3,sys; "
            "c=sqlite3.connect(sys.argv[1], isolation_level=None, timeout=5); "
            "c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall(); "
            "print(c.execute('PRAGMA journal_mode=DELETE').fetchone()[0]); c.close()",
            str(db.DB_PATH),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert rollback.stdout.strip() == "delete"
    with sqlite3.connect(db.DB_PATH) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
