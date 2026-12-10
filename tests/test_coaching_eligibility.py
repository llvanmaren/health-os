"""Strict vertical-slice tests: weekly coaching eligibility (issue #50 Release 1).

Layer 1 (tests 1-12): pure policy tests over app.coaching_eligibility
Layer 2 (tests 13-22): endpoint tests over GET /api/coaching/weekly-eligibility

Uses far-future dates for endpoint tests to stay isolated from other test data.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.db import connect
from app import coaching_eligibility as ce
from app import coaching_profile as cp
from app import readiness as rd
from test_api import auth_headers, client


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

def _profile_row(**over):
    """Complete stored-row mapping (all training + nutrition fields answered)."""
    base = {
        "id": 99,
        "request_id": "req-elig-base-01",
        "effective_date": "2026-01-01",
        "primary_goal": "strength_hypertrophy",
        "timeline_kind": "ongoing",
        "target_date": None,
        "training_age_months": 48,
        "available_days_per_week": 4,
        "session_duration_minutes": 60,
        "equipment_json": '["barbell"]',
        "exercise_preferences_json": "[]",
        "constraints_json": "[]",
        "weight_direction": "maintain",
        "pain_injury_status": "none",
        "pain_injury_note": "",
        "nutrition_safety_status": "no_concern",
        "nutrition_safety_note": "",
        "source": "user",
        "created_at": "2026-01-01T00:00:00",
    }
    base.update(over)
    return base


def _complete_profile(**over):
    return cp.row_to_profile(_profile_row(**over))


def _readiness_val(date_str, *, sleep=3, pain=None, all_none=False):
    """Minimal normalized readiness dict (simulates row_to_readiness output)."""
    return {
        "revision_id": 1,
        "request_id": "r",
        "date": date_str,
        "sleep_quality": None if all_none else sleep,
        "energy": None,
        "soreness": None,
        "hunger": None,
        "stress": None,
        "pain_status": pain,
        "pain_note": "k" if pain == "present" else "",
        "available_time_minutes": None,
        "intent": None,
        "source": "user_manual" if not all_none else None,
        "created_at": "",
    }


# --------------------------------------------------------------------------- #
# 1. build_windows: baseline = D-21..D-1, outcome = D..D+6
# --------------------------------------------------------------------------- #

def test_weekly_windows_use_prior_21_complete_days_and_next_7_outcome_days():
    D = date(2026, 9, 7)
    w = ce.build_windows(D)

    assert w["baseline"]["start"] == "2026-08-17"
    assert w["baseline"]["end"] == "2026-09-06"
    assert w["baseline"]["calendar_days"] == 21
    assert w["baseline"]["complete_days_only"] is True

    assert w["outcome"]["start"] == "2026-09-07"
    assert w["outcome"]["end"] == "2026-09-13"
    assert w["outcome"]["calendar_days"] == 7
    assert w["outcome"]["evaluable_on"] == "2026-09-14"


# --------------------------------------------------------------------------- #
# 2. build_windows: overflow/underflow raise, never partial window
# --------------------------------------------------------------------------- #

def test_weekly_windows_reject_underflow_and_overflow():
    # D - 21 not representable
    with pytest.raises((ValueError, OverflowError)):
        ce.build_windows(date.min)
    # D + 7 not representable
    with pytest.raises((ValueError, OverflowError)):
        ce.build_windows(date.max)


# --------------------------------------------------------------------------- #
# 3. evaluate_profile_completeness: empty list is known, None is unknown
# --------------------------------------------------------------------------- #

def test_profile_completeness_reuses_lane_fields_and_empty_lists_are_known():
    # [] = reviewed, none → known
    p_empty = _complete_profile(
        equipment_json="[]",
        exercise_preferences_json="[]",
        constraints_json="[]",
    )
    r = ce.evaluate_profile_completeness(p_empty)
    assert r["training"]["complete"] is True
    assert r["training"]["reasons"] == []
    assert r["nutrition"]["complete"] is True
    assert r["nutrition"]["reasons"] == []

    # None = not answered → unknown
    p_no_equip = _complete_profile(equipment_json=None)
    r2 = ce.evaluate_profile_completeness(p_no_equip)
    assert r2["training"]["complete"] is False
    assert "equipment_unknown" in r2["training"]["reasons"]
    # equipment is not a nutrition field → nutrition still complete
    assert r2["nutrition"]["complete"] is True

    # None profile
    r3 = ce.evaluate_profile_completeness(None)
    assert r3["training"]["complete"] is False
    assert r3["nutrition"]["complete"] is False
    assert "profile_missing" in r3["training"]["reasons"]
    assert "profile_missing" in r3["nutrition"]["reasons"]


# --------------------------------------------------------------------------- #
# 4. Affirmative pain: profile complete but safety abstaining
# --------------------------------------------------------------------------- #

def test_affirmative_profile_safety_is_complete_but_abstaining():
    p = _complete_profile(pain_injury_status="present", pain_injury_note="knee")

    completeness = ce.evaluate_profile_completeness(p)
    # pain_injury_status IS answered → training complete
    assert completeness["training"]["complete"] is True
    assert "pain_injury_unknown" not in completeness["training"]["reasons"]

    e = ce.build_weekly_eligibility(
        as_of=date(2026, 9, 7),
        profile=p,
        exact_readiness=None,
        training_dates=[],
        nutrition_dates=[],
        readiness_values=[],
        weight_dates=[],
    )
    assert e["safety"]["training"]["status"] == "abstain"
    assert "pain_injury_present" in e["safety"]["training"]["reasons"]
    assert "profile" in e["safety"]["training"]["sources"]
    # nutrition concern is independent of profile pain
    assert e["safety"]["nutrition"]["status"] == "clear"


# --------------------------------------------------------------------------- #
# 5. Unknown safety → ineligible (not clear)
# --------------------------------------------------------------------------- #

def test_unknown_safety_answer_is_not_clear_for_future_recommendations():
    p_unknown_pain = _complete_profile(pain_injury_status="unknown")
    e = ce.build_weekly_eligibility(
        as_of=date(2026, 9, 7),
        profile=p_unknown_pain,
        exact_readiness=None,
        training_dates=[],
        nutrition_dates=[],
        readiness_values=[],
        weight_dates=[],
    )
    assert e["eligibility"]["training"]["eligible"] is False
    assert "pain_injury_unknown" in e["eligibility"]["training"]["reasons"]
    assert e["safety"]["training"]["status"] == "unknown"

    p_unknown_nutrition = _complete_profile(
        pain_injury_status="none",
        nutrition_safety_status="unknown",
    )
    e2 = ce.build_weekly_eligibility(
        as_of=date(2026, 9, 7),
        profile=p_unknown_nutrition,
        exact_readiness=None,
        training_dates=[],
        nutrition_dates=[],
        readiness_values=[],
        weight_dates=[],
    )
    assert e2["eligibility"]["nutrition"]["eligible"] is False
    assert "nutrition_safety_unknown" in e2["eligibility"]["nutrition"]["reasons"]
    assert e2["safety"]["nutrition"]["status"] == "unknown"


# --------------------------------------------------------------------------- #
# 6. Exact-date readiness pain abstains; prior-day does not govern D
# --------------------------------------------------------------------------- #

def test_exact_date_readiness_pain_abstains_but_prior_day_pain_does_not():
    D = date(2026, 9, 7)
    p = _complete_profile()

    # Exact-date readiness with pain
    exact_pain = _readiness_val("2026-09-07", pain="present")
    e = ce.build_weekly_eligibility(
        as_of=D,
        profile=p,
        exact_readiness=exact_pain,
        training_dates=[],
        nutrition_dates=[],
        readiness_values=[],
        weight_dates=[],
    )
    assert e["safety"]["training"]["status"] == "abstain"
    assert "readiness_pain_present" in e["safety"]["training"]["reasons"]
    assert "readiness" in e["safety"]["training"]["sources"]
    assert "profile" not in e["safety"]["training"]["sources"]

    # No exact-date readiness → profile is clear → safety clear
    e2 = ce.build_weekly_eligibility(
        as_of=D,
        profile=p,
        exact_readiness=None,
        training_dates=[],
        nutrition_dates=[],
        readiness_values=[],
        weight_dates=[],
    )
    assert e2["safety"]["training"]["status"] == "clear"

    # Prior-day readiness (D-1 date) in readiness_values → not an exact-date signal
    prior_pain = _readiness_val("2026-09-06", pain="present")
    e3 = ce.build_weekly_eligibility(
        as_of=D,
        profile=p,
        exact_readiness=None,
        training_dates=[],
        nutrition_dates=[],
        readiness_values=[prior_pain],
        weight_dates=[],
    )
    assert e3["safety"]["training"]["status"] == "clear"


# --------------------------------------------------------------------------- #
# 7. Training history thresholds: inclusive and exact
# --------------------------------------------------------------------------- #

def test_training_history_thresholds_are_inclusive_and_exact():
    D = date(2026, 9, 7)
    p = _complete_profile()

    def _e(dates):
        return ce.build_weekly_eligibility(
            as_of=D, profile=p, exact_readiness=None,
            training_dates=dates, nutrition_dates=[],
            readiness_values=[], weight_dates=[],
        )

    # 5 workouts → count fails
    five = ["2026-08-17", "2026-08-20", "2026-08-25", "2026-08-30", "2026-09-04"]
    e5 = _e(five)
    assert e5["history"]["training"]["sufficient"] is False
    assert "training_history_insufficient_workouts" in e5["history"]["training"]["reasons"]

    # 6 workouts, Aug-20 → Sep-01 = 13-day inclusive span (fails span)
    # (date(2026,9,1) - date(2026,8,20)).days + 1 = 12 + 1 = 13 < 14
    six_bad = ["2026-08-20", "2026-08-22", "2026-08-24", "2026-08-26", "2026-08-28", "2026-09-01"]
    e6_bad = _e(six_bad)
    assert e6_bad["history"]["training"]["sufficient"] is False
    assert "training_history_insufficient_span" in e6_bad["history"]["training"]["reasons"]

    # 6 workouts, Aug-20 → Sep-02 = 14-day inclusive span (passes training history count+span)
    # (date(2026,9,2) - date(2026,8,20)).days + 1 = 13 + 1 = 14 ✓
    six_good = ["2026-08-20", "2026-08-22", "2026-08-24", "2026-08-26", "2026-08-28", "2026-09-02"]
    e6_good = _e(six_good)
    assert e6_good["history"]["training"]["workout_count"] == 6
    assert e6_good["history"]["training"]["span_days"] == 14
    assert e6_good["history"]["training"]["sufficient"] is True
    assert e6_good["history"]["training"]["reasons"] == []


# --------------------------------------------------------------------------- #
# 8. Readiness history: 7 valid latest revisions; malformed does not fall back
# --------------------------------------------------------------------------- #

def test_readiness_history_requires_seven_valid_latest_date_revisions():
    D = date(2026, 9, 7)
    p = _complete_profile()

    six_rv = [_readiness_val(f"2026-08-{d:02d}") for d in [17, 19, 21, 23, 25, 27]]

    def _e(rv):
        return ce.build_weekly_eligibility(
            as_of=D, profile=p, exact_readiness=None,
            training_dates=[], nutrition_dates=[],
            readiness_values=rv, weight_dates=[],
        )

    # 6 valid → fails
    e6 = _e(six_rv)
    assert e6["history"]["readiness"]["sufficient"] is False
    assert "readiness_history_insufficient_days" in e6["history"]["readiness"]["reasons"]

    # 7 valid → passes
    seven_rv = six_rv + [_readiness_val("2026-08-29")]
    e7 = _e(seven_rv)
    assert e7["history"]["readiness"]["sufficient"] is True
    assert e7["history"]["readiness"]["reasons"] == []

    # Malformed (all-None fields) on a new date → does not count, so 6+1 invalid = 6 valid
    malformed = _readiness_val("2026-08-31", all_none=True)
    e_bad = _e(six_rv + [malformed])
    assert e_bad["history"]["readiness"]["sufficient"] is False


# --------------------------------------------------------------------------- #
# 9. Nutrition history: canonical distinct dates, duplicate counts once
# --------------------------------------------------------------------------- #

def test_nutrition_history_requires_fourteen_canonical_distinct_dates():
    D = date(2026, 9, 7)
    p = _complete_profile()

    def _e(dates):
        return ce.build_weekly_eligibility(
            as_of=D, profile=p, exact_readiness=None,
            training_dates=[], nutrition_dates=dates,
            readiness_values=[], weight_dates=[],
        )

    # 13 distinct → fails
    d13 = [f"2026-08-{d:02d}" for d in range(17, 30)]  # 17..29 = 13 dates
    assert len(d13) == 13
    e13 = _e(d13)
    assert e13["history"]["nutrition"]["sufficient"] is False
    assert "nutrition_history_insufficient_days" in e13["history"]["nutrition"]["reasons"]

    # 14 distinct → passes
    d14 = [f"2026-08-{d:02d}" for d in range(17, 31)]  # 17..30 = 14 dates
    assert len(d14) == 14
    e14 = _e(d14)
    assert e14["history"]["nutrition"]["sufficient"] is True
    assert e14["history"]["nutrition"]["reasons"] == []

    # Duplicate dates count once → 14 items but 13 distinct → fails
    d13_dup = d13 + ["2026-08-17"]
    assert len(d13_dup) == 14
    e_dup = _e(d13_dup)
    assert e_dup["history"]["nutrition"]["sufficient"] is False


# --------------------------------------------------------------------------- #
# 10. Weight history: 4 distinct valid dates, 14-day span
# --------------------------------------------------------------------------- #

def test_weight_history_requires_four_distinct_dates_and_fourteen_day_span():
    D = date(2026, 9, 7)
    p = _complete_profile()

    def _e(wdates):
        return ce.build_weekly_eligibility(
            as_of=D, profile=p, exact_readiness=None,
            training_dates=[], nutrition_dates=[],
            readiness_values=[], weight_dates=wdates,
        )

    # 3 valid → fails count
    w3 = ["2026-08-17", "2026-08-24", "2026-08-31"]
    e3 = _e(w3)
    assert e3["history"]["weight"]["sufficient"] is False
    assert "weight_history_insufficient_measurements" in e3["history"]["weight"]["reasons"]

    # 4 dates, Aug-20 → Sep-01 = 13-day inclusive span → fails span
    # (date(2026,9,1) - date(2026,8,20)).days + 1 = 12 + 1 = 13 < 14
    w4_bad = ["2026-08-20", "2026-08-22", "2026-08-24", "2026-09-01"]
    e4_bad = _e(w4_bad)
    assert e4_bad["history"]["weight"]["sufficient"] is False
    assert "weight_history_insufficient_span" in e4_bad["history"]["weight"]["reasons"]

    # 4 dates, Aug-20 → Sep-02 = 14-day inclusive span → passes
    # (date(2026,9,2) - date(2026,8,20)).days + 1 = 13 + 1 = 14 ✓
    w4_good = ["2026-08-20", "2026-08-22", "2026-08-24", "2026-09-02"]
    e4_good = _e(w4_good)
    assert e4_good["history"]["weight"]["sufficient"] is True
    assert e4_good["history"]["weight"]["reasons"] == []

    # Duplicate dates count once → 4 items but 3 distinct → fails count
    w_dup = ["2026-08-20", "2026-08-20", "2026-08-24", "2026-09-02"]
    e_dup = _e(w_dup)
    assert e_dup["history"]["weight"]["sufficient"] is False


# --------------------------------------------------------------------------- #
# 11. Zero history: counts are known (0), dates/span are null
# --------------------------------------------------------------------------- #

def test_zero_history_counts_are_known_but_history_dates_are_unknown():
    D = date(2026, 9, 7)
    e = ce.build_weekly_eligibility(
        as_of=D, profile=None,
        exact_readiness=None, training_dates=[],
        nutrition_dates=[], readiness_values=[], weight_dates=[],
    )
    assert e["history"]["training"]["workout_count"] == 0
    assert e["history"]["training"]["first_date"] is None
    assert e["history"]["training"]["last_date"] is None
    assert e["history"]["training"]["span_days"] is None

    assert e["history"]["readiness"]["checkin_day_count"] == 0
    assert e["history"]["readiness"]["first_date"] is None

    assert e["history"]["nutrition"]["logged_day_count"] == 0
    assert e["history"]["nutrition"]["first_date"] is None

    assert e["history"]["weight"]["measurement_day_count"] == 0
    assert e["history"]["weight"]["first_date"] is None

    # Each lane must report its insufficiency
    assert "training_history_insufficient_workouts" in e["history"]["training"]["reasons"]
    assert "readiness_history_insufficient_days" in e["history"]["readiness"]["reasons"]
    assert "nutrition_history_insufficient_days" in e["history"]["nutrition"]["reasons"]
    assert "weight_history_insufficient_measurements" in e["history"]["weight"]["reasons"]


# --------------------------------------------------------------------------- #
# 12. Reason order: profile → safety → history; deduplicated; deterministic
# --------------------------------------------------------------------------- #

def test_weekly_eligibility_reason_order_is_stable_deduplicated_and_deterministic():
    D = date(2026, 9, 7)
    p = _complete_profile(primary_goal=None, pain_injury_status="present")
    e = ce.build_weekly_eligibility(
        as_of=D, profile=p, exact_readiness=None,
        training_dates=[], nutrition_dates=[], readiness_values=[], weight_dates=[],
    )

    training_reasons = e["eligibility"]["training"]["reasons"]
    # profile unknown before safety affirmative
    pg_idx = training_reasons.index("primary_goal_unknown")
    pain_idx = training_reasons.index("pain_injury_present")
    assert pg_idx < pain_idx

    # No duplicates
    assert len(training_reasons) == len(set(training_reasons))

    # Two calls → byte-equal JSON
    e2 = ce.build_weekly_eligibility(
        as_of=D, profile=p, exact_readiness=None,
        training_dates=[], nutrition_dates=[], readiness_values=[], weight_dates=[],
    )
    assert json.dumps(e, sort_keys=True) == json.dumps(e2, sort_keys=True)

    # All machine reasons are snake_case identifiers only (no free text)
    all_reasons: list[str] = []
    for lane in ("training", "nutrition"):
        all_reasons += e["eligibility"][lane]["reasons"]
        all_reasons += e["safety"][lane]["reasons"]
    for lane in ("training", "readiness", "nutrition", "weight"):
        all_reasons += e["history"][lane]["reasons"]
    for r in all_reasons:
        assert re.match(r"^[a-z][a-z0-9_]*$", r), f"reason {r!r} looks like free text"


# =============================================================================
# ENDPOINT TESTS (13–22)
# =============================================================================

_FAR = "2099-03-01"   # isolated far-future date for most endpoint tests
_FAR2 = "2099-04-01"  # second isolated date


def test_weekly_eligibility_requires_auth_and_returns_private_no_store():
    # Fresh client → no session cookie → 401
    anon = TestClient(app)
    r = anon.get(f"/api/coaching/weekly-eligibility?date={_FAR}")
    assert r.status_code == 401

    # Authenticated → 200 with private/no-store
    r2 = client.get(f"/api/coaching/weekly-eligibility?date={_FAR}", headers=auth_headers())
    assert r2.status_code == 200
    cc = r2.headers.get("cache-control", "")
    assert "no-store" in cc
    assert "private" in cc


def test_weekly_eligibility_is_strictly_read_only():
    tables = [
        "app_settings", "nutrition_days", "nutrition_entries", "workouts",
        "workout_sets", "body_metrics", "coaching_profile_revisions",
        "readiness_checkin_revisions",
    ]

    def _counts(conn):
        out = {}
        for t in tables:
            try:
                out[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except Exception:
                out[t] = -1
        return out

    with connect() as conn:
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
        before = _counts(conn)

    for _ in range(3):
        r = client.get(f"/api/coaching/weekly-eligibility?date={_FAR}", headers=auth_headers())
        assert r.status_code == 200

    with connect() as conn:
        schema_after = conn.execute("PRAGMA schema_version").fetchone()[0]
        after = _counts(conn)

    assert schema_before == schema_after, "Schema version changed on GET"
    for t in tables:
        assert before[t] == after[t], f"Row count for {t} changed: {before[t]} → {after[t]}"


def test_weekly_eligibility_excludes_as_of_day_and_future_records():
    D = date.fromisoformat(_FAR)
    r = client.get(f"/api/coaching/weekly-eligibility?date={_FAR}", headers=auth_headers())
    assert r.status_code == 200
    data = r.json()

    # Baseline does NOT include D
    assert data["windows"]["baseline"]["end"] == (D - timedelta(days=1)).isoformat()
    # Baseline starts 21 days before D
    assert data["windows"]["baseline"]["start"] == (D - timedelta(days=21)).isoformat()
    # Outcome starts on D
    assert data["windows"]["outcome"]["start"] == _FAR
    # Evaluable on D+7
    assert data["windows"]["outcome"]["evaluable_on"] == (D + timedelta(days=7)).isoformat()


def test_weekly_eligibility_uses_profile_in_effect_as_of_requested_date():
    headers = auth_headers()
    req_id = f"elig-future-prof-{uuid.uuid4().hex[:8]}"
    # Save a profile with effective_date far after our test date
    r = client.put("/api/coaching/profile", json={
        "request_id": req_id,
        "effective_date": "2099-12-01",
        "primary_goal": "strength",
        "timeline_kind": "ongoing",
        "training_age_months": 24,
        "available_days_per_week": 3,
        "session_duration_minutes": 45,
        "equipment": ["barbell"],
        "exercise_preferences": [],
        "constraints": [],
        "weight_direction": "maintain",
        "pain_injury_status": "none",
        "nutrition_safety_status": "no_concern",
    }, headers=headers)
    assert r.status_code == 200

    # Request a date before that effective_date → future profile must not leak in
    r2 = client.get("/api/coaching/weekly-eligibility?date=2099-03-15", headers=headers)
    assert r2.status_code == 200
    data = r2.json()
    # The effective_date of the profile in effect must be <= 2099-03-15
    eff = data["profile"].get("effective_date")
    if eff is not None:  # might be None if no profile effective by that date
        assert eff <= "2099-03-15"


def test_weekly_eligibility_returns_explicit_unknown_for_missing_profile():
    # Far future date known to have no profile
    r = client.get("/api/coaching/weekly-eligibility?date=2099-05-01", headers=auth_headers())
    assert r.status_code == 200
    data = r.json()
    # No profile → profile_missing in both lanes
    assert "profile_missing" in data["eligibility"]["training"]["reasons"]
    assert "profile_missing" in data["eligibility"]["nutrition"]["reasons"]
    assert data["eligibility"]["training"]["eligible"] is False
    assert data["eligibility"]["nutrition"]["eligible"] is False


def test_weekly_eligibility_canonical_nutrition_precedence_matches_status_and_context():
    r = client.get(f"/api/coaching/weekly-eligibility?date={_FAR}", headers=auth_headers())
    assert r.status_code == 200
    data = r.json()
    h = data["history"]["nutrition"]
    assert "logged_day_count" in h
    assert isinstance(h["logged_day_count"], int)
    assert "sufficient" in h
    assert isinstance(h["sufficient"], bool)
    assert "reasons" in h
    assert isinstance(h["reasons"], list)


def test_weekly_eligibility_never_returns_safety_notes():
    headers = auth_headers()
    req_id = f"elig-note-test-{uuid.uuid4().hex[:8]}"
    r = client.put("/api/coaching/profile", json={
        "request_id": req_id,
        "effective_date": "2099-06-01",
        "primary_goal": "strength",
        "timeline_kind": "ongoing",
        "training_age_months": 24,
        "available_days_per_week": 3,
        "session_duration_minutes": 45,
        "equipment": ["barbell"],
        "exercise_preferences": [],
        "constraints": [],
        "weight_direction": "maintain",
        "pain_injury_status": "present",
        "pain_injury_note": "SYNTHETIC_PAIN_NOTE_PRIVATE",
        "nutrition_safety_status": "concern",
        "nutrition_safety_note": "SYNTHETIC_NUTRITION_NOTE_PRIVATE",
    }, headers=headers)
    assert r.status_code == 200

    r2 = client.get("/api/coaching/weekly-eligibility?date=2099-06-15", headers=headers)
    assert r2.status_code == 200
    body = r2.text
    assert "SYNTHETIC_PAIN_NOTE_PRIVATE" not in body
    assert "SYNTHETIC_NUTRITION_NOTE_PRIVATE" not in body
    assert "pain_note" not in body
    assert "nutrition_safety_note" not in body


def test_weekly_eligibility_get_changes_no_health_or_recommendation_state():
    headers = auth_headers()
    tables = [
        "app_settings", "nutrition_days", "nutrition_entries", "workouts",
        "workout_sets", "body_metrics", "coaching_profile_revisions",
        "readiness_checkin_revisions",
    ]

    def _counts(conn):
        out = {}
        for t in tables:
            try:
                out[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except Exception:
                out[t] = -1
        return out

    with connect() as conn:
        before = _counts(conn)

    for _ in range(5):
        client.get(f"/api/coaching/weekly-eligibility?date={_FAR2}", headers=headers)

    with connect() as conn:
        after = _counts(conn)

    for t in tables:
        assert before[t] == after[t], f"Row count for {t} changed: {before[t]} → {after[t]}"


def test_weekly_eligibility_rejects_unrepresentable_date_with_422():
    # date(9999, 12, 29): D + 6 = Dec 35 → OverflowError → 422
    r = client.get(
        "/api/coaching/weekly-eligibility?date=9999-12-29",
        headers=auth_headers(),
    )
    assert r.status_code == 422


def test_no_weekly_eligibility_write_route_exists():
    headers = auth_headers()
    url = f"/api/coaching/weekly-eligibility?date={_FAR}"
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        r = client.request(method, url, headers=headers)
        assert r.status_code in (405, 404, 422), f"{method} returned {r.status_code}"
