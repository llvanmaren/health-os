"""Authenticated GET-only Current split audit endpoint."""
import json
from datetime import date, timedelta

import pytest

from app import current_split_audit, db, main
from test_api import auth_headers, client
from app.clock import server_today

URL = "/api/coaching/current-split-audit"


def _today():
    return server_today().isoformat()


def _save_templates(value):
    with db.connect() as conn:
        conn.execute("DELETE FROM app_settings WHERE key='workout_templates'")
        if value is not None:
            conn.execute("INSERT INTO app_settings(key,value,updated_at) VALUES ('workout_templates',?,'synthetic-now')", (value,))
        conn.commit()


def _clear_training():
    with db.connect() as conn:
        conn.execute("DELETE FROM workout_sets")
        conn.execute("DELETE FROM workouts")
        conn.commit()


def setup_function():
    db.init_db()
    _clear_training()
    _save_templates(None)
    with db.connect() as conn:
        conn.execute("DELETE FROM coaching_profile_revisions WHERE request_id LIKE 'audit-profile-%'")
        conn.execute("DELETE FROM readiness_checkin_revisions WHERE request_id LIKE 'audit-readiness-%'")
        conn.commit()


def test_auth_query_contract_method_and_private_headers():
    client.cookies.clear()
    unauth = client.get(URL, params={"date": _today()})
    assert unauth.status_code == 401
    assert unauth.headers["cache-control"] == "no-store, private"
    missing = client.get(URL, headers=auth_headers())
    assert missing.status_code == 422
    assert missing.headers["cache-control"] == "no-store, private"
    extra = client.get(URL, params={"date": _today(), "extra": "x"}, headers=auth_headers())
    assert extra.status_code == 422
    repeated = client.get(URL + f"?date={_today()}&date={_today()}", headers=auth_headers())
    assert repeated.status_code == 422
    for method in (client.post, client.put, client.patch, client.delete):
        response = method(URL, params={"date": _today()}, headers=auth_headers())
        assert response.status_code == 405
        assert response.headers["cache-control"] == "no-store, private"


def test_saved_snapshot_sessions_names_and_notes_never_leak():
    _save_templates(json.dumps({"templates":[{"key":"push","title":"<Push>","exercises":[{"name":"Bench & Press","sets":3}]}]}))
    as_of = server_today()
    monday = as_of - timedelta(days=as_of.weekday())
    workout_day = monday - timedelta(days=2)
    with db.connect() as conn:
        wid = conn.execute("INSERT INTO workouts(date,title,notes) VALUES (?,'private title','LEAK_WORKOUT_NOTE')", (workout_day.isoformat(),)).lastrowid
        conn.execute("INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,notes) VALUES (?,'bench & press',1,5,100,'LEAK_SET_NOTE')", (wid,))
        conn.commit()
    response = client.get(URL, params={"date": as_of.isoformat()}, headers=auth_headers())
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    payload = response.json()
    assert payload["template_snapshot"]["status"] == "known"
    assert payload["observed"]["completed_sessions"] == 1
    raw = response.text
    assert "LEAK_" not in raw and "private title" not in raw
    assert "workout_id" not in raw and '"id"' not in raw


def test_missing_malformed_and_repeated_get_are_explicit_and_write_nothing():
    first = client.get(URL, params={"date": _today()}, headers=auth_headers())
    assert first.status_code == 200
    assert first.json()["template_snapshot"]["status"] == "not_saved"
    _save_templates("malformed")
    headers = auth_headers()
    with db.connect() as conn:
        before = "\n".join(conn.iterdump())
    second = client.get(URL, params={"date": _today()}, headers=headers)
    third = client.get(URL, params={"date": _today()}, headers=headers)
    with db.connect() as conn:
        after = "\n".join(conn.iterdump())
    assert second.json()["template_snapshot"]["status"] == "invalid"
    assert second.json() == third.json()
    assert before == after


@pytest.mark.parametrize(
    "template",
    [
        {"key": "a", "title": f" {'x' * 48} ", "exercises": []},
        {
            "key": "a",
            "title": "A",
            "exercises": [{"name": f" {'x' * 80} ", "sets": 3}],
        },
    ],
)
def test_endpoint_rejects_raw_padded_overlength_template_fields(template):
    _save_templates(json.dumps({"templates": [template]}))
    response = client.get(URL, params={"date": _today()}, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["template_snapshot"]["status"] == "invalid"
    assert response.json()["state"] == "partial"


def test_endpoint_normalizes_canonical_coercible_and_default_sets():
    payload = {
        "templates": [{
            "key": "a",
            "title": "A",
            "exercises": [
                {"name": "String", "sets": "3"},
                {"name": "Float", "sets": 3.0},
                {"name": "Bool", "sets": True},
                {"name": "Default"},
            ],
        }]
    }
    _save_templates(json.dumps(payload))
    response = client.get(URL, params={"date": _today()}, headers=auth_headers())
    assert response.status_code == 200
    snapshot = response.json()["template_snapshot"]
    assert snapshot["status"] == "known"
    assert [row["sets"] for row in snapshot["templates"][0]["exercises"]] == [3, 3, 1, 3]


def test_date_skew_rejected_not_clamped(monkeypatch):
    # The endpoint resolves browser skew against UTC — ``server_utc_today``, the
    # policy pinned by ``test_endpoint_uses_server_utc_today_policy`` below —
    # while ``server_today()`` is the owner's Vancouver calendar day. Between
    # 00:00 and 07:00 UTC the two disagree, so a date two days off the *local*
    # day is only one day off UTC: inside the tolerated skew, and answered 200.
    # Freeze the clock the endpoint actually reads so this contract is asserted
    # against that clock at every hour of the day.
    frozen = date(2026, 6, 15)
    monkeypatch.setattr(current_split_audit, "server_utc_today", lambda: frozen)
    for claimed in (frozen - timedelta(days=2), frozen + timedelta(days=2)):
        response = client.get(URL, params={"date": claimed.isoformat()}, headers=auth_headers())
        assert response.status_code == 422
        assert response.headers["cache-control"] == "no-store, private"


def test_endpoint_uses_server_utc_today_policy(monkeypatch):
    monkeypatch.setattr(current_split_audit, "server_utc_today", lambda: date(2026, 1, 15))
    response = client.get(URL, params={"date": "2026-01-15"}, headers=auth_headers())
    assert response.status_code == 200


def test_overflow_e1rm_and_blob_setting_metadata_never_break_json():
    import sqlite3

    payload = json.dumps({
        "templates": [{"key": "huge", "title": "Huge", "exercises": [{"name": "Huge lift", "sets": 1}]}]
    })
    as_of = server_today()
    monday = as_of - timedelta(days=as_of.weekday())
    with db.connect() as conn:
        conn.execute("DELETE FROM app_settings WHERE key='workout_templates'")
        conn.execute(
            "INSERT INTO app_settings(key,value,updated_at) VALUES ('workout_templates',?,?)",
            (payload, sqlite3.Binary(b"\xff")),
        )
        wid = conn.execute(
            "INSERT INTO workouts(date,title,notes) VALUES (?,'synthetic','')",
            ((monday - timedelta(days=2)).isoformat(),),
        ).lastrowid
        conn.execute(
            "INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,notes) "
            "VALUES (?,'Huge lift',1,1e308,1e308,'')",
            (wid,),
        )
        conn.commit()
    response = client.get(URL, params={"date": as_of.isoformat()}, headers=auth_headers())
    assert response.status_code == 200
    assert "updated_at" not in response.text
    assert response.json()["coverage"]["exercises"][0]["progression"]["external_load_e1rm"] == {
        "compatible_exposures": 0,
        "earliest_top_set": None,
        "latest_top_set": None,
        "relation": "insufficient",
    }


def test_current_safety_pauses_but_keeps_history_visible():
    _save_templates(json.dumps({"templates":[{"key":"empty","title":"Empty","exercises":[]}]}))
    today = server_today().isoformat()
    with db.connect() as conn:
        conn.execute("INSERT INTO coaching_profile_revisions(request_id,effective_date,pain_injury_status,pain_injury_note,source) VALUES ('audit-profile-pain',?,'present','LEAK_PAIN_NOTE','user')", (today,))
        conn.commit()
    response = client.get(URL, params={"date":today}, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["safety"]["state"] == "paused"
    assert "LEAK_PAIN_NOTE" not in response.text


def test_missing_profile_safety_remains_unknown_not_clear():
    response = client.get(URL, params={"date": _today()}, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["safety"] == {
        "state": "unknown", "reason_codes": ["current_profile_safety_unknown"]
    }


def test_missing_profile_does_not_hide_exact_date_readiness_pain():
    today = _today()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO readiness_checkin_revisions"
            "(request_id,date,pain_status,pain_note,source) "
            "VALUES (?,?,?,'LEAK_READINESS_NOTE','user_manual')",
            ("audit-readiness-pain", today, "present"),
        )
        conn.commit()
    response = client.get(URL, params={"date": today}, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["safety"] == {
        "state": "paused",
        "reason_codes": [
            "current_profile_safety_unknown",
            "exact_date_readiness_pain_reported",
        ],
    }
    assert response.json()["state"] == "partial"
    assert "current_safety_unknown" in response.json()["unknowns"]
    assert "LEAK_READINESS_NOTE" not in response.text


def test_future_profile_does_not_govern_today_and_exact_readiness_pain_does():
    today = server_today()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO coaching_profile_revisions"
            "(request_id,effective_date,pain_injury_status,source) VALUES (?,?,?,'user')",
            ("audit-profile-safe", today.isoformat(), "none"),
        )
        conn.execute(
            "INSERT INTO coaching_profile_revisions"
            "(request_id,effective_date,pain_injury_status,pain_injury_note,source) "
            "VALUES (?,?,?,'LEAK_FUTURE_NOTE','user')",
            ("audit-profile-future", (today + timedelta(days=1)).isoformat(), "present"),
        )
        conn.commit()
    safe = client.get(URL, params={"date": today.isoformat()}, headers=auth_headers())
    assert safe.status_code == 200
    assert safe.json()["safety"] == {"state": "clear", "reason_codes": []}
    assert "LEAK_FUTURE_NOTE" not in safe.text

    with db.connect() as conn:
        conn.execute(
            "INSERT INTO readiness_checkin_revisions"
            "(request_id,date,pain_status,pain_note,source) VALUES (?,?,?,'LEAK_READINESS_NOTE','user_manual')",
            ("audit-readiness-pain", today.isoformat(), "present"),
        )
        conn.commit()
    paused = client.get(URL, params={"date": today.isoformat()}, headers=auth_headers())
    assert paused.status_code == 200
    assert paused.json()["safety"] == {
        "state": "paused", "reason_codes": ["exact_date_readiness_pain_reported"]
    }
    assert "LEAK_READINESS_NOTE" not in paused.text


def test_missing_legacy_tables_fail_closed_and_get_creates_nothing(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy.db"
    import sqlite3
    conn = sqlite3.connect(legacy)
    conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.commit(); conn.close()
    def legacy_connect():
        connection = sqlite3.connect(legacy)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection
    monkeypatch.setattr(main, "connect_read_only", legacy_connect)
    response = client.get(URL, params={"date":_today()}, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["state"] == "unavailable"
    conn = sqlite3.connect(legacy)
    assert [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")] == ["app_settings"]
    conn.close()


def test_missing_legacy_columns_and_malformed_workout_dates_are_explicit(tmp_path, monkeypatch):
    import sqlite3

    legacy = tmp_path / "legacy-columns.db"
    conn = sqlite3.connect(legacy)
    conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY)")
    conn.commit(); conn.close()

    def legacy_connect():
        connection = sqlite3.connect(legacy)
        connection.row_factory = sqlite3.Row
        return connection

    monkeypatch.setattr(main, "connect_read_only", legacy_connect)
    unavailable = client.get(URL, params={"date": _today()}, headers=auth_headers())
    assert unavailable.status_code == 200
    assert unavailable.json()["state"] == "unavailable"

    monkeypatch.setattr(main, "connect_read_only", db.connect_read_only)
    _save_templates(json.dumps({"templates": [{"key": "a", "title": "A", "exercises": []}]}))
    window = current_split_audit.evidence_window(server_today())
    malformed_date = window["start"][:-1] + "x"
    with db.connect() as conn:
        wid = conn.execute(
            "INSERT INTO workouts(date,title,notes) VALUES (?,'synthetic','')",
            (malformed_date,),
        ).lastrowid
        conn.execute(
            "INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,notes) "
            "VALUES (?,'Synthetic',1,5,10,'')",
            (wid,),
        )
        conn.commit()
    malformed = client.get(URL, params={"date": _today()}, headers=auth_headers())
    assert malformed.status_code == 200
    assert malformed.json()["state"] == "unavailable"
    assert "observed_training_storage_unavailable" in malformed.json()["unknowns"]

    with db.connect() as conn:
        conn.execute("DELETE FROM workout_sets")
        conn.execute("DELETE FROM workouts")
        wid = conn.execute(
            "INSERT INTO workouts(date,title,notes) VALUES ('not-a-date','synthetic','')"
        ).lastrowid
        conn.execute(
            "INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,notes) "
            "VALUES (?,'Synthetic',1,5,10,'')",
            (wid,),
        )
        conn.commit()
    outside = client.get(URL, params={"date": _today()}, headers=auth_headers())
    assert outside.status_code == 200
    assert outside.json()["state"] == "unavailable"
    assert "observed_training_storage_unavailable" in outside.json()["unknowns"]


def test_malformed_readiness_pain_status_cannot_be_safety_clear():
    today = _today()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO coaching_profile_revisions"
            "(request_id,effective_date,pain_injury_status,source) VALUES (?,?,?,'user')",
            ("audit-profile-safe", today, "none"),
        )
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            "INSERT INTO readiness_checkin_revisions"
            "(request_id,date,pain_status,source) VALUES (?,?,'garbage','user_manual')",
            ("audit-readiness-malformed", today),
        )
        conn.execute("PRAGMA ignore_check_constraints = OFF")
        conn.commit()
    response = client.get(URL, params={"date": today}, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["safety"] == {
        "state": "unknown", "reason_codes": ["safety_storage_malformed"]
    }
    assert response.json()["state"] == "partial"
    assert "current_safety_unknown" in response.json()["unknowns"]


def test_missing_readiness_storage_cannot_be_safety_clear(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy-no-readiness.db"
    monkeypatch.setattr(db, "DB_PATH", legacy)
    db.init_db()
    today = _today()
    headers = auth_headers()
    with db.connect() as conn:
        conn.execute("DROP TABLE readiness_checkin_revisions")
        conn.execute(
            "INSERT INTO coaching_profile_revisions"
            "(request_id,effective_date,pain_injury_status,source) VALUES (?,?,?,'user')",
            ("audit-profile-safe", today, "none"),
        )
        conn.commit()
    monkeypatch.setattr(main, "connect_read_only", db.connect_read_only)
    response = client.get(URL, params={"date": today}, headers=headers)
    assert response.status_code == 200
    assert response.json()["safety"] == {
        "state": "unknown", "reason_codes": ["safety_storage_unavailable"]
    }
    assert response.json()["state"] == "partial"


def test_malformed_non_null_load_never_becomes_bodyweight_evidence():
    today = server_today()
    window = current_split_audit.evidence_window(today)
    with db.connect() as conn:
        wid = conn.execute(
            "INSERT INTO workouts(date,title,notes) VALUES (?,'synthetic','')",
            (window["start"],),
        ).lastrowid
        conn.execute(
            "INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,notes) "
            "VALUES (?,'Synthetic',1,5,'malformed','')",
            (wid,),
        )
        conn.commit()
    response = client.get(URL, params={"date": today.isoformat()}, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["state"] == "unavailable"
    assert "observed_training_storage_unavailable" in response.json()["unknowns"]
    assert response.json()["observed"]["performed_sets"] == 0


@pytest.mark.parametrize(
    ("exercise", "set_index", "reps", "weight_kg"),
    [
        ("", 1, 5, 10),
        ("x" * 81, 1, 5, 10),
        ("Bench", 0, 5, 10),
        ("Bench", 1, -1, 10),
        ("Bench", 1, 2.5, 10),
        ("Bench", 1, 5, -1),
    ],
)
def test_noncanonical_stored_set_domains_fail_closed(
    exercise, set_index, reps, weight_kg
):
    today = server_today()
    window = current_split_audit.evidence_window(today)
    with db.connect() as conn:
        wid = conn.execute(
            "INSERT INTO workouts(date,title,notes) VALUES (?,'synthetic','')",
            (window["start"],),
        ).lastrowid
        conn.execute(
            "INSERT INTO workout_sets"
            "(workout_id,exercise,set_index,reps,weight_kg,notes) VALUES (?,?,?,?,?,'')",
            (wid, exercise, set_index, reps, weight_kg),
        )
        conn.commit()
    response = client.get(URL, params={"date": today.isoformat()}, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["state"] == "unavailable"
    assert "observed_training_storage_unavailable" in response.json()["unknowns"]
    assert response.json()["observed"]["performed_sets"] == 0
