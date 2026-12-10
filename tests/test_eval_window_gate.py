"""TDD — evaluation-window / unresolved-decision abstention gate (issue #50 Release 1).

Gap closed: when a prior week's training recommendation exists but has no
decision yet (or is still within its 7-day evaluation window), the engine
must abstain rather than generate another recommendation.

Strict TDD order: every test here was written before the implementation.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest

from app import coaching_eligibility as ce
from app import coaching_profile as cp
from app import weekly_training_recommendation as wtr

# 2099-06-02 is a Monday (verified by calendar arithmetic).
ANCHOR = date(2099, 6, 2)
PRIOR_ANCHOR = ANCHOR - timedelta(days=7)  # 2099-05-26, prior Monday


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _profile(**over):
    base = {
        "id": 1, "request_id": "req-eval-01", "effective_date": "2080-01-01",
        "primary_goal": "hypertrophy", "timeline_kind": "ongoing", "target_date": None,
        "training_age_months": 36, "available_days_per_week": 4,
        "session_duration_minutes": 60, "equipment_json": '["barbell"]',
        "exercise_preferences_json": "[]", "constraints_json": "[]",
        "weight_direction": "maintain", "pain_injury_status": "none",
        "pain_injury_note": "", "nutrition_safety_status": "no_concern",
        "nutrition_safety_note": "", "source": "user",
        "created_at": "2080-01-01T00:00:00",
    }
    base.update(over)
    return cp.row_to_profile(base)


def _full_eligibility():
    """Full training eligibility: 6 workouts, 14-day span, 7 readiness days."""
    baseline_start = ANCHOR - timedelta(days=21)
    workout_dates = [
        (baseline_start + timedelta(days=d)).isoformat()
        for d in [0, 2, 5, 7, 10, 14]
    ]
    readiness_values = [
        {
            "revision_id": i + 1, "request_id": f"eval-r{i}",
            "date": (baseline_start + timedelta(days=i)).isoformat(),
            "sleep_quality": 3, "energy": 3, "soreness": 2,
            "hunger": None, "stress": None, "pain_status": None, "pain_note": "",
            "available_time_minutes": None, "intent": None,
            "source": "user_manual", "created_at": "",
        }
        for i in range(7)
    ]
    weight_dates = [
        (baseline_start + timedelta(days=d)).isoformat()
        for d in [0, 4, 8, 14]
    ]
    nutrition_dates = [
        (baseline_start + timedelta(days=d)).isoformat()
        for d in range(14)
    ]
    return ce.build_weekly_eligibility(
        as_of=ANCHOR, profile=_profile(), exact_readiness=None,
        training_dates=workout_dates, readiness_values=readiness_values,
        nutrition_dates=nutrition_dates, weight_dates=weight_dates,
    )


def _build(latest=None, active_heads=None):
    """Build a recommendation at ANCHOR with full eligibility and no pain."""
    elig = _full_eligibility()
    baseline_start = ANCHOR - timedelta(days=21)
    training_dates = [
        (baseline_start + timedelta(days=d)).isoformat()
        for d in [0, 2, 5, 7, 10, 14]
    ]
    return wtr.build_training_recommendation(
        anchor=ANCHOR,
        eligibility=elig,
        profile=_profile(),
        readiness_pain_in_recent_week=False,
        training_dates_baseline=training_dates,
        soreness_recent=None,
        soreness_prior=None,
        energy_recent=None,
        energy_prior=None,
        recent_intents=[],
        latest_training_recommendation=latest,
        active_training_recommendations=active_heads,
    )


# --------------------------------------------------------------------------- #
# RED — the gap: these tests fail before the gate is implemented
# --------------------------------------------------------------------------- #

def test_undecided_prior_recommendation_causes_abstention():
    """An undecided prior training recommendation blocks a new one (decision loop not closed)."""
    result = _build(latest={"as_of_date": PRIOR_ANCHOR.isoformat(), "decided": False})
    assert result["state"] == "abstained"
    assert wtr.REASON_PRIOR_DECISION_PENDING in result["abstention_reasons"]


def test_decided_prior_within_evaluation_window_causes_abstention():
    """A decided prior rec that is still within its 7-day evaluation window also blocks."""
    # Prior anchor 3 days before current anchor (not a realistic scenario but verifies the window).
    # anchor - 3 < anchor - 3 + 7 = anchor + 4, so it IS within the evaluation window.
    recent_prior = ANCHOR - timedelta(days=3)
    result = _build(latest={"as_of_date": recent_prior.isoformat(), "decided": True})
    assert result["state"] == "abstained"
    assert wtr.REASON_EVALUATION_WINDOW_OPEN in result["abstention_reasons"]


def test_decided_prior_outside_evaluation_window_does_not_block():
    """A decided prior rec whose evaluation window has fully elapsed does not block."""
    # OUTCOME_WINDOW_DAYS = 7. Prior anchor exactly at ANCHOR - 7 → evaluable_on = ANCHOR.
    # anchor >= evaluable_on → window closed → gate passes.
    result = _build(latest={"as_of_date": PRIOR_ANCHOR.isoformat(), "decided": True})
    assert result["state"] == "available"
    assert wtr.REASON_PRIOR_DECISION_PENDING not in (result.get("abstention_reasons") or [])
    assert wtr.REASON_EVALUATION_WINDOW_OPEN not in (result.get("abstention_reasons") or [])


def test_no_prior_recommendation_does_not_block():
    """When there is no prior training recommendation, the gate is a no-op."""
    result = _build(latest=None)
    assert result["state"] == "available"


def test_unparseable_prior_date_fails_closed():
    """An unparseable stored date fails closed (treated as pending decision)."""
    result = _build(latest={"as_of_date": "not-a-date", "decided": False})
    assert result["state"] == "abstained"
    assert wtr.REASON_PRIOR_DECISION_PENDING in result["abstention_reasons"]


def test_resolved_head_missing_as_of_date_fails_closed():
    """A resolved current head with no date is unsafe to evaluate and stays pending."""
    result = _build(active_heads=[{"as_of_date": None, "decision": "keep", "decided": True}])
    assert result["state"] == "abstained"
    assert wtr.REASON_PRIOR_DECISION_PENDING in result["abstention_reasons"]


def test_resolved_head_malformed_as_of_date_fails_closed():
    """A resolved current head with a malformed date fails closed instead of passing."""
    result = _build(active_heads=[{"as_of_date": "not-a-date", "decision": "keep", "decided": True}])
    assert result["state"] == "abstained"
    assert wtr.REASON_PRIOR_DECISION_PENDING in result["abstention_reasons"]


def test_resolved_head_max_as_of_date_is_overflow_safe_and_blocks():
    """A schema-valid max date must not overflow while checking the open window."""
    result = _build(active_heads=[{"as_of_date": "9999-12-31", "decision": "keep", "decided": True}])
    assert result["state"] == "abstained"
    assert wtr.REASON_EVALUATION_WINDOW_OPEN in result["abstention_reasons"]


def test_reason_constants_are_defined():
    """Stable machine codes exist so the API contract is inspectable."""
    assert hasattr(wtr, "REASON_PRIOR_DECISION_PENDING")
    assert hasattr(wtr, "REASON_EVALUATION_WINDOW_OPEN")
    assert isinstance(wtr.REASON_PRIOR_DECISION_PENDING, str)
    assert isinstance(wtr.REASON_EVALUATION_WINDOW_OPEN, str)
    assert wtr.GENERATION_GATE_POLICY_ID == "hosweekly-training-generation-gates"
    assert wtr.GENERATION_GATE_POLICY_VERSION == "1.0.0"


# --------------------------------------------------------------------------- #
# Integration tests (DB reader + API endpoint)
# --------------------------------------------------------------------------- #

import uuid as _uuid

from fastapi.testclient import TestClient as _TestClient
from app.db import connect as _connect, init_db as _init_db
from app import main as _main
from app.main import _find_latest_prior_training_recommendation as _find_prior
from test_api import auth_headers as _auth_headers, client as _client

_client_no_raise = _TestClient(_main.app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _isolate_integration_rows():
    """Keep this module's intentionally old rows out of the shared API test DB."""
    def clean():
        _init_db()
        with _connect() as conn:
            # Test teardown is the sole deliberate bypass of production
            # append-only history. Recreate the guard immediately afterwards.
            conn.execute("DROP TRIGGER IF EXISTS trg_followthrough_no_delete")
            conn.execute(
                "DELETE FROM recommendation_followthrough_revisions "
                "WHERE recommendation_revision_id IN "
                "(SELECT id FROM recommendation_revisions "
                " WHERE as_of_date BETWEEN '2010-01-01' AND '2011-04-01'"
                "    OR request_id LIKE 'int-raw-%')"
            )
            conn.execute(
                "DELETE FROM recommendation_decision_revisions WHERE recommendation_revision_id IN "
                "(SELECT id FROM recommendation_revisions "
                " WHERE as_of_date BETWEEN '2010-01-01' AND '2011-04-01'"
                "    OR request_id LIKE 'int-raw-%')"
            )
            conn.execute(
                "DELETE FROM recommendation_revisions "
                "WHERE as_of_date BETWEEN '2010-01-01' AND '2011-04-01'"
                "   OR request_id LIKE 'int-raw-%'"
            )
            conn.execute(
                "DELETE FROM workout_sets WHERE workout_id IN "
                "(SELECT id FROM workouts WHERE title = 'Int gate test')"
            )
            conn.execute("DELETE FROM workouts WHERE title = 'Int gate test'")
            conn.execute("DELETE FROM readiness_checkin_revisions WHERE request_id LIKE 'int-rd-%'")
            conn.execute("DELETE FROM coaching_profile_revisions WHERE request_id LIKE 'int-prf-%'")
            conn.execute("DELETE FROM body_metrics WHERE date BETWEEN '2009-01-01' AND '2011-03-01'")
            conn.execute("DELETE FROM nutrition_days WHERE date BETWEEN '2009-01-01' AND '2011-03-01'")
        _init_db()

    clean()
    yield
    clean()


# Integration anchors — old dates isolated from all other test anchors while
# still satisfying the endpoint's no-future-date contract.
# All Mondays (ANCHOR is known Monday; each is an exact-week multiple from it).
_IA_DB2 = wtr.monday_anchor(date(2010, 2, 7))       # DB reader: undecided within window
_IA_DB3 = wtr.monday_anchor(date(2010, 3, 7))       # DB reader: decided within window
_IA_DB4 = wtr.monday_anchor(date(2010, 4, 7))       # DB reader: general domain
_IA_EP_UND = wtr.monday_anchor(date(2010, 8, 4))    # endpoint: undecided within window
_IA_EP_OLD = wtr.monday_anchor(date(2010, 5, 7))    # endpoint: old undecided
_IA_EP_BND = wtr.monday_anchor(date(2010, 9, 1))    # endpoint: decided at exact boundary
_IA_EP_IDP = wtr.monday_anchor(date(2010, 10, 6))   # endpoint: same-week idempotency
_IA_EP_CC = wtr.monday_anchor(date(2010, 11, 3))    # endpoint: cache-control on 409
_IA_EP_GWF = wtr.monday_anchor(date(2011, 1, 7))    # endpoint: GET write-free
_IA_EP_BACKDATE = wtr.monday_anchor(date(2010, 12, 1))  # endpoint: backdated bypass
_IA_EP_NUTR = wtr.monday_anchor(date(2010, 6, 2))   # endpoint: nutrition-domain prior
_IA_DB_OTHER = wtr.monday_anchor(date(2010, 7, 7))  # DB reader: decision on another row
_IA_EP_GETR = wtr.monday_anchor(date(2011, 2, 2))   # endpoint: GET names the gate
_IA_EP_DISCUSS = wtr.monday_anchor(date(2011, 2, 23))  # endpoint: current discuss state
_IA_EP_CHAIN = wtr.monday_anchor(date(2011, 3, 7))  # endpoint: correction chain
_IA_EP_BACKDATED_DECIDED = wtr.monday_anchor(date(2010, 3, 29))  # endpoint: newer decided open
_IA_EP_RACE_A = wtr.monday_anchor(date(2011, 1, 24))  # endpoint: concurrent POST A
_IA_EP_RACE_B = wtr.monday_anchor(date(2011, 1, 31))  # endpoint: concurrent POST B
_IA_EP_MAX_HEAD = wtr.monday_anchor(date(2011, 3, 28))  # endpoint: max-date head

_INT_WORKOUT = "INSERT INTO workouts (date, title) VALUES (?, 'Int gate test')"
_INT_SET = (
    "INSERT INTO workout_sets (workout_id, exercise, set_index, reps, weight_kg) "
    "VALUES (?, 'Squat', 1, 5, 80.0)"
)


def _seed_int(conn, anchor: date) -> None:
    """Full-eligibility seed for integration endpoint tests."""
    bs = anchor - timedelta(days=21)
    conn.execute(
        "INSERT OR IGNORE INTO coaching_profile_revisions "
        "(request_id, effective_date, primary_goal, timeline_kind, training_age_months, "
        "available_days_per_week, session_duration_minutes, equipment_json, "
        "exercise_preferences_json, constraints_json, weight_direction, "
        "pain_injury_status, nutrition_safety_status, source) "
        "VALUES (?, ?, 'strength', 'ongoing', 24, 4, 60, '[]', '[]', '[]', 'maintain', 'none', 'no_concern', 'user')",
        (f"int-prf-{anchor}", (anchor - timedelta(days=30)).isoformat()),
    )
    for d in [0, 2, 5, 7, 10, 14]:
        cur = conn.execute(_INT_WORKOUT, ((bs + timedelta(days=d)).isoformat(),))
        conn.execute(_INT_SET, (cur.lastrowid,))
    for i in range(7):
        conn.execute(
            "INSERT OR IGNORE INTO readiness_checkin_revisions "
            "(date, request_id, sleep_quality, energy, soreness, source) "
            "VALUES (?, ?, 3, 3, 2, 'user_manual')",
            ((bs + timedelta(days=i)).isoformat(), f"int-rd-{anchor}-{i}"),
        )
    for d in [0, 5, 10, 14]:
        conn.execute(
            "INSERT OR IGNORE INTO body_metrics (date, weight_kg) VALUES (?, 80.0)",
            ((bs + timedelta(days=d)).isoformat(),),
        )
    for i in range(14):
        conn.execute(
            "INSERT OR IGNORE INTO nutrition_days (date, calories, protein_g) VALUES (?, 2000.0, 150.0)",
            ((bs + timedelta(days=i)).isoformat(),),
        )
    rs, _ = wtr.recent_week_window(anchor)
    for i in range(4):
        cur = conn.execute(_INT_WORKOUT, ((rs + timedelta(days=i)).isoformat(),))
        conn.execute(_INT_SET, (cur.lastrowid,))


def _raw_rec(
    conn,
    anchor: date,
    domain: str = "training",
    *,
    supersedes_recommendation_revision_id: int | None = None,
) -> int:
    """Insert minimal undecided recommendation revision. Returns row id."""
    cur = conn.execute(
        "INSERT INTO recommendation_revisions "
        "(request_id, as_of_date, domain, observation_json, recommendation_json, "
        "evidence_json, policy_id, policy_version, supersedes_recommendation_revision_id) "
        "VALUES (?, ?, ?, '{}', '{}', '{}', 'hosweekly-training-1', '1.0.0', ?)",
        (
            f"int-raw-{anchor}-{_uuid.uuid4().hex[:8]}",
            anchor.isoformat(),
            domain,
            supersedes_recommendation_revision_id,
        ),
    )
    return cur.lastrowid


def _decide_rec(conn, rev_id: int, decision: str = "keep") -> int:
    conn.execute(
        "INSERT INTO recommendation_decision_revisions "
        "(request_id, recommendation_revision_id, decision) VALUES (?, ?, ?)",
        (f"int-dec-{_uuid.uuid4().hex[:8]}", rev_id, decision),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


# --- DB reader ---

def test_db_reader_missing_schema_returns_none():
    """DB reader on a bare connection (no schema) returns None — gate passes."""
    import sqlite3 as _sl3
    raw = _sl3.connect(":memory:")
    raw.row_factory = _sl3.Row
    try:
        assert _find_prior(raw, date(2099, 1, 1)) is None
    finally:
        raw.close()


def test_db_reader_undecided_within_window_found_as_pending():
    """Undecided rec 7d prior (at window boundary) is found and reported pending."""
    _init_db()
    anchor = _IA_DB2
    with _connect() as conn:
        _raw_rec(conn, anchor - timedelta(days=7))
        result = _find_prior(conn, anchor)
    assert result is not None and result["decided"] is False


def test_db_reader_decided_within_window_found_as_decided():
    """Decided rec 7d prior is found and reported decided=True."""
    _init_db()
    anchor = _IA_DB3
    with _connect() as conn:
        rev_id = _raw_rec(conn, anchor - timedelta(days=7))
        _decide_rec(conn, rev_id)
        result = _find_prior(conn, anchor)
    assert result is not None and result["decided"] is True


def test_db_reader_latest_discuss_decision_is_still_pending():
    """A current discuss decision is explicitly undecided, not a resolved state."""
    _init_db()
    anchor = _IA_EP_DISCUSS
    with _connect() as conn:
        rev_id = _raw_rec(conn, anchor - timedelta(days=14))
        _decide_rec(conn, rev_id, "accept")
        _decide_rec(conn, rev_id, "discuss")
        result = _find_prior(conn, anchor)
    assert result is not None
    assert result["decided"] is False


def test_db_reader_general_domain_prior_is_found():
    """General-domain rec within window is found (training lane checks both domains)."""
    _init_db()
    anchor = _IA_DB4
    with _connect() as conn:
        _raw_rec(conn, anchor - timedelta(days=7), domain="general")
        result = _find_prior(conn, anchor)
    assert result is not None and result["decided"] is False


# --- Endpoint ---

def test_endpoint_undecided_prior_within_window_returns_409():
    """Undecided prior within window → POST 409 with prior_decision_pending reason."""
    _init_db()
    anchor = _IA_EP_UND
    with _connect() as conn:
        _raw_rec(conn, anchor - timedelta(days=7))
    headers = _auth_headers()
    r = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 409
    reasons = r.json()["detail"]["abstention_reasons"]
    assert wtr.REASON_PRIOR_DECISION_PENDING in reasons


def test_endpoint_old_undecided_prior_still_blocks_generation():
    """An unresolved decision blocks even after its evaluation window elapsed."""
    _init_db()
    anchor = _IA_EP_OLD
    with _connect() as conn:
        _raw_rec(conn, anchor - timedelta(days=14))
        _seed_int(conn, anchor)
    headers = _auth_headers()
    r = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 409
    assert wtr.REASON_PRIOR_DECISION_PENDING in r.json()["detail"]["abstention_reasons"]


def test_endpoint_current_discuss_blocks_until_resolving_decision_and_window_closed():
    """Latest discuss blocks indefinitely; a later resolving decision permits only after window close."""
    _init_db()
    anchor = _IA_EP_DISCUSS
    recent_non_monday_prior = anchor - timedelta(days=3)
    with _connect() as conn:
        rev_id = _raw_rec(conn, recent_non_monday_prior)
        first = _decide_rec(conn, rev_id, "discuss")
        _seed_int(conn, anchor)
    blocked = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert blocked.status_code == 409
    assert wtr.REASON_PRIOR_DECISION_PENDING in blocked.json()["detail"]["abstention_reasons"]

    with _connect() as conn:
        conn.execute(
            "INSERT INTO recommendation_decision_revisions "
            "(request_id, recommendation_revision_id, decision, supersedes_decision_revision_id) "
            "VALUES (?, ?, 'keep', ?)",
            (f"int-dec-{_uuid.uuid4().hex[:8]}", rev_id, first),
        )
    still_open = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert still_open.status_code == 409
    assert wtr.REASON_PRIOR_DECISION_PENDING not in still_open.json()["detail"]["abstention_reasons"]
    assert wtr.REASON_EVALUATION_WINDOW_OPEN in still_open.json()["detail"]["abstention_reasons"]

    later_anchor = anchor + timedelta(days=7)
    with _connect() as conn:
        _seed_int(conn, later_anchor)
    allowed = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": later_anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert allowed.status_code == 200, allowed.json()
    assert allowed.json()["state"] == "stored"


def test_endpoint_decided_prior_at_exact_boundary_allows_generation():
    """Decided prior at anchor-7 (evaluable_on==anchor, window closed) allows new POST."""
    _init_db()
    anchor = _IA_EP_BND
    with _connect() as conn:
        rev_id = _raw_rec(conn, anchor - timedelta(days=7))
        _decide_rec(conn, rev_id)
        _seed_int(conn, anchor)
    headers = _auth_headers()
    r = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 200, f"Expected 200 at boundary; got {r.status_code}: {r.json()}"
    assert r.json()["state"] == "stored"


def test_endpoint_same_week_idempotent_bypasses_gate():
    """A same-week stored row returns unchanged without re-evaluating the gate."""
    _init_db()
    anchor = _IA_EP_IDP
    with _connect() as conn:
        revision_id = _raw_rec(conn, anchor)
        conn.execute(
            "UPDATE recommendation_revisions SET request_id = ? WHERE id = ?",
            (wtr.request_key(anchor), revision_id),
        )
    response = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert response.status_code == 200
    assert response.json()["recommendation_revision_id"] == revision_id
    assert response.json()["policy_version"] == "1.0.0"


def test_endpoint_abstained_409_has_private_no_store():
    """Abstained 409 response carries Cache-Control: no-store, private."""
    _init_db()
    anchor = _IA_EP_CC
    with _connect() as conn:
        _raw_rec(conn, anchor - timedelta(days=7))
    headers = _auth_headers()
    r = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert wtr.REASON_PRIOR_DECISION_PENDING in detail["abstention_reasons"]
    assert detail["generation_gate_policy"] == {
        "id": wtr.GENERATION_GATE_POLICY_ID,
        "version": wtr.GENERATION_GATE_POLICY_VERSION,
    }
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc and "private" in cc


def test_backdated_anchor_cannot_bypass_pending_decision():
    """An earlier anchor must not slip past an unresolved LATER recommendation.

    The gate exists so at most one undecided proposal is outstanding. The
    latest-strictly-prior lookup alone lets a caller pick an older ``date`` and
    generate a second undecided proposal, defeating the invariant.
    """
    _init_db()
    anchor = _IA_EP_BACKDATE
    later_undecided = anchor + timedelta(days=14)
    with _connect() as conn:
        _raw_rec(conn, later_undecided)
        _seed_int(conn, anchor)
        before = conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0]
    r = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 409, f"backdated bypass stored a second proposal: {r.json()}"
    assert wtr.REASON_PRIOR_DECISION_PENDING in r.json()["detail"]["abstention_reasons"]
    with _connect() as conn:
        after = conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0]
    assert after == before


def test_backdated_anchor_blocked_by_newer_decided_head_with_open_window():
    """A backdated request is blocked by a later current head whose evaluation window is open."""
    _init_db()
    anchor = _IA_EP_BACKDATED_DECIDED
    later_non_monday = anchor + timedelta(days=3)
    with _connect() as conn:
        later_id = _raw_rec(conn, later_non_monday)
        _decide_rec(conn, later_id, "keep")
        _seed_int(conn, anchor)
        before = conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0]
    response = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert response.status_code == 409, response.json()
    reasons = response.json()["detail"]["abstention_reasons"]
    assert wtr.REASON_EVALUATION_WINDOW_OPEN in reasons
    with _connect() as conn:
        after = conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0]
    assert after == before


def test_endpoint_resolved_max_date_current_head_safely_abstains_without_500():
    """A schema-valid max-date current head must abstain instead of overflowing."""
    _init_db()
    anchor = _IA_EP_MAX_HEAD
    with _connect() as conn:
        head_id = _raw_rec(conn, date(9999, 12, 31), domain="general")
        _decide_rec(conn, head_id, "keep")
        _seed_int(conn, anchor)
    login = _client_no_raise.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert login.status_code == 200
    response = _client_no_raise.get(
        f"/api/coaching/weekly-recommendation?date={anchor.isoformat()}",
    )
    assert response.status_code == 200
    cc = response.headers.get("cache-control", "")
    assert "no-store" in cc and "private" in cc
    body = response.json()
    assert body["state"] == "abstained"
    assert wtr.REASON_EVALUATION_WINDOW_OPEN in body["abstention_reasons"]
    assert body["generation_gate_policy"] == {
        "id": wtr.GENERATION_GATE_POLICY_ID,
        "version": wtr.GENERATION_GATE_POLICY_VERSION,
    }


def test_current_correction_head_governs_over_corrected_original_chain():
    """Superseded originals are immutable history; only the current correction head gates."""
    _init_db()
    anchor = _IA_EP_CHAIN
    with _connect() as conn:
        original = _raw_rec(conn, anchor - timedelta(days=21))
        correction = _raw_rec(
            conn,
            anchor - timedelta(days=14),
            supersedes_recommendation_revision_id=original,
        )
        current_head = _raw_rec(
            conn,
            anchor - timedelta(days=14),
            supersedes_recommendation_revision_id=correction,
        )
        _decide_rec(conn, correction, "accept")
        _decide_rec(conn, current_head, "discuss")
        _seed_int(conn, anchor)

    blocked = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert blocked.status_code == 409
    assert wtr.REASON_PRIOR_DECISION_PENDING in blocked.json()["detail"]["abstention_reasons"]

    with _connect() as conn:
        _decide_rec(conn, current_head, "keep")
    allowed = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert allowed.status_code == 200, allowed.json()
    assert allowed.json()["state"] == "stored"


def test_concurrent_different_anchor_posts_cannot_create_two_unresolved_proposals(monkeypatch):
    """The full generation gate is rechecked under the write transaction that inserts."""
    _init_db()
    anchors = (_IA_EP_RACE_A, _IA_EP_RACE_B)
    with _connect() as conn:
        for anchor in anchors:
            _seed_int(conn, anchor)
        before = conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0]

    original_compute = _main._build_weekly_rec_compute_result
    barrier = threading.Barrier(2)
    barrier_calls = 0
    barrier_lock = threading.Lock()

    def synchronized_compute(conn, anchor):
        result = original_compute(conn, anchor)
        nonlocal barrier_calls
        with barrier_lock:
            barrier_calls += 1
            should_wait = barrier_calls <= 2
        if should_wait:
            barrier.wait(timeout=10)
        return result

    monkeypatch.setattr(_main, "_build_weekly_rec_compute_result", synchronized_compute)

    # One login for both threads, taken before they start. `_client` is a module
    # level TestClient, so its cookie jar is shared: a login inside the worker
    # races the other worker's login, the jar keeps only the newer session
    # cookie, and the older thread then posts that cookie with its own CSRF
    # token and is refused with 403. The second thread never reaches the
    # barrier, so its partner times out and reports 500. The race under test is
    # two simultaneous generation POSTs, not two simultaneous logins.
    headers = _auth_headers()

    def post(anchor: date):
        response = _client.post(
            "/api/coaching/weekly-recommendation",
            headers=headers,
            json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
        )
        return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(post, anchors))

    statuses = sorted(status for status, _ in results)
    assert statuses == [200, 409], results
    conflict_bodies = [body for status, body in results if status == 409]
    assert len(conflict_bodies) == 1
    assert wtr.REASON_PRIOR_DECISION_PENDING in conflict_bodies[0]["detail"]["abstention_reasons"]
    with _connect() as conn:
        after = conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0]
    assert after == before + 1


def test_nutrition_domain_undecided_prior_does_not_block_training():
    """Only the training lane (training/general) governs training generation."""
    _init_db()
    anchor = _IA_EP_NUTR
    with _connect() as conn:
        _raw_rec(conn, anchor - timedelta(days=7), domain="nutrition")
        _seed_int(conn, anchor)
    r = _client.post(
        "/api/coaching/weekly-recommendation",
        headers=_auth_headers(),
        json={"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 200, f"nutrition-domain prior wrongly blocked training: {r.json()}"
    assert r.json()["state"] == "stored"


def test_decision_on_another_recommendation_does_not_mark_prior_decided():
    """A decision belongs to exactly one recommendation revision."""
    _init_db()
    anchor = _IA_DB_OTHER
    with _connect() as conn:
        other_id = _raw_rec(conn, anchor - timedelta(days=21))
        _decide_rec(conn, other_id)
        _raw_rec(conn, anchor - timedelta(days=7))
        result = _find_prior(conn, anchor)
    assert result is not None and result["decided"] is False


def test_get_reports_gate_abstention_reason():
    """The read-only GET names the gate, not merely a generic abstention."""
    _init_db()
    anchor = _IA_EP_GETR
    with _connect() as conn:
        _raw_rec(conn, anchor - timedelta(days=7))
        _seed_int(conn, anchor)
    r = _client.get(
        f"/api/coaching/weekly-recommendation?date={anchor.isoformat()}",
        headers=_auth_headers(),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "abstained"
    assert wtr.REASON_PRIOR_DECISION_PENDING in body["abstention_reasons"]


def test_monday_anchoring_keeps_evaluation_window_closed_for_own_output():
    """Documented reachability: this generator's own rows are Monday-anchored.

    Two distinct Mondays differ by at least EVALUATION_WINDOW_DAYS, so a decided
    prior produced by this endpoint can never leave the window open. The
    evaluation-window branch therefore only constrains training-lane rows stored
    with a non-Monday as-of date through the generic recommendation contract.
    """
    anchor = wtr.monday_anchor(date(2026, 8, 17))
    prior = anchor - timedelta(days=7)
    assert (anchor - prior).days >= wtr.EVALUATION_WINDOW_DAYS
    decided_own_row = _build(latest={"as_of_date": prior.isoformat(), "decided": True})
    assert wtr.REASON_EVALUATION_WINDOW_OPEN not in (
        decided_own_row.get("abstention_reasons") or []
    )
    non_monday = ANCHOR - timedelta(days=3)
    assert non_monday.weekday() != 0
    external = _build(latest={"as_of_date": non_monday.isoformat(), "decided": True})
    assert wtr.REASON_EVALUATION_WINDOW_OPEN in external["abstention_reasons"]


def test_endpoint_get_does_not_write_rows():
    """GET endpoint is strictly read-only: recommendation_revisions count unchanged."""
    _init_db()
    anchor = _IA_EP_GWF
    with _connect() as conn:
        before = conn.execute(
            "SELECT COUNT(*) FROM recommendation_revisions"
        ).fetchone()[0]
    _client.get(
        f"/api/coaching/weekly-recommendation?date={anchor.isoformat()}",
        headers=_auth_headers(),
    )
    with _connect() as conn:
        after = conn.execute(
            "SELECT COUNT(*) FROM recommendation_revisions"
        ).fetchone()[0]
    assert after == before
