"""Bounded daily readiness check-in contract (issue #26)."""
import json
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import auth, main
from app.db import connect
from app.main import app
from app import readiness
from test_api import auth_headers, client


def _row(**over):
    base = {
        "id": 7, "request_id": "ready-00000001", "date": "2060-01-10",
        "sleep_quality": None, "energy": None, "soreness": None, "hunger": None,
        "stress": None, "pain_status": None, "pain_note": "",
        "available_time_minutes": None, "intent": None, "source": "user_manual",
        "created_at": "2060-01-10T09:00:00",
    }
    base.update(over)
    return base


def _payload(**over):
    base = {
        "request_id": f"readiness-{uuid.uuid4().hex}", "date": "2060-01-10",
        "sleep_quality": 4, "energy": 3, "soreness": 2, "hunger": 3,
        "stress": 2, "pain_status": "none", "available_time_minutes": 60,
        "intent": "train",
    }
    base.update(over)
    return base


def _save(payload):
    return client.put("/api/readiness", json=payload, headers=auth_headers())


def test_pure_helper_preserves_unknown_zero_and_stable_presence():
    view = readiness.build_readiness_view(readiness.row_to_readiness(_row(available_time_minutes=0)), as_of="2060-01-10")
    assert view["readiness"]["available_time_minutes"] == 0
    assert view["known"] == ["available_time_minutes"]
    assert view["unknown"] == [f for f in readiness.READINESS_FIELDS if f != "available_time_minutes"]
    assert view["freshness"] == {"status": "current", "signal_date": "2060-01-10", "as_of": "2060-01-10"}


def test_pure_helper_fails_closed_for_malformed_stored_values_and_omits_note_from_context():
    value = readiness.row_to_readiness(_row(
        sleep_quality=0, energy=6, soreness=True, hunger="3", stress=-1,
        pain_status="maybe", pain_note="private", available_time_minutes=601,
        intent="maybe", source="device",
    ))
    assert value["sleep_quality"] is None and value["energy"] is None
    assert value["soreness"] is None and value["hunger"] is None and value["stress"] is None
    assert value["pain_status"] is None and value["pain_note"] == ""
    assert value["available_time_minutes"] is None and value["intent"] is None
    summary = readiness.context_readiness_summary(readiness.build_readiness_view(value, as_of="2060-01-11"))
    assert "pain_note" not in json.dumps(summary)
    assert summary["freshness"]["status"] == "stale"


def test_missing_readiness_is_explicit_unknown():
    view = readiness.build_readiness_view(None, as_of="2060-01-10")
    assert view["readiness"] is None
    assert view["known"] == []
    assert view["unknown"] == list(readiness.READINESS_FIELDS)
    assert view["freshness"]["status"] == "unknown"


def test_readiness_requires_auth_csrf_and_private_no_store():
    anon = TestClient(app)
    assert anon.get("/api/readiness?date=2060-01-10").status_code == 401
    assert anon.put("/api/readiness", json=_payload()).status_code == 401
    auth_headers()
    assert client.put("/api/readiness", json=_payload()).status_code == 403
    get = client.get("/api/readiness?date=2060-01-10", headers=auth_headers())
    assert get.status_code == 200 and get.headers["cache-control"] == "no-store, private"
    put = _save(_payload(date="2060-01-11"))
    assert put.status_code == 200 and put.headers["cache-control"] == "no-store, private"


def test_get_is_exact_date_and_strictly_read_only(monkeypatch):
    _save(_payload(date="2060-02-01", energy=1))
    _save(_payload(date="2060-02-03", energy=5))
    assert client.get("/api/readiness?date=2060-02-02", headers=auth_headers()).json()["readiness"] is None
    assert client.get("/api/readiness?date=2060-02-03", headers=auth_headers()).json()["readiness"]["energy"] == 5
    def forbidden(*args, **kwargs):
        raise AssertionError("read endpoint initialized schema")
    headers = auth_headers()
    monkeypatch.setattr(main, "init_db", forbidden)
    monkeypatch.setattr(auth, "init_db", forbidden)
    with connect() as conn:
        before = (conn.execute("PRAGMA schema_version").fetchone()[0], conn.execute("SELECT COUNT(*) FROM readiness_checkin_revisions").fetchone()[0])
    assert client.get("/api/readiness?date=2060-02-02", headers=headers).status_code == 200
    with connect() as conn:
        after = (conn.execute("PRAGMA schema_version").fetchone()[0], conn.execute("SELECT COUNT(*) FROM readiness_checkin_revisions").fetchone()[0])
    assert after == before


def test_put_rejects_all_blank_and_validates_ranges_enums_conditional_note():
    blank = {"request_id": f"readiness-{uuid.uuid4().hex}", "date": "2060-03-01"}
    assert _save(blank).status_code == 422
    for change in (
        {"sleep_quality": 0}, {"energy": 6}, {"soreness": 0}, {"hunger": 9}, {"stress": -1},
        {"pain_status": "maybe"}, {"available_time_minutes": -1}, {"available_time_minutes": 601},
        {"intent": "maybe"}, {"pain_status": "present", "pain_note": "x" * 501},
    ):
        assert _save(_payload(**change)).status_code == 422, change
    quiet = _save(_payload(date="2060-03-02", pain_status="none", pain_note="discard me"))
    assert quiet.status_code == 200
    assert quiet.json()["readiness"]["pain_note"] == ""


@pytest.mark.parametrize("change", [
    {"energy": True}, {"energy": "3"}, {"energy": 3.0},
    {"available_time_minutes": False}, {"available_time_minutes": "60"},
    {"available_time_minutes": 60.0}, {"expected_revision_id": True},
    {"expected_revision_id": "1"}, {"expected_revision_id": 1.0},
    {"expected_revision_id": 0}, {"expected_revision_id": -1},
    {"unexpected": "not part of the contract"},
])
def test_put_forbids_extra_fields_and_requires_strict_bounded_integers(change):
    assert _save(_payload(**change)).status_code == 422


def test_schema_is_additive_append_only_and_enforces_contract():
    first = _save(_payload(date="2060-04-01", energy=2)).json()
    second = _save(_payload(date="2060-04-01", energy=4, expected_revision_id=first["revision_id"])).json()
    assert second["revision_id"] > first["revision_id"]
    with connect() as conn:
        rows = conn.execute("SELECT id, energy FROM readiness_checkin_revisions WHERE date='2060-04-01' ORDER BY id").fetchall()
        assert [(r["id"], r["energy"]) for r in rows][-2:] == [(first["revision_id"], 2), (second["revision_id"], 4)]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO readiness_checkin_revisions(request_id,date,sleep_quality) VALUES('bad-key-0001','2060-04-02',0)")
        conn.rollback()
        for request_id, malformed_date in (
            ("bad-date-0001", "2060-garbage"),
            ("bad-date-0002", "2060-13-99"),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO readiness_checkin_revisions(request_id,date,energy) VALUES(?,?,3)",
                    (request_id, malformed_date),
                )
            conn.rollback()
    assert client.request("DELETE", "/api/readiness", headers=auth_headers()).status_code == 405


def test_idempotent_replay_conflicting_key_and_date_specific_concurrency():
    payload = _payload(date="2060-05-01")
    first = _save(payload).json()
    replay = _save(payload)
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    assert replay.json()["revision_id"] == first["revision_id"]
    assert _save(dict(payload, energy=1)).status_code == 409
    # A revision on another date does not stale this date's anchor.
    _save(_payload(date="2060-05-02"))
    ok = _save(_payload(date="2060-05-01", expected_revision_id=first["revision_id"], energy=5))
    assert ok.status_code == 200
    stale = _save(_payload(date="2060-05-01", expected_revision_id=first["revision_id"], energy=2))
    assert stale.status_code == 409


def test_old_idempotency_key_replay_preserves_current_exact_date_view_and_head():
    payload = _payload(date="2060-05-03", energy=2)
    first = _save(payload).json()
    latest = _save(
        _payload(
            date="2060-05-03",
            energy=5,
            expected_revision_id=first["revision_id"],
        )
    ).json()

    replay = _save(payload)

    assert replay.status_code == 200
    body = replay.json()
    assert body["duplicate"] is True
    assert body["revision_id"] == first["revision_id"]
    assert body["concurrency_head_revision_id"] == latest["revision_id"]
    assert body["readiness"]["revision_id"] == latest["revision_id"]
    assert body["readiness"]["energy"] == 5


def test_concurrent_saves_from_one_date_head_only_append_once():
    seed = _save(_payload(date="2060-06-01")).json()
    barrier = threading.Barrier(2)
    def competing(energy):
        body = main.ReadinessRequest(**_payload(date="2060-06-01", energy=energy, expected_revision_id=seed["revision_id"]))
        barrier.wait(timeout=5)
        try:
            with connect() as conn:
                result = main.save_readiness_revision(conn, body, assert_expected=True)
                return "saved", result["row"]["id"]
        except HTTPException as exc:
            return "conflict", exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(competing, (1, 5)))
    assert sorted(x[0] for x in results) == ["conflict", "saved"]


def test_context_uses_latest_readiness_on_or_before_as_of_with_provenance_and_no_note():
    _save(_payload(date="2060-07-01", energy=2, pain_status="present", pain_note="private detail"))
    latest = _save(_payload(date="2060-07-03", energy=5, pain_status="none")).json()
    context = client.get("/api/coaching/context?date=2060-07-04", headers=auth_headers()).json()["context"]
    assert context["readiness"]["revision_id"] == latest["revision_id"]
    assert context["readiness"]["date"] == "2060-07-03"
    assert context["readiness"]["freshness"]["status"] == "stale"
    assert context["readiness"]["source"] == "user_manual"
    assert "pain_note" not in json.dumps(context["readiness"])


def test_only_same_day_pain_suppresses_training_gap_advice():
    day = "2060-08-10"
    headers = auth_headers()
    with connect() as conn:
        original = conn.execute("SELECT value, updated_at FROM app_settings WHERE key='goals'").fetchone()
    assert client.put("/api/goals", json={"workouts_per_week": 4}, headers=headers).status_code == 200
    try:
        before = [a["id"] for a in client.get(f"/api/today/plan?date={day}", headers=headers).json()["actions"]]
        assert "training_gap" in before
        _save(_payload(date=day, pain_status="present"))
        same_day = [a["id"] for a in client.get(f"/api/today/plan?date={day}", headers=headers).json()["actions"]]
        assert "training_gap" not in same_day
        # The latest prior-day pain is stale and cannot govern another day's advice.
        next_day = [a["id"] for a in client.get("/api/today/plan?date=2060-08-11", headers=headers).json()["actions"]]
        assert "training_gap" in next_day
    finally:
        with connect() as conn:
            if original is None:
                conn.execute("DELETE FROM app_settings WHERE key='goals'")
            else:
                conn.execute("UPDATE app_settings SET value=?,updated_at=? WHERE key='goals'", (original["value"], original["updated_at"]))


def test_checkin_sourced_pain_abstention_cites_the_checkin_not_the_profile():
    """A pain answer entered in today's check-in must not be blamed on the profile.

    The stored coaching profile still says pain is unknown here, so telling the
    user "your coaching profile reports pain" would send them to a Settings
    screen that contradicts the claim.
    """
    day = "2060-08-12"
    headers = auth_headers()
    with connect() as conn:
        original = conn.execute("SELECT value, updated_at FROM app_settings WHERE key='goals'").fetchone()
    assert client.put("/api/goals", json={"workouts_per_week": 4}, headers=headers).status_code == 200
    try:
        saved = _save(_payload(date=day, pain_status="present", pain_note="left knee")).json()
        actions = client.get(f"/api/today/plan?date={day}", headers=headers).json()["actions"]
        abstention = next(a for a in actions if a["id"] == "pain_injury_abstain")
        assert "coaching profile" not in abstention["why"].lower()
        assert "check-in" in abstention["why"].lower()
        # Same-day check-in provenance, matching the readiness training action.
        assert saved["revision_id"] > 0
        assert abstention["why"] == ("Today's readiness check-in reports current pain."
                                    " Health OS cannot assess or clear an injury, so it is not nudging you toward more training.")
        assert "revision" not in abstention["confidence"]["reason"].lower()
        assert "profile answer" not in abstention["confidence"]["reason"].lower()
        # An exact-date check-in is a dated signal, not an undated standing answer.
        assert abstention["freshness"] == {"as_of": day, "signal_date": day, "status": "current"}
        # The private note never leaves the readiness endpoint.
        assert "left knee" not in json.dumps(actions)
    finally:
        with connect() as conn:
            if original is None:
                conn.execute("DELETE FROM app_settings WHERE key='goals'")
            else:
                conn.execute("UPDATE app_settings SET value=?,updated_at=? WHERE key='goals'", (original["value"], original["updated_at"]))
