"""Pure, side-effect-free bounded four-week stabilization proposal policy."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import coaching_eligibility
from . import coaching_profile

SCHEMA_VERSION = 1
POLICY_ID = "hos-four-week-strength-hypertrophy-stabilization"
POLICY_VERSION = "1.0.0"
SUPPORTED_GOALS = {"strength", "hypertrophy", "strength_hypertrophy"}


def server_utc_today() -> date:
    return datetime.now(timezone.utc).date()


def resolve_date(value: Any, *, server_today: date) -> date:
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("date is required")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value or abs((parsed - server_today).days) > 1:
        raise ValueError("date outside browser-local skew")
    # Validate both required windows before any storage read begins.
    baseline_window(parsed)
    proposal_window(parsed)
    return parsed


UNKNOWN_FIELDS = [
    "planned_weekly_frequency",
    "weekday_schedule",
    "template_rotation_order",
    "planned_weekly_sets",
    "muscle_group_coverage",
    "movement_pattern_coverage",
    "direct_indirect_sets",
    "rep_ranges",
    "load_targets",
    "rir",
    "tempo",
    "rest_intervals",
    "range_of_motion",
    "technique",
    "progression_method",
    "deload_method",
    "equipment_compatibility",
    "preference_alignment",
    "efficacy",
]


def proposal_window(as_of: date) -> dict:
    """Return four explicit, contiguous seven-day blocks beginning on ``as_of``."""
    end = as_of + timedelta(days=27)
    weeks = []
    for index in range(4):
        start = as_of + timedelta(days=index * 7)
        weeks.append({
            "week_number": index + 1,
            "start": start.isoformat(),
            "end": (start + timedelta(days=6)).isoformat(),
        })
    return {
        "kind": "four_consecutive_seven_day_blocks",
        "start": as_of.isoformat(),
        "end": end.isoformat(),
        "calendar_days": 28,
        "weeks": weeks,
    }


def baseline_window(as_of: date) -> dict:
    return {
        "start": (as_of - timedelta(days=21)).isoformat(),
        "end": (as_of - timedelta(days=1)).isoformat(),
        "calendar_days": 21,
        "complete_days_only": True,
    }


def _summarize_training_sessions(dates: list[str]) -> dict:
    ordered = sorted(dates)
    if not ordered:
        return {"count": 0, "first_date": None, "last_date": None, "span_days": None}
    first, last = ordered[0], ordered[-1]
    span = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
    return {
        "count": len(ordered), "first_date": first, "last_date": last, "span_days": span,
    }


def _append(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)


def _profile_reasons(profile: dict | None, *, horizon_end: str) -> list[str]:
    if profile is None:
        return [coaching_profile.REASON_PROFILE_MISSING]
    reasons: list[str] = []
    for field in coaching_profile.PROFILE_FIELDS:
        if field not in coaching_profile.TRAINING_ELIGIBILITY_FIELDS:
            continue
        if not coaching_profile.field_is_known(profile, field):
            _append(reasons, coaching_profile.FIELD_UNKNOWN_REASONS[field])
    goal = profile.get("primary_goal")
    if goal is not None and goal not in SUPPORTED_GOALS:
        _append(reasons, "goal_outside_strength_hypertrophy_v1")
    if profile.get("available_days_per_week") == 0:
        _append(reasons, "no_training_days_available")
    if (
        profile.get("timeline_kind") == "target_date"
        and isinstance(profile.get("target_date"), str)
        and profile["target_date"] < horizon_end
    ):
        _append(reasons, "timeline_shorter_than_proposal_horizon")
    nutrition = profile.get("nutrition_safety_status")
    if nutrition == "unknown" or nutrition is None:
        _append(reasons, "nutrition_safety_unknown")
    elif nutrition == "concern":
        _append(reasons, "nutrition_safety_concern")
    if profile.get("constraints"):
        _append(reasons, "constraints_require_manual_review")
    return reasons


def _template_facts(split_audit: dict) -> dict:
    snapshot = split_audit["template_snapshot"]
    return {
        "temporal_scope": "current_snapshot_not_historical",
        "source": "saved_app_setting",
        "template_order_semantics": "display_order_only_not_rotation_order",
        "templates": [
            {
                "template_key": template["key"],
                "title": template["title"],
                "exercises": [
                    {
                        "name": exercise["name"],
                        "sets_per_template_occurrence": exercise["sets"],
                    }
                    for exercise in template["exercises"]
                ],
            }
            for template in snapshot["templates"]
        ],
    }


def _proposal_weeks(window: dict) -> list[dict]:
    return [
        {
            **week,
            "mode": "hold_current_template_pool",
            "template_pool_ref": "current_template_facts",
            "assigned_sessions": None,
            "weekly_frequency": None,
            "weekday_schedule": None,
            "template_sequence": None,
            "prescription_changes": [],
        }
        for week in window["weeks"]
    ]


def unavailable_proposal(*, as_of: date, reason_codes: list[str]) -> dict:
    """Return a stable fail-closed response without exposing raw storage errors."""
    try:
        window = proposal_window(as_of)
    except OverflowError:
        window = None
    return {
        "schema_version": SCHEMA_VERSION,
        "policy": {"id": POLICY_ID, "version": POLICY_VERSION},
        "state": "unavailable",
        "reason_codes": list(dict.fromkeys(reason_codes)),
        "as_of_date": as_of.isoformat(),
        "proposal_window": window,
        "proposal": None,
        "evidence": {},
        "unknowns": list(UNKNOWN_FIELDS),
        "provenance": {"external_services_used": False},
    }


def build_proposal(
    *,
    as_of: date,
    profile: dict | None,
    training_dates: list[str],
    readiness_dates: list[str],
    exact_readiness_pain: bool,
    recent_readiness_pain: bool,
    split_audit: dict,
) -> dict:
    """Evaluate all deterministic gates over already-read, normalized evidence."""
    window = proposal_window(as_of)
    baseline = baseline_window(as_of)
    training = _summarize_training_sessions(training_dates)
    readiness = coaching_eligibility.summarize_dated_history(readiness_dates)
    reasons = _profile_reasons(profile, horizon_end=window["end"])

    if profile and profile.get("pain_injury_status") == "present":
        _append(reasons, coaching_profile.REASON_PAIN_INJURY_PRESENT)
    if exact_readiness_pain:
        _append(reasons, "exact_date_readiness_pain_reported")
    if recent_readiness_pain:
        _append(reasons, "readiness_pain_recent_week")
    if training["count"] < coaching_eligibility.TRAINING_MIN_WORKOUTS:
        _append(reasons, coaching_eligibility.REASON_TRAINING_HISTORY_INSUFFICIENT_WORKOUTS)
    if training["span_days"] is None or training["span_days"] < coaching_eligibility.TRAINING_MIN_SPAN_DAYS:
        _append(reasons, coaching_eligibility.REASON_TRAINING_HISTORY_INSUFFICIENT_SPAN)
    if readiness["count"] < coaching_eligibility.READINESS_MIN_DAYS:
        _append(reasons, coaching_eligibility.REASON_READINESS_HISTORY_INSUFFICIENT_DAYS)

    snapshot = split_audit.get("template_snapshot", {})
    if split_audit.get("state") != "ready":
        _append(reasons, "current_split_audit_not_ready")
    if snapshot.get("status") != "known":
        _append(reasons, "current_template_snapshot_not_known")
    templates = snapshot.get("templates") if isinstance(snapshot.get("templates"), list) else []
    if not templates:
        _append(reasons, "current_template_pool_empty")
    elif not any(template.get("exercises") for template in templates if isinstance(template, dict)):
        _append(reasons, "current_template_exercises_empty")
    if split_audit.get("safety", {}).get("state") != "clear":
        _append(reasons, "current_split_safety_not_clear")

    state = "available" if not reasons else "abstained"
    template_facts = _template_facts(split_audit) if state == "available" else None
    proposal = None
    if state == "available":
        proposal = {
            "kind": "stabilize_current_template_snapshot",
            "goal_context": profile["primary_goal"],
            "summary": "Keep the current saved template structure unchanged for four weeks while collecting comparable training evidence.",
            "rationale": "The current coaching profile and baseline are sufficient to describe a bounded observation block, but the stored data does not establish a weekly schedule, muscle coverage, technique, effort prescription, or progression method.",
            "requires_review": True,
            "applies_nothing": True,
            "confidence": {
                "level": "limited",
                "basis": [
                    "current_profile_training_fields_complete",
                    "training_baseline_sufficient",
                    "current_template_snapshot_known",
                ],
                "limitations": [
                    "weekly_frequency_unknown",
                    "template_rotation_order_unknown",
                    "progression_method_unknown",
                ],
            },
            "current_template_facts": template_facts,
            "weeks": _proposal_weeks(window),
        }

    profile_evidence: dict[str, Any] | None = None
    if profile is not None:
        profile_evidence = {
            "source_type": "coaching_profile_revision",
            "source_revision_id": profile.get("revision_id"),
            "effective_date": profile.get("effective_date"),
            "primary_goal": profile.get("primary_goal"),
            "available_days_per_week": {
                "value": profile.get("available_days_per_week"),
                "semantics": "availability_capacity_not_prescribed_frequency",
            },
            "session_duration_minutes": profile.get("session_duration_minutes"),
        }
    audit_window = split_audit.get("evidence_window", {})
    observed = split_audit.get("observed", {})
    split_evidence = {
        "source_policy": "current_split_audit_v1",
        "state": split_audit.get("state"),
        "evidence_window": {
            key: audit_window.get(key) for key in ("kind", "start", "end")
        },
        "template_count": snapshot.get("template_count", 0),
        "completed_sessions": observed.get("completed_sessions", 0),
        "performed_sets": observed.get("performed_sets", 0),
        "template_temporal_scope": "current_snapshot_not_historical",
        "exercise_identity_rule": split_audit.get("coverage", {}).get("identity_rule"),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "policy": {"id": POLICY_ID, "version": POLICY_VERSION},
        "state": state,
        "reason_codes": reasons,
        "as_of_date": as_of.isoformat(),
        "proposal_window": window,
        "proposal": proposal,
        "evidence": {
            "profile": profile_evidence,
            "baseline": {
                "window": baseline,
                "completed_workout_sessions": training["count"],
                "workout_span_days": training["span_days"],
                "readiness_checkin_days": readiness["count"],
                "policy_thresholds": {
                    "minimum_workouts": coaching_eligibility.TRAINING_MIN_WORKOUTS,
                    "minimum_workout_span_days": coaching_eligibility.TRAINING_MIN_SPAN_DAYS,
                    "minimum_readiness_days": coaching_eligibility.READINESS_MIN_DAYS,
                },
            },
            "split_audit": split_evidence,
            "safety": {
                "state": "clear" if not any(code in reasons for code in (
                    coaching_profile.REASON_PAIN_INJURY_PRESENT,
                    "exact_date_readiness_pain_reported",
                    "readiness_pain_recent_week",
                )) else "abstain",
                "profile_as_of": as_of.isoformat(),
                "exact_date_readiness_checked": as_of.isoformat(),
                "recent_readiness_window": {
                    "start": (as_of - timedelta(days=7)).isoformat(),
                    "end": (as_of - timedelta(days=1)).isoformat(),
                },
                "reason_codes": [code for code in reasons if code in {
                    coaching_profile.REASON_PAIN_INJURY_PRESENT,
                    "exact_date_readiness_pain_reported",
                    "readiness_pain_recent_week",
                }],
            },
        },
        "unknowns": list(UNKNOWN_FIELDS),
        "provenance": {
            "profile_precedence": "latest_effective_date_lte_as_of_then_highest_revision_id",
            "template_precedence": "current_saved_workout_templates_setting",
            "workout_precedence": "canonical_workout_rows_with_at_least_one_stored_set",
            "performed_set_rule": "stored_workout_sets_with_positive_reps",
            "readiness_precedence": "highest_revision_id_per_exact_date",
            "external_services_used": False,
        },
    }
