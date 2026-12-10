"""Versioned coaching profile + deterministic eligibility foundation (issue #74).

Three layers, mirroring ``test_coaching.py``'s conventions:

* Pure unit tests over ``app.coaching_profile`` covering enum/range/list
  normalization, the exact ``NULL`` list (not answered) versus ``[]``
  (reviewed, none) distinction, malformed-stored-data fail-closed behavior,
  the stable known/unknown ordering, and the separate training/nutrition
  eligibility reason codes.
* Endpoint tests over ``GET/PUT /api/coaching/profile`` proving auth + CSRF,
  ``no-store, private`` caching, append-only revision history, as-of lookup,
  idempotent replay, conflicting request-key reuse, stale expected revision,
  a strictly read-only GET, and that saving changes no goals/templates/health
  records.
* Deterministic safety tests proving pain/nutrition-concern suppression in the
  Today Plan and Coach note while preserving missing-profile behavior.

Endpoint tests reuse the shared authenticated client/DB from ``test_api`` and
use far-future isolated dates so per-date presence stays deterministic in the
accumulating test database.
"""

import json
import re
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import nutrition_knowledge as nk
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.db import connect
from app.main import app
from app import auth
from app import coaching_profile as cp
from app import main
from app.coaching import build_context
from app.today_plan import build_plan
from test_api import auth_headers, client


# --------------------------------------------------------------------------- #
# Pure unit tests over app.coaching_profile
# --------------------------------------------------------------------------- #

def _row(**over):
    """A stored-row shaped mapping (what SQLite hands back), not a view."""
    base = {
        "id": 7,
        "request_id": "req-00000001",
        "effective_date": "2026-08-11",
        "primary_goal": None,
        "timeline_kind": "unknown",
        "target_date": None,
        "training_age_months": None,
        "available_days_per_week": None,
        "session_duration_minutes": None,
        "equipment_json": None,
        "exercise_preferences_json": None,
        "constraints_json": None,
        "weight_direction": "unknown",
        "pain_injury_status": "unknown",
        "pain_injury_note": "",
        "nutrition_safety_status": "unknown",
        "nutrition_safety_note": "",
        "source": "user",
        "created_at": "2026-08-11T09:00:00",
    }
    base.update(over)
    return base


def _complete_row(**over):
    base = _row(
        primary_goal="strength_hypertrophy",
        timeline_kind="ongoing",
        training_age_months=48,
        available_days_per_week=4,
        session_duration_minutes=75,
        equipment_json=json.dumps(["Barbell", "Dumbbells"]),
        exercise_preferences_json=json.dumps(["Squat"]),
        constraints_json=json.dumps([]),
        weight_direction="maintain",
        pain_injury_status="none",
        nutrition_safety_status="no_concern",
    )
    base.update(over)
    return base


def test_null_list_is_unknown_but_empty_list_is_reviewed_none():
    not_answered = cp.row_to_profile(_row(equipment_json=None))
    reviewed_none = cp.row_to_profile(_row(equipment_json="[]"))
    assert not_answered["equipment"] is None
    assert reviewed_none["equipment"] == []
    assert "equipment" in cp.build_profile_view(not_answered, as_of="2026-08-11")["unknown"]
    assert "equipment" in cp.build_profile_view(reviewed_none, as_of="2026-08-11")["known"]


def test_list_items_are_trimmed_deduplicated_and_bounded():
    values = ["  Barbell  ", "barbell", "Dumbbells", "", "   ", "x" * 200]
    normalized = cp.normalize_list_items(values)
    assert normalized[:3] == ["Barbell", "Dumbbells", "x" * cp.MAX_LIST_ITEM_LENGTH]
    assert len(normalized) == 3
    assert cp.normalize_list_items(None) is None
    assert cp.normalize_list_items([]) == []
    assert len(cp.normalize_list_items([f"item {n}" for n in range(200)])) == cp.MAX_LIST_ITEMS


def test_malformed_stored_json_fails_closed_to_unknown():
    for broken in ("{not json", '{"a": 1}', '"barbell"', "123", json.dumps([{"a": 1}])):
        assert cp.parse_stored_list(broken) is None
    assert cp.parse_stored_list(json.dumps(["Barbell", 5, None])) is None
    assert cp.parse_stored_list("[]") == []


def test_malformed_stored_enums_and_ranges_fail_closed_to_unknown():
    profile = cp.row_to_profile(
        _row(
            primary_goal="powerlifting_maybe",
            timeline_kind="someday",
            weight_direction="down_a_bit",
            pain_injury_status="maybe",
            nutrition_safety_status="probably",
            training_age_months=-4,
            available_days_per_week=99,
            session_duration_minutes=0,
        )
    )
    assert profile["primary_goal"] is None
    assert profile["timeline_kind"] == "unknown"
    assert profile["weight_direction"] == "unknown"
    assert profile["pain_injury_status"] == "unknown"
    assert profile["nutrition_safety_status"] == "unknown"
    assert profile["training_age_months"] is None
    assert profile["available_days_per_week"] is None
    assert profile["session_duration_minutes"] is None


def test_target_date_timeline_without_a_date_is_not_known():
    profile = cp.row_to_profile(_row(timeline_kind="target_date", target_date=None))
    view = cp.build_profile_view(profile, as_of="2026-08-11")
    assert "timeline" in view["unknown"]
    dated = cp.row_to_profile(_row(timeline_kind="target_date", target_date="2027-01-01"))
    assert "timeline" in cp.build_profile_view(dated, as_of="2026-08-11")["known"]
    malformed = cp.row_to_profile(_row(timeline_kind="target_date", target_date="not-a-date"))
    assert malformed["target_date"] is None
    assert "timeline" in cp.build_profile_view(malformed, as_of="2026-08-11")["unknown"]
    assert cp.row_to_profile(_complete_row(effective_date="0000-01-01")) is None
    # A non-target timeline never carries a dangling target date.
    assert cp.row_to_profile(_row(timeline_kind="ongoing", target_date="2027-01-01"))["target_date"] is None


def test_notes_are_dropped_unless_the_status_is_affirmative():
    quiet = cp.row_to_profile(
        _row(pain_injury_status="none", pain_injury_note="left knee", nutrition_safety_status="no_concern", nutrition_safety_note="x")
    )
    assert quiet["pain_injury_note"] == ""
    assert quiet["nutrition_safety_note"] == ""
    loud = cp.row_to_profile(
        _row(pain_injury_status="present", pain_injury_note="left knee", nutrition_safety_status="concern", nutrition_safety_note="x")
    )
    assert loud["pain_injury_note"] == "left knee"
    assert loud["nutrition_safety_note"] == "x"


def test_known_unknown_ordering_is_stable_and_exhaustive():
    view = cp.build_profile_view(cp.row_to_profile(_row()), as_of="2026-08-11")
    assert view["known"] == []
    assert view["unknown"] == list(cp.PROFILE_FIELDS)
    complete = cp.build_profile_view(cp.row_to_profile(_complete_row()), as_of="2026-08-11")
    assert complete["known"] == list(cp.PROFILE_FIELDS)
    assert complete["unknown"] == []
    partial = cp.build_profile_view(
        cp.row_to_profile(_complete_row(training_age_months=None, weight_direction="unknown")),
        as_of="2026-08-11",
    )
    # Order always follows PROFILE_FIELDS, never insertion or alphabetical order.
    assert partial["unknown"] == ["training_age_months", "weight_direction"]
    assert partial["known"] == [f for f in cp.PROFILE_FIELDS if f not in partial["unknown"]]


def test_missing_profile_is_ineligible_for_both_lanes_with_one_explicit_reason():
    view = cp.build_profile_view(None, as_of="2026-08-11")
    assert view["profile"] is None
    assert view["known"] == []
    assert view["unknown"] == list(cp.PROFILE_FIELDS)
    for lane in ("training", "nutrition"):
        assert view["eligibility"][lane]["eligible"] is False
        assert view["eligibility"][lane]["reasons"] == [cp.REASON_PROFILE_MISSING]
    assert view["provenance"]["revision_id"] is None
    assert view["provenance"]["as_of"] == "2026-08-11"


def test_training_and_nutrition_eligibility_reasons_are_separate():
    profile = cp.row_to_profile(
        _complete_row(training_age_months=None, equipment_json=None, weight_direction="unknown")
    )
    eligibility = cp.build_profile_view(profile, as_of="2026-08-11")["eligibility"]
    assert eligibility["training"]["reasons"] == ["training_age_unknown", "equipment_unknown"]
    assert eligibility["nutrition"]["reasons"] == ["weight_direction_unknown"]
    assert eligibility["training"]["eligible"] is False
    assert eligibility["nutrition"]["eligible"] is False


def test_complete_profile_without_concerns_is_eligible_in_both_lanes():
    view = cp.build_profile_view(cp.row_to_profile(_complete_row()), as_of="2026-08-11")
    assert view["eligibility"]["training"] == {"eligible": True, "reasons": []}
    assert view["eligibility"]["nutrition"] == {"eligible": True, "reasons": []}
    assert view["safety"] == {"suppress_training_gap": False, "suppress_nutrition_targets": False}


def test_unknown_safety_answers_are_ineligible_but_do_not_suppress_today():
    profile = cp.row_to_profile(_complete_row(pain_injury_status="unknown", nutrition_safety_status="unknown"))
    view = cp.build_profile_view(profile, as_of="2026-08-11")
    assert view["eligibility"]["training"]["reasons"] == ["pain_injury_unknown"]
    assert view["eligibility"]["nutrition"]["reasons"] == ["nutrition_safety_unknown"]
    # Backward compatibility: unknown never silently changes existing Today output.
    assert view["safety"] == {"suppress_training_gap": False, "suppress_nutrition_targets": False}


def test_affirmative_concerns_are_ineligible_and_suppress_their_own_lane():
    profile = cp.row_to_profile(_complete_row(pain_injury_status="present", nutrition_safety_status="concern"))
    view = cp.build_profile_view(profile, as_of="2026-08-11")
    assert view["eligibility"]["training"]["reasons"] == ["pain_injury_present"]
    assert view["eligibility"]["nutrition"]["reasons"] == ["nutrition_safety_concern"]
    assert view["safety"] == {"suppress_training_gap": True, "suppress_nutrition_targets": True}


def test_every_reason_code_is_stable_and_declared():
    declared = set(cp.ELIGIBILITY_REASONS)
    assert cp.REASON_PROFILE_MISSING in declared
    assert set(cp.FIELD_UNKNOWN_REASONS.values()) <= declared
    assert {"pain_injury_present", "nutrition_safety_concern"} <= declared
    assert set(cp.FIELD_UNKNOWN_REASONS) == set(cp.PROFILE_FIELDS)
    # Reason codes never leak a raw note or free text.
    for reason in cp.ELIGIBILITY_REASONS:
        assert reason == reason.lower() and " " not in reason


def test_profile_view_is_deterministic_and_side_effect_free():
    row = _complete_row()
    first = cp.build_profile_view(cp.row_to_profile(row), as_of="2026-08-11")
    second = cp.build_profile_view(cp.row_to_profile(row), as_of="2026-08-11")
    assert first == second
    assert row == _complete_row()


def test_profile_view_never_invents_device_or_readiness_signals():
    view = cp.build_profile_view(cp.row_to_profile(_complete_row()), as_of="2026-08-11")
    blob = json.dumps(view).lower()
    # Word-bounded so the legitimate "constraints" field cannot mask a real
    # "strain" signal (and vice versa).
    for invented in ("hrv", "sleep_score", "readiness", "strain", "steps", "recovery_score"):
        assert re.search(rf"\b{invented}\b", blob) is None, invented


# --------------------------------------------------------------------------- #
# Endpoint tests over GET/PUT /api/coaching/profile
# --------------------------------------------------------------------------- #

def _request_id() -> str:
    return f"profile-{uuid.uuid4().hex}"


def _payload(**over) -> dict:
    base = {
        "request_id": _request_id(),
        "effective_date": "2041-01-10",
        "primary_goal": "strength_hypertrophy",
        "timeline_kind": "ongoing",
        "training_age_months": 48,
        "available_days_per_week": 4,
        "session_duration_minutes": 75,
        "equipment": ["Barbell", "Dumbbells"],
        "exercise_preferences": ["Squat"],
        "constraints": [],
        "weight_direction": "maintain",
        "pain_injury_status": "none",
        "nutrition_safety_status": "no_concern",
    }
    base.update(over)
    return base


def _save(payload: dict):
    return client.put("/api/coaching/profile", json=payload, headers=auth_headers())


def _latest_revision_id():
    with connect() as conn:
        row = conn.execute("SELECT id FROM coaching_profile_revisions ORDER BY id DESC LIMIT 1").fetchone()
    return int(row["id"]) if row else None


def test_coaching_profile_requires_auth_on_read_and_write():
    anon = TestClient(app)  # fresh cookie jar, never logged in
    assert anon.get("/api/coaching/profile").status_code == 401
    assert anon.put("/api/coaching/profile", json=_payload()).status_code == 401


def test_coaching_profile_write_requires_csrf():
    auth_headers()  # establish the session cookie without sending the CSRF header
    response = client.put("/api/coaching/profile", json=_payload())
    assert response.status_code == 403
    assert client.put("/api/coaching/profile", json=_payload(), headers={"X-CSRF-Token": "wrong"}).status_code == 403


def test_coaching_profile_read_is_private_and_uncacheable():
    response = client.get("/api/coaching/profile?date=2041-01-01", headers=auth_headers())
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    saved = _save(_payload(effective_date="2041-01-02"))
    assert saved.headers["cache-control"] == "no-store, private"


def test_missing_profile_reads_as_explicit_unknown_not_an_error():
    body = client.get("/api/coaching/profile?date=1999-01-01", headers=auth_headers()).json()
    assert body["profile"] is None
    assert body["known"] == []
    assert body["unknown"] == list(cp.PROFILE_FIELDS)
    assert body["eligibility"]["training"] == {"eligible": False, "reasons": ["profile_missing"]}
    assert body["eligibility"]["nutrition"] == {"eligible": False, "reasons": ["profile_missing"]}
    assert body["date"] == "1999-01-01"


def test_save_appends_a_revision_and_never_rewrites_history():
    first = _save(_payload(effective_date="2041-02-01", session_duration_minutes=60))
    assert first.status_code == 200
    first_id = first.json()["revision_id"]
    second = _save(_payload(effective_date="2041-02-05", session_duration_minutes=90))
    second_id = second.json()["revision_id"]
    assert second_id > first_id
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, session_duration_minutes FROM coaching_profile_revisions WHERE id IN (?, ?) ORDER BY id",
            (first_id, second_id),
        ).fetchall()
    # The original revision is preserved byte for byte alongside the new one.
    assert [(r["id"], r["session_duration_minutes"]) for r in rows] == [(first_id, 60), (second_id, 90)]


def test_as_of_lookup_uses_latest_effective_date_then_highest_id():
    _save(_payload(effective_date="2042-03-01", training_age_months=10))
    _save(_payload(effective_date="2042-03-10", training_age_months=20))
    # Same effective date, later id wins.
    _save(_payload(effective_date="2042-03-10", training_age_months=30))
    _save(_payload(effective_date="2042-03-20", training_age_months=40))
    headers = auth_headers()
    for day, expected in (("2042-03-05", 10), ("2042-03-10", 30), ("2042-03-19", 30), ("2042-03-25", 40)):
        body = client.get(f"/api/coaching/profile?date={day}", headers=headers).json()
        assert body["profile"]["training_age_months"] == expected, day


def test_future_revisions_never_leak_into_a_backdated_read():
    first = _save(_payload(effective_date="2043-06-01", primary_goal="strength")).json()
    future = _save(_payload(effective_date="2043-09-01", primary_goal="hypertrophy")).json()
    body = client.get("/api/coaching/profile?date=2043-07-15", headers=auth_headers()).json()
    assert body["profile"]["primary_goal"] == "strength"
    assert body["profile"]["effective_date"] == "2043-06-01"
    assert body["profile"]["revision_id"] == first["revision_id"]
    # The future profile stays out of the as-of view but remains visible as the
    # optimistic-concurrency head, so a Settings reload can recover and save.
    assert body["concurrency_head_revision_id"] == future["revision_id"]
    saved = _save(_payload(
        effective_date="2043-07-16",
        primary_goal="body_recomposition",
        expected_revision_id=body["concurrency_head_revision_id"],
    ))
    assert saved.status_code == 200


def test_null_list_and_empty_list_round_trip_through_the_api():
    _save(_payload(effective_date="2044-01-01", equipment=None, exercise_preferences=[]))
    body = client.get("/api/coaching/profile?date=2044-01-01", headers=auth_headers()).json()
    assert body["profile"]["equipment"] is None
    assert body["profile"]["exercise_preferences"] == []
    assert "equipment" in body["unknown"]
    assert "exercise_preferences" in body["known"]
    with connect() as conn:
        row = conn.execute(
            "SELECT equipment_json, exercise_preferences_json FROM coaching_profile_revisions "
            "WHERE effective_date = '2044-01-01' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row["equipment_json"] is None
    assert row["exercise_preferences_json"] == "[]"


def test_saved_list_items_are_trimmed_deduplicated_and_bounded():
    _save(_payload(effective_date="2044-02-01", equipment=["  Barbell ", "BARBELL", "Rack", "x" * 200]))
    body = client.get("/api/coaching/profile?date=2044-02-01", headers=auth_headers()).json()
    assert body["profile"]["equipment"] == ["Barbell", "Rack", "x" * cp.MAX_LIST_ITEM_LENGTH]


def test_exact_idempotent_replay_returns_the_original_revision_and_writes_nothing():
    payload = _payload(effective_date="2045-01-01")
    first = _save(payload).json()
    with connect() as conn:
        count_before = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    replay = _save(payload)
    assert replay.status_code == 200
    assert replay.json()["revision_id"] == first["revision_id"]
    assert replay.json()["duplicate"] is True
    assert first["duplicate"] is False
    with connect() as conn:
        count_after = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    assert count_after == count_before


def test_conflicting_request_key_reuse_returns_409_and_writes_nothing():
    payload = _payload(effective_date="2045-02-01", available_days_per_week=3)
    _save(payload)
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    conflicting = dict(payload, available_days_per_week=5)
    response = _save(conflicting)
    assert response.status_code == 409
    assert "different" in response.json()["detail"].lower()
    with connect() as conn:
        after = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    assert after == before


def test_stale_expected_revision_returns_409_instead_of_overwriting():
    _save(_payload(effective_date="2046-01-01", primary_goal="strength"))
    stale_id = _latest_revision_id() - 1
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    response = _save(_payload(effective_date="2046-01-02", expected_revision_id=stale_id))
    assert response.status_code == 409
    assert "reload" in response.json()["detail"].lower()
    with connect() as conn:
        after = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    assert after == before
    # The current revision id is accepted and appends normally.
    ok = _save(_payload(effective_date="2046-01-02", expected_revision_id=_latest_revision_id()))
    assert ok.status_code == 200


def test_concurrent_distinct_keys_cannot_both_append_from_one_expected_revision():
    seed = _save(_payload(effective_date="2046-01-10", primary_goal="strength")).json()
    expected = seed["revision_id"]
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]

    barrier = threading.Barrier(2)

    def competing_save(goal):
        payload = main.CoachingProfileRequest(**_payload(
            effective_date="2046-01-11",
            primary_goal=goal,
            expected_revision_id=expected,
        ))
        barrier.wait(timeout=5)
        try:
            with connect() as conn:
                result = main.save_coaching_profile_revision(conn, payload, assert_expected=True)
                return ("saved", int(result["row"]["id"]))
        except HTTPException as exc:
            return ("conflict", exc.status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(competing_save, ("strength", "hypertrophy")))

    assert sorted(status for status, _ in results) == ["conflict", "saved"]
    assert [value for status, value in results if status == "conflict"] == [409]
    with connect() as conn:
        after = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    assert after == before + 1


def test_explicit_null_expected_revision_asserts_no_prior_revision():
    _save(_payload(effective_date="2046-02-01"))
    response = _save(_payload(effective_date="2046-02-02", expected_revision_id=None))
    assert response.status_code == 409
    # Omitting the key entirely skips the assertion (scripted/Hermes save path).
    assert _save(_payload(effective_date="2046-02-03")).status_code == 200


def test_enums_ranges_and_conditional_notes_are_validated():
    headers = auth_headers()
    bad_payloads = [
        _payload(primary_goal="powerlifting"),
        _payload(timeline_kind="someday"),
        _payload(weight_direction="downward"),
        _payload(pain_injury_status="maybe"),
        _payload(nutrition_safety_status="probably"),
        _payload(training_age_months=-1),
        _payload(training_age_months=cp.MAX_TRAINING_AGE_MONTHS + 1),
        _payload(available_days_per_week=8),
        _payload(session_duration_minutes=1),
        _payload(session_duration_minutes=cp.MAX_SESSION_DURATION_MINUTES + 1),
        _payload(timeline_kind="target_date"),  # missing the required target_date
        _payload(request_id="short"),
        _payload(request_id="bad key with spaces!"),
    ]
    for payload in bad_payloads:
        assert client.put("/api/coaching/profile", json=payload, headers=headers).status_code == 422, payload


def test_schema_rejects_malformed_effective_and_target_dates():
    with connect() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO coaching_profile_revisions(request_id, effective_date) VALUES (?, ?)",
                (f"bad-date-{uuid.uuid4()}", "not-a-date"),
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO coaching_profile_revisions(request_id, effective_date) VALUES (?, ?)",
                (f"year-zero-{uuid.uuid4()}", "0000-01-01"),
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO coaching_profile_revisions"
                "(request_id, effective_date, timeline_kind, target_date) VALUES (?, ?, ?, ?)",
                (f"bad-target-{uuid.uuid4()}", "2046-12-01", "target_date", "not-a-date"),
            )
        conn.rollback()


def test_notes_are_stored_only_for_affirmative_states():
    _save(_payload(
        effective_date="2047-01-01",
        pain_injury_status="none", pain_injury_note="ignored",
        nutrition_safety_status="no_concern", nutrition_safety_note="ignored",
    ))
    quiet = client.get("/api/coaching/profile?date=2047-01-01", headers=auth_headers()).json()["profile"]
    assert quiet["pain_injury_note"] == ""
    assert quiet["nutrition_safety_note"] == ""
    _save(_payload(
        effective_date="2047-02-01",
        pain_injury_status="present", pain_injury_note="  right shoulder  ",
        nutrition_safety_status="concern", nutrition_safety_note="  keeping an eye on it  ",
    ))
    loud = client.get("/api/coaching/profile?date=2047-02-01", headers=auth_headers()).json()["profile"]
    assert loud["pain_injury_note"] == "right shoulder"
    assert loud["nutrition_safety_note"] == "keeping an eye on it"


def test_target_date_timeline_round_trips_and_clears_when_not_used():
    _save(_payload(effective_date="2047-03-01", timeline_kind="target_date", target_date="2047-12-31"))
    dated = client.get("/api/coaching/profile?date=2047-03-01", headers=auth_headers()).json()
    assert dated["profile"]["target_date"] == "2047-12-31"
    assert "timeline" in dated["known"]
    _save(_payload(effective_date="2047-04-01", timeline_kind="ongoing", target_date="2047-12-31"))
    ongoing = client.get("/api/coaching/profile?date=2047-04-01", headers=auth_headers()).json()
    assert ongoing["profile"]["target_date"] is None


def test_profile_get_performs_no_writes_and_no_schema_initialization(monkeypatch):
    headers = auth_headers()

    def forbidden(*args, **kwargs):
        raise AssertionError("read-only coaching profile endpoint invoked an initializing helper")

    monkeypatch.setattr(main, "init_db", forbidden)
    monkeypatch.setattr(auth, "init_db", forbidden)
    monkeypatch.setattr(main, "load_goals", forbidden)
    with connect() as conn:
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
        counts_before = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    for _ in range(3):
        assert client.get("/api/coaching/profile?date=2048-01-01", headers=headers).status_code == 200
    with connect() as conn:
        schema_after = conn.execute("PRAGMA schema_version").fetchone()[0]
        counts_after = conn.execute("SELECT COUNT(*) AS c FROM coaching_profile_revisions").fetchone()["c"]
    assert schema_after == schema_before
    assert counts_after == counts_before


def test_profile_get_on_a_database_without_the_table_reports_unknown(tmp_path):
    """A pre-#74 database must read as "no profile", never be migrated by a GET."""
    import sqlite3

    legacy = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy)
    conn.row_factory = sqlite3.Row
    try:
        assert main.read_coaching_profile_row(conn, "2026-08-11") is None
        assert main.coaching_profile_as_of(conn, "2026-08-11") is None
        assert main.read_coaching_profile_snapshot(conn, "2026-08-11") == (None, None)
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert "coaching_profile_revisions" not in tables


def test_saving_a_profile_changes_no_goals_templates_or_health_records():
    headers = auth_headers()
    goals_before = client.get("/api/goals", headers=headers).json()
    templates_before = client.get("/api/workout-templates", headers=headers).json()
    with connect() as conn:
        counts_before = tuple(
            conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
            for table in ("nutrition_entries", "nutrition_days", "workouts", "workout_sets", "body_metrics")
        )
        settings_before = conn.execute(
            "SELECT key, value FROM app_settings ORDER BY key"
        ).fetchall()
    assert _save(_payload(effective_date="2049-01-01")).status_code == 200
    assert client.get("/api/goals", headers=headers).json() == goals_before
    assert client.get("/api/workout-templates", headers=headers).json() == templates_before
    with connect() as conn:
        counts_after = tuple(
            conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
            for table in ("nutrition_entries", "nutrition_days", "workouts", "workout_sets", "body_metrics")
        )
        settings_after = conn.execute("SELECT key, value FROM app_settings ORDER BY key").fetchall()
    assert counts_after == counts_before
    assert [tuple(row) for row in settings_after] == [tuple(row) for row in settings_before]


def test_no_delete_endpoint_exists_for_profile_revisions():
    assert client.request("DELETE", "/api/coaching/profile", headers=auth_headers()).status_code == 405


def test_saved_profile_flows_into_the_coaching_context_provenance():
    day = "2050-01-05"
    _save(_payload(effective_date=day))
    context = client.get(f"/api/coaching/context?date={day}", headers=auth_headers()).json()["context"]
    assert context["profile"]["revision_id"] == _latest_revision_id()
    assert context["profile"]["effective_date"] == day
    assert context["profile"]["source"] == "user"
    assert context["profile"]["eligibility"]["training"]["eligible"] is True
    assert context["profile"]["eligibility"]["nutrition"]["eligible"] is True
    # Free-text safety notes stay where they were entered.
    assert "pain_injury_note" not in json.dumps(context["profile"])


def test_coaching_context_without_a_profile_reports_missing_not_assumed():
    context = client.get("/api/coaching/context?date=1998-05-05", headers=auth_headers()).json()["context"]
    assert context["profile"]["revision_id"] is None
    assert context["profile"]["eligibility"]["training"]["reasons"] == ["profile_missing"]
    assert context["profile"]["eligibility"]["nutrition"]["reasons"] == ["profile_missing"]


# --------------------------------------------------------------------------- #
# Deterministic safety behavior (suppression + backward compatibility)
# --------------------------------------------------------------------------- #

def _plan(**over):
    base = dict(
        date="2026-08-11",
        goals={"calorie_target": 2200, "protein_target_g": 160, "workouts_per_week": 4},
        nutrition_today={"calories": 1500, "protein_g": 90.0},
        workouts_7d=1,
        last_workout={"date": "2026-08-08", "title": "Legs"},
        days_since_workout=3,
        recent_weights=[],
        nutrition_source="entries",
    )
    base.update(over)
    return build_plan(**base)


def test_missing_profile_preserves_existing_today_plan_behavior():
    baseline = _plan()
    assert _plan(readiness=None) == baseline
    assert _plan(readiness={"date": "2026-08-10", "intent": "rest", "available_time_minutes": 0}) == baseline
    assert _plan(profile_safety=None) == baseline
    assert _plan(profile_safety=cp.safety_flags(None)) == baseline
    ids = [action["id"] for action in baseline]
    assert "training_gap" in ids and "nutrition_gap" in ids


def test_unknown_safety_answers_preserve_existing_today_plan_behavior():
    unknown = cp.safety_flags(cp.row_to_profile(_row()))
    assert _plan(profile_safety=unknown) == _plan()


def test_readiness_without_open_training_gap_adds_no_action():
    for readiness_value in (
        {"date": "2026-08-11", "intent": "rest"},
        {"date": "2026-08-11", "available_time_minutes": 0},
        {"date": "2026-08-11", "intent": "rest", "available_time_minutes": 0},
    ):
        assert _plan(goals={}, readiness=readiness_value) == [
            action for action in _plan(goals={}) if action["id"] != "training_gap"
        ]
        met = _plan(
            goals={"workouts_per_week": 1},
            workouts_7d=1,
            readiness=readiness_value,
        )
        assert not {"readiness_rest_intent", "readiness_time_conflict", "training_gap"} & {
            action["id"] for action in met
        }


def test_readiness_rest_takes_precedence_over_zero_minutes_for_one_conflict_action():
    actions = _plan(readiness={
        "date": "2026-08-11", "intent": "rest", "available_time_minutes": 0,
    })
    ids = [action["id"] for action in actions]
    assert "readiness_rest_intent" in ids
    assert "readiness_time_conflict" not in ids
    assert "training_gap" not in ids


def test_readiness_explicit_rest_replaces_generic_training_gap_without_prescribing_rest():
    action = next(
        a for a in _plan(readiness={"revision_id": 44, "date": "2026-08-11", "intent": "rest"})
        if a["id"] == "readiness_rest_intent"
    )
    assert "training_gap" not in [a["id"] for a in _plan(readiness={"date": "2026-08-11", "intent": "rest"})]
    assert "explicit same-day intent" in action["confidence"]["reason"]
    assert "not inferring recovery" in action["confidence"]["reason"]
    assert "review which one should govern" in action["action"]
    assert "keep" not in action["action"].lower()
    assert action["why"] == (
        "Today's readiness check-in explicitly says Rest, while logged workouts still show an open rolling target gap."
    )
    assert "revision" not in action["confidence"]["reason"].lower()


def test_readiness_zero_minutes_replaces_generic_training_gap_with_conflict():
    actions = _plan(readiness={"revision_id": 45, "date": "2026-08-11", "available_time_minutes": 0})
    ids = [a["id"] for a in actions]
    assert "readiness_time_conflict" in ids
    assert "training_gap" not in ids
    conflict = next(a for a in actions if a["id"] == "readiness_time_conflict")
    assert "0 available workout minutes" in conflict["why"]
    assert "prescribing" not in conflict["action"].lower()


def test_readiness_available_time_bounds_training_gap_but_changes_no_template():
    actions = _plan(readiness={"revision_id": 46, "date": "2026-08-11", "intent": "train", "available_time_minutes": 45})
    training = next(a for a in actions if a["id"] == "training_gap")
    assert training["action"] == "Choose a workout that fits your recorded 45-minute window."
    assert "45 available minutes" in training["why"]
    assert "no template is changed automatically" in training["tradeoff"]


def test_readiness_scores_alone_do_not_change_today_plan():
    baseline = _plan()
    scored = _plan(readiness={
        "revision_id": 47,
        "date": "2026-08-11",
        "sleep_quality": 1,
        "energy": 1,
        "soreness": 5,
        "hunger": 5,
        "stress": 5,
    })
    assert scored == baseline


def test_pain_present_suppresses_training_gap_and_prescribes_nothing():
    safety = cp.safety_flags(cp.row_to_profile(_complete_row(pain_injury_status="present")))
    actions = _plan(profile_safety=safety)
    ids = [action["id"] for action in actions]
    assert "training_gap" not in ids
    assert "pain_injury_abstain" in ids
    # Nutrition advice is a separate lane and is untouched by a pain answer.
    assert "nutrition_gap" in ids
    abstention = next(a for a in actions if a["id"] == "pain_injury_abstain")
    blob = json.dumps(abstention).lower()
    for prescription in ("rest ", "deload", "rehab", "stretch", "ice ", "physio exercise", "alternate workout"):
        assert prescription not in blob
    assert "clinician" in blob or "physio" in blob
    assert abstention["freshness"]["status"] == "unknown"


def test_nutrition_concern_suppresses_target_advice_but_keeps_weight_data_caution():
    safety = cp.safety_flags(cp.row_to_profile(_complete_row(nutrition_safety_status="concern")))
    weights = [{"date": "2026-08-11", "weight_kg": 84.0}, {"date": "2026-08-09", "weight_kg": 81.0}]
    actions = _plan(profile_safety=safety, recent_weights=weights)
    ids = [action["id"] for action in actions]
    assert "nutrition_gap" not in ids
    assert "nutrition_conflict_caution" not in ids
    assert "nutrition_safety_abstain" in ids
    # Neutral data-quality and training behavior survive.
    assert "weight_data_caution" in ids
    assert "training_gap" in ids
    blob = json.dumps([a for a in actions if a["id"] == "nutrition_safety_abstain"]).lower()
    for pressure in ("restrict", "catch up", "catch-up", "compensate", "burn off", "weight loss", "adherence"):
        assert pressure not in blob


def test_nutrition_concern_also_suppresses_the_conflict_caution_case():
    safety = cp.safety_flags(cp.row_to_profile(_complete_row(nutrition_safety_status="concern")))
    over_budget = {"calories": 2400, "protein_g": 120.0}
    ids = [a["id"] for a in _plan(profile_safety=safety, nutrition_today=over_budget)]
    assert "nutrition_conflict_caution" not in ids
    assert "nutrition_safety_abstain" in ids
    # Without the concern the conflict caution is exactly as it was before.
    assert "nutrition_conflict_caution" in [a["id"] for a in _plan(nutrition_today=over_budget)]


def test_both_concerns_together_stay_within_the_action_cap():
    safety = cp.safety_flags(
        cp.row_to_profile(_complete_row(pain_injury_status="present", nutrition_safety_status="concern"))
    )
    actions = _plan(profile_safety=safety)
    ids = [a["id"] for a in actions]
    assert len(actions) <= 4
    assert ids == ["nutrition_safety_abstain", "pain_injury_abstain"]


def test_coach_note_is_suppressed_by_a_nutrition_concern_only():
    kwargs = dict(
        date="2026-08-11", phase="midday",
        goals={"calorie_target": 2200, "protein_target_g": 160},
        nutrition_today={"calories": 1700, "protein_g": 120.0},
        workouts_7d=2, last_workout=None, days_since_workout=None,
        weight_latest=None, weight_previous=None, top_exercise=None,
    )
    assert build_context(**kwargs)["note"] is not None
    unknown = cp.safety_flags(cp.row_to_profile(_row()))
    assert build_context(**kwargs, profile_safety=unknown)["note"] is not None
    concern = cp.safety_flags(cp.row_to_profile(_complete_row(nutrition_safety_status="concern")))
    assert build_context(**kwargs, profile_safety=concern)["note"] is None
    pain = cp.safety_flags(cp.row_to_profile(_complete_row(pain_injury_status="present")))
    assert build_context(**kwargs, profile_safety=pain)["note"] is not None


def test_end_to_end_concern_suppression_through_the_today_plan_endpoint():
    day = "2051-04-10"
    headers = auth_headers()
    with connect() as conn:
        original_goals = conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'goals'").fetchone()
        entry_id = conn.execute(
            "INSERT INTO nutrition_entries(date, meal, food_name, calories, protein_g) "
            "VALUES (?, 'Lunch', 'Isolated day meal', 400, 20)",
            (day,),
        ).lastrowid
        nk.store(
            conn,
            "entry",
            entry_id,
            nk.from_explicit_values({"calories": 400, "protein_g": 20}),
        )
    assert client.put(
        "/api/goals",
        json={"calorie_target": 2200, "protein_target_g": 160, "workouts_per_week": 4, "notes": ""},
        headers=headers,
    ).status_code == 200
    try:
        before = [a["id"] for a in client.get(f"/api/today/plan?date={day}", headers=headers).json()["actions"]]
        assert "nutrition_gap" in before
        _save(_payload(effective_date=day, nutrition_safety_status="concern", nutrition_safety_note="x"))
        after = client.get(f"/api/today/plan?date={day}", headers=headers).json()["actions"]
        ids = [a["id"] for a in after]
        assert "nutrition_gap" not in ids
        assert "nutrition_safety_abstain" in ids
        # A day before the revision takes effect is unaffected: no retroactive change.
        earlier = [a["id"] for a in client.get("/api/today/plan?date=2051-04-09", headers=headers).json()["actions"]]
        assert "nutrition_safety_abstain" not in earlier
    finally:
        with connect() as conn:
            if original_goals is None:
                conn.execute("DELETE FROM app_settings WHERE key = 'goals'")
            else:
                conn.execute(
                    "UPDATE app_settings SET value = ?, updated_at = ? WHERE key = 'goals'",
                    (original_goals["value"], original_goals["updated_at"]),
                )


def test_end_to_end_same_day_readiness_intent_and_time_shape_today_plan():
    day = "2051-04-11"
    headers = auth_headers()
    with connect() as conn:
        original_goals = conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'goals'").fetchone()
    assert client.put(
        "/api/goals",
        json={"calorie_target": 2200, "protein_target_g": 160, "workouts_per_week": 4, "notes": ""},
        headers=headers,
    ).status_code == 200
    try:
        rest = main.ReadinessRequest(**{
            "request_id": f"readiness-{uuid.uuid4().hex}", "date": day,
            "intent": "rest", "available_time_minutes": 45,
        })
        with connect() as conn:
            main.save_readiness_revision(conn, rest, assert_expected=False)
        actions = client.get(f"/api/today/plan?date={day}", headers=headers).json()["actions"]
        ids = [a["id"] for a in actions]
        assert "readiness_rest_intent" in ids
        assert "training_gap" not in ids

        head = client.get(f"/api/readiness?date={day}", headers=headers).json()["concurrency_head_revision_id"]
        train = main.ReadinessRequest(**{
            "request_id": f"readiness-{uuid.uuid4().hex}", "date": day,
            "intent": "train", "available_time_minutes": 45,
            "expected_revision_id": head,
        })
        with connect() as conn:
            main.save_readiness_revision(conn, train, assert_expected=True)
        actions = client.get(f"/api/today/plan?date={day}", headers=headers).json()["actions"]
        training = next(a for a in actions if a["id"] == "training_gap")
        assert training["action"] == "Choose a workout that fits your recorded 45-minute window."
    finally:
        with connect() as conn:
            if original_goals is None:
                conn.execute("DELETE FROM app_settings WHERE key = 'goals'")
            else:
                conn.execute(
                    "UPDATE app_settings SET value = ?, updated_at = ? WHERE key = 'goals'",
                    (original_goals["value"], original_goals["updated_at"]),
                )


def test_future_goal_row_does_not_leak_into_a_backdated_coaching_context():
    day = "1997-03-03"
    headers = auth_headers()
    with connect() as conn:
        original = conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'goals'").fetchone()
    assert client.put(
        "/api/goals",
        json={"calorie_target": 2500, "protein_target_g": 190, "workouts_per_week": 5, "notes": ""},
        headers=headers,
    ).status_code == 200
    try:
        context = client.get(f"/api/coaching/context?date={day}", headers=headers).json()["context"]
        # The goals row was updated today; a 1997 read must not cite it.
        assert context["nutrition"]["calorie_target"] is None
        assert context["training"]["workouts_per_week_target"] is None
        assert {"calorie_target", "workouts_per_week_target"} <= set(context["unknown"])
        # Today still sees it, so this is an as-of rule, not a regression.
        current = client.get("/api/coaching/context", headers=headers).json()["context"]
        assert current["nutrition"]["calorie_target"] == 2500
    finally:
        if original is not None:
            with connect() as conn:
                conn.execute(
                    "UPDATE app_settings SET value = ?, updated_at = ? WHERE key = 'goals'",
                    (original["value"], original["updated_at"]),
                )


def test_a_locked_or_corrupt_database_is_not_reported_as_no_profile():
    """Only "no such table" fails closed; a real fault must still surface."""
    import sqlite3

    class BrokenConn:
        def execute(self, *args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError):
        main.read_coaching_profile_row(BrokenConn(), "2026-08-11")


# --------------------------------------------------------------------------- #
# The owner's own weekly target and goal weight (S13)
# --------------------------------------------------------------------------- #

def test_an_unanswered_own_target_is_unknown_and_never_a_default():
    profile = cp.row_to_profile(_row())
    assert profile["target_rate_kg_per_week"] is None
    assert profile["goal_weight_kg"] is None
    # Not tracked as a coaching-profile question: an unset target opens no gate
    # and adds no reason code, so eligibility is exactly what it was.
    assert "target_rate_kg_per_week" not in cp.PROFILE_FIELDS
    assert "goal_weight_kg" not in cp.PROFILE_FIELDS
    view = cp.build_profile_view(cp.row_to_profile(_complete_row()), as_of="2026-08-11")
    assert view["unknown"] == []
    assert view["eligibility"]["nutrition"]["eligible"] is True


@pytest.mark.parametrize("stored,expected", [
    (0.2, 0.2),
    (-0.5, -0.5),
    (0, 0.0),            # an answered rate of zero is an answer, not unknown
    (0.75, 0.75),        # the documented edges are inside the range
    (-1.0, -1.0),
    (0.76, None),        # outside the range fails closed, never clamped
    (-1.01, None),
    (True, None),        # a boolean is not a rate
    ("0.2", None),
    (float("nan"), None),
    (float("inf"), None),
    (None, None),
])
def test_a_stored_target_rate_fails_closed_to_unknown(stored, expected):
    assert cp.row_to_profile(_row(target_rate_kg_per_week=stored))[
        "target_rate_kg_per_week"] == expected


@pytest.mark.parametrize("stored,expected", [
    (75.0, 75.0),
    (75, 75.0),
    (20.0, 20.0),
    (400.0, 400.0),
    (19.9, None),
    (400.1, None),
    (0, None),
    (-75.0, None),
    ("75", None),
    (None, None),
])
def test_a_stored_goal_weight_fails_closed_to_unknown(stored, expected):
    assert cp.row_to_profile(_row(goal_weight_kg=stored))["goal_weight_kg"] == expected


def test_the_bounds_are_published_once_and_mirror_the_table_check():
    assert (cp.MIN_TARGET_RATE_KG_PER_WEEK, cp.MAX_TARGET_RATE_KG_PER_WEEK) == (-1.0, 0.75)
    assert (cp.MIN_GOAL_WEIGHT_KG, cp.MAX_GOAL_WEIGHT_KG) == (20.0, 400.0)
    from app import db_schema

    table = db_schema.SCHEMA.split("CREATE TABLE IF NOT EXISTS coaching_profile_revisions (", 1)[1]
    table = table.split(");", 1)[0]
    assert "target_rate_kg_per_week REAL" in table
    assert "goal_weight_kg REAL" in table
    assert f"target_rate_kg_per_week BETWEEN {cp.MIN_TARGET_RATE_KG_PER_WEEK} " \
           f"AND {cp.MAX_TARGET_RATE_KG_PER_WEEK}" in table
    assert f"goal_weight_kg BETWEEN {cp.MIN_GOAL_WEIGHT_KG} " \
           f"AND {cp.MAX_GOAL_WEIGHT_KG}" in table


def test_an_older_database_gains_the_two_columns_without_changing_a_row():
    """The additive migration is a column add, never a rewrite."""
    import sqlite3
    import tempfile
    from pathlib import Path

    from app import db as db_module

    with tempfile.TemporaryDirectory(prefix="own-target-") as directory:
        path = Path(directory) / "legacy.db"
        legacy = sqlite3.connect(path)
        # A pre-S13 revisions table: the same columns, minus the two new ones.
        legacy.execute(
            "CREATE TABLE coaching_profile_revisions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL UNIQUE, "
            "effective_date TEXT NOT NULL, primary_goal TEXT, "
            "timeline_kind TEXT NOT NULL DEFAULT 'unknown', target_date TEXT, "
            "training_age_months INTEGER, available_days_per_week INTEGER, "
            "session_duration_minutes INTEGER, equipment_json TEXT, "
            "exercise_preferences_json TEXT, constraints_json TEXT, "
            "weight_direction TEXT NOT NULL DEFAULT 'unknown', "
            "pain_injury_status TEXT NOT NULL DEFAULT 'unknown', "
            "pain_injury_note TEXT NOT NULL DEFAULT '', "
            "nutrition_safety_status TEXT NOT NULL DEFAULT 'unknown', "
            "nutrition_safety_note TEXT NOT NULL DEFAULT '', "
            "source TEXT NOT NULL DEFAULT 'user', "
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        legacy.execute(
            "INSERT INTO coaching_profile_revisions(request_id, effective_date, "
            "weight_direction) VALUES ('legacy-00000001', '2026-01-05', 'lose')"
        )
        legacy.commit()
        legacy.close()

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(db_module, "DB_PATH", path)
            db_module.init_db()
            # Idempotent: a second start adds nothing and breaks nothing.
            db_module.init_db()
            with db_module.connect() as conn:
                columns = {row["name"] for row in
                           conn.execute("PRAGMA table_info(coaching_profile_revisions)")}
                assert {"target_rate_kg_per_week", "goal_weight_kg"} <= columns
                row = conn.execute(
                    f"SELECT {main.COACHING_PROFILE_COLUMNS} FROM "
                    "coaching_profile_revisions WHERE request_id = 'legacy-00000001'"
                ).fetchone()
        profile = cp.row_to_profile(row)
        # The pre-existing revision keeps reading exactly as it did, with the
        # two new answers explicitly unknown.
        assert profile["weight_direction"] == "lose"
        assert profile["effective_date"] == "2026-01-05"
        assert profile["target_rate_kg_per_week"] is None
        assert profile["goal_weight_kg"] is None


def test_saving_an_own_target_appends_one_revision_and_reads_back(monkeypatch):
    payload = _payload(effective_date="2041-03-04", weight_direction="gain",
                       target_rate_kg_per_week=0.2, goal_weight_kg=75)
    saved = _save(payload)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["profile"]["target_rate_kg_per_week"] == 0.2
    assert body["profile"]["goal_weight_kg"] == 75.0
    read = client.get("/api/coaching/profile?date=2041-03-04", headers=auth_headers()).json()
    assert read["profile"]["target_rate_kg_per_week"] == 0.2
    assert read["profile"]["goal_weight_kg"] == 75.0
    # Omitting the fields is "not answered", never "keep the previous answer".
    cleared = _save(_payload(effective_date="2041-03-05", weight_direction="gain",
                             expected_revision_id=body["profile"]["revision_id"]))
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["profile"]["target_rate_kg_per_week"] is None
    assert cleared.json()["profile"]["goal_weight_kg"] is None
    # The earlier revision is untouched history.
    earlier = client.get("/api/coaching/profile?date=2041-03-04", headers=auth_headers()).json()
    assert earlier["profile"]["target_rate_kg_per_week"] == 0.2


@pytest.mark.parametrize("field,value", [
    ("target_rate_kg_per_week", 0.8),
    ("target_rate_kg_per_week", -1.5),
    ("target_rate_kg_per_week", "fast"),
    ("goal_weight_kg", 19),
    ("goal_weight_kg", 500),
    ("goal_weight_kg", -75),
])
def test_an_out_of_range_own_target_is_refused_rather_than_clamped(field, value):
    response = _save(_payload(effective_date="2041-03-06", **{field: value}))
    assert response.status_code == 422


def test_replaying_a_key_with_a_different_own_target_is_a_conflict():
    key = _request_id()
    first = _save(_payload(request_id=key, effective_date="2041-03-07",
                           target_rate_kg_per_week=0.2))
    assert first.status_code == 200, first.text
    replay = _save(_payload(request_id=key, effective_date="2041-03-07",
                            target_rate_kg_per_week=0.2))
    assert replay.status_code == 200
    assert replay.json()["profile"]["revision_id"] == first.json()["profile"]["revision_id"]
    clash = _save(_payload(request_id=key, effective_date="2041-03-07",
                           target_rate_kg_per_week=0.3))
    assert clash.status_code == 409
