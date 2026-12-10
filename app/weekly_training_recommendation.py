"""Deterministic weekly training-frequency recommendation (issue #29, #50 Release 1).

Decision contract (priority order when not abstaining):
  1. Conflict: training increased while adequately sampled mean soreness worsened >=1
     and energy dropped >=1; OR training below target while strict majority of known
     recent intents are rest.
     Code: training_hold_conflicting_signals
  2. Add one session: target T>=1 and both recent and prior weeks below T.
     Code: training_frequency_add_one_session
  3. On-track: recent sessions >= T.
     Code: training_hold_on_track
  4. Hold: recent below T, only one down week.
     Code: training_hold_single_down_week

Abstention (zero recommendations) when:
  - Training eligibility not met (covers profile completeness, profile pain, history)
  - Any readiness pain check-in in the recent week (anchor-7..anchor-1)
  - Nutrition safety concern on the profile
  - The prior training recommendation has no decision or its evaluation window is open

Design invariants (mirror coaching_eligibility.py):
  - Pure and side-effect-free. Every value is passed in; nothing connects or writes.
  - Zero is a known count, not missing. Unknown values are null with explicit status.
  - Confidence is deterministic and quotes actual counts.
  - All snapshot dates are bounded by the anchor date (no future dates stored).
  - Frequency only: no exercise, load, reps, or session content in the recommendation.
"""
from __future__ import annotations

from datetime import date, timedelta

# --------------------------------------------------------------------------- #
# Policy constants
# --------------------------------------------------------------------------- #

POLICY_ID = "hosweekly-training-1"
POLICY_VERSION = "1.1.0"
REFINEMENT_POLICY_ID = "hosweekly-training-refinement"
REFINEMENT_POLICY_VERSION = "1.0.0"

# Generation permission is a
# separate additive contract so it can evolve without forcing a PWA shell bump
# merely to keep the client's expected recommendation-content version aligned.
GENERATION_GATE_POLICY_ID = "hosweekly-training-generation-gates"
GENERATION_GATE_POLICY_VERSION = "1.0.0"

CODES = (
    "training_hold_conflicting_signals",
    "training_frequency_add_one_session",
    "training_hold_on_track",
    "training_hold_on_track_target_zero",
    "training_hold_single_down_week",
    "training_hold_evaluated_threshold",
    "training_hold_review_feasibility",
)

# Minimum distinct sample days required in *each* window for C1 (soreness+energy
# worsening) to fire. Two or fewer observations are considered insufficient to
# distinguish signal from noise; missing data must never trigger conflict.
MIN_CONFLICT_SAMPLES = 3

# Evaluation-window / unresolved-decision abstention gate (issue #50 Release 1).
# A prior training recommendation must be decided and its evaluation window must
# have elapsed before a new one can be generated.
REASON_PRIOR_DECISION_PENDING = "prior_decision_pending"
REASON_EVALUATION_WINDOW_OPEN = "evaluation_window_open"

# Must match coaching_eligibility.OUTCOME_WINDOW_DAYS (7); kept local to avoid
# a circular import between the two pure modules.
EVALUATION_WINDOW_DAYS = 7

# --------------------------------------------------------------------------- #
# Human-readable content (frequency only; no exercise/load/rep content)
# --------------------------------------------------------------------------- #

_SUMMARIES = {
    "training_hold_conflicting_signals": (
        "Training signals are mixed. Maintain current frequency without adding sessions."
    ),
    "training_frequency_add_one_session": (
        "Adding one training session this week is consistent with your target frequency."
    ),
    "training_hold_on_track": (
        "Training frequency is on track with your target. No change proposed."
    ),
    "training_hold_on_track_target_zero": (
        "Your target is zero sessions per week. No frequency increase is proposed."
    ),
    "training_hold_single_down_week": (
        "One week below target frequency. Holding current frequency before reassessing."
    ),
    "training_hold_evaluated_threshold": (
        "Hold the evaluated training frequency for another week."
    ),
    "training_hold_review_feasibility": (
        "Hold frequency and review what made the prior action difficult to test."
    ),
}

_RATIONALES = {
    "training_hold_conflicting_signals": (
        "Conflicting signals were detected in the recent week. "
        "No frequency increase is proposed while signals are ambiguous."
    ),
    "training_frequency_add_one_session": (
        "Both the recent week and the prior week recorded fewer sessions than your target. "
        "One additional session this week would move frequency toward the target."
    ),
    "training_hold_on_track": (
        "The recent week met or exceeded the training frequency target. "
        "Maintaining current frequency is appropriate."
    ),
    "training_hold_on_track_target_zero": (
        "The profile sets the target at 0 sessions per week. "
        "No frequency increase is proposed; update the profile to receive a frequency recommendation."
    ),
    "training_hold_single_down_week": (
        "The recent week was below the training frequency target, "
        "but the prior week met the target. One down week is within normal variation."
    ),
    "training_hold_evaluated_threshold": (
        "The prior typed action was carried out for one complete window. One execution "
        "window supports holding that threshold, not another increase."
    ),
    "training_hold_review_feasibility": (
        "The prior typed action was below threshold or not fully tested. Frequency is held "
        "while feasibility and constraints are reviewed."
    ),
}

_TRADEOFFS = {
    "training_hold_conflicting_signals": [
        "Holding frequency while signals are mixed reduces the risk of overreaching.",
        "If signals resolve, a frequency increase may be appropriate next week.",
    ],
    "training_frequency_add_one_session": [
        "Adding a session increases training stimulus and also fatigue; "
        "monitor how energy and soreness respond.",
        "Frequency only — session content, load, and exercise selection are not specified here.",
    ],
    "training_hold_on_track": [
        "Maintaining current frequency preserves consistency without added fatigue.",
        "Any adjustment to session content is a separate decision from frequency.",
    ],
    "training_hold_on_track_target_zero": [
        "A target of zero means no frequency guidance can be derived from the profile.",
        "Update available days per week in the coaching profile to enable frequency recommendations.",
    ],
    "training_hold_single_down_week": [
        "One down week is common and does not require an immediate response.",
        "If frequency remains below target for multiple weeks, reassessment may be warranted.",
    ],
    "training_hold_evaluated_threshold": [
        "One completed execution window does not establish a physiological benefit.",
        "No further frequency increase is proposed from this evaluation.",
    ],
    "training_hold_review_feasibility": [
        "Reviewing feasibility avoids treating an untested action as a policy failure.",
        "No frequency increase is proposed from incomplete or below-threshold execution.",
    ],
}


# --------------------------------------------------------------------------- #
# Window and key helpers
# --------------------------------------------------------------------------- #

def monday_anchor(as_of: date) -> date:
    """Return the Monday of the ISO week containing as_of."""
    return as_of - timedelta(days=as_of.weekday())


def request_key(anchor: date) -> str:
    """Deterministic idempotency key for one anchor week."""
    return f"{POLICY_ID}-{anchor.isoformat()}"


def recent_week_window(anchor: date) -> tuple[date, date]:
    """The 7 days immediately before the anchor: anchor-7 to anchor-1."""
    return anchor - timedelta(days=7), anchor - timedelta(days=1)


def prior_week_window(anchor: date) -> tuple[date, date]:
    """The 7 days before the recent week: anchor-14 to anchor-8."""
    return anchor - timedelta(days=14), anchor - timedelta(days=8)


# --------------------------------------------------------------------------- #
# Computation helpers
# --------------------------------------------------------------------------- #

def _count_in_range(dates: list[str], start: date, end: date) -> int:
    """Count deduplicated ISO date strings within [start, end] inclusive."""
    start_s, end_s = start.isoformat(), end.isoformat()
    return len({d for d in dates if start_s <= d <= end_s})


def _mean_or_none(values) -> float | None:
    """Arithmetic mean of non-None values, or None if no non-None values."""
    valid = [v for v in values if v is not None]
    return sum(valid) / len(valid) if valid else None


def _majority_rest(intents: list) -> bool | None:
    """True if a strict majority of KNOWN intents are 'rest'; None if no known intents."""
    known = [i for i in intents if i is not None]
    if not known:
        return None
    return sum(1 for i in known if i == "rest") > len(known) / 2


# --------------------------------------------------------------------------- #
# Conflict detection (reachable non-pain rules only)
# --------------------------------------------------------------------------- #

def _detect_conflict(
    *,
    target: int,
    recent_count: int,
    prior_count: int,
    soreness_recent: float | None,
    soreness_prior: float | None,
    soreness_recent_n: int = 0,
    soreness_prior_n: int = 0,
    energy_recent: float | None,
    energy_prior: float | None,
    energy_recent_n: int = 0,
    energy_prior_n: int = 0,
    recent_intents: list,
) -> bool:
    """Return True if any reachable non-pain conflict is detected.

    Conflict 1: training increased (recent > prior) while *adequately sampled*
    mean soreness worsened >=1 AND mean energy dropped >=1. "Adequately
    sampled" requires at least MIN_CONFLICT_SAMPLES distinct observation days
    for *both* soreness AND energy in *both* windows. Fewer samples, or any
    unknown value, leaves the signal ambiguous — missing data must never trigger.

    Conflict 2: training below target while a strict majority of KNOWN
    recent intents are rest.
    """
    # Conflict 1
    if recent_count > prior_count:
        adequate = (
            soreness_recent is not None
            and soreness_prior is not None
            and energy_recent is not None
            and energy_prior is not None
            and soreness_recent_n >= MIN_CONFLICT_SAMPLES
            and soreness_prior_n >= MIN_CONFLICT_SAMPLES
            and energy_recent_n >= MIN_CONFLICT_SAMPLES
            and energy_prior_n >= MIN_CONFLICT_SAMPLES
        )
        if adequate:
            soreness_worsened = soreness_recent - soreness_prior >= 1.0
            energy_dropped = energy_prior - energy_recent >= 1.0
            if soreness_worsened and energy_dropped:
                return True

    # Conflict 2
    if target >= 1 and recent_count < target:
        if _majority_rest(recent_intents) is True:
            return True

    return False


# --------------------------------------------------------------------------- #
# Main pure builder
# --------------------------------------------------------------------------- #

def build_training_recommendation(
    *,
    anchor: date,
    eligibility: dict,
    profile,
    readiness_pain_in_recent_week: bool,
    training_dates_baseline: list[str],
    soreness_recent: float | None,
    soreness_prior: float | None,
    soreness_recent_n: int = 0,
    soreness_prior_n: int = 0,
    energy_recent: float | None,
    energy_prior: float | None,
    energy_recent_n: int = 0,
    energy_prior_n: int = 0,
    recent_intents: list,
    latest_training_recommendation: dict | None = None,
    has_undecided_training_recommendation: bool = False,
    active_training_recommendations: list[dict] | None = None,
    prior_evaluation: dict | None = None,
) -> dict:
    """Build the weekly training recommendation or an abstention record.

    Returns a dict with:
      state: 'abstained' | 'available'
      abstention_reasons: list[str] | None
      code: str | None
      observation: dict | None
      recommendation: dict | None
      evidence: list | None
      anchor: str (ISO date)
      request_key: str
    """
    rkey = request_key(anchor)
    recent_start, recent_end = recent_week_window(anchor)
    prior_start, prior_end = prior_week_window(anchor)
    baseline_start = anchor - timedelta(days=21)
    baseline_end = anchor - timedelta(days=1)

    # ---- Abstention checks -------------------------------------------------- #
    # Order: eligibility (covers profile completeness, profile pain, history),
    # then recent-week readiness pain, then nutrition safety.
    abstention_reasons: list[str] = []

    training_elig = eligibility.get("eligibility", {}).get("training", {})
    if not training_elig.get("eligible", False):
        for reason in training_elig.get("reasons", []):
            if reason not in abstention_reasons:
                abstention_reasons.append(reason)

    if readiness_pain_in_recent_week:
        code = "readiness_pain_recent_week"
        if code not in abstention_reasons:
            abstention_reasons.append(code)

    if profile is not None and profile.get("nutrition_safety_status") == "concern":
        code = "nutrition_safety_concern"
        if code not in abstention_reasons:
            abstention_reasons.append(code)

    # Evaluation-window / unresolved-decision gate: current correction heads in
    # the training lane govern generation. A superseded row is immutable
    # history, not a live proposal. Only accept/modify/reject/keep resolve the
    # decision loop; discuss is explicitly still undecided. A current head blocks
    # date-independently while unresolved, and also while its evaluation window
    # remains open, including for backdated request anchors.
    if active_training_recommendations is not None:
        active_heads = active_training_recommendations
    else:
        active_heads = []
        if has_undecided_training_recommendation:
            active_heads.append({"as_of_date": None, "decision": None, "decided": False})
        if latest_training_recommendation is not None:
            active_heads.append(latest_training_recommendation)

    for active_head in active_heads:
        decision = None
        try:
            head_as_of_raw = active_head.get("as_of_date")
            head_as_of = (
                None if head_as_of_raw is None else date.fromisoformat(str(head_as_of_raw))
            )
            decision = active_head.get("decision")
            if decision is None and "decided" in active_head:
                decision = "keep" if active_head.get("decided") is True else None
            resolved = decision in {"accept", "modify", "reject", "keep"}
        except (TypeError, ValueError, AttributeError, OverflowError):
            head_as_of = None
            resolved = False
        if not resolved or head_as_of is None:
            _code = REASON_PRIOR_DECISION_PENDING
            if _code not in abstention_reasons:
                abstention_reasons.append(_code)
        elif anchor < head_as_of or (anchor - head_as_of).days < EVALUATION_WINDOW_DAYS:
            _code = REASON_EVALUATION_WINDOW_OPEN
            if _code not in abstention_reasons:
                abstention_reasons.append(_code)
        elif (
            active_head.get("is_refinement_cycle") is True
            and active_head.get("policy_version") == POLICY_VERSION
        ):
            evaluation = active_head.get("evaluation")
            if decision in {"accept", "keep"} and not isinstance(evaluation, dict):
                _code = "prior_evaluation_missing"
                if _code not in abstention_reasons:
                    abstention_reasons.append(_code)
            elif decision == "modify" or (
                isinstance(evaluation, dict)
                and (
                    evaluation.get("state") == "abstained"
                    or evaluation.get("classification") == "evidence_conflict"
                )
            ):
                _code = "prior_evaluation_abstained"
                if _code not in abstention_reasons:
                    abstention_reasons.append(_code)

    if isinstance(prior_evaluation, dict):
        prior_expected = prior_evaluation.get("expected_sessions")
        current_target = profile.get("available_days_per_week") if isinstance(profile, dict) else None
        if (
            prior_evaluation.get("state") == "evaluated"
            and prior_evaluation.get("classification") == "met_action"
            and isinstance(prior_expected, int)
            and not isinstance(prior_expected, bool)
            and isinstance(current_target, int)
            and not isinstance(current_target, bool)
            and prior_expected > current_target
            and "prior_evaluation_exceeds_current_target" not in abstention_reasons
        ):
            abstention_reasons.append("prior_evaluation_exceeds_current_target")

    if abstention_reasons:
        return {
            "state": "abstained",
            "generation_gate_policy": {
                "id": GENERATION_GATE_POLICY_ID,
                "version": GENERATION_GATE_POLICY_VERSION,
            },
            "abstention_reasons": abstention_reasons,
            "code": None,
            "observation": None,
            "recommendation": None,
            "evidence": None,
            "prior_evaluation": prior_evaluation,
            "refinement_policy": {
                "id": REFINEMENT_POLICY_ID,
                "version": REFINEMENT_POLICY_VERSION,
                "action": "abstain",
                "reason_code": abstention_reasons[0],
            },
            "anchor": anchor.isoformat(),
            "request_key": rkey,
        }

    # ---- Training counts ---------------------------------------------------- #
    # Guard: profile["available_days_per_week"] can be None when the field was not
    # answered. Eligibility should have caught this (available_days_unknown reason),
    # but defend locally so an unanswered field never propagates as a TypeError.
    raw_target = profile["available_days_per_week"]
    assert raw_target is not None, (
        "available_days_per_week must not be None when a recommendation is being built; "
        "eligibility should have abstained via available_days_unknown."
    )
    target: int = int(raw_target)
    recent_count = _count_in_range(training_dates_baseline, recent_start, recent_end)
    prior_count = _count_in_range(training_dates_baseline, prior_start, prior_end)

    # ---- Decision logic (conflict takes priority) ---------------------------- #
    if target == 0:
        # Target of zero means no frequency guidance is possible from the profile.
        # Always report on-track with the zero-specific copy so no increase is implied.
        rec_code = "training_hold_on_track_target_zero"
    elif _detect_conflict(
        target=target,
        recent_count=recent_count,
        prior_count=prior_count,
        soreness_recent=soreness_recent,
        soreness_prior=soreness_prior,
        soreness_recent_n=soreness_recent_n,
        soreness_prior_n=soreness_prior_n,
        energy_recent=energy_recent,
        energy_prior=energy_prior,
        energy_recent_n=energy_recent_n,
        energy_prior_n=energy_prior_n,
        recent_intents=recent_intents,
    ):
        rec_code = "training_hold_conflicting_signals"
    elif target >= 1 and recent_count < target and prior_count < target:
        rec_code = "training_frequency_add_one_session"
    elif recent_count >= target:
        rec_code = "training_hold_on_track"
    else:
        rec_code = "training_hold_single_down_week"

    refinement_policy = {
        "id": REFINEMENT_POLICY_ID,
        "version": REFINEMENT_POLICY_VERSION,
        "action": "none",
        "reason_code": "no_prior_evaluation",
    }
    proposed_sessions = 0 if target == 0 else recent_count
    if rec_code == "training_frequency_add_one_session":
        proposed_sessions = min(target, recent_count + 1)

    if isinstance(prior_evaluation, dict):
        prior_state = prior_evaluation.get("state")
        prior_classification = prior_evaluation.get("classification")
        prior_expected = prior_evaluation.get("expected_sessions")
        if (
            prior_state == "evaluated"
            and prior_classification == "met_action"
            and isinstance(prior_expected, int)
            and not isinstance(prior_expected, bool)
            and prior_expected >= 0
        ):
            rec_code = "training_hold_evaluated_threshold"
            proposed_sessions = prior_expected
            refinement_policy.update(action="hold", reason_code="prior_action_met")
        elif (
            (prior_state == "evaluated" and prior_classification == "below_action")
            or prior_state == "not_tested"
        ):
            rec_code = "training_hold_review_feasibility"
            proposed_sessions = recent_count
            refinement_policy.update(
                action="review_feasibility",
                reason_code="prior_action_not_met_or_not_tested",
            )

    # ---- Confidence --------------------------------------------------------- #
    # Deterministic: quotes the counts and reflects data completeness.
    has_readiness = any(v is not None for v in [soreness_recent, soreness_prior, energy_recent, energy_prior])
    confidence_level = "medium" if has_readiness else "low"
    confidence_reason = (
        f"{recent_count} session(s) in the recent week, "
        f"{prior_count} in the prior week, "
        f"target {target} sessions per week."
    )

    # ---- Observation -------------------------------------------------------- #
    # Known signals are those we measured. Unknown signals are explicitly listed.
    obs_known = [
        "training_sessions_recent_week",
        "training_sessions_prior_week",
        "training_target_sessions_per_week",
    ]
    obs_unknown = []
    if soreness_recent is not None:
        obs_known.append("soreness_mean_recent_week")
    else:
        obs_unknown.append("soreness_mean_recent_week")
    if soreness_prior is not None:
        obs_known.append("soreness_mean_prior_week")
    else:
        obs_unknown.append("soreness_mean_prior_week")
    if energy_recent is not None:
        obs_known.append("energy_mean_recent_week")
    else:
        obs_unknown.append("energy_mean_recent_week")
    if energy_prior is not None:
        obs_known.append("energy_mean_prior_week")
    else:
        obs_unknown.append("energy_mean_prior_week")

    observation = {
        "schema_version": 1,
        # Window bounded by baseline_end (anchor - 1 day), never a future date.
        "window": {
            "start": baseline_start.isoformat(),
            "end": baseline_end.isoformat(),
        },
        "summary": (
            f"{recent_count} session(s) in the recent week, "
            f"{prior_count} in the prior week, "
            f"target {target} sessions per week."
        ),
        "known": obs_known,
        "unknown": obs_unknown,
        "conflicts": [],
    }

    # ---- Recommendation ----------------------------------------------------- #
    recommendation = {
        "schema_version": 1,
        "code": rec_code,
        "summary": _SUMMARIES[rec_code],
        "rationale": _RATIONALES[rec_code],
        "tradeoffs": list(_TRADEOFFS[rec_code]),
        "confidence": {
            "level": confidence_level,
            "reason": confidence_reason,
        },
        "requires_review": True,
    }

    # ---- Evidence ----------------------------------------------------------- #
    # All 7 signals are always present. Unknown signals carry status="unknown"
    # and value=null so the consumer knows we looked but had no data — absence
    # of an entry must never be confused with "unknown".
    profile_revision_id = profile.get("revision_id") if profile else None
    if isinstance(profile_revision_id, int) and profile_revision_id < 1:
        profile_revision_id = None

    def _readiness_entry(signal, value, n, derivation, window_start, window_end):
        known = value is not None
        return {
            "signal": signal,
            "status": "known" if known else "unknown",
            "value": round(value, 2) if known else None,
            "unit": "scale_1_5",
            "observed_on": None,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "source_type": "readiness_revision",
            # source_revision_id stays null: this is a mean over multiple rows;
            # there is no single authoritative revision id.
            "source_revision_id": None,
            "freshness": "current" if known else "unknown",
            # Encode sample count in derivation so provenance is auditable without
            # a separate field (e.g. "mean_soreness_v1_n3").
            "derivation": f"{derivation}_n{n}" if known else None,
        }

    evidence: list[dict] = [
        {
            "signal": "training_sessions_recent_week",
            "status": "known",
            "value": recent_count,
            "unit": "count",
            "observed_on": None,
            "window_start": recent_start.isoformat(),
            "window_end": recent_end.isoformat(),
            "source_type": "workouts",
            "source_revision_id": None,
            "freshness": "current",
            "derivation": "count_by_date_v1",
        },
        {
            "signal": "training_sessions_prior_week",
            "status": "known",
            "value": prior_count,
            "unit": "count",
            "observed_on": None,
            "window_start": prior_start.isoformat(),
            "window_end": prior_end.isoformat(),
            "source_type": "workouts",
            "source_revision_id": None,
            "freshness": "current",
            "derivation": "count_by_date_v1",
        },
        {
            "signal": "training_target_sessions_per_week",
            "status": "known",
            "value": target,
            "unit": "count",
            "observed_on": None,
            "window_start": None,
            "window_end": None,
            "source_type": "coaching_profile_revision",
            "source_revision_id": profile_revision_id,
            "freshness": "current",
            "derivation": None,
        },
        {
            "signal": "training_baseline_sessions_per_week",
            "status": "known",
            "value": recent_count,
            "unit": "count",
            "observed_on": None,
            "window_start": recent_start.isoformat(),
            "window_end": recent_end.isoformat(),
            "source_type": "workouts",
            "source_revision_id": None,
            "freshness": "current",
            "derivation": "count_completed_workout_sessions_v1",
        },
        {
            "signal": "training_proposed_sessions_for_outcome_window",
            "status": "known",
            "value": proposed_sessions,
            "unit": "count",
            "observed_on": None,
            # The exact D…D+6 outcome window is derived from the immutable
            # recommendation as_of_date. Evidence timestamps are historical
            # provenance and must never point beyond that snapshot date.
            "window_start": None,
            "window_end": None,
            "source_type": "derived",
            "source_revision_id": None,
            "freshness": "current",
            "derivation": "weekly_training_frequency_action_v1",
        },
        _readiness_entry("soreness_mean_recent_week", soreness_recent, soreness_recent_n, "mean_soreness_v1", recent_start, recent_end),
        _readiness_entry("soreness_mean_prior_week", soreness_prior, soreness_prior_n, "mean_soreness_v1", prior_start, prior_end),
        _readiness_entry("energy_mean_recent_week", energy_recent, energy_recent_n, "mean_energy_v1", recent_start, recent_end),
        _readiness_entry("energy_mean_prior_week", energy_prior, energy_prior_n, "mean_energy_v1", prior_start, prior_end),
    ]

    return {
        "state": "available",
        "generation_gate_policy": {
            "id": GENERATION_GATE_POLICY_ID,
            "version": GENERATION_GATE_POLICY_VERSION,
        },
        "abstention_reasons": None,
        "code": rec_code,
        "observation": observation,
        "recommendation": recommendation,
        "evidence": evidence,
        "prior_evaluation": prior_evaluation,
        "refinement_policy": refinement_policy,
        "anchor": anchor.isoformat(),
        "request_key": rkey,
    }
