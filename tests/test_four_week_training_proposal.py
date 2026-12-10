"""Pure four-week stabilization proposal policy contract."""
from datetime import date
import json

import pytest

from app import four_week_training_proposal as proposal


def _profile(**changes):
    value = {
        "revision_id": 42,
        "effective_date": "2026-08-01",
        "primary_goal": "strength_hypertrophy",
        "timeline_kind": "ongoing",
        "target_date": None,
        "training_age_months": 36,
        "available_days_per_week": 4,
        "session_duration_minutes": 60,
        "equipment": ["Rack"],
        "exercise_preferences": [],
        "constraints": [],
        "pain_injury_status": "none",
        "nutrition_safety_status": "no_concern",
        "source": "user",
    }
    value.update(changes)
    return value


def _audit(**changes):
    value = {
        "state": "ready",
        "evidence_window": {
            "kind": "three_complete_monday_sunday_weeks",
            "start": "2026-08-03",
            "end": "2026-08-23",
        },
        "template_snapshot": {
            "status": "known",
            "template_count": 1,
            "templates": [{
                "key": "push",
                "title": "Push",
                "exercises": [{"name": "Bench press", "sets": 3}],
            }],
        },
        "observed": {"completed_sessions": 8, "performed_sets": 74},
        "coverage": {"identity_rule": "trim_casefold_exercise_name_v1"},
        "safety": {"state": "clear", "reason_codes": []},
    }
    value.update(changes)
    return value


def _build(**changes):
    values = {
        "as_of": date(2026, 8, 30),
        "profile": _profile(),
        "training_dates": [
            "2026-08-09", "2026-08-12", "2026-08-15",
            "2026-08-18", "2026-08-24", "2026-08-27",
        ],
        "readiness_dates": [f"2026-08-{day:02d}" for day in range(20, 27)],
        "exact_readiness_pain": False,
        "recent_readiness_pain": False,
        "split_audit": _audit(),
    }
    values.update(changes)
    return proposal.build_proposal(**values)


def test_proposal_window_is_four_contiguous_seven_day_blocks():
    window = proposal.proposal_window(date(2026, 8, 30))

    assert window == {
        "kind": "four_consecutive_seven_day_blocks",
        "start": "2026-08-30",
        "end": "2026-09-26",
        "calendar_days": 28,
        "weeks": [
            {"week_number": 1, "start": "2026-08-30", "end": "2026-09-05"},
            {"week_number": 2, "start": "2026-09-06", "end": "2026-09-12"},
            {"week_number": 3, "start": "2026-09-13", "end": "2026-09-19"},
            {"week_number": 4, "start": "2026-09-20", "end": "2026-09-26"},
        ],
    }


def test_available_proposal_preserves_structural_facts_without_prescribing():
    result = _build()

    assert result["state"] == "available"
    assert result["reason_codes"] == []
    assert result["proposal"]["current_template_facts"]["templates"] == [{
        "template_key": "push",
        "title": "Push",
        "exercises": [{
            "name": "Bench press",
            "sets_per_template_occurrence": 3,
        }],
    }]
    for week in result["proposal"]["weeks"]:
        assert week["assigned_sessions"] is None
        assert week["weekly_frequency"] is None
        assert week["weekday_schedule"] is None
        assert week["template_sequence"] is None
        assert week["prescription_changes"] == []
    serialized_copy = " ".join((
        result["proposal"]["summary"],
        result["proposal"]["rationale"],
    )).lower()
    for forbidden in ("balanced", "optimal", "effective", "overtrained", "plateau", "new best"):
        assert forbidden not in serialized_copy
    assert json.dumps(result, sort_keys=True) == json.dumps(_build(), sort_keys=True)


@pytest.mark.parametrize("goal", ["strength", "hypertrophy", "strength_hypertrophy"])
def test_only_supported_goals_can_be_available(goal):
    assert _build(profile=_profile(primary_goal=goal))["state"] == "available"


def test_ordered_profile_scope_and_safety_gates_abstain():
    result = _build(
        profile=_profile(
            primary_goal="other",
            available_days_per_week=0,
            constraints=["LEAK_PRIVATE_CONSTRAINT"],
            pain_injury_status="present",
            nutrition_safety_status="concern",
        ),
        exact_readiness_pain=True,
        recent_readiness_pain=True,
    )

    assert result["state"] == "abstained"
    assert result["proposal"] is None
    assert result["reason_codes"] == [
        "goal_outside_strength_hypertrophy_v1",
        "no_training_days_available",
        "nutrition_safety_concern",
        "constraints_require_manual_review",
        "pain_injury_present",
        "exact_date_readiness_pain_reported",
        "readiness_pain_recent_week",
    ]
    assert "LEAK_PRIVATE_CONSTRAINT" not in json.dumps(result)


def test_target_timeline_must_cover_horizon_and_horizon_overflow_fails():
    assert _build(profile=_profile(
        timeline_kind="target_date", target_date="2026-09-25"
    ))["reason_codes"] == ["timeline_shorter_than_proposal_horizon"]
    assert _build(profile=_profile(
        timeline_kind="target_date", target_date="2026-09-26"
    ))["state"] == "available"
    with pytest.raises(OverflowError):
        proposal.proposal_window(date.max)


def test_baseline_counts_sessions_not_distinct_training_dates():
    result = _build(training_dates=[
        "2026-08-09", "2026-08-09", "2026-08-12",
        "2026-08-15", "2026-08-18", "2026-08-27",
    ])
    assert result["state"] == "available"
    assert result["evidence"]["baseline"]["completed_workout_sessions"] == 6


def test_baseline_and_split_gates_are_stable_and_ordered():
    result = _build(
        training_dates=["2026-08-20"],
        readiness_dates=[],
        split_audit=_audit(state="partial"),
    )
    assert result["reason_codes"] == [
        "training_history_insufficient_workouts",
        "training_history_insufficient_span",
        "readiness_history_insufficient_days",
        "current_split_audit_not_ready",
    ]
    assert result["proposal"] is None
