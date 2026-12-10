"""S45 reliability: unhandled API errors leave one private-safe journal line, and
``/api/health`` answers from the database rather than a constant.

Synthetic data only. The "private" strings below are planted so the tests can
prove they never reach the log line.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.error_log import LOGGER_NAME, MAX_FRAMES
from app.main import app

ROOT = Path(__file__).resolve().parents[1]

PRIVATE_MESSAGE = "synthetic weight 81.4 kg for breakfast oats"
PRIVATE_BODY = "synthetic-body-note-skyr-250g"
PRIVATE_TOKEN = "synthetic-csrf-token-9f8e7d"
PRIVATE_COOKIE = "synthetic-session-cookie-abc123"
PRIVATE_QUERY = "2026-03-14"


def _error_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER_NAME and r.levelno == logging.ERROR]


@pytest.fixture
def failing_route():
    def _inner_helper(entry_id: int) -> None:
        raise ValueError(PRIVATE_MESSAGE)

    async def synthetic_failure(entry_id: int) -> None:
        _inner_helper(entry_id)

    app.add_api_route("/api/_test/s45-failure/{entry_id}", synthetic_failure, methods=["POST"])
    added = app.routes[-1]
    try:
        yield
    finally:
        app.routes.remove(added)


def test_unhandled_api_exception_writes_one_structured_line(failing_route, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app, raise_server_exceptions=False) as client:
        client.cookies.set("health_os_session", PRIVATE_COOKIE)
        response = client.post(
            f"/api/_test/s45-failure/417?date={PRIVATE_QUERY}",
            json={"note": PRIVATE_BODY},
            headers={"X-CSRF-Token": PRIVATE_TOKEN, "Authorization": f"Bearer {PRIVATE_TOKEN}"},
        )

    # The client contract is unchanged: a bare, private 500.
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert PRIVATE_MESSAGE not in response.text

    records = _error_records(caplog)
    assert len(records) == 1, [r.getMessage() for r in records]
    line = records[0].getMessage()
    assert "\n" not in line
    fields = json.loads(line)
    assert fields["event"] == "unhandled_exception"
    assert fields["method"] == "POST"
    assert fields["route"] == "/api/_test/s45-failure/{entry_id}"
    assert fields["exception"] == "ValueError"
    assert 1 <= len(fields["where"]) <= MAX_FRAMES
    assert fields["where"][-1].startswith("tests/test_reliability_s45.py:")
    assert fields["where"][-1].endswith(" in _inner_helper")
    assert not any(part.startswith("/") for part in fields["where"]), "no absolute paths"

    for secret in (PRIVATE_MESSAGE, "81.4", PRIVATE_BODY, PRIVATE_TOKEN, PRIVATE_COOKIE, PRIVATE_QUERY, "417"):
        assert secret not in line, secret


def test_handled_errors_and_successes_write_no_error_line(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/goals").status_code == 401  # HTTPException, handled
        assert client.post("/api/auth/login", json={}).status_code == 422  # validation, handled
    assert _error_records(caplog) == []


def test_the_error_line_reaches_stderr_under_a_bare_uvicorn_logging_setup(failing_route, capfd):
    # Production runs uvicorn with the access log off and no root handler; the
    # module's own handler is what puts the line in the journal.
    from app import error_log

    assert any(isinstance(h, logging.StreamHandler) for h in error_log.logger.handlers)
    with TestClient(app, raise_server_exceptions=False) as client:
        client.post("/api/_test/s45-failure/1", json={})
    err = capfd.readouterr().err
    matching = [line for line in err.splitlines() if '"event":"unhandled_exception"' in line]
    assert len(matching) == 1, err
    assert matching[0].startswith(f"ERROR: {LOGGER_NAME} ")


# --- /api/health ---------------------------------------------------------------


def test_health_reads_the_database_and_stays_public():
    with TestClient(app) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "personal-health-os"}
    assert "set-cookie" not in response.headers


def test_health_is_503_when_the_database_file_is_missing(tmp_path, monkeypatch, caplog):
    missing = tmp_path / "absent" / "health.db"
    monkeypatch.setattr(db, "DB_PATH", missing)
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    response = TestClient(app).get("/api/health")
    assert response.status_code == 503
    assert response.json() == {"ok": False, "service": "personal-health-os"}
    assert response.headers["cache-control"] == "no-store"
    assert not missing.exists(), "the probe must never create the database"
    warnings = [r.getMessage() for r in caplog.records if r.name == LOGGER_NAME and r.levelno == logging.WARNING]
    assert warnings == ['{"event":"health_check_failed","exception":"OperationalError"}']
    assert str(tmp_path) not in response.text + "".join(warnings)


def test_health_is_503_when_the_file_is_not_a_database(tmp_path, monkeypatch):
    corrupt = tmp_path / "health.db"
    corrupt.write_bytes(b"synthetic garbage, not an SQLite header" * 200)
    monkeypatch.setattr(db, "DB_PATH", corrupt)
    response = TestClient(app).get("/api/health")
    assert response.status_code == 503
    assert response.json() == {"ok": False, "service": "personal-health-os"}


def test_health_probe_is_bounded_by_its_timeout(monkeypatch):
    seen = {}

    def fake_ping(timeout: float) -> None:
        seen["timeout"] = timeout
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "ping", fake_ping)
    response = TestClient(app).get("/api/health")
    assert response.status_code == 503
    assert 0 < seen["timeout"] <= 2


def test_ping_reads_without_writing(tmp_path, monkeypatch):
    path = tmp_path / "health.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE synthetic (x)")
    before = path.read_bytes()
    monkeypatch.setattr(db, "DB_PATH", path)
    db.ping(timeout=0.5)
    assert path.read_bytes() == before


# --- CI hang backstop ----------------------------------------------------------


def test_pytest_dumps_and_exits_on_a_hung_test():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]
    assert 0 < int(config["faulthandler_timeout"]) <= 300
    assert config["faulthandler_exit_on_timeout"] is True


# --- CI split --------------------------------------------------------------------


def _workflow() -> dict:
    import yaml

    return yaml.safe_load((ROOT / ".github/workflows/quality.yml").read_text())


def test_ci_runs_the_suite_in_two_parallel_jobs_that_partition_it():
    workflow = _workflow()
    shard = workflow["env"]["BROWSER_SHARD_A"]
    jobs = workflow["jobs"]
    assert set(jobs) == {"test-security-browser", "test-app-browser", "secret-scan"}
    for name in ("test-security-browser", "test-app-browser"):
        assert "needs" not in jobs[name], "the two pytest jobs must run in parallel"
        assert jobs[name]["timeout-minutes"] <= 30
    runs_a = "\n".join(step.get("run", "") for step in jobs["test-security-browser"]["steps"])
    runs_b = "\n".join(step.get("run", "") for step in jobs["test-app-browser"]["steps"])
    # One glob, used both ways: A runs exactly it, B runs everything else.
    assert "python -m pytest -q $BROWSER_SHARD_A\n" in runs_a
    assert 'python -m pytest -q --ignore-glob="$BROWSER_SHARD_A"' in runs_b
    assert runs_a.count("python -m pytest") == 1 and runs_b.count("python -m pytest") == 1
    shard_files = sorted(ROOT.glob(shard))
    all_files = sorted((ROOT / "tests").glob("test_*.py"))
    assert shard_files and len(shard_files) < len(all_files)
    # Every other gate stays in the browser job.
    for gate in ("ruff check", "bandit", "pip-audit", "node_http_fixture.py", "lhci autorun",
                 "browser_smoke.py", "compileall", "--offline-sheet-render"):
        assert gate in runs_a, gate
