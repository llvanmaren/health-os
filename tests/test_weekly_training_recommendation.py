"""Strict vertical-slice tests: weekly training-frequency recommendation (issue #29, #50).

Layer 1 (tests 1-21): pure policy tests over app.weekly_training_recommendation
Layer 2 (tests 22-35): endpoint tests over GET/POST /api/coaching/weekly-recommendation

Uses far-future dates for endpoint tests to stay isolated from other test data.
TDD: every test in this file was written before the implementation existed.
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app import main
from app.main import app
from app import coaching_eligibility as ce
from app import coaching_profile as cp
from app import readiness as rd
from app import weekly_training_recommendation as wtr
from test_api import auth_headers, client
from app.clock import server_today


@pytest.fixture(autouse=True)
def _isolate_weekly_recommendation_history():
    """Each endpoint scenario owns its recommendation/decision history.

    The production gate intentionally lets an unresolved prior recommendation
    block later weeks. Test scenarios therefore cannot share those rows merely
    because this module uses one temporary SQLite database.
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


# --------------------------------------------------------------------------- #
# Shared test helpers
# --------------------------------------------------------------------------- #

ANCHOR = date(2090, 7, 7)   # far-future Monday for isolation
AS_OF = ANCHOR.isoformat()


def _complete_profile_row(**over):
    base = {
        "id": 99, "request_id": "req-wtr-base-01",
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


def _eligibility(profile=None, training_dates=None, readiness_values=None, weight_dates=None, nutrition_dates=None, exact_readiness=None):
    """Build eligibility at ANCHOR using the canonical builder."""
    if profile is None:
        profile = _profile()
    return ce.build_weekly_eligibility(
        as_of=ANCHOR,
        profile=profile,
        exact_readiness=exact_readiness,
        training_dates=training_dates or [],
        nutrition_dates=nutrition_dates or [],
        readiness_values=readiness_values or [],
        weight_dates=weight_dates or [],
    )


def _full_eligibility():
    """Eligibility that passes all training gates (6 workouts, 14+ day span, 7+ readiness days)."""
    baseline_start = ANCHOR - timedelta(days=21)
    # 6 workouts spanning 14 days within baseline
    workout_dates = [
        (baseline_start + timedelta(days=d)).isoformat()
        for d in [0, 2, 5, 7, 10, 14]
    ]
    readiness_dates_base = [
        (baseline_start + timedelta(days=d)).isoformat()
        for d in range(7)
    ]
    readiness_values = [
        {
            "revision_id": i + 1, "request_id": f"r{i}",
            "date": readiness_dates_base[i],
            "sleep_quality": 3, "energy": 3, "soreness": 2,
            "hunger": None, "stress": None,
            "pain_status": None, "pain_note": "",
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
        as_of=ANCHOR,
        profile=_profile(),
        exact_readiness=None,
        training_dates=workout_dates,
        readiness_values=readiness_values,
        nutrition_dates=nutrition_dates,
        weight_dates=weight_dates,
    )


def _rec(
    *,
    eligibility=None,
    profile=None,
    readiness_pain_in_recent_week=False,
    training_dates_baseline=None,
    soreness_recent=None,
    soreness_prior=None,
    soreness_recent_n=0,
    soreness_prior_n=0,
    energy_recent=None,
    energy_prior=None,
    energy_recent_n=0,
    energy_prior_n=0,
    recent_intents=None,
    anchor=ANCHOR,
):
    if eligibility is None:
        eligibility = _full_eligibility()
    if profile is None:
        profile = _profile()
    return wtr.build_training_recommendation(
        anchor=anchor,
        eligibility=eligibility,
        profile=profile,
        readiness_pain_in_recent_week=readiness_pain_in_recent_week,
        training_dates_baseline=training_dates_baseline or [],
        soreness_recent=soreness_recent,
        soreness_prior=soreness_prior,
        soreness_recent_n=soreness_recent_n,
        soreness_prior_n=soreness_prior_n,
        energy_recent=energy_recent,
        energy_prior=energy_prior,
        energy_recent_n=energy_recent_n,
        energy_prior_n=energy_prior_n,
        recent_intents=recent_intents or [],
    )


def _training_dates_in_recent_prior(
    recent_count: int,
    prior_count: int,
    anchor: date = ANCHOR,
) -> list[str]:
    """Build date lists with the given counts in recent/prior weeks."""
    dates = []
    recent_start, recent_end = wtr.recent_week_window(anchor)
    prior_start, prior_end = wtr.prior_week_window(anchor)
    for i in range(recent_count):
        dates.append((recent_start + timedelta(days=i)).isoformat())
    for i in range(prior_count):
        dates.append((prior_start + timedelta(days=i)).isoformat())
    return dates


# --------------------------------------------------------------------------- #
# Layer 1: Pure policy tests
# --------------------------------------------------------------------------- #

# Test 1: monday_anchor on a Monday
def test_monday_anchor_monday():
    monday = date(2026, 8, 17)  # A Monday
    assert wtr.monday_anchor(monday) == monday


# Test 2: monday_anchor on a Sunday
def test_monday_anchor_sunday():
    sunday = date(2026, 8, 23)  # A Sunday
    assert wtr.monday_anchor(sunday) == date(2026, 8, 17)


# Test 3: monday_anchor on a Wednesday
def test_monday_anchor_wednesday():
    wed = date(2026, 8, 19)  # A Wednesday
    assert wtr.monday_anchor(wed) == date(2026, 8, 17)


# Test 4: request_key format
def test_request_key_format():
    anchor = date(2026, 8, 17)
    key = wtr.request_key(anchor)
    assert key == "hosweekly-training-1-2026-08-17"
    assert key.startswith(wtr.POLICY_ID + "-")


# Test 5: windows are correct relative to anchor
def test_windows_relative_to_anchor():
    anchor = ANCHOR
    rs, re = wtr.recent_week_window(anchor)
    ps, pe = wtr.prior_week_window(anchor)
    assert rs == anchor - timedelta(days=7)
    assert re == anchor - timedelta(days=1)
    assert ps == anchor - timedelta(days=14)
    assert pe == anchor - timedelta(days=8)
    # No gap: prior_end + 1 day = recent_start
    assert pe + timedelta(days=1) == rs


# Test 6: abstain when training not eligible (history insufficient)
def test_abstain_when_training_not_eligible():
    elig = _eligibility()  # no training dates = insufficient history
    assert not elig["eligibility"]["training"]["eligible"]
    result = _rec(eligibility=elig, training_dates_baseline=[])
    assert result["state"] == "abstained"
    assert result["code"] is None
    assert result["recommendation"] is None
    assert result["evidence"] is None
    assert result["observation"] is None
    assert len(result["abstention_reasons"]) > 0


# Test 7: abstain when profile is None
def test_abstain_when_no_profile():
    elig = ce.build_weekly_eligibility(
        as_of=ANCHOR, profile=None, exact_readiness=None,
        training_dates=[], nutrition_dates=[], readiness_values=[], weight_dates=[],
    )
    result = _rec(eligibility=elig, profile=None, training_dates_baseline=[])
    assert result["state"] == "abstained"
    assert "profile_missing" in result["abstention_reasons"]


# Test 8: abstain when profile has pain
def test_abstain_when_profile_pain():
    p = _profile(pain_injury_status="present")
    elig = _eligibility(profile=p)
    assert not elig["eligibility"]["training"]["eligible"]
    result = _rec(eligibility=elig, profile=p)
    assert result["state"] == "abstained"


# Test 9: abstain when readiness pain in recent week
def test_abstain_readiness_pain_in_recent_week():
    elig = _full_eligibility()
    assert elig["eligibility"]["training"]["eligible"]
    # 4 sessions both weeks - normally would produce on-track
    training_dates = _training_dates_in_recent_prior(4, 4)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
        readiness_pain_in_recent_week=True,
    )
    assert result["state"] == "abstained"
    assert "readiness_pain_recent_week" in result["abstention_reasons"]
    assert result["code"] is None


# Test 10: abstain when nutrition safety concern
def test_abstain_nutrition_safety_concern():
    p = _profile(nutrition_safety_status="concern")
    # Make training lane eligible: override safety but training eligibility checks training fields
    # Profile with nutrition concern but no pain - training eligibility still needs history
    elig = _full_eligibility()
    # Full eligibility was built with clean profile, but now profile has nutrition concern
    training_dates = _training_dates_in_recent_prior(4, 4)
    result = _rec(
        eligibility=elig,
        profile=p,
        training_dates_baseline=training_dates,
        readiness_pain_in_recent_week=False,
    )
    assert result["state"] == "abstained"
    assert "nutrition_safety_concern" in result["abstention_reasons"]


# Test 11: conflict: training increased while soreness worsened >=1 and energy dropped >=1
# C1 requires >=3 sample days per metric per window
def test_decision_conflict_soreness_energy():
    elig = _full_eligibility()
    # Recent: 4 sessions, Prior: 2 sessions (training increased)
    training_dates = _training_dates_in_recent_prior(4, 2)
    # Soreness worsened: recent 4.0, prior 2.0 (delta >= 1)
    # Energy dropped: recent 2.0, prior 4.0 (delta >= 1)
    # n=3 per window per metric satisfies MIN_CONFLICT_SAMPLES
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
        soreness_recent=4.0,
        soreness_prior=2.0,
        soreness_recent_n=3,
        soreness_prior_n=3,
        energy_recent=2.0,
        energy_prior=4.0,
        energy_recent_n=3,
        energy_prior_n=3,
    )
    assert result["state"] == "available"
    assert result["code"] == "training_hold_conflicting_signals"


# Test 12: conflict: below target while strict majority of known recent intents are rest
def test_decision_conflict_rest_majority():
    elig = _full_eligibility()
    # Target = 4, recent = 1 (below target)
    training_dates = _training_dates_in_recent_prior(1, 0)
    # 3 of 4 known intents are rest (strict majority)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
        recent_intents=["rest", "rest", "rest", "train"],
    )
    assert result["state"] == "available"
    assert result["code"] == "training_hold_conflicting_signals"


# Test 13: no conflict when soreness/energy data unknown
def test_no_conflict_on_unknown_soreness():
    elig = _full_eligibility()
    # Training increased but soreness/energy unknown → no conflict
    training_dates = _training_dates_in_recent_prior(4, 2)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
        soreness_recent=None,
        soreness_prior=None,
        energy_recent=None,
        energy_prior=None,
    )
    assert result["state"] == "available"
    assert result["code"] != "training_hold_conflicting_signals"


# Test 14: add one session: T>=1, both recent and prior below T
def test_decision_add_session_both_below_target():
    elig = _full_eligibility()  # target=4
    # Recent: 2, Prior: 2 (both below 4)
    training_dates = _training_dates_in_recent_prior(2, 2)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
    )
    assert result["state"] == "available"
    assert result["code"] == "training_frequency_add_one_session"


# Test 15: on-track when recent >= target
def test_decision_on_track():
    elig = _full_eligibility()  # target=4
    # Recent: 4 (= target), Prior: 3
    training_dates = _training_dates_in_recent_prior(4, 3)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
    )
    assert result["state"] == "available"
    assert result["code"] == "training_hold_on_track"


# Test 16: hold single down week: only recent below target, prior was OK
def test_decision_hold_single_down_week():
    elig = _full_eligibility()  # target=4
    # Recent: 2 (below target), Prior: 4 (= target)
    training_dates = _training_dates_in_recent_prior(2, 4)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
    )
    assert result["state"] == "available"
    assert result["code"] == "training_hold_single_down_week"


# Test 17: conflict takes priority over add session
def test_conflict_takes_priority_over_add_session():
    elig = _full_eligibility()  # target=4
    # Target=4, recent=1, prior=0 (both below target → would add)
    # BUT majority rest intent → conflict wins
    training_dates = _training_dates_in_recent_prior(1, 0)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
        recent_intents=["rest", "rest", "train"],  # 2/3 rest = strict majority
    )
    assert result["code"] == "training_hold_conflicting_signals"


# Test 18: zero sessions is a known count (not missing)
def test_zero_sessions_is_known():
    elig = _full_eligibility()  # target=4
    # Recent: 0 (zero is known), Prior: 0 → both below target → add session
    training_dates = []  # zero sessions in any window
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
    )
    assert result["state"] == "available"
    assert result["code"] == "training_frequency_add_one_session"
    # Evidence must include the zero counts, not null
    ev_signals = {e["signal"]: e for e in result["evidence"]}
    assert ev_signals["training_sessions_recent_week"]["value"] == 0
    assert ev_signals["training_sessions_recent_week"]["status"] == "known"


# Test 19: no future dates in snapshot
def test_no_future_dates_in_snapshot():
    elig = _full_eligibility()
    training_dates = _training_dates_in_recent_prior(4, 3)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
    )
    anchor_str = ANCHOR.isoformat()
    # Observation window must be <= anchor
    obs = result["observation"]
    assert obs["window"]["end"] <= anchor_str
    assert obs["window"]["start"] <= anchor_str
    # Evidence dates must be <= anchor
    for ev in result["evidence"]:
        for field in ("window_start", "window_end", "observed_on"):
            if ev.get(field) is not None:
                assert ev[field] <= anchor_str, f"{field} = {ev[field]} is after anchor {anchor_str}"


# Test 20: confidence reason quotes actual counts
def test_confidence_quotes_counts():
    elig = _full_eligibility()
    training_dates = _training_dates_in_recent_prior(3, 1)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
    )
    reason = result["recommendation"]["confidence"]["reason"]
    assert "3" in reason  # recent count
    assert "1" in reason  # prior count


# Test 21: code is one of the four exact codes
def test_code_is_one_of_exact_codes():
    for count in [(4, 4), (2, 2), (4, 3), (2, 4)]:
        elig = _full_eligibility()
        training_dates = _training_dates_in_recent_prior(*count)
        result = _rec(eligibility=elig, training_dates_baseline=training_dates)
        assert result["code"] in wtr.CODES, f"Unknown code for {count}: {result['code']}"


# Test 22a: C1 boundary — 2 sample days per window is NOT enough to trigger conflict
def test_c1_conflict_requires_3_samples_not_2():
    elig = _full_eligibility()
    training_dates = _training_dates_in_recent_prior(4, 2)  # increased
    # n=2 is below MIN_CONFLICT_SAMPLES — conflict must NOT trigger even with bad metrics
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
        soreness_recent=5.0,
        soreness_prior=1.0,
        soreness_recent_n=2,
        soreness_prior_n=2,
        energy_recent=1.0,
        energy_prior=5.0,
        energy_recent_n=2,
        energy_prior_n=2,
    )
    assert result["state"] == "available"
    assert result["code"] != "training_hold_conflicting_signals"


# Test 22b: C1 boundary — exactly 3 sample days IS enough to trigger conflict
def test_c1_conflict_triggers_at_3_samples():
    elig = _full_eligibility()
    training_dates = _training_dates_in_recent_prior(4, 2)  # increased
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
        soreness_recent=4.0,
        soreness_prior=2.0,
        soreness_recent_n=3,
        soreness_prior_n=3,
        energy_recent=2.0,
        energy_prior=4.0,
        energy_recent_n=3,
        energy_prior_n=3,
    )
    assert result["code"] == "training_hold_conflicting_signals"


# Test 22c: C1 boundary — asymmetric sample counts — only prior has 2 → no trigger
def test_c1_no_trigger_when_prior_has_only_2_samples():
    elig = _full_eligibility()
    training_dates = _training_dates_in_recent_prior(4, 2)
    result = _rec(
        eligibility=elig,
        training_dates_baseline=training_dates,
        soreness_recent=4.0,
        soreness_prior=2.0,
        soreness_recent_n=3,
        soreness_prior_n=2,   # prior only has 2 — must not trigger
        energy_recent=2.0,
        energy_prior=4.0,
        energy_recent_n=3,
        energy_prior_n=3,
    )
    assert result["code"] != "training_hold_conflicting_signals"


# Test 22d: exhaustive decision sweep — all (recent, prior) pairs 0..5 with target=4
def test_exhaustive_decision_sweep_target4():
    elig = _full_eligibility()
    target = 4  # _profile() default
    for recent in range(6):
        for prior in range(6):
            training_dates = _training_dates_in_recent_prior(recent, prior)
            result = _rec(eligibility=elig, training_dates_baseline=training_dates)
            code = result["code"]
            assert code in wtr.CODES, f"Bad code {code!r} for recent={recent} prior={prior}"
            # C2 conflict (rest-majority) not triggered here — check only non-conflict rules
            if recent >= target:
                assert code == "training_hold_on_track", f"recent={recent},prior={prior}"
            elif recent < target and prior < target:
                assert code == "training_frequency_add_one_session", f"recent={recent},prior={prior}"
            else:
                assert code == "training_hold_single_down_week", f"recent={recent},prior={prior}"


# Test 22e: target=0 — recent always >= target, always on-track
def test_target_zero_always_on_track():
    elig = _full_eligibility()
    p = _profile(available_days_per_week=0)
    for recent in range(5):
        for prior in range(5):
            training_dates = _training_dates_in_recent_prior(recent, prior)
            result = wtr.build_training_recommendation(
                anchor=ANCHOR,
                eligibility=elig,
                profile=p,
                readiness_pain_in_recent_week=False,
                training_dates_baseline=training_dates,
                soreness_recent=None,
                soreness_prior=None,
                energy_recent=None,
                energy_prior=None,
                recent_intents=[],
            )
            assert result["state"] == "available"
            assert result["code"] == "training_hold_on_track_target_zero", (
                f"target=0 recent={recent} prior={prior} → expected target_zero on_track"
            )


# Test 22f: evidence always has typed action signals; unknowns are explicit
def test_evidence_always_has_typed_action_signals_with_explicit_unknowns():
    elig = _full_eligibility()
    training_dates = _training_dates_in_recent_prior(3, 2)
    result = _rec(eligibility=elig, training_dates_baseline=training_dates)
    # No readiness data supplied → soreness/energy are unknown
    ev = {e["signal"]: e for e in result["evidence"]}
    assert len(ev) == 9
    expected_signals = {
        "training_sessions_recent_week",
        "training_sessions_prior_week",
        "training_target_sessions_per_week",
        "training_baseline_sessions_per_week",
        "training_proposed_sessions_for_outcome_window",
        "soreness_mean_recent_week",
        "soreness_mean_prior_week",
        "energy_mean_recent_week",
        "energy_mean_prior_week",
    }
    assert set(ev.keys()) == expected_signals
    for sig in ("soreness_mean_recent_week", "soreness_mean_prior_week",
                "energy_mean_recent_week", "energy_mean_prior_week"):
        assert ev[sig]["status"] == "unknown"
        assert ev[sig]["value"] is None


@pytest.mark.parametrize(
    "recent,prior,expected_code,expected_proposed",
    [
        (2, 2, "training_frequency_add_one_session", 3),
        (4, 3, "training_hold_on_track", 4),
        (2, 4, "training_hold_single_down_week", 2),
    ],
)
def test_typed_action_threshold_matches_the_exact_frequency_action(
    recent, prior, expected_code, expected_proposed
):
    result = _rec(training_dates_baseline=_training_dates_in_recent_prior(recent, prior))
    signals = {item["signal"]: item["value"] for item in result["evidence"]}
    assert result["code"] == expected_code
    assert signals["training_baseline_sessions_per_week"] == recent
    assert signals["training_proposed_sessions_for_outcome_window"] == expected_proposed
    assert signals["training_target_sessions_per_week"] == 4


def test_target_zero_freezes_zero_as_the_action_threshold():
    result = _rec(
        profile=_profile(available_days_per_week=0),
        training_dates_baseline=_training_dates_in_recent_prior(3, 3),
    )
    signals = {item["signal"]: item["value"] for item in result["evidence"]}
    assert signals["training_proposed_sessions_for_outcome_window"] == 0


def test_met_prior_action_holds_the_evaluated_threshold_instead_of_escalating_again():
    result = wtr.build_training_recommendation(
        anchor=ANCHOR,
        eligibility=_full_eligibility(),
        profile=_profile(),
        readiness_pain_in_recent_week=False,
        training_dates_baseline=_training_dates_in_recent_prior(2, 2),
        soreness_recent=None, soreness_prior=None, energy_recent=None, energy_prior=None,
        recent_intents=[],
        prior_evaluation={
            "state": "evaluated", "classification": "met_action",
            "expected_sessions": 3, "refinement_permission": "hold",
        },
    )
    signals = {item["signal"]: item["value"] for item in result["evidence"]}
    assert result["code"] == "training_hold_evaluated_threshold"
    assert signals["training_proposed_sessions_for_outcome_window"] == 3
    assert result["refinement_policy"] == {
        "id": "hosweekly-training-refinement", "version": "1.0.0",
        "action": "hold", "reason_code": "prior_action_met",
    }


def test_met_prior_threshold_above_current_target_abstains_instead_of_prescribing_it():
    result = wtr.build_training_recommendation(
        anchor=ANCHOR, eligibility=_full_eligibility(),
        profile={**_profile(), "available_days_per_week": 2},
        readiness_pain_in_recent_week=False,
        training_dates_baseline=_training_dates_in_recent_prior(2, 2),
        soreness_recent=None, soreness_prior=None, energy_recent=None, energy_prior=None,
        recent_intents=[],
        prior_evaluation={
            "state": "evaluated", "classification": "met_action",
            "expected_sessions": 4, "refinement_permission": "hold",
        },
    )
    assert result["state"] == "abstained"
    assert "prior_evaluation_exceeds_current_target" in result["abstention_reasons"]
    assert result["recommendation"] is None


@pytest.mark.parametrize("state,classification", [
    ("evaluated", "below_action"), ("not_tested", None),
])
def test_below_or_not_tested_prior_action_can_only_review_feasibility(state, classification):
    result = wtr.build_training_recommendation(
        anchor=ANCHOR, eligibility=_full_eligibility(), profile=_profile(),
        readiness_pain_in_recent_week=False,
        training_dates_baseline=_training_dates_in_recent_prior(2, 2),
        soreness_recent=None, soreness_prior=None, energy_recent=None, energy_prior=None,
        recent_intents=[],
        prior_evaluation={
            "state": state, "classification": classification,
            "expected_sessions": 3, "refinement_permission": "review_feasibility",
        },
    )
    assert result["code"] == "training_hold_review_feasibility"
    assert result["refinement_policy"]["action"] == "review_feasibility"
    proposed = {e["signal"]: e["value"] for e in result["evidence"]}[
        "training_proposed_sessions_for_outcome_window"
    ]
    assert proposed == 2


def test_safety_abstention_outranks_a_met_prior_evaluation():
    result = wtr.build_training_recommendation(
        anchor=ANCHOR, eligibility=_full_eligibility(), profile=_profile(),
        readiness_pain_in_recent_week=True,
        training_dates_baseline=_training_dates_in_recent_prior(2, 2),
        soreness_recent=None, soreness_prior=None, energy_recent=None, energy_prior=None,
        recent_intents=[],
        prior_evaluation={"state": "evaluated", "classification": "met_action"},
    )
    assert result["state"] == "abstained"
    assert "readiness_pain_recent_week" in result["abstention_reasons"]


def test_new_accepted_policy_cycle_without_an_evaluation_blocks_refinement():
    result = wtr.build_training_recommendation(
        anchor=ANCHOR, eligibility=_full_eligibility(), profile=_profile(),
        readiness_pain_in_recent_week=False,
        training_dates_baseline=_training_dates_in_recent_prior(2, 2),
        soreness_recent=None, soreness_prior=None, energy_recent=None, energy_prior=None,
        recent_intents=[],
        active_training_recommendations=[{
            "revision_id": 1, "as_of_date": (ANCHOR - timedelta(days=7)).isoformat(),
            "policy_version": "1.1.0", "is_refinement_cycle": True,
            "decision": "accept", "evaluation": None,
        }],
    )
    assert result["state"] == "abstained"
    assert "prior_evaluation_missing" in result["abstention_reasons"]


def test_rejected_prior_policy_is_not_treated_as_a_failed_test():
    result = wtr.build_training_recommendation(
        anchor=ANCHOR, eligibility=_full_eligibility(), profile=_profile(),
        readiness_pain_in_recent_week=False,
        training_dates_baseline=_training_dates_in_recent_prior(2, 2),
        soreness_recent=None, soreness_prior=None, energy_recent=None, energy_prior=None,
        recent_intents=[],
        active_training_recommendations=[{
            "revision_id": 1, "as_of_date": (ANCHOR - timedelta(days=7)).isoformat(),
            "policy_version": "1.1.0", "decision": "reject", "evaluation": {
                "state": "not_tested", "classification": None,
            },
        }],
    )
    assert result["state"] == "available"
    assert result["refinement_policy"]["action"] == "none"


# Test 22g: zero sessions is a known count — evidence value=0 not null
def test_zero_sessions_not_null_in_evidence():
    elig = _full_eligibility()
    result = _rec(eligibility=elig, training_dates_baseline=[])
    ev = {e["signal"]: e for e in result["evidence"]}
    assert ev["training_sessions_recent_week"]["status"] == "known"
    assert ev["training_sessions_recent_week"]["value"] == 0
    assert ev["training_sessions_prior_week"]["status"] == "known"
    assert ev["training_sessions_prior_week"]["value"] == 0


# --------------------------------------------------------------------------- #
# Layer 2: Endpoint tests
# --------------------------------------------------------------------------- #

ENDPOINT_DATE = date(2023, 7, 25)  # A Tuesday for isolation
ENDPOINT_ANCHOR = wtr.monday_anchor(ENDPOINT_DATE)  # 2023-07-24

_WORKOUT_INSERT = """
    INSERT INTO workouts (date, title) VALUES (?, 'Test workout')
"""
_SET_INSERT = """
    INSERT INTO workout_sets (workout_id, exercise, set_index, reps, weight_kg)
    VALUES (?, 'Squat', 1, 5, 80.0)
"""


def _seed_eligible_training_data(conn, anchor: date):
    """Insert training workouts to make the training lane eligible."""
    baseline_start = anchor - timedelta(days=21)
    dates_to_insert = [
        (baseline_start + timedelta(days=d)).isoformat()
        for d in [0, 2, 5, 7, 10, 14]
    ]
    for d in dates_to_insert:
        cursor = conn.execute(_WORKOUT_INSERT, (d,))
        conn.execute(_SET_INSERT, (cursor.lastrowid,))


def _seed_eligible_readiness_data(conn, anchor: date):
    """Insert readiness check-ins to make readiness history sufficient."""
    baseline_start = anchor - timedelta(days=21)
    for i in range(7):
        d = (baseline_start + timedelta(days=i)).isoformat()
        key = f"readiness-ep-{anchor.isoformat()}-{i:04d}"
        conn.execute(
            "INSERT OR IGNORE INTO readiness_checkin_revisions "
            "(date, request_id, sleep_quality, energy, soreness, pain_status, source) "
            "VALUES (?, ?, 3, 3, 2, NULL, 'user_manual')",
            (d, key),
        )


def _seed_eligible_weight_data(conn, anchor: date):
    """Insert weight measurements to make weight history sufficient."""
    baseline_start = anchor - timedelta(days=21)
    for i in [0, 5, 10, 14]:
        d = (baseline_start + timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT OR IGNORE INTO body_metrics (date, weight_kg) VALUES (?, ?)",
            (d, 80.0),
        )


def _seed_eligible_nutrition_data(conn, anchor: date):
    """Insert nutrition days to make nutrition history sufficient."""
    baseline_start = anchor - timedelta(days=21)
    for i in range(14):
        d = (baseline_start + timedelta(days=i)).isoformat()
        conn.execute(
            "INSERT OR IGNORE INTO nutrition_days (date, calories, protein_g) VALUES (?, ?, ?)",
            (d, 2000.0, 150.0),
        )


def _seed_profile(conn, anchor: date):
    """Insert a complete coaching profile in effect at the anchor date."""
    key = f"profile-wtr-ep-{anchor.isoformat()}"
    conn.execute(
        "INSERT OR IGNORE INTO coaching_profile_revisions "
        "(request_id, effective_date, primary_goal, timeline_kind, training_age_months, "
        "available_days_per_week, session_duration_minutes, equipment_json, "
        "exercise_preferences_json, constraints_json, weight_direction, "
        "pain_injury_status, nutrition_safety_status, source) "
        "VALUES (?, ?, 'strength', 'ongoing', 24, 4, 60, '[]', '[]', '[]', 'maintain', 'none', 'no_concern', 'user')",
        (key, (anchor - timedelta(days=30)).isoformat()),
    )


# Test 22: GET requires auth
def test_get_weekly_recommendation_requires_auth():
    client.cookies.clear()
    r = client.get(f"/api/coaching/weekly-recommendation?date={ENDPOINT_DATE.isoformat()}")
    assert r.status_code == 401


# Test 23: GET is missing-table-safe (returns abstained on empty DB)
def test_get_weekly_recommendation_missing_table_safe():
    headers = auth_headers()
    r = client.get(
        f"/api/coaching/weekly-recommendation?date={ENDPOINT_DATE.isoformat()}",
        headers=headers,
    )
    assert r.status_code == 200
    data = r.json()
    assert data["state"] == "abstained"


# Test 24: GET returns available state when eligible and no stored rec
def test_get_returns_available_when_eligible():
    init_db()
    anchor = ENDPOINT_ANCHOR
    with connect() as conn:
        _seed_profile(conn, anchor)
        _seed_eligible_training_data(conn, anchor)
        _seed_eligible_readiness_data(conn, anchor)
        _seed_eligible_weight_data(conn, anchor)
        _seed_eligible_nutrition_data(conn, anchor)
        # Seed recent and prior week training for the recommendation
        recent_start, _ = wtr.recent_week_window(anchor)
        for i in range(4):
            cur = conn.execute(_WORKOUT_INSERT, ((recent_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))
        prior_start, _ = wtr.prior_week_window(anchor)
        for i in range(4):
            cur = conn.execute(_WORKOUT_INSERT, ((prior_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))

    headers = auth_headers()
    r = client.get(
        f"/api/coaching/weekly-recommendation?date={ENDPOINT_DATE.isoformat()}",
        headers=headers,
    )
    assert r.status_code == 200
    data = r.json()
    assert data["state"] == "available"
    assert data["code"] in wtr.CODES
    assert data["recommendation"] is not None
    assert data["recommendation_revision_id"] is None


# Test 25: GET has no-store private header
def test_get_has_no_store_header():
    headers = auth_headers()
    r = client.get(
        f"/api/coaching/weekly-recommendation?date={ENDPOINT_DATE.isoformat()}",
        headers=headers,
    )
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "").lower()


# Test 26: GET is strictly read-only — no table created, no row written in any table
def test_get_is_read_only():
    init_db()
    headers = auth_headers()

    def _snapshot(conn):
        tables = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        counts = {}
        for tbl in sorted(tables):
            counts[tbl] = conn.execute(f"SELECT COUNT(*) AS n FROM {tbl}").fetchone()["n"]
        return tables, counts

    with connect() as conn:
        tables_before, counts_before = _snapshot(conn)

    original_writable_connect = main.connect
    main.connect = lambda: (_ for _ in ()).throw(
        AssertionError("weekly recommendation GET used a writable connector")
    )
    try:
        r = client.get(
            f"/api/coaching/weekly-recommendation?date={ENDPOINT_DATE.isoformat()}",
            headers=headers,
        )
    finally:
        main.connect = original_writable_connect
    assert r.status_code == 200

    with connect() as conn:
        tables_after, counts_after = _snapshot(conn)

    assert tables_after == tables_before, "GET created a new table"
    for tbl in counts_before:
        assert counts_after[tbl] == counts_before[tbl], f"GET wrote to table {tbl!r}"


# Test 27: POST requires CSRF
def test_post_weekly_recommendation_requires_csrf():
    # Without CSRF token → 403
    r = client.post(
        "/api/coaching/weekly-recommendation",
        json={"date": ENDPOINT_DATE.isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 403


# Test 28: POST rejects wrong policy version with 409 (conflict, not validation error)
def test_post_wrong_policy_version_rejected():
    init_db()
    headers = auth_headers()
    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": ENDPOINT_DATE.isoformat(), "expected_policy_version": "0.9.0"},
    )
    assert r.status_code == 409


# Test 29: POST abstaining returns 409 and creates zero rows
def test_post_abstaining_returns_409():
    init_db()
    anchor = wtr.monday_anchor(date(2018, 8, 6))  # different anchor for isolation
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) AS n FROM recommendation_revisions").fetchone()["n"]

    headers = auth_headers()
    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": (anchor + timedelta(days=3)).isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["state"] == "abstained"
    assert len(detail["abstention_reasons"]) > 0

    with connect() as conn:
        after = conn.execute("SELECT COUNT(*) AS n FROM recommendation_revisions").fetchone()["n"]
    assert after == before  # no rows created on abstention


# Test 30: POST with eligible data creates and stores recommendation;
# proves server-fixed fields (producer_type, policy_id, policy_version, content_schema_version)
# and that non-recommendation tables are unchanged.
def test_post_stores_recommendation():
    import json as _json
    from app import recommendation_outcomes as ro
    init_db()
    anchor = wtr.monday_anchor(date(2018, 9, 10))  # isolated anchor

    def _non_rec_counts(conn):
        non_rec = [
            "workouts", "workout_sets", "readiness_checkin_revisions",
            "body_metrics", "nutrition_days", "coaching_profile_revisions",
        ]
        return {t: conn.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"] for t in non_rec}

    with connect() as conn:
        _seed_profile(conn, anchor)
        _seed_eligible_training_data(conn, anchor)
        _seed_eligible_readiness_data(conn, anchor)
        _seed_eligible_weight_data(conn, anchor)
        _seed_eligible_nutrition_data(conn, anchor)
        recent_start, _ = wtr.recent_week_window(anchor)
        for i in range(3):
            cur = conn.execute(_WORKOUT_INSERT, ((recent_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))
        prior_start, _ = wtr.prior_week_window(anchor)
        for i in range(3):
            cur = conn.execute(_WORKOUT_INSERT, ((prior_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))
        counts_before = _non_rec_counts(conn)

    headers = auth_headers()
    r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": (anchor + timedelta(days=2)).isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["state"] == "stored"
    rev_id = data["recommendation_revision_id"]
    assert rev_id is not None
    assert data["recommendation"] is not None
    assert data["recommendation"]["recommendation"]["code"] in wtr.CODES

    # Verify server-fixed fields in the stored row
    with connect() as conn:
        row = conn.execute(
            "SELECT producer_type, policy_id, policy_version, content_schema_version "
            "FROM recommendation_revisions WHERE id = ?", (rev_id,)
        ).fetchone()
        assert row["producer_type"] == ro.PRODUCER_TYPE
        assert row["policy_id"] == wtr.POLICY_ID
        assert row["policy_version"] == wtr.POLICY_VERSION
        assert row["content_schema_version"] == ro.CONTENT_SCHEMA_VERSION
        # Non-recommendation tables unchanged
        counts_after = _non_rec_counts(conn)
    for tbl, before in counts_before.items():
        assert counts_after[tbl] == before, f"POST mutated table {tbl!r}"


# Test 31: same-week POST returns idempotent frozen stored row
def test_post_same_week_idempotent():
    init_db()
    anchor = wtr.monday_anchor(date(2018, 10, 1))  # isolated anchor
    with connect() as conn:
        _seed_profile(conn, anchor)
        _seed_eligible_training_data(conn, anchor)
        _seed_eligible_readiness_data(conn, anchor)
        _seed_eligible_weight_data(conn, anchor)
        _seed_eligible_nutrition_data(conn, anchor)
        recent_start, _ = wtr.recent_week_window(anchor)
        for i in range(3):
            cur = conn.execute(_WORKOUT_INSERT, ((recent_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))
        prior_start, _ = wtr.prior_week_window(anchor)
        for i in range(3):
            cur = conn.execute(_WORKOUT_INSERT, ((prior_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))

    headers = auth_headers()
    date_str = (anchor + timedelta(days=1)).isoformat()
    r1 = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": date_str, "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r1.status_code == 200
    data1 = r1.json()
    assert data1["state"] == "stored"
    rev_id1 = data1["recommendation_revision_id"]

    # Second POST for the same week (different day in the same week)
    r2 = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": (anchor + timedelta(days=3)).isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r2.status_code == 200
    data2 = r2.json()
    assert data2["state"] == "stored"
    assert data2["recommendation_revision_id"] == rev_id1  # same frozen row


def test_same_anchor_post_replay_resolves_the_current_correction_head():
    init_db()
    anchor = wtr.monday_anchor(date(2018, 11, 5))
    with connect() as conn:
        _seed_full_eligible(conn, anchor)
    headers = auth_headers()
    payload = {"date": anchor.isoformat(), "expected_policy_version": wtr.POLICY_VERSION}
    first = client.post("/api/coaching/weekly-recommendation", headers=headers, json=payload)
    assert first.status_code == 200
    root = first.json()["recommendation_revision_id"]
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM recommendation_revisions WHERE id = ?", (root,)
        ).fetchone()
        correction = conn.execute(
            "INSERT INTO recommendation_revisions("
            "request_id, supersedes_recommendation_revision_id, as_of_date, domain, "
            "observation_json, recommendation_json, evidence_json, producer_type, "
            "policy_id, policy_version, content_schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"correction-{uuid.uuid4().hex}", root, row["as_of_date"], row["domain"],
                row["observation_json"], row["recommendation_json"], row["evidence_json"],
                row["producer_type"], row["policy_id"], row["policy_version"],
                row["content_schema_version"],
            ),
        ).lastrowid
        conn.commit()

    replay = client.post("/api/coaching/weekly-recommendation", headers=headers, json=payload)
    assert replay.status_code == 200
    assert replay.json()["recommendation_revision_id"] == correction


# Test 32: backdated data change doesn't change stored frozen row for same week
def test_post_backdated_data_change_returns_frozen_stored():
    init_db()
    anchor = wtr.monday_anchor(date(2019, 11, 11))  # isolated past anchor
    with connect() as conn:
        _seed_profile(conn, anchor)
        _seed_eligible_training_data(conn, anchor)
        _seed_eligible_readiness_data(conn, anchor)
        _seed_eligible_weight_data(conn, anchor)
        _seed_eligible_nutrition_data(conn, anchor)
        recent_start, _ = wtr.recent_week_window(anchor)
        for i in range(3):
            cur = conn.execute(_WORKOUT_INSERT, ((recent_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))
        prior_start, _ = wtr.prior_week_window(anchor)
        for i in range(3):
            cur = conn.execute(_WORKOUT_INSERT, ((prior_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))

    headers = auth_headers()
    date_str = (anchor + timedelta(days=2)).isoformat()
    r1 = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": date_str, "expected_policy_version": wtr.POLICY_VERSION},
    )
    data1 = r1.json()
    assert data1["state"] == "stored"
    rev_id1 = data1["recommendation_revision_id"]
    code1 = data1["recommendation"]["recommendation"]["code"]

    # Backdate: add more training sessions to the prior week (changes count)
    with connect() as conn:
        prior_start, _ = wtr.prior_week_window(anchor)
        for i in range(3, 6):
            cur = conn.execute(_WORKOUT_INSERT, ((prior_start + timedelta(days=i)).isoformat(),))
            conn.execute(_SET_INSERT, (cur.lastrowid,))

    # POST again for same week → same frozen row, same code
    r2 = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": (anchor + timedelta(days=4)).isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    data2 = r2.json()
    assert data2["state"] == "stored"
    assert data2["recommendation_revision_id"] == rev_id1
    assert data2["recommendation"]["recommendation"]["code"] == code1


def _seed_full_eligible(conn, anchor):
    """Seed all eligibility requirements for anchor — used by multiple tests."""
    _seed_profile(conn, anchor)
    _seed_eligible_training_data(conn, anchor)
    _seed_eligible_readiness_data(conn, anchor)
    _seed_eligible_weight_data(conn, anchor)
    _seed_eligible_nutrition_data(conn, anchor)
    recent_start, _ = wtr.recent_week_window(anchor)
    for i in range(4):
        cur = conn.execute(_WORKOUT_INSERT, ((recent_start + timedelta(days=i)).isoformat(),))
        conn.execute(_SET_INSERT, (cur.lastrowid,))


# Test 33: next week creates two distinct stored rows (no conditional)
def test_post_next_week_creates_new_row_after_prior_decision_and_window():
    init_db()
    anchor1 = wtr.monday_anchor(date(2019, 12, 9))   # isolated past week 1
    anchor2 = anchor1 + timedelta(days=7)             # next week

    with connect() as conn:
        _seed_full_eligible(conn, anchor1)
        _seed_full_eligible(conn, anchor2)

    headers = auth_headers()
    r1 = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": (anchor1 + timedelta(days=1)).isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r1.status_code == 200
    data1 = r1.json()
    assert data1["state"] == "stored", f"week1 abstained: {data1}"

    decision = client.put(
        f"/api/coaching/recommendations/{data1['recommendation_revision_id']}/decision",
        headers=headers,
        json={
            "request_id": f"decision-next-week-{uuid.uuid4().hex[:12]}",
            "decision": "keep",
            "reason": "",
            "modification": None,
            "expected_decision_revision_id": None,
        },
    )
    assert decision.status_code == 200
    decision_id = decision.json()["decision"]["decision_revision_id"]

    # A v1.1 recommendation needs the completed, user-confirmed execution
    # outcome before the next recommendation may be generated. Log the exact
    # keep-threshold in D…D+6, then freeze follow-through against this decision.
    with connect() as conn:
        for offset in range(3):
            workout_id = conn.execute(
                _WORKOUT_INSERT, ((anchor1 + timedelta(days=offset)).isoformat(),)
            ).lastrowid
            conn.execute(_SET_INSERT, (workout_id,))
        conn.commit()
    followthrough = client.post(
        f"/api/coaching/recommendations/{data1['recommendation_revision_id']}/followthrough",
        headers=headers,
        json={
            "request_id": f"followthrough-next-week-{uuid.uuid4().hex[:12]}",
            "reported_status": "followed",
            "note": "",
            "expected_followthrough_revision_id": None,
            "expected_decision_revision_id": decision_id,
            "date": server_today().isoformat(),
        },
    )
    assert followthrough.status_code == 200, followthrough.json()

    r2 = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": (anchor2 + timedelta(days=1)).isoformat(), "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert r2.status_code == 200
    data2 = r2.json()
    assert data2["state"] == "stored", f"week2 abstained: {data2}"
    assert data2["prior_evaluation"]["classification"] == "met_action"
    assert data2["refinement_policy"]["action"] == "hold"
    assert data2["recommendation"]["recommendation"]["code"] == "training_hold_evaluated_threshold"

    assert data1["recommendation_revision_id"] != data2["recommendation_revision_id"]


# Test 34: GET returns strictly "stored" state after a POST
def test_get_returns_stored_after_post():
    init_db()
    anchor = wtr.monday_anchor(date(2020, 1, 13))  # isolated past anchor
    with connect() as conn:
        _seed_full_eligible(conn, anchor)

    headers = auth_headers()
    date_str = (anchor + timedelta(days=2)).isoformat()

    post_r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": date_str, "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert post_r.status_code == 200
    assert post_r.json()["state"] == "stored"

    r = client.get(
        f"/api/coaching/weekly-recommendation?date={date_str}",
        headers=headers,
    )
    assert r.status_code == 200
    data = r.json()
    assert data["state"] == "stored"  # must be stored, not just available


# Test 35: decision integration — no skip allowed; POST must produce stored state
def test_decision_integration_with_stored_recommendation():
    init_db()
    anchor = wtr.monday_anchor(date(2020, 2, 10))  # isolated past anchor
    with connect() as conn:
        _seed_full_eligible(conn, anchor)

    headers = auth_headers()
    date_str = (anchor + timedelta(days=1)).isoformat()

    post_r = client.post(
        "/api/coaching/weekly-recommendation",
        headers=headers,
        json={"date": date_str, "expected_policy_version": wtr.POLICY_VERSION},
    )
    assert post_r.status_code == 200
    post_data = post_r.json()
    assert post_data["state"] == "stored", f"Expected stored, got: {post_data}"

    revision_id = post_data["recommendation_revision_id"]

    # Use the existing decision endpoint with "keep"
    decision_r = client.put(
        f"/api/coaching/recommendations/{revision_id}/decision",
        headers=headers,
        json={
            "request_id": f"decision-wtr-{uuid.uuid4().hex[:12]}",
            "decision": "keep",
            "reason": "",
            "modification": None,
            "expected_decision_revision_id": None,
        },
    )
    assert decision_r.status_code == 200
    decision_data = decision_r.json()
    assert decision_data["decision"]["decision"] == "keep"
