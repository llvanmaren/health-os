"""Authenticated private GET-only four-week stabilization proposal endpoint."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

import pytest

from app import auth, db, four_week_training_proposal, main
from test_api import auth_headers, client
from app.clock import server_today

URL = "/api/coaching/four-week-training-proposal"


def _seed_available(as_of: date) -> None:
    with db.connect() as conn:
        for table in (
            "workout_sets", "workouts", "readiness_checkin_revisions",
            "coaching_profile_revisions",
        ):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM app_settings WHERE key='workout_templates'")
        conn.execute(
            "INSERT INTO app_settings(key,value,updated_at) VALUES ('workout_templates',?,'synthetic')",
            (json.dumps({"templates": [{
                "key": "push", "title": "<Synthetic Push>",
                "exercises": [{"name": "Bench & press", "sets": 3}],
            }]}),),
        )
        conn.execute(
            "INSERT INTO coaching_profile_revisions("
            "request_id,effective_date,primary_goal,timeline_kind,training_age_months,"
            "available_days_per_week,session_duration_minutes,equipment_json,"
            "exercise_preferences_json,constraints_json,weight_direction,"
            "pain_injury_status,pain_injury_note,nutrition_safety_status,"
            "nutrition_safety_note,source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "proposal-profile-synthetic", (as_of - timedelta(days=40)).isoformat(),
                "strength_hypertrophy", "ongoing", 36, 4, 60, '["rack"]', "[]", "[]",
                "maintain", "none", "", "no_concern", "", "user",
            ),
        )
        for index, offset in enumerate((21, 18, 15, 12, 6, 1), 1):
            workout_date = (as_of - timedelta(days=offset)).isoformat()
            workout_id = conn.execute(
                "INSERT INTO workouts(date,title,notes) VALUES (?,'Synthetic','LEAK_WORKOUT_SECRET')",
                (workout_date,),
            ).lastrowid
            conn.execute(
                "INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,notes) "
                "VALUES (?,'Bench & press',1,5,80,'LEAK_SET_SECRET')",
                (workout_id,),
            )
        for index, offset in enumerate(range(7, 0, -1), 1):
            conn.execute(
                "INSERT INTO readiness_checkin_revisions("
                "request_id,date,energy,pain_status,pain_note,source) VALUES (?,?,4,'none','','user_manual')",
                (f"proposal-readiness-{index}", (as_of - timedelta(days=offset)).isoformat()),
            )
        conn.commit()


def setup_function():
    db.init_db()
    _seed_available(server_today())


def teardown_function():
    with db.connect() as conn:
        conn.execute("DELETE FROM workout_sets")
        conn.execute("DELETE FROM workouts")
        conn.execute("DELETE FROM readiness_checkin_revisions WHERE request_id LIKE 'proposal-readiness-%'")
        conn.execute("DELETE FROM coaching_profile_revisions WHERE request_id='proposal-profile-synthetic'")
        conn.execute("DELETE FROM app_settings WHERE key='workout_templates'")
        conn.execute("DELETE FROM auth_sessions WHERE session_hash='expired-proposal-session'")
        conn.commit()


def test_available_response_is_private_and_never_leaks_notes():
    response = client.get(URL, params={"date": server_today().isoformat()}, headers=auth_headers())

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    assert response.json()["state"] == "available"
    assert response.json()["proposal"]["applies_nothing"] is True
    assert "LEAK_" not in response.text
    assert "pain_note" not in response.text
    assert "nutrition_safety_note" not in response.text


def test_auth_validation_and_every_non_get_method_are_private(monkeypatch):
    # Skew is resolved against UTC (``server_utc_today``), not the owner's
    # Vancouver day, so between 00:00 and 07:00 UTC a date two days off the
    # local day is only one day off UTC and is legitimately accepted. Freeze the
    # clock the endpoint reads so "two days off is rejected" holds at any hour.
    frozen = date(2026, 6, 15)
    monkeypatch.setattr(four_week_training_proposal, "server_utc_today", lambda: frozen)
    today = frozen.isoformat()
    client.cookies.clear()
    anonymous = client.get(URL, params={"date": today})
    assert anonymous.status_code == 401
    assert anonymous.headers["cache-control"] == "no-store, private"
    headers = auth_headers()
    invalid_urls = [
        URL,
        f"{URL}?date={today}&date={today}",
        f"{URL}?date={today}&extra=x",
        f"{URL}?date=not-a-date",
        f"{URL}?date={(frozen + timedelta(days=2)).isoformat()}",
    ]
    for invalid_url in invalid_urls:
        response = client.get(invalid_url, headers=headers)
        assert response.status_code == 422
        assert response.headers["cache-control"] == "no-store, private"
    for method in ("head", "options", "post", "put", "patch", "delete"):
        response = client.request(method, URL, params={"date": today}, headers=headers)
        assert response.status_code == 405
        assert response.headers["cache-control"] == "no-store, private"


def test_read_only_auth_storage_failures_are_private_503(monkeypatch):
    auth_headers()

    opened = []

    class FaultingAuthConnection:
        def __init__(self, failure_point):
            self.failure_point = failure_point
            self.close_calls = 0
            opened.append(self)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            if self.failure_point == "exit":
                raise sqlite3.OperationalError("disk I/O error")
            return False

        def close(self):
            self.close_calls += 1

        def execute(self, sql, parameters=()):
            if self.failure_point == "select":
                raise sqlite3.OperationalError("database is locked")
            return self

        def fetchone(self):
            return {
                "username": "owner",
                "csrf_token": "synthetic",
                "expires_at": "2999-01-01T00:00:00+00:00",
            }

    for failure_point in ("connect", "select", "exit"):
        def faulting_connect(point=failure_point):
            if point == "connect":
                raise sqlite3.OperationalError("interrupted")
            return FaultingAuthConnection(point)

        monkeypatch.setattr(auth, "connect_read_only", faulting_connect)
        response = client.get(URL, params={"date": server_today().isoformat()})
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store, private"
        assert response.json() == {"detail": "Authentication service unavailable"}
        assert "sqlite" not in response.text.lower()
        assert "locked" not in response.text.lower()
    assert len(opened) == 2
    assert [conn.close_calls for conn in opened] == [1, 1]


def test_malformed_auth_session_expiry_is_private_503():
    auth_headers()
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET expires_at='not-a-date'")
        conn.commit()

    response = client.get(URL, params={"date": server_today().isoformat()})

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store, private"
    assert response.json() == {"detail": "Authentication service unavailable"}
    assert "not-a-date" not in response.text


def test_repeated_gets_write_nothing_including_expired_auth_session():
    headers = auth_headers()
    with db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO auth_sessions(session_hash,username,csrf_token,expires_at) "
            "VALUES ('expired-proposal-session','owner','synthetic','2000-01-01T00:00:00+00:00')"
        )
        conn.commit()
        before_dump = "\n".join(conn.iterdump())
        before_schema = conn.execute("PRAGMA schema_version").fetchone()[0]
    first = client.get(URL, params={"date": server_today().isoformat()}, headers=headers)
    second = client.get(URL, params={"date": server_today().isoformat()}, headers=headers)
    with db.connect() as conn:
        after_dump = "\n".join(conn.iterdump())
        after_schema = conn.execute("PRAGMA schema_version").fetchone()[0]
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert (before_dump, before_schema) == (after_dump, after_schema)


def test_missing_required_storage_and_malformed_template_fail_closed(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy.db"
    connection = sqlite3.connect(legacy)
    connection.execute("CREATE TABLE app_settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    connection.commit()
    connection.close()

    def legacy_connect():
        value = sqlite3.connect(legacy)
        value.row_factory = sqlite3.Row
        return value

    monkeypatch.setattr(main, "connect_read_only", legacy_connect)
    missing = client.get(URL, params={"date": server_today().isoformat()}, headers=auth_headers())
    assert missing.status_code == 200
    assert missing.json()["state"] == "unavailable"
    assert missing.json()["proposal"] is None
    connection = sqlite3.connect(legacy)
    assert connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("app_settings",)]
    connection.close()

    monkeypatch.setattr(main, "connect_read_only", db.connect_read_only)
    with db.connect() as conn:
        conn.execute("UPDATE app_settings SET value='not-json' WHERE key='workout_templates'")
        conn.commit()
    malformed = client.get(URL, params={"date": server_today().isoformat()}, headers=auth_headers())
    assert malformed.status_code == 200
    assert malformed.json()["state"] == "unavailable"
    assert malformed.json()["proposal"] is None


@pytest.mark.parametrize("raw_sets", [None, "3", 3.0, True])
def test_missing_or_coercible_template_sets_are_unavailable(raw_sets):
    exercise = {"name": "Bench & press"}
    if raw_sets is not None:
        exercise["sets"] = raw_sets
    with db.connect() as conn:
        conn.execute(
            "UPDATE app_settings SET value=? WHERE key='workout_templates'",
            (json.dumps({"templates": [{
                "key": "push", "title": "Push", "exercises": [exercise],
            }]}),),
        )
        conn.commit()

    response = client.get(URL, params={"date": server_today().isoformat()}, headers=auth_headers())

    assert response.status_code == 200
    assert response.json()["state"] == "unavailable"
    assert response.json()["proposal"] is None
    assert response.json()["reason_codes"] == ["storage_malformed"]


def test_finite_workout_values_with_overflowing_e1rm_are_unavailable():
    with db.connect() as conn:
        conn.execute(
            "UPDATE workout_sets SET reps=12, weight_kg=? WHERE id=(SELECT MIN(id) FROM workout_sets)",
            (1.7e308,),
        )
        conn.commit()

    response = client.get(URL, params={"date": server_today().isoformat()}, headers=auth_headers())

    assert response.status_code == 200
    assert response.json()["state"] == "unavailable"
    assert response.json()["proposal"] is None
    assert response.json()["reason_codes"] == ["storage_malformed"]


def test_read_only_connector_never_creates_an_absent_database(tmp_path, monkeypatch):
    absent = tmp_path / "absent" / "health.db"
    monkeypatch.setattr(db, "DB_PATH", absent)

    with pytest.raises(sqlite3.OperationalError):
        db.connect_read_only()

    assert not absent.exists()
    assert not absent.parent.exists()


@pytest.mark.parametrize("failure_point", ["connect", "begin", "select", "rollback"])
def test_every_sqlite_read_failure_returns_private_unavailable(monkeypatch, failure_point):
    headers = auth_headers()

    class FaultingConnection:
        def __init__(self):
            self.inner = db.connect_read_only()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.inner.close()
            return False

        def execute(self, sql, parameters=()):
            normalized = sql.strip().upper()
            if failure_point == "begin" and normalized == "BEGIN":
                raise sqlite3.OperationalError("interrupted")
            if failure_point == "select" and normalized.startswith("SELECT"):
                raise sqlite3.OperationalError("SQL logic error")
            return self.inner.execute(sql, parameters)

        def close(self):
            return self.inner.close()

        def rollback(self):
            if failure_point == "rollback":
                raise sqlite3.OperationalError("disk I/O error")
            return self.inner.rollback()

    def faulting_connect():
        if failure_point == "connect":
            raise sqlite3.OperationalError("out of memory")
        return FaultingConnection()

    monkeypatch.setattr(main, "connect_read_only", faulting_connect)
    response = client.get(URL, params={"date": server_today().isoformat()}, headers=headers)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    assert response.json()["state"] == "unavailable"
    assert response.json()["proposal"] is None
    assert response.json()["reason_codes"] == ["storage_unavailable"]


def test_query_only_transaction_reads_one_coherent_snapshot(monkeypatch, tmp_path):
    snapshot_path = tmp_path / "coherent-snapshot.db"
    with db.connect_read_only() as source, sqlite3.connect(snapshot_path) as destination:
        source.backup(destination)
    with sqlite3.connect(snapshot_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")

    headers = auth_headers()

    def open_snapshot_read_only():
        uri = snapshot_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        return conn

    class InjectingConnection:
        def __init__(self):
            self.inner = open_snapshot_read_only()
            self.injected = False

        def execute(self, sql, parameters=()):
            cursor = self.inner.execute(sql, parameters)
            if not self.injected and "FROM coaching_profile_revisions" in sql:
                self.injected = True
                with sqlite3.connect(snapshot_path) as writer:
                    writer.execute(
                        "UPDATE app_settings SET value='not-json' WHERE key='workout_templates'"
                    )
                    writer.commit()
            return cursor

        def rollback(self):
            return self.inner.rollback()

        def close(self):
            return self.inner.close()

    monkeypatch.setattr(main, "connect_read_only", InjectingConnection)
    response = client.get(URL, params={"date": server_today().isoformat()}, headers=headers)

    assert response.status_code == 200
    assert response.json()["state"] == "available"
    with sqlite3.connect(snapshot_path) as conn:
        assert conn.execute(
            "SELECT value FROM app_settings WHERE key='workout_templates'"
        ).fetchone()[0] == "not-json"


def test_date_arithmetic_underflow_and_horizon_overflow_are_422(monkeypatch):
    headers = auth_headers()
    monkeypatch.setattr(four_week_training_proposal, "server_utc_today", lambda: date.min)
    underflow = client.get(URL, params={"date": date.min.isoformat()}, headers=headers)
    assert underflow.status_code == 422
    monkeypatch.setattr(four_week_training_proposal, "server_utc_today", lambda: date.max)
    overflow = client.get(URL, params={"date": date.max.isoformat()}, headers=headers)
    assert overflow.status_code == 422


def test_malformed_profile_enum_is_unavailable_not_silently_unknown():
    with db.connect() as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            "UPDATE coaching_profile_revisions SET primary_goal='invented' "
            "WHERE request_id='proposal-profile-synthetic'"
        )
        conn.commit()

    response = client.get(URL, params={"date": server_today().isoformat()}, headers=auth_headers())

    assert response.status_code == 200
    assert response.json()["state"] == "unavailable"
    assert response.json()["reason_codes"] == ["storage_malformed"]


def test_malformed_profile_timeline_target_pair_is_unavailable():
    headers = auth_headers()
    with db.connect() as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            "UPDATE coaching_profile_revisions SET timeline_kind='ongoing', target_date=? "
            "WHERE request_id='proposal-profile-synthetic'",
            ((server_today() + timedelta(days=60)).isoformat(),),
        )
        conn.commit()
    dangling = client.get(URL, params={"date": server_today().isoformat()}, headers=headers)
    assert dangling.status_code == 200
    assert dangling.json()["state"] == "unavailable"
    assert dangling.json()["reason_codes"] == ["storage_malformed"]

    with db.connect() as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            "UPDATE coaching_profile_revisions SET timeline_kind='target_date', target_date=NULL "
            "WHERE request_id='proposal-profile-synthetic'"
        )
        conn.commit()
    missing = client.get(URL, params={"date": server_today().isoformat()}, headers=headers)
    assert missing.status_code == 200
    assert missing.json()["state"] == "unavailable"
    assert missing.json()["reason_codes"] == ["storage_malformed"]


def test_malformed_rows_outside_all_evidence_windows_do_not_block_current_proposal():
    as_of = server_today()
    with db.connect() as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        workout_id = conn.execute(
            "INSERT INTO workouts(date,title,notes) VALUES ('0000-not-a-date','Old malformed','')"
        ).lastrowid
        conn.execute(
            "INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,notes) "
            "VALUES (?,'Old',1,5,1,'')",
            (workout_id,),
        )
        conn.execute(
            "INSERT INTO readiness_checkin_revisions(request_id,date,energy,pain_status,pain_note,source) "
            "VALUES ('proposal-readiness-outside','0000-not-a-date',4,'none','','user_manual')"
        )
        conn.commit()

    response = client.get(URL, params={"date": as_of.isoformat()}, headers=auth_headers())

    assert response.status_code == 200
    assert response.json()["state"] == "available"
