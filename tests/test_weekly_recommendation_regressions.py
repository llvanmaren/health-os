"""Regression tests for PR #91 Opus review findings (RED phase, issue #29/#50).

Each test is named and numbered by finding. All tests FAIL before the fix
and PASS after. No production code is modified in this file.

Findings:
  F1: available-state payload is flat (rec.recommendation) not nested
  F2: modification payload must be {schema_version:1, summary:text}
  F3: decision must use concurrency_head_decision_revision_id, not always null
  F4: policy-version and abstention 409s must include Cache-Control: no-store
  F5: stored state must include explicit inert disclaimer
  F6: text passed to textContent must NOT go through escapeHtml
  F7: all decision buttons must lock during a request
  F8: Modify must not submit on textarea blur; needs explicit confirm button
  F9: target=0 summary must explicitly state zero and no increase
  F10: normalization ValueError in POST must be guarded (no leaked 500)
      + readiness evidence derivation must encode sample count
"""

from __future__ import annotations

from test_delivery_identity_v110 import assert_content_digest_identity
import re
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.main import app
import app.main as main_module
from app import weekly_training_recommendation as wtr
from app import coaching_eligibility as ce
from app import coaching_profile as cp
from test_api import auth_headers, client
from app.clock import server_today
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

# --------------------------------------------------------------------------- #
# Shared helpers (mirrors test_weekly_training_recommendation.py)
# --------------------------------------------------------------------------- #

ROOT = Path(__file__).resolve().parent.parent
INDEX_DOCUMENT = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT


def _block():
    return INDEX.split("// >>> WEEKLY_RECOMMENDATION", 1)[1].split("// <<< WEEKLY_RECOMMENDATION", 1)[0]


ANCHOR = date(2095, 3, 3)  # far-future Monday for isolation
AS_OF = ANCHOR.isoformat()


@pytest.fixture(autouse=True)
def _isolate_weekly_recommendation_history():
    """Each scenario owns its recommendation/decision history.

    The generation gate intentionally blocks while ANY training-lane
    recommendation is undecided, so rows left behind by other test modules
    sharing this temporary database would otherwise leak into these scenarios.
    """
    def clean():
        init_db()
        with connect() as conn:
            # Test teardown is the sole deliberate bypass of production
            # append-only history. Recreate the guard immediately afterwards.
            conn.execute("DROP TRIGGER IF EXISTS trg_followthrough_no_delete")
            conn.execute("DELETE FROM recommendation_followthrough_revisions")
            conn.execute("DELETE FROM recommendation_decision_revisions")
            conn.execute("DELETE FROM recommendation_revisions")
        init_db()

    clean()
    yield
    clean()


_WORKOUT_INSERT = "INSERT INTO workouts (date, title) VALUES (?, 'Reg test workout')"
_SET_INSERT = "INSERT INTO workout_sets (workout_id, exercise, set_index, reps) VALUES (?, 'Squat', 1, 5)"


def _complete_profile_row(**over):
    base = {
        "id": 199, "request_id": "req-reg-base-01",
        "effective_date": "2080-01-01",
        "primary_goal": "strength_hypertrophy",
        "timeline_kind": "ongoing", "target_date": None,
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
        "created_at": "2080-01-01T00:00:00",
    }
    base.update(over)
    return base


def _profile(**over):
    return cp.row_to_profile(_complete_profile_row(**over))


def _full_eligibility(anchor=ANCHOR):
    baseline_start = anchor - timedelta(days=21)
    workout_dates = [(baseline_start + timedelta(days=d)).isoformat() for d in [0, 2, 5, 7, 10, 14]]
    readiness_dates = [(baseline_start + timedelta(days=d)).isoformat() for d in range(7)]
    readiness_values = [
        {
            "revision_id": i + 1, "request_id": f"r{i}",
            "date": readiness_dates[i],
            "sleep_quality": 3, "energy": 3, "soreness": 2,
            "hunger": None, "stress": None,
            "pain_status": None, "pain_note": "",
            "available_time_minutes": None, "intent": None,
            "source": "user_manual", "created_at": "",
        }
        for i in range(7)
    ]
    return ce.build_weekly_eligibility(
        as_of=anchor,
        profile=_profile(),
        exact_readiness=None,
        training_dates=workout_dates,
        readiness_values=readiness_values,
        nutrition_dates=[(baseline_start + timedelta(days=d)).isoformat() for d in range(14)],
        weight_dates=[(baseline_start + timedelta(days=d)).isoformat() for d in [0, 4, 8, 14]],
    )


def _seed_all(conn, anchor):
    baseline_start = anchor - timedelta(days=21)
    key = f"profile-reg-{anchor.isoformat()}"
    conn.execute(
        "INSERT OR IGNORE INTO coaching_profile_revisions "
        "(request_id, effective_date, primary_goal, timeline_kind, training_age_months, "
        "available_days_per_week, session_duration_minutes, equipment_json, "
        "exercise_preferences_json, constraints_json, weight_direction, "
        "pain_injury_status, nutrition_safety_status, source) "
        "VALUES (?, ?, 'strength', 'ongoing', 24, 4, 60, '[]', '[]', '[]', 'maintain', 'none', 'no_concern', 'user')",
        (key, (anchor - timedelta(days=30)).isoformat()),
    )
    for d in [0, 2, 5, 7, 10, 14]:
        cur = conn.execute(_WORKOUT_INSERT, ((baseline_start + timedelta(days=d)).isoformat(),))
        conn.execute(_SET_INSERT, (cur.lastrowid,))
    for i in range(7):
        d = (baseline_start + timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT OR IGNORE INTO readiness_checkin_revisions "
            "(date, request_id, sleep_quality, energy, soreness, pain_status, source) "
            "VALUES (?, ?, 3, 3, 2, NULL, 'user_manual')",
            (d, f"reg-read-{anchor.isoformat()}-{i:04d}"),
        )
    for i in [0, 5, 10, 14]:
        conn.execute(
            "INSERT OR IGNORE INTO body_metrics (date, weight_kg) VALUES (?, ?)",
            ((baseline_start + timedelta(days=i)).isoformat(), 80.0),
        )
    for i in range(14):
        conn.execute(
            "INSERT OR IGNORE INTO nutrition_days (date, calories, protein_g) VALUES (?, ?, ?)",
            ((baseline_start + timedelta(days=i)).isoformat(), 2000.0, 150.0),
        )
    recent_start, _ = wtr.recent_week_window(anchor)
    for i in range(4):
        cur = conn.execute(_WORKOUT_INSERT, ((recent_start + timedelta(days=i)).isoformat(),))
        conn.execute(_SET_INSERT, (cur.lastrowid,))


# --------------------------------------------------------------------------- #
# F4: Policy-version mismatch 409 must have Cache-Control: no-store, private
# --------------------------------------------------------------------------- #

REG_DATE_F4A = date(2019, 4, 15)  # isolated past date; future dates now 400 before policy check


def test_f4_policy_version_mismatch_409_has_no_store_header():
    """Finding 4: wrong policy version → 409 with Cache-Control: no-store, private."""
    init_db()
    headers = auth_headers()
    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": REG_DATE_F4A.isoformat(), "expected_policy_version": "0.9.0"},
    )
    assert r.status_code == 409
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc.lower(), (
        f"Policy-version 409 is missing Cache-Control: no-store. Got: {cc!r}"
    )


# --------------------------------------------------------------------------- #
# F4: Abstention 409 must have Cache-Control: no-store, private
# --------------------------------------------------------------------------- #

REG_DATE_F4B = date(2019, 5, 20)  # isolated; no eligibility data


def test_f4_abstention_409_has_no_store_header():
    """Finding 4: engine abstains → 409 with Cache-Control: no-store, private."""
    init_db()
    headers = auth_headers()
    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": REG_DATE_F4B.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 409
    detail = r.json().get("detail", {})
    assert detail.get("state") == "abstained", f"Expected abstained detail, got: {detail}"
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc.lower(), (
        f"Abstention 409 is missing Cache-Control: no-store. Got: {cc!r}"
    )


# --------------------------------------------------------------------------- #
# F9: target=0 summary must explicitly state zero and no increase
# --------------------------------------------------------------------------- #

def test_f9_target_zero_summary_mentions_zero():
    """Finding 9: when available_days_per_week=0 the summary must say zero."""
    elig = _full_eligibility()
    p = _profile(available_days_per_week=0)
    result = wtr.build_training_recommendation(
        anchor=ANCHOR,
        eligibility=elig,
        profile=p,
        readiness_pain_in_recent_week=False,
        training_dates_baseline=[],
        soreness_recent=None,
        soreness_prior=None,
        energy_recent=None,
        energy_prior=None,
        recent_intents=[],
    )
    assert result["state"] == "available"
    assert result["code"] == "training_hold_on_track_target_zero", (
        f"target=0 must produce the target-zero specific code, got: {result['code']!r}"
    )
    rec = result["recommendation"]
    text = rec["summary"].lower() + " " + rec["rationale"].lower()
    assert "0" in text or "zero" in text, (
        f"target=0 copy must mention zero explicitly. "
        f"summary={rec['summary']!r}, rationale={rec['rationale']!r}"
    )


def test_f9_target_zero_no_prescriptive_language():
    """Finding 9: target=0 copy must not imply any increase is proposed."""
    elig = _full_eligibility()
    p = _profile(available_days_per_week=0)
    result = wtr.build_training_recommendation(
        anchor=ANCHOR,
        eligibility=elig,
        profile=p,
        readiness_pain_in_recent_week=False,
        training_dates_baseline=[],
        soreness_recent=None,
        soreness_prior=None,
        energy_recent=None,
        energy_prior=None,
        recent_intents=[],
    )
    rec = result["recommendation"]
    text = (rec["summary"] + " " + rec["rationale"]).lower()
    for bad in ("add a session", "increase frequency", "additional session", "adding one"):
        assert bad not in text, (
            f"target=0 copy must not suggest an increase. Found {bad!r} in: {text!r}"
        )


# --------------------------------------------------------------------------- #
# F10: readiness evidence derivation must encode sample count
# --------------------------------------------------------------------------- #

def test_f10_readiness_evidence_encodes_sample_count():
    """Finding 10: evidence soreness/energy derivation must include sample count."""
    elig = _full_eligibility()
    p = _profile()
    recent_start, recent_end = wtr.recent_week_window(ANCHOR)
    prior_start, prior_end = wtr.prior_week_window(ANCHOR)
    # 3 recent, 2 prior soreness/energy samples
    result = wtr.build_training_recommendation(
        anchor=ANCHOR,
        eligibility=elig,
        profile=p,
        readiness_pain_in_recent_week=False,
        training_dates_baseline=[(recent_start + timedelta(days=i)).isoformat() for i in range(3)],
        soreness_recent=3.0,
        soreness_prior=2.5,
        soreness_recent_n=3,
        soreness_prior_n=2,
        energy_recent=3.0,
        energy_prior=3.5,
        energy_recent_n=3,
        energy_prior_n=2,
        recent_intents=[],
    )
    assert result["state"] == "available"
    ev = {e["signal"]: e for e in result["evidence"]}
    for sig in ("soreness_mean_recent_week", "energy_mean_recent_week"):
        deriv = ev[sig].get("derivation")
        assert deriv is not None, f"{sig} derivation must be set when known"
        # Sample count must be encoded (e.g. "mean_soreness_v1_n3")
        assert re.search(r"_n\d+", deriv), (
            f"{sig} derivation must encode sample count (e.g. _n3). Got: {deriv!r}"
        )


def test_f10_post_endpoint_guards_normalization_error_without_writing(monkeypatch):
    """Finding 10: malformed policy output fails deliberately, privately, and before storage."""
    init_db()
    anchor = wtr.monday_anchor(date(2022, 8, 1))
    with connect() as conn:
        _seed_all(conn, anchor)
        before = conn.execute(
            "SELECT COUNT(*) AS n FROM recommendation_revisions"
        ).fetchone()["n"]

    def reject_observation(*args, **kwargs):
        raise ValueError("synthetic malformed policy output")

    monkeypatch.setattr(
        main_module.recommendation_outcomes,
        "normalize_observation",
        reject_observation,
    )
    response = client.post(
        "/api/coaching/weekly-recommendation",
        headers=auth_headers(),
        json={
            "date": (anchor + timedelta(days=1)).isoformat(),
            "expected_policy_version": wtr.POLICY_VERSION,
        },
    )

    assert response.status_code == 500
    assert response.json()["detail"] == (
        "Internal: recommendation candidate failed validation; nothing was stored."
    )
    assert "no-store" in response.headers.get("cache-control", "").lower()
    with connect() as conn:
        after = conn.execute(
            "SELECT COUNT(*) AS n FROM recommendation_revisions"
        ).fetchone()["n"]
    assert after == before


# --------------------------------------------------------------------------- #
# F1: Available-state payload is flat (rec.recommendation), not nested
# --------------------------------------------------------------------------- #

def test_f1_available_markup_reads_flat_recommendation():
    """Finding 1: weeklyRecAvailableMarkup must not read rec.recommendation.recommendation."""
    block = _block()
    avail_fn = block.split("function weeklyRecAvailableMarkup(", 1)[1].split("\n    function ", 1)[0]
    assert "rec.recommendation.recommendation" not in avail_fn, (
        "weeklyRecAvailableMarkup reads the stored nested shape "
        "(rec.recommendation.recommendation) instead of the flat available shape "
        "(rec.recommendation). Summary/rationale will be blank in the browser."
    )


def test_f1_get_available_payload_shape_is_flat():
    """Finding 1: GET endpoint available state returns flat rec.recommendation."""
    init_db()
    anchor = wtr.monday_anchor(date(2021, 6, 7))
    with connect() as conn:
        _seed_all(conn, anchor)

    headers = auth_headers()
    r = client.get(
        f"/api/coaching/weekly-recommendation?date={(anchor + timedelta(days=1)).isoformat()}",
        headers=headers,
    )
    assert r.status_code == 200
    data = r.json()
    assert data["state"] == "available"
    rec = data.get("recommendation")
    assert rec is not None, "available state must have recommendation"
    assert "summary" in rec, (
        "available state recommendation must be flat ({summary, rationale, ...}), "
        "not nested (rec.recommendation.recommendation)"
    )


# --------------------------------------------------------------------------- #
# F2: Modify modification payload must be {schema_version:1, summary:text}
# --------------------------------------------------------------------------- #

def test_f2_modify_payload_sends_schema_version_and_summary():
    """Finding 2: modification payload must be {schema_version:1, summary:...}."""
    block = _block()
    wire_fn = block.split("function wireWeeklyRecDecisionButtons(", 1)[1].split("\n    function ", 1)[0]
    # Must include schema_version: 1 in the modification object
    assert "schema_version: 1" in wire_fn or '"schema_version":1' in wire_fn or '"schema_version": 1' in wire_fn, (
        "Modify payload must include schema_version: 1 (server requires it)"
    )
    # Must use 'summary' as the text field, not 'note' — search whole wire function
    # (summary lives in submitBtn handler, not the decision==='modify' early-return branch)
    assert "summary" in wire_fn, (
        "Modify payload must use 'summary' field not 'note' — "
        "check wireWeeklyRecDecisionButtons for {schema_version: 1, summary: ...}"
    )


def test_f2_modify_payload_does_not_use_note_field():
    """Finding 2: modification must NOT send {note: text} — server requires {schema_version, summary}."""
    block = _block()
    # The wired PUT body for modify must NOT contain `modification: { note` (shorthand or keyed)
    # Capture the PUT body construction in the modify decision branch.
    # Look for the JSON.stringify body where decision === 'modify' is handled.
    assert re.search(r"modification:\s*\{\s*note", block) is None, (
        "Modify payload sends {note} (shorthand or keyed) — server normalize_modification "
        "requires {schema_version: 1, summary: <text>}. The 422 rejects the request."
    )


# --------------------------------------------------------------------------- #
# F3: Decision must use concurrency_head_decision_revision_id, not always null
# --------------------------------------------------------------------------- #

def test_f3_block_reads_concurrency_head():
    """Finding 3: block must read concurrency_head_decision_revision_id from response."""
    block = _block()
    assert "concurrency_head_decision_revision_id" in block, (
        "UI must read concurrency_head_decision_revision_id to pass correct "
        "expected_decision_revision_id. Always sending null breaks second decisions."
    )


def test_f3_sequential_decisions_succeed():
    """Finding 3: second decision on the same recommendation must succeed (not 409)."""
    init_db()
    anchor = wtr.monday_anchor(date(2020, 7, 6))
    with connect() as conn:
        _seed_all(conn, anchor)

    headers = auth_headers()
    date_str = (anchor + timedelta(days=1)).isoformat()

    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": date_str, "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 200
    post_data = r.json()
    assert post_data["state"] == "stored"
    rev_id = post_data["recommendation_revision_id"]
    head = post_data.get("concurrency_head_decision_revision_id")  # None for fresh

    # First decision: expected_decision_revision_id should be None (no prior decisions)
    r1 = client.put(
        f"/api/coaching/recommendations/{rev_id}/decision",
        headers=headers,
        json={
            "request_id": f"reg-dec1-{uuid.uuid4().hex[:12]}",
            "decision": "keep",
            "reason": "",
            "modification": None,
            "expected_decision_revision_id": head,
        },
    )
    assert r1.status_code == 200, f"First decision failed: {r1.json()}"
    dec1_head = r1.json()["concurrency_head_decision_revision_id"]
    assert dec1_head is not None, "First decision response must include non-null concurrency head"

    # Second decision: MUST use dec1_head (the id of the first decision), not null
    r2 = client.put(
        f"/api/coaching/recommendations/{rev_id}/decision",
        headers=headers,
        json={
            "request_id": f"reg-dec2-{uuid.uuid4().hex[:12]}",
            "decision": "discuss",
            "reason": "",
            "modification": None,
            "expected_decision_revision_id": dec1_head,
        },
    )
    assert r2.status_code == 200, (
        f"Second decision with correct head failed: {r2.json()}. "
        "The UI must use concurrency_head_decision_revision_id, not always null."
    )


# --------------------------------------------------------------------------- #
# F5: Stored state must have explicit inert disclaimer
# --------------------------------------------------------------------------- #

def test_f5_stored_state_has_inert_disclaimer():
    """Finding 5: stored state markup must say decisions record feedback and apply nothing."""
    block = _block()
    stored_fn = block.split("function weeklyRecStoredMarkup(", 1)[1].split("\n    function ", 1)[0]
    # Must say something about decisions being feedback-only / not changing goals
    has_disclaimer = (
        "Nothing here changes" in stored_fn
        or "applies nothing" in stored_fn
        or "only records feedback" in stored_fn
        or "records feedback" in stored_fn
        or "no change" in stored_fn.lower()
    )
    assert has_disclaimer, (
        "weeklyRecStoredMarkup must include a disclaimer stating that "
        "Keep/Approve/Modify/Discuss only record feedback and apply nothing "
        "to goals, templates, workouts, or logs."
    )


def test_f5_approve_inert_disclaimer_explicit():
    """Finding 5: disclaimer must clarify Approve/accept applies nothing."""
    block = _block()
    stored_fn = block.split("function weeklyRecStoredMarkup(", 1)[1].split("\n    function ", 1)[0]
    # Approve maps to accept but must NOT apply anything
    has_clarification = (
        "applies nothing" in stored_fn
        or "apply nothing" in stored_fn
        or "no goals" in stored_fn.lower()
        or "Nothing here changes" in stored_fn
    )
    assert has_clarification, (
        "Stored state must clarify that Approve (→accept) applies nothing"
    )


# --------------------------------------------------------------------------- #
# F6: textContent must receive raw string, not escapeHtml-encoded string
# --------------------------------------------------------------------------- #

def test_f6_status_not_double_escaped():
    """Finding 6: error messages to setWeeklyRecommendationStatus must NOT use escapeHtml."""
    block = _block()
    # Find all lines that call setWeeklyRecommendationStatus with an err.message
    for line in block.split("\n"):
        stripped = line.strip()
        if "setWeeklyRecommendationStatus" in stripped and "err.message" in stripped:
            assert "escapeHtml" not in stripped, (
                f"setWeeklyRecommendationStatus uses textContent (safe), "
                f"so err.message must NOT be escaped with escapeHtml "
                f"(ampersands would show as &amp;). Line: {stripped!r}"
            )


# --------------------------------------------------------------------------- #
# F7: All decision buttons must be disabled during a request
# --------------------------------------------------------------------------- #

def test_f7_all_buttons_locked_during_request():
    """Finding 7: inside the click handler ALL buttons must be disabled before the request."""
    block = _block()
    wire_fn = block.split("function wireWeeklyRecDecisionButtons(", 1)[1].split("\n    function ", 1)[0]
    # The click handler (inside the forEach callback) must disable ALL buttons via
    # querySelectorAll, not only the single `btn` that was clicked.
    # Extract just the click-handler body: the async arrow after btn.addEventListener('click'
    click_body = wire_fn.split("addEventListener('click'", 1)[1].split("});", 1)[0] if "addEventListener('click'" in wire_fn else ""
    has_bulk_disable = (
        "querySelectorAll('[data-decision]')" in click_body
        or 'querySelectorAll("[data-decision]")' in click_body
        or "forEach" in click_body  # e.g. allBtns.forEach(b => { b.disabled = true })
        or "_sendDecision" in click_body  # refactored: helper owns the bulk-disable
    )
    assert has_bulk_disable, (
        "Inside the click handler, ALL [data-decision] buttons must be disabled "
        "(not just the clicked btn). The click handler must either call querySelectorAll "
        "directly or delegate to a helper (_sendDecision) that does so. "
        "Otherwise a second button can fire while the first request is still in flight."
    )
    # Verify that _sendDecision (if used) actually does the bulk disable in the wire function
    wire_fn = block.split("function wireWeeklyRecDecisionButtons(", 1)[1].split("\n    function ", 1)[0]
    if "_sendDecision" in click_body:
        assert "querySelectorAll('[data-decision]')" in wire_fn or 'querySelectorAll("[data-decision]")' in wire_fn, (
            "_sendDecision is called from the click handler but does not itself "
            "disable all [data-decision] buttons via querySelectorAll."
        )


# --------------------------------------------------------------------------- #
# F8: Modify must not submit on textarea blur; needs explicit confirm button
# --------------------------------------------------------------------------- #

def test_f8_blur_does_not_submit():
    """Finding 8: textarea blur must NOT trigger a modification submit."""
    block = _block()
    if "addEventListener('blur'" not in block:
        return  # no blur handler at all — pass (blur removed)
    blur_section = block.split("addEventListener('blur'", 1)[1].split("});", 1)[0]
    assert "api(" not in blur_section, (
        "Textarea blur must NOT call api() to submit the modification. "
        "Submission must require an explicit button click."
    )


def test_f8_modify_has_explicit_confirm_button():
    """Finding 8: modification textarea must have a sibling confirm/submit button."""
    block = _block()
    # The stored state markup must include a submit button for modifications
    stored_fn = block.split("function weeklyRecStoredMarkup(", 1)[1].split("\n    function ", 1)[0]
    has_submit = (
        "weekly-rec-modify-submit" in stored_fn
        or "modify-submit" in stored_fn
        or ("button" in stored_fn.lower() and "submit" in stored_fn.lower() and "modif" in stored_fn.lower())
    )
    assert has_submit, (
        "Stored state must include an explicit modification submit button "
        "so the user can confirm before the PUT is sent."
    )


# --------------------------------------------------------------------------- #
# 430x932 / mobile geometry / CSS
# --------------------------------------------------------------------------- #

STYLES = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")


def test_mobile_decision_row_wraps_at_narrow_viewport():
    """430x932: .weekly-rec-decision-row must flex-wrap so buttons wrap on 430px."""
    assert ".weekly-rec-decision-row" in STYLES, (
        ".weekly-rec-decision-row CSS rule is missing"
    )
    rule = STYLES.split(".weekly-rec-decision-row {", 1)[1].split("}", 1)[0]
    assert "flex-wrap: wrap" in rule, (
        ".weekly-rec-decision-row must use flex-wrap: wrap so decision buttons "
        "wrap rather than overflow on 430px (iPhone 14) screens"
    )


def test_mobile_textarea_width_safe_for_narrow_viewport():
    """430x932: .weekly-rec-modification textarea must be box-sizing:border-box + width:100%."""
    assert ".weekly-rec-modification" in STYLES
    rule = STYLES.split(".weekly-rec-modification {", 1)[1].split("}", 1)[0]
    assert "width: 100%" in rule or "width:100%" in rule, (
        ".weekly-rec-modification must be 100% width for mobile"
    )
    assert "box-sizing: border-box" in rule or "box-sizing:border-box" in rule, (
        ".weekly-rec-modification must use box-sizing:border-box to avoid overflow on 430px"
    )


def test_mobile_weekly_rec_card_has_min_width_zero():
    """430x932: .weekly-rec-card must set min-width:0 so it shrinks inside CSS grid on narrow viewports."""
    assert ".weekly-rec-card" in STYLES
    rule = STYLES.split(".weekly-rec-card {", 1)[1].split("}", 1)[0]
    assert "min-width: 0" in rule or "min-width:0" in rule, (
        ".weekly-rec-card must set min-width:0 (CSS grid shrinkability) for 430px viewports"
    )


# --------------------------------------------------------------------------- #
# Bug 1 (HIGH): textarea not re-enabled after failed PUT
# --------------------------------------------------------------------------- #

def test_b1_send_decision_catch_reenables_textarea():
    """Bug 1: _sendDecision catch block must set textarea.disabled = false after failure."""
    block = _block()
    wire_fn = block.split("function wireWeeklyRecDecisionButtons(", 1)[1].split("\n    function ", 1)[0]
    send_fn = wire_fn.split("async function _sendDecision(", 1)[1] if "async function _sendDecision(" in wire_fn else wire_fn
    catch_body = send_fn.split("} catch (err) {", 1)[1].split("return false;", 1)[0] if "} catch (err) {" in send_fn else ""
    assert "textarea.disabled = false" in catch_body, (
        "_sendDecision catch block must re-enable textarea (textarea.disabled = false). "
        "Currently the textarea stays locked forever after a rejected PUT decision."
    )


# --------------------------------------------------------------------------- #
# Bug 2 (MEDIUM): stale concurrencyHead on 409 — silent head refresh required
# --------------------------------------------------------------------------- #

def test_b2_catch_handles_409_via_silent_head_refresh():
    """Bug 2 (updated): 409 must do a silent head refresh, NOT a full re-render reload.

    Calling loadWeeklyRecommendation on 409 immediately overwrites the conflict
    message with 'Loading recommendation…' and discards any typed Modify note.
    The fix uses _silentRefreshHead which updates headRef.value in-place without
    touching the status or card HTML.
    """
    block = _block()
    wire_fn = block.split("function wireWeeklyRecDecisionButtons(", 1)[1].split("\n    function ", 1)[0]
    send_fn = wire_fn.split("async function _sendDecision(", 1)[1] if "async function _sendDecision(" in wire_fn else wire_fn
    catch_body = send_fn.split("} catch (err) {", 1)[1].split("return false;", 1)[0] if "} catch (err) {" in send_fn else ""
    assert "409" in catch_body, (
        "_sendDecision catch must detect err.status === 409."
    )
    # Must NOT call loadWeeklyRecommendation — that re-renders the card and
    # clobbers the conflict message and any typed Modify note.
    assert "loadWeeklyRecommendation" not in catch_body, (
        "_sendDecision 409 handler must NOT call loadWeeklyRecommendation "
        "(which immediately overwrites the conflict status with 'Loading recommendation…' "
        "and destroys any typed Modify note by re-rendering the card). "
        "Use _silentRefreshHead instead."
    )
    # Must call the silent background refresh that only updates the head reference.
    assert "_silentRefreshHead" in catch_body, (
        "_sendDecision 409 handler must call _silentRefreshHead to silently update "
        "concurrencyHead without re-rendering the card or clobbering the status."
    )


# --------------------------------------------------------------------------- #
# Bug 3 (LOW): blank/whitespace Modify note silently returns with stale status
# --------------------------------------------------------------------------- #

def test_b3_blank_note_submit_shows_feedback():
    """Bug 3: blank modification note submit must show actionable feedback, not silently return."""
    block = _block()
    wire_fn = block.split("function wireWeeklyRecDecisionButtons(", 1)[1].split("\n    function ", 1)[0]
    submit_section = (
        wire_fn.split("submitBtn.addEventListener('click'", 1)[1]
        if "submitBtn.addEventListener('click'" in wire_fn
        else ""
    )
    blank_guard = submit_section.split("if (!note)", 1)[1] if "if (!note)" in submit_section else ""
    has_feedback = "setWeeklyRecommendationStatus" in blank_guard
    assert has_feedback, (
        "When modification note is blank/whitespace, the submit handler must call "
        "setWeeklyRecommendationStatus with actionable feedback before returning. "
        "Currently it silently returns while a stale 'Saved' status remains visible."
    )


# --------------------------------------------------------------------------- #
# Bug 4 (LOW): GET/POST accept arbitrary future dates
# --------------------------------------------------------------------------- #

REG_DATE_FUTURE = server_today() + timedelta(days=8)


def test_b4_get_rejects_future_date():
    """Bug 4: GET /api/coaching/weekly-recommendation must reject future dates with 400."""
    init_db()
    r = client.get(
        f"/api/coaching/weekly-recommendation?date={REG_DATE_FUTURE.isoformat()}",
        headers=auth_headers(),
    )
    assert r.status_code == 400, (
        f"GET with future date must return 400, got {r.status_code}. "
        "Future dates allow a permanently frozen future recommendation."
    )
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc.lower(), (
        f"Future-date 400 must include Cache-Control: no-store. Got: {cc!r}"
    )


def test_b4_post_rejects_future_date():
    """Bug 4: POST /api/coaching/weekly-recommendation must reject future dates with 400."""
    init_db()
    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=auth_headers(),
        json={"date": REG_DATE_FUTURE.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 400, (
        f"POST with future date must return 400, got {r.status_code}. "
        "Future dates allow a permanently frozen future recommendation."
    )
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc.lower(), (
        f"Future-date POST 400 must include Cache-Control: no-store. Got: {cc!r}"
    )


def test_b4_get_accepts_today():
    """Bug 4: GET must accept today's date (must not be rejected as future)."""
    init_db()
    r = client.get(
        f"/api/coaching/weekly-recommendation?date={server_today().isoformat()}",
        headers=auth_headers(),
    )
    assert r.status_code == 200, (
        f"GET with today's date must return 200, got {r.status_code}"
    )


def test_b4_get_accepts_past_date():
    """Bug 4: GET must accept a past date (idempotent read of historical week)."""
    init_db()
    past = (server_today() - timedelta(days=14)).isoformat()
    r = client.get(
        f"/api/coaching/weekly-recommendation?date={past}",
        headers=auth_headers(),
    )
    assert r.status_code == 200, (
        f"GET with past date must return 200, got {r.status_code}"
    )


def test_b4_post_accepts_past_date():
    """Bug 4 (strengthened): POST with past date + seeded eligibility must store the recommendation.

    _seed_all provides a complete eligibility baseline for the given anchor so the
    engine produces a recommendation (not an abstention). The only valid outcome is
    200 state=stored; 409 would mean the seed is broken or eligibility gates changed.
    """
    init_db()
    anchor = wtr.monday_anchor(server_today() - timedelta(days=14))
    with connect() as conn:
        _seed_all(conn, anchor)
    past = (anchor + timedelta(days=1)).isoformat()
    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=auth_headers(),
        json={"date": past, "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 200, (
        f"POST with seeded past date must store the recommendation (200), got {r.status_code}. "
        "If _seed_all provides full eligibility, abstention (409) is a seed or eligibility bug."
    )
    data = r.json()
    assert data.get("state") == "stored", (
        f"Past-date POST with full eligibility must return state=stored, got: {data.get('state')!r}"
    )


# --------------------------------------------------------------------------- #
# Bug 6: PWA v52 cache-reference coherence in weekly-recommendation regression suite
# --------------------------------------------------------------------------- #

SERVICE_WORKER = (ROOT / "app" / "static" / "service-worker.js").read_text(encoding="utf-8")


def test_v51_pwa_cache_coherence():
    """Bug 6: all three v52 cache references must be coherent across index.html and service-worker.js."""
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER, (
        f"service-worker.js CACHE_NAME must be personal-health-os-v{SHELL_VERSION}"
    )
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER, (
        f"service-worker.js precache list must include styles.css?v={SHELL_VERSION}"
    )
    assert_content_digest_identity()
    assert "personal-health-os-v44" not in SERVICE_WORKER, (
        "v44 cache key must be gone from service-worker.js"
    )
    assert "v=44" not in SERVICE_WORKER and "v=44" not in INDEX, (
        "v=44 stylesheet reference must be gone from both files"
    )


# --------------------------------------------------------------------------- #
# Blocker 2: Cache-Control: no-store, private on 401 (anonymous GET) and
# 403 (missing-CSRF POST) for /api/coaching/weekly-recommendation.
# The middleware path check must cover this prefix, not only /api/coaching/recommendations.
# --------------------------------------------------------------------------- #

def test_blocker2_anonymous_get_401_has_no_store():
    """Blocker 2: anonymous GET /api/coaching/weekly-recommendation 401 must have no-store header."""
    from fastapi.testclient import TestClient
    from app.main import app as _app
    anon = TestClient(_app)  # fresh client — no session cookie
    r = anon.get("/api/coaching/weekly-recommendation?date=2090-01-07")
    assert r.status_code == 401, (
        f"Anonymous GET must return 401, got {r.status_code}"
    )
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc.lower(), (
        f"Anonymous 401 on /api/coaching/weekly-recommendation must include "
        f"Cache-Control: no-store so browsers never cache a private-data error. Got: {cc!r}"
    )
    assert "private" in cc.lower(), (
        f"401 must include Cache-Control: private. Got: {cc!r}"
    )


def test_blocker2_missing_csrf_post_403_has_no_store():
    """Blocker 2: authenticated POST without CSRF token must return 403 with no-store header."""
    init_db()
    auth_headers()  # sets the session cookie in the shared test client
    r = client.post(
        "/api/coaching/weekly-recommendation",
        json={"date": "2090-01-07", "expected_policy_version": wtr.POLICY_VERSION},
        # deliberately omit X-CSRF-Token header
    )
    assert r.status_code == 403, (
        f"POST without CSRF token must return 403, got {r.status_code}"
    )
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc.lower(), (
        f"Missing-CSRF 403 on /api/coaching/weekly-recommendation must include "
        f"Cache-Control: no-store. Got: {cc!r}"
    )
    assert "private" in cc.lower(), (
        f"403 must include Cache-Control: private. Got: {cc!r}"
    )


# --------------------------------------------------------------------------- #
# Blocker 3: Future-date guard must fire before stale policy-version check.
# A future date + stale policy version must return 400 (future date), not 409
# (policy version). The GET endpoint already has the right order; only POST needs
# the fix.
# --------------------------------------------------------------------------- #

REG_DATE_FUTURE_STALE = server_today() + timedelta(days=15)


def test_blocker3_post_future_and_stale_policy_rejects_as_future():
    """Blocker 3: POST with future date + wrong policy version must reject as 400 (future), not 409."""
    init_db()
    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=auth_headers(),
        json={
            "date": REG_DATE_FUTURE_STALE.isoformat(),
            "expected_policy_version": "0.0.0",  # stale/wrong version
        },
    )
    assert r.status_code == 400, (
        f"Future date + stale policy must be rejected as 400 (future-date), "
        f"not 409 (policy version). Got {r.status_code}. "
        "The future-date guard must run before the policy-version check."
    )
    detail = r.json().get("detail", "")
    assert "future" in str(detail).lower(), (
        f"400 detail must mention 'future'. Got: {detail!r}"
    )
    cc = r.headers.get("cache-control", "")
    assert "no-store" in cc.lower(), (
        f"Future-date 400 must include Cache-Control: no-store. Got: {cc!r}"
    )
