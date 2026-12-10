"""Pure weekly training-frequency execution evaluation.

This module evaluates only whether one typed frequency action was executed in its
fixed seven-day window.  It does not evaluate physiology, efficacy, or causality.
"""
from __future__ import annotations

from datetime import date, timedelta

SCHEMA_VERSION = 1
POLICY_ID = "hosweekly-training-execution-evaluation"
POLICY_VERSION = "1.0.0"
SUPPORTED_RECOMMENDATION_POLICY_ID = "hosweekly-training-1"
SUPPORTED_RECOMMENDATION_POLICY_VERSION = "1.1.0"
SCOPE = "training_frequency_execution_only"
LIMITATIONS = [
    "does_not_measure_strength_or_hypertrophy",
    "does_not_establish_causality",
    "single_seven_day_window",
]

_BASELINE_SIGNAL = "training_baseline_sessions_per_week"
_PROPOSED_SIGNAL = "training_proposed_sessions_for_outcome_window"
_TARGET_SIGNAL = "training_target_sessions_per_week"
_BASELINE_HOLD_CODES = {
    "training_hold_conflicting_signals",
    "training_hold_on_track",
    "training_hold_single_down_week",
    "training_hold_review_feasibility",
}


def _positive_id(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _session_count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _iso_date(value):
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _typed_signal(evidence, signal):
    matches = []
    for item in evidence if isinstance(evidence, list) else ():
        if isinstance(item, dict) and item.get("signal") == signal:
            matches.append(item)
    if len(matches) != 1:
        return None
    item = matches[0]
    if item.get("status") != "known":
        return None
    return _session_count(item.get("value"))


def _typed_action_is_possible(rec, baseline, proposed, target):
    code = (rec.get("recommendation") or {}).get("code")
    if None in {baseline, proposed, target}:
        return False
    if code == "training_frequency_add_one_session":
        return baseline < target and proposed == min(target, baseline + 1)
    if code == "training_hold_on_track_target_zero":
        return target == 0 and proposed == 0
    if code in _BASELINE_HOLD_CODES:
        return proposed == baseline
    if code == "training_hold_evaluated_threshold":
        # The carried-forward threshold is frozen from the prior evaluation;
        # it need not equal this snapshot's recent count, but cannot exceed the
        # still-frozen profile capacity target.
        return proposed <= target
    return False


def _base(*, recommendation, decision, followthrough, window):
    return {
        "schema_version": SCHEMA_VERSION,
        "state": "abstained",
        "reason_code": None,
        "scope": SCOPE,
        "policy": {"id": POLICY_ID, "version": POLICY_VERSION},
        "recommendation_revision_id": _positive_id((recommendation or {}).get("revision_id")),
        "decision_revision_id": _positive_id((decision or {}).get("decision_revision_id")),
        "followthrough_revision_id": _positive_id(
            (followthrough or {}).get("followthrough_revision_id")
        ),
        "outcome_window": window,
        "expected_sessions": None,
        "observed_sessions": None,
        "user_reported_status": (followthrough or {}).get("reported_status"),
        "classification": None,
        "refinement_permission": "none",
        "summary": "Health OS abstained from evaluating this execution window.",
        "limitations": list(LIMITATIONS),
    }


def _finish(result, *, state, reason, classification=None, permission="none", summary):
    result.update(
        state=state,
        reason_code=reason,
        classification=classification,
        refinement_permission=permission,
        summary=summary,
    )
    return result


def _observed_sessions(observed):
    if not isinstance(observed, dict):
        return None
    complete = (
        observed.get("state") == "complete"
        or (
            observed.get("window_state") == "evaluable"
            and observed.get("completeness") == "complete"
        )
    )
    if not complete:
        return None
    return _session_count(observed.get("observed_sessions"))


def evaluate_training_execution(
    *, recommendation, decision, followthrough, current_observed, as_of
) -> dict:
    """Evaluate one immutable recommendation/decision/follow-through topology."""
    rec = recommendation if isinstance(recommendation, dict) else {}
    dec = decision if isinstance(decision, dict) else {}
    ft = followthrough if isinstance(followthrough, dict) else {}
    as_of_date = _iso_date(as_of)
    anchor = _iso_date(rec.get("as_of_date"))
    window = None
    if anchor is not None:
        try:
            window = {
                "start": anchor.isoformat(),
                "end": (anchor + timedelta(days=6)).isoformat(),
            }
        except OverflowError:
            window = None
    result = _base(recommendation=rec, decision=dec, followthrough=ft, window=window)

    if (
        rec.get("domain") != "training"
        or rec.get("policy_id") != SUPPORTED_RECOMMENDATION_POLICY_ID
        or rec.get("policy_version") != SUPPORTED_RECOMMENDATION_POLICY_VERSION
    ):
        return _finish(
            result, state="abstained", reason="unsupported_recommendation_policy",
            summary="This recommendation policy is not eligible for execution evaluation.",
        )
    rec_id = _positive_id(rec.get("revision_id"))
    dec_id = _positive_id(dec.get("decision_revision_id"))
    if rec_id is None or anchor is None or window is None:
        return _finish(result, state="abstained", reason="recommendation_unreadable",
                       summary="The recommendation binding could not be read.")
    if _positive_id(dec.get("recommendation_revision_id")) != rec_id:
        return _finish(result, state="abstained", reason="decision_recommendation_mismatch",
                       summary="The current decision belongs to a different recommendation.")

    kind = dec.get("decision")
    if dec_id is None:
        return _finish(result, state="abstained", reason="decision_unreadable",
                       summary="The current decision could not be evaluated.")
    if kind in {"reject", "discuss"}:
        return _finish(
            result, state="not_tested", reason=f"decision_{kind}",
            summary="This decision did not define an action to test in this window.",
        )
    if kind == "modify":
        return _finish(
            result, state="abstained", reason="modified_action_not_typed",
            summary="Modified free text is not parsed as a training-frequency action.",
        )
    if kind not in {"accept", "keep"}:
        return _finish(result, state="abstained", reason="decision_unreadable",
                       summary="The current decision could not be evaluated.")

    baseline = _typed_signal(rec.get("evidence"), _BASELINE_SIGNAL)
    proposed = _typed_signal(rec.get("evidence"), _PROPOSED_SIGNAL)
    target = _typed_signal(rec.get("evidence"), _TARGET_SIGNAL)
    if baseline is None or proposed is None or target is None:
        return _finish(result, state="abstained", reason="typed_action_unreadable",
                       summary="The typed training-frequency action is missing or malformed.")
    if not _typed_action_is_possible(rec, baseline, proposed, target):
        return _finish(result, state="abstained", reason="typed_action_derivation_invalid",
                       summary="The typed training-frequency action contradicts its policy code.")
    expected = proposed if kind == "accept" else baseline
    result["expected_sessions"] = expected

    if _positive_id(ft.get("recommendation_revision_id")) != rec_id:
        return _finish(result, state="abstained", reason="followthrough_recommendation_mismatch",
                       summary="The follow-through belongs to a different recommendation.")
    if _positive_id(ft.get("decision_revision_id")) != dec_id:
        return _finish(result, state="abstained", reason="followthrough_decision_mismatch",
                       summary="Follow-through has not been recorded for the current decision.")
    ft_window = ft.get("outcome_window")
    if not isinstance(ft_window, dict) or {
        "start": ft_window.get("start"), "end": ft_window.get("end")
    } != window:
        return _finish(result, state="abstained", reason="outcome_window_mismatch",
                       summary="The follow-through describes a different outcome window.")
    window_end = _iso_date(window["end"])
    if as_of_date is None or window_end is None or as_of_date <= window_end:
        return _finish(result, state="abstained", reason="outcome_window_incomplete",
                       summary="The complete seven-day outcome window is not available yet.")

    reported = ft.get("reported_status")
    result["user_reported_status"] = reported
    if reported in {"partially_followed", "not_followed", "unknown"}:
        return _finish(
            result, state="not_tested", reason=f"user_reported_{reported}",
            summary="The user report does not mark this bounded action as fully followed.",
        )
    if reported != "followed":
        return _finish(result, state="abstained", reason="followthrough_unreadable",
                       summary="The user-reported follow-through could not be read.")

    frozen = _observed_sessions(ft.get("observed_at_confirmation"))
    current = _observed_sessions(current_observed)
    if frozen is None or current is None:
        return _finish(result, state="abstained", reason="observed_evidence_unreadable",
                       summary="Canonical completed-session evidence could not be read.")
    result["observed_sessions"] = frozen

    frozen_class = "met_action" if frozen >= expected else "below_action"
    current_class = "met_action" if current >= expected else "below_action"
    if frozen != current and frozen_class != current_class:
        return _finish(
            result, state="abstained", reason="canonical_evidence_changed_classification",
            summary="Canonical logs changed after confirmation and would change the classification.",
        )
    if frozen == 0 and expected > 0:
        return _finish(
            result, state="evaluated", reason=None, classification="evidence_conflict",
            summary="The user reported followed, while canonical logs show zero completed sessions.",
        )
    permission = "hold" if frozen_class == "met_action" else "review_feasibility"
    summary = (
        f"Canonical logs show {frozen} completed session(s) against the "
        f"decision-specific threshold of {expected}. This evaluates execution only."
    )
    return _finish(
        result, state="evaluated", reason=None, classification=frozen_class,
        permission=permission, summary=summary,
    )
