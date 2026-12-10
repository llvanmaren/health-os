from copy import deepcopy

import pytest

from app import recommendation_evaluation as evaluation


WINDOW = {"start": "2026-08-17", "end": "2026-08-23", "calendar_days": 7, "evaluable_on": "2026-08-24"}


def evidence(signal, value):
    return {
        "signal": signal, "status": "known", "value": value, "unit": "count",
        "observed_on": None, "window_start": None, "window_end": None,
        "source_type": "workouts", "source_revision_id": None,
        "freshness": "current", "derivation": "count_completed_workout_sessions_v1",
    }


def recommendation(policy_version="1.1.0", domain="training"):
    return {
        "revision_id": 11, "as_of_date": "2026-08-17",
        "domain": domain,
        "policy_id": "hosweekly-training-1", "policy_version": policy_version,
        "recommendation": {"schema_version": 1, "code": "training_frequency_add_one_session"},
        "evidence": [
            evidence("training_baseline_sessions_per_week", 2),
            evidence("training_proposed_sessions_for_outcome_window", 3),
            evidence("training_target_sessions_per_week", 4),
        ],
    }


def decision(kind="accept", revision_id=31, modification=None):
    return {
        "recommendation_revision_id": 11, "decision_revision_id": revision_id,
        "decision": kind, "modification": modification,
    }


def observed(sessions=3):
    return {
        "state": "complete", "reason_code": None, "window": WINDOW,
        "observed_sessions": sessions, "observed_session_ids": list(range(1, sessions + 1)),
        "observed_session_dates": ["2026-08-18"] * sessions,
        "target_sessions_per_week": 4, "comparison_to_target": "below_target",
        "source_type": "workouts", "derivation": "count_completed_workout_sessions_v1",
    }


def followthrough(status="followed", sessions=3, decision_revision_id=31):
    return {
        "followthrough_revision_id": 71, "recommendation_revision_id": 11,
        "decision_revision_id": decision_revision_id,
        "outcome_window": {"start": WINDOW["start"], "end": WINDOW["end"]},
        "reported_status": status, "observed_at_confirmation": observed(sessions),
    }


def evaluate(**overrides):
    values = {
        "recommendation": recommendation(), "decision": decision(),
        "followthrough": followthrough(), "current_observed": observed(),
        "as_of": "2026-08-24",
    }
    values.update(overrides)
    return evaluation.evaluate_training_execution(**values)


def test_accept_followed_at_threshold_is_met_action():
    result = evaluate()
    assert result["state"] == "evaluated"
    assert result["classification"] == "met_action"
    assert result["expected_sessions"] == 3
    assert result["observed_sessions"] == 3
    assert result["refinement_permission"] == "hold"


def test_accept_followed_below_threshold_is_below_action():
    result = evaluate(followthrough=followthrough(sessions=2), current_observed=observed(2))
    assert result["state"] == "evaluated"
    assert result["classification"] == "below_action"
    assert result["refinement_permission"] == "review_feasibility"


def test_keep_uses_baseline_instead_of_proposed_threshold():
    result = evaluate(decision=decision("keep"), followthrough=followthrough(sessions=2), current_observed=observed(2))
    assert result["expected_sessions"] == 2
    assert result["classification"] == "met_action"


def test_modify_abstains_without_parsing_free_text():
    result = evaluate(decision=decision("modify", modification={"summary": "Try 9 sessions"}))
    assert result["state"] == "abstained"
    assert result["reason_code"] == "modified_action_not_typed"
    assert result["expected_sessions"] is None


@pytest.mark.parametrize("kind", ["reject", "discuss"])
def test_reject_and_discuss_are_not_tested(kind):
    result = evaluate(decision=decision(kind), followthrough=None)
    assert result["state"] == "not_tested"
    assert result["classification"] is None
    assert result["refinement_permission"] == "none"


@pytest.mark.parametrize("status", ["partially_followed", "not_followed", "unknown"])
def test_non_followed_reports_are_not_tested(status):
    result = evaluate(followthrough=followthrough(status=status))
    assert result["state"] == "not_tested"
    assert result["reason_code"] == f"user_reported_{status}"


@pytest.mark.parametrize("bad", [True, -1, "3", 1.5, None])
def test_malformed_typed_action_fails_closed(bad):
    rec = recommendation()
    rec["evidence"][1]["value"] = bad
    if bad is None:
        rec["evidence"][1]["status"] = "unknown"
    result = evaluate(recommendation=rec)
    assert result["state"] == "abstained"
    assert result["reason_code"] == "typed_action_unreadable"


def test_conflicting_duplicate_typed_signal_fails_closed():
    rec = recommendation()
    rec["evidence"].append(evidence("training_proposed_sessions_for_outcome_window", 4))
    assert evaluate(recommendation=rec)["reason_code"] == "typed_action_unreadable"


@pytest.mark.parametrize(
    "code,baseline,target,proposed",
    [
        ("training_frequency_add_one_session", 8, 4, 99),
        ("training_frequency_add_one_session", 2, 4, 4),
        ("training_hold_on_track", 3, 4, 4),
        ("training_hold_on_track_target_zero", 0, 1, 0),
    ],
)
def test_impossible_code_specific_typed_action_derivation_fails_closed(
    code, baseline, target, proposed
):
    rec = recommendation()
    rec["recommendation"]["code"] = code
    values = {
        "training_baseline_sessions_per_week": baseline,
        "training_target_sessions_per_week": target,
        "training_proposed_sessions_for_outcome_window": proposed,
    }
    for item in rec["evidence"]:
        item["value"] = values[item["signal"]]
    result = evaluate(recommendation=rec)
    assert result["state"] == "abstained"
    assert result["reason_code"] == "typed_action_derivation_invalid"


def test_old_policy_is_not_retroactively_evaluated():
    result = evaluate(recommendation=recommendation("1.0.0"))
    assert result["state"] == "abstained"
    assert result["reason_code"] == "unsupported_recommendation_policy"


def test_generic_domain_cannot_impersonate_the_weekly_training_policy():
    result = evaluate(recommendation=recommendation(domain="general"))
    assert result["state"] == "abstained"
    assert result["reason_code"] == "unsupported_recommendation_policy"


def test_wrong_window_or_incomplete_window_abstains():
    wrong = followthrough()
    wrong["outcome_window"]["end"] = "2026-08-22"
    assert evaluate(followthrough=wrong)["reason_code"] == "outcome_window_mismatch"
    assert evaluate(as_of="2026-08-23")["reason_code"] == "outcome_window_incomplete"


def test_id_and_decision_head_mismatches_abstain():
    bad_decision = decision(); bad_decision["recommendation_revision_id"] = 99
    assert evaluate(decision=bad_decision)["reason_code"] == "decision_recommendation_mismatch"
    bad_ft = followthrough(decision_revision_id=30)
    assert evaluate(followthrough=bad_ft)["reason_code"] == "followthrough_decision_mismatch"
    bad_ft = followthrough(); bad_ft["recommendation_revision_id"] = 99
    assert evaluate(followthrough=bad_ft)["reason_code"] == "followthrough_recommendation_mismatch"


@pytest.mark.parametrize("kind", ["reject", "discuss"])
def test_reject_and_discuss_with_unreadable_decision_id_fail_closed(kind):
    malformed = decision(kind)
    malformed["decision_revision_id"] = None
    assert evaluate(decision=malformed)["reason_code"] == "decision_unreadable"


def test_followed_report_that_frozen_logs_contradict_is_visible_conflict():
    result = evaluate(followthrough=followthrough(sessions=0), current_observed=observed(0))
    assert result["state"] == "evaluated"
    assert result["classification"] == "evidence_conflict"
    assert result["user_reported_status"] == "followed"
    assert result["observed_sessions"] == 0
    assert result["refinement_permission"] == "none"


def test_backfill_that_changes_classification_abstains_from_refinement():
    result = evaluate(followthrough=followthrough(sessions=2), current_observed=observed(3))
    assert result["state"] == "abstained"
    assert result["reason_code"] == "canonical_evidence_changed_classification"
    assert result["refinement_permission"] == "none"


def test_output_is_explicitly_non_causal():
    blob = repr(evaluate()).lower()
    assert evaluation.LIMITATIONS == [
        "does_not_measure_strength_or_hypertrophy",
        "does_not_establish_causality",
        "single_seven_day_window",
    ]
    for banned in ("worked", "effective", "caused", "proved"):
        assert banned not in blob
