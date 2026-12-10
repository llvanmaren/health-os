"""Pure, side-effect-free weekly recommendation-eligibility logic (issue #50 Release 1).

Answers: "As of this local date, are the training and nutrition lanes complete,
historically sufficient, and safety-clear enough to permit a future weekly
recommendation—and what exact machine reasons prevent one?"

Design invariants:
- Nothing here connects to SQLite, writes, or calls external services.
- All input is passed in from already-read data; output is a plain dict.
- Thresholds are fixed Release 1 constants, intentionally inspectable.
- Reason codes are stable machine identifiers, never free text.
- Reason ordering: profile-incomplete → affirmative-safety → history.
- Zero counts are known; missing first/last/span are null (not zero or unknown).
"""
from __future__ import annotations

import math
from datetime import date, timedelta

from . import coaching_profile as cp
from . import readiness as rd

# --------------------------------------------------------------------------- #
# Fixed Release 1 thresholds
# --------------------------------------------------------------------------- #

BASELINE_CALENDAR_DAYS = 21
OUTCOME_WINDOW_DAYS = 7

TRAINING_MIN_WORKOUTS = 6
TRAINING_MIN_SPAN_DAYS = 14
READINESS_MIN_DAYS = 7

NUTRITION_MIN_LOGGED_DAYS = 14
WEIGHT_MIN_MEASUREMENT_DAYS = 4
WEIGHT_MIN_SPAN_DAYS = 14

# --------------------------------------------------------------------------- #
# New reason codes (existing codes reused from coaching_profile)
# --------------------------------------------------------------------------- #

REASON_READINESS_PAIN_PRESENT = "readiness_pain_present"

REASON_TRAINING_HISTORY_INSUFFICIENT_WORKOUTS = "training_history_insufficient_workouts"
REASON_TRAINING_HISTORY_INSUFFICIENT_SPAN = "training_history_insufficient_span"
REASON_READINESS_HISTORY_INSUFFICIENT_DAYS = "readiness_history_insufficient_days"

REASON_NUTRITION_HISTORY_INSUFFICIENT_DAYS = "nutrition_history_insufficient_days"
REASON_WEIGHT_HISTORY_INSUFFICIENT_MEASUREMENTS = "weight_history_insufficient_measurements"
REASON_WEIGHT_HISTORY_INSUFFICIENT_SPAN = "weight_history_insufficient_span"


# --------------------------------------------------------------------------- #
# Window arithmetic
# --------------------------------------------------------------------------- #

def build_windows(as_of: date) -> dict:
    """Compute the baseline and outcome windows for a given anchor date.

    Raises OverflowError if either window boundary is not representable as a
    Python date. The caller must convert this to a 422 for the HTTP layer.
    """
    # These arithmetic ops raise OverflowError when out of date range.
    baseline_start = as_of - timedelta(days=BASELINE_CALENDAR_DAYS)
    baseline_end = as_of - timedelta(days=1)
    outcome_end = as_of + timedelta(days=OUTCOME_WINDOW_DAYS - 1)
    evaluable_on = as_of + timedelta(days=OUTCOME_WINDOW_DAYS)

    return {
        "baseline": {
            "start": baseline_start.isoformat(),
            "end": baseline_end.isoformat(),
            "calendar_days": BASELINE_CALENDAR_DAYS,
            "complete_days_only": True,
        },
        "outcome": {
            "start": as_of.isoformat(),
            "end": outcome_end.isoformat(),
            "calendar_days": OUTCOME_WINDOW_DAYS,
            "evaluable_on": evaluable_on.isoformat(),
        },
    }


# --------------------------------------------------------------------------- #
# Profile completeness (separated from safety)
# --------------------------------------------------------------------------- #

def evaluate_profile_completeness(profile) -> dict:
    """Return which profile fields are unknown, per lane, without safety codes.

    An affirmative pain/nutrition-safety answer is profile-complete (the field
    IS known). The safety abstention code belongs only in the safety block.
    This is deliberately stricter than current Today behavior.
    """
    if profile is None:
        missing = [cp.REASON_PROFILE_MISSING]
        return {
            "training": {"complete": False, "reasons": missing},
            "nutrition": {"complete": False, "reasons": missing},
        }

    training_reasons: list[str] = []
    for field in cp.PROFILE_FIELDS:
        if field not in cp.TRAINING_ELIGIBILITY_FIELDS:
            continue
        if not cp.field_is_known(profile, field):
            training_reasons.append(cp.FIELD_UNKNOWN_REASONS[field])

    nutrition_reasons: list[str] = []
    for field in cp.PROFILE_FIELDS:
        if field not in cp.NUTRITION_ELIGIBILITY_FIELDS:
            continue
        if not cp.field_is_known(profile, field):
            nutrition_reasons.append(cp.FIELD_UNKNOWN_REASONS[field])

    return {
        "training": {"complete": not training_reasons, "reasons": training_reasons},
        "nutrition": {"complete": not nutrition_reasons, "reasons": nutrition_reasons},
    }


# --------------------------------------------------------------------------- #
# Dated-history summary helper
# --------------------------------------------------------------------------- #

def summarize_dated_history(dates: list[str]) -> dict:
    """Count, first, last, and inclusive span for a deduplicated sorted list."""
    unique = sorted(set(dates))
    count = len(unique)
    if count == 0:
        return {"count": 0, "first_date": None, "last_date": None, "span_days": None}
    first = unique[0]
    last = unique[-1]
    span = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
    return {"count": count, "first_date": first, "last_date": last, "span_days": span}


def _has_known_readiness_field(rv: dict) -> bool:
    """True if at least one READINESS_FIELDS value is non-None in this dict."""
    return any(rv.get(field) is not None for field in rd.READINESS_FIELDS)


# --------------------------------------------------------------------------- #
# Main pure builder
# --------------------------------------------------------------------------- #

def build_weekly_eligibility(
    *,
    as_of: date,
    profile,
    exact_readiness,
    training_dates: list[str],
    nutrition_dates: list[str],
    readiness_values: list[dict],
    weight_dates: list[str],
) -> dict:
    """Assemble the full weekly eligibility read model from already-fetched inputs.

    ``exact_readiness`` is the normalized readiness dict for ``as_of`` only (exact
    date match), used solely for the same-day pain safety check. It never enters
    baseline history counts. ``readiness_values`` are the highest-revision-per-date
    dicts for the 21-day baseline.
    """
    windows = build_windows(as_of)

    # ---- Profile section -------------------------------------------------- #
    completeness = evaluate_profile_completeness(profile)
    if profile is None:
        profile_section = {
            "revision_id": None,
            "effective_date": None,
            "source": None,
            "known": [],
            "unknown": list(cp.PROFILE_FIELDS),
            "completeness": completeness,
        }
    else:
        known = [f for f in cp.PROFILE_FIELDS if cp.field_is_known(profile, f)]
        unknown = [f for f in cp.PROFILE_FIELDS if f not in known]
        profile_section = {
            "revision_id": profile.get("revision_id"),
            "effective_date": profile.get("effective_date"),
            "source": profile.get("source"),
            "known": known,
            "unknown": unknown,
            "completeness": completeness,
        }

    # ---- Safety section --------------------------------------------------- #
    # Training: profile pain first, then exact-date readiness pain.
    training_safety_reasons: list[str] = []
    training_safety_sources: list[str] = []

    if profile is None:
        training_safety_status = "unknown"
    else:
        pain = profile.get("pain_injury_status", "unknown")
        if pain == "present":
            training_safety_status = "abstain"
            training_safety_reasons.append(cp.REASON_PAIN_INJURY_PRESENT)
            training_safety_sources.append("profile")
        elif pain == "none":
            training_safety_status = "clear"
        else:
            training_safety_status = "unknown"

    # Exact-date readiness pain (only governs D, never prior days)
    if exact_readiness is not None and exact_readiness.get("pain_status") == "present":
        if training_safety_status == "clear":
            training_safety_status = "abstain"
        elif training_safety_status == "unknown":
            training_safety_status = "abstain"
        training_safety_reasons.append(REASON_READINESS_PAIN_PRESENT)
        training_safety_sources.append("readiness")

    # Nutrition: only the explicit profile answer governs.
    if profile is None:
        nutrition_safety_status = "unknown"
        nutrition_safety_reasons: list[str] = []
        nutrition_safety_sources: list[str] = []
    else:
        ns = profile.get("nutrition_safety_status", "unknown")
        if ns == "concern":
            nutrition_safety_status = "abstain"
            nutrition_safety_reasons = [cp.REASON_NUTRITION_SAFETY_CONCERN]
            nutrition_safety_sources = ["profile"]
        elif ns == "no_concern":
            nutrition_safety_status = "clear"
            nutrition_safety_reasons = []
            nutrition_safety_sources = []
        else:
            nutrition_safety_status = "unknown"
            nutrition_safety_reasons = []
            nutrition_safety_sources = []

    safety_section = {
        "training": {
            "status": training_safety_status,
            "reasons": training_safety_reasons,
            "sources": training_safety_sources,
        },
        "nutrition": {
            "status": nutrition_safety_status,
            "reasons": nutrition_safety_reasons,
            "sources": nutrition_safety_sources,
        },
    }

    # ---- History section -------------------------------------------------- #

    # Training workouts
    training_hist = summarize_dated_history(training_dates)
    wcount = training_hist["count"]
    training_hist_reasons: list[str] = []
    if wcount < TRAINING_MIN_WORKOUTS:
        training_hist_reasons.append(REASON_TRAINING_HISTORY_INSUFFICIENT_WORKOUTS)
    if training_hist["span_days"] is None or training_hist["span_days"] < TRAINING_MIN_SPAN_DAYS:
        training_hist_reasons.append(REASON_TRAINING_HISTORY_INSUFFICIENT_SPAN)
    training_sufficient = not training_hist_reasons

    # Readiness (baseline only; exact-date is safety-only)
    valid_readiness = [rv for rv in readiness_values if _has_known_readiness_field(rv)]
    readiness_dates = [rv["date"] for rv in valid_readiness]
    readiness_hist = summarize_dated_history(readiness_dates)
    rcount = readiness_hist["count"]
    readiness_hist_reasons: list[str] = []
    if rcount < READINESS_MIN_DAYS:
        readiness_hist_reasons.append(REASON_READINESS_HISTORY_INSUFFICIENT_DAYS)
    readiness_sufficient = not readiness_hist_reasons

    # Nutrition (canonical distinct dates, already de-prioritized in caller)
    nutrition_hist = summarize_dated_history(nutrition_dates)
    ncount = nutrition_hist["count"]
    nutrition_hist_reasons: list[str] = []
    if ncount < NUTRITION_MIN_LOGGED_DAYS:
        nutrition_hist_reasons.append(REASON_NUTRITION_HISTORY_INSUFFICIENT_DAYS)
    nutrition_sufficient = not nutrition_hist_reasons

    # Weight (may have duplicates; pure module deduplicates)
    weight_hist = summarize_dated_history(weight_dates)
    wmcount = weight_hist["count"]
    weight_hist_reasons: list[str] = []
    if wmcount < WEIGHT_MIN_MEASUREMENT_DAYS:
        weight_hist_reasons.append(REASON_WEIGHT_HISTORY_INSUFFICIENT_MEASUREMENTS)
    if weight_hist["span_days"] is None or weight_hist["span_days"] < WEIGHT_MIN_SPAN_DAYS:
        weight_hist_reasons.append(REASON_WEIGHT_HISTORY_INSUFFICIENT_SPAN)
    weight_sufficient = not weight_hist_reasons

    history_section = {
        "training": {
            "workout_count": wcount,
            "first_date": training_hist["first_date"],
            "last_date": training_hist["last_date"],
            "span_days": training_hist["span_days"],
            "sufficient": training_sufficient,
            "reasons": training_hist_reasons,
        },
        "readiness": {
            "checkin_day_count": rcount,
            "first_date": readiness_hist["first_date"],
            "last_date": readiness_hist["last_date"],
            "span_days": readiness_hist["span_days"],
            "sufficient": readiness_sufficient,
            "reasons": readiness_hist_reasons,
        },
        "nutrition": {
            "logged_day_count": ncount,
            "first_date": nutrition_hist["first_date"],
            "last_date": nutrition_hist["last_date"],
            "span_days": nutrition_hist["span_days"],
            "sufficient": nutrition_sufficient,
            "reasons": nutrition_hist_reasons,
        },
        "weight": {
            "measurement_day_count": wmcount,
            "first_date": weight_hist["first_date"],
            "last_date": weight_hist["last_date"],
            "span_days": weight_hist["span_days"],
            "sufficient": weight_sufficient,
            "reasons": weight_hist_reasons,
        },
    }

    # ---- Eligibility aggregation ------------------------------------------ #
    # Order: profile-incomplete → affirmative-safety → history.
    # Deduplicate preserving order; never sort alphabetically.

    def _aggregate(profile_reasons, safety_reasons, *history_reason_lists):
        seen: set[str] = set()
        out: list[str] = []
        for r in profile_reasons:
            if r not in seen:
                seen.add(r)
                out.append(r)
        for r in safety_reasons:
            if r not in seen:
                seen.add(r)
                out.append(r)
        for lst in history_reason_lists:
            for r in lst:
                if r not in seen:
                    seen.add(r)
                    out.append(r)
        return out

    training_elig_reasons = _aggregate(
        completeness["training"]["reasons"],
        training_safety_reasons,
        training_hist_reasons,
        readiness_hist_reasons,
    )
    nutrition_elig_reasons = _aggregate(
        completeness["nutrition"]["reasons"],
        nutrition_safety_reasons,
        nutrition_hist_reasons,
        weight_hist_reasons,
    )

    eligibility_section = {
        "training": {
            "eligible": not training_elig_reasons,
            "reasons": training_elig_reasons,
        },
        "nutrition": {
            "eligible": not nutrition_elig_reasons,
            "reasons": nutrition_elig_reasons,
        },
    }

    return {
        "date": as_of.isoformat(),
        "windows": windows,
        "thresholds": {
            "training_workouts": TRAINING_MIN_WORKOUTS,
            "training_span_days": TRAINING_MIN_SPAN_DAYS,
            "readiness_days": READINESS_MIN_DAYS,
            "nutrition_logged_days": NUTRITION_MIN_LOGGED_DAYS,
            "weight_measurement_days": WEIGHT_MIN_MEASUREMENT_DAYS,
            "weight_span_days": WEIGHT_MIN_SPAN_DAYS,
        },
        "profile": profile_section,
        "history": history_section,
        "safety": safety_section,
        "eligibility": eligibility_section,
    }
