"""Versioned coaching profile + deterministic eligibility (issue #74, #50 Release 1a).

This is the user-entered baseline the coaching loop is allowed to reason from:
goal, timeline, experience, availability, equipment, preferences, constraints,
weight direction, and two explicit safety answers. It is the *profile in effect*
reference later check-ins and recommendations will cite.

Design invariants (see issue #74 and the issue #50 delivery rules):

- Pure and side-effect free. Every value is passed in from an already-read row;
  nothing here connects, writes, or requires a schema.
- Append-only. A revision is a complete snapshot; history is never rewritten.
  The as-of lookup (latest ``effective_date <= requested_date``, then highest
  id) lives in the caller's single read query.
- ``NULL`` list means *not answered* (unknown). ``[]`` means *explicitly
  reviewed and none*. These are never collapsed into each other.
- Missing or malformed stored data fails closed to an explicit ``unknown``:
  an out-of-range number, an unrecognized enum, or unparseable list JSON is
  reported as unknown rather than guessed, defaulted, or raised.
- Eligibility is deterministic and reported as stable machine reason codes in
  two separate lanes (training and nutrition), never as prose.
- Nothing here diagnoses, clears an injury, prescribes rehab/treatment, or
  encourages restriction. An affirmative concern only *suppresses* advice.
"""

from __future__ import annotations

import json
from datetime import date

# --------------------------------------------------------------------------- #
# Controlled vocabularies and bounds (mirrored by the table CHECK constraints)
# --------------------------------------------------------------------------- #

PRIMARY_GOALS = ("strength", "hypertrophy", "strength_hypertrophy", "body_recomposition", "other")
TIMELINE_KINDS = ("unknown", "ongoing", "target_date")
WEIGHT_DIRECTIONS = ("unknown", "lose", "maintain", "gain")
PAIN_INJURY_STATUSES = ("unknown", "none", "present")
NUTRITION_SAFETY_STATUSES = ("unknown", "no_concern", "concern")
PROFILE_SOURCES = ("user",)

MIN_TRAINING_AGE_MONTHS = 0
MAX_TRAINING_AGE_MONTHS = 1200
MIN_AVAILABLE_DAYS_PER_WEEK = 0
MAX_AVAILABLE_DAYS_PER_WEEK = 7
MIN_SESSION_DURATION_MINUTES = 5
MAX_SESSION_DURATION_MINUTES = 600

# The owner's own weekly weight target (issue #29, S13). Both are optional and
# separate from ``weight_direction``: the direction says which way, these say how
# fast and where to stop. ``None`` means not answered, and nothing substitutes a
# default — an unanswered target leaves the review on its goal bands.
#
# The rate is signed kilograms per week, negative for loss, so one number covers
# every direction. The bounds are deliberately narrow: this is a sustained weekly
# target, not a crash rate, and a number outside them is refused rather than
# clamped into something the owner did not type.
MIN_TARGET_RATE_KG_PER_WEEK = -1.0
MAX_TARGET_RATE_KG_PER_WEEK = 0.75
# A plausible adult body weight. Out-of-range values fail closed to unknown
# rather than becoming a goal the owner never set.
MIN_GOAL_WEIGHT_KG = 20.0
MAX_GOAL_WEIGHT_KG = 400.0

MAX_LIST_ITEMS = 20
MAX_LIST_ITEM_LENGTH = 60
MAX_NOTE_LENGTH = 500
MIN_REQUEST_ID_LENGTH = 8
MAX_REQUEST_ID_LENGTH = 200
REQUEST_ID_PATTERN = r"^[A-Za-z0-9._-]{8,200}$"

LIST_FIELDS = ("equipment", "exercise_preferences", "constraints")

# Presence is tracked for exactly these fields, always in this order, so a
# consumer sees a stable known/unknown contract instead of dict ordering.
PROFILE_FIELDS = (
    "primary_goal",
    "timeline",
    "training_age_months",
    "available_days_per_week",
    "session_duration_minutes",
    "equipment",
    "exercise_preferences",
    "constraints",
    "weight_direction",
    "pain_injury_status",
    "nutrition_safety_status",
)

# --------------------------------------------------------------------------- #
# Stable eligibility reason codes
# --------------------------------------------------------------------------- #

REASON_PROFILE_MISSING = "profile_missing"
REASON_PAIN_INJURY_PRESENT = "pain_injury_present"
REASON_NUTRITION_SAFETY_CONCERN = "nutrition_safety_concern"

FIELD_UNKNOWN_REASONS = {
    "primary_goal": "primary_goal_unknown",
    "timeline": "timeline_unknown",
    "training_age_months": "training_age_unknown",
    "available_days_per_week": "available_days_unknown",
    "session_duration_minutes": "session_duration_unknown",
    "equipment": "equipment_unknown",
    "exercise_preferences": "exercise_preferences_unknown",
    "constraints": "constraints_unknown",
    "weight_direction": "weight_direction_unknown",
    "pain_injury_status": "pain_injury_unknown",
    "nutrition_safety_status": "nutrition_safety_unknown",
}

ELIGIBILITY_REASONS = (
    (REASON_PROFILE_MISSING,)
    + tuple(FIELD_UNKNOWN_REASONS[field] for field in PROFILE_FIELDS)
    + (REASON_PAIN_INJURY_PRESENT, REASON_NUTRITION_SAFETY_CONCERN)
)

# Adaptive *training* changes need the physical/logistical picture plus an
# explicit pain answer. Adaptive *nutrition* changes need the goal direction
# plus an explicit nutrition-safety answer. Keeping the two lanes separate is
# what lets one stay honest while the other abstains.
TRAINING_ELIGIBILITY_FIELDS = (
    "primary_goal",
    "timeline",
    "training_age_months",
    "available_days_per_week",
    "session_duration_minutes",
    "equipment",
    "exercise_preferences",
    "constraints",
    "pain_injury_status",
)
NUTRITION_ELIGIBILITY_FIELDS = (
    "primary_goal",
    "timeline",
    "weight_direction",
    "constraints",
    "nutrition_safety_status",
)

PROVENANCE = (
    "User-entered coaching profile versions only; unanswered fields are unknown, not assumed."
)

# The one thing Health OS may say about an affirmative pain/injury answer. It
# names the boundary and points outward; it never triages, clears, or rehabs.
PAIN_INJURY_ABSTENTION = (
    "You reported current pain or injury, so Health OS is not suggesting training changes. "
    "It cannot assess or clear an injury — check with a qualified clinician or physio if you need that."
)
NUTRITION_SAFETY_ABSTENTION = (
    "You reported a nutrition or eating concern, so Health OS is not giving calorie or protein "
    "target advice. It cannot support this clinically — a qualified clinician or dietitian can."
)


# --------------------------------------------------------------------------- #
# Normalization (fail closed to unknown)
# --------------------------------------------------------------------------- #

def _enum_or(value, allowed, fallback):
    """Return ``value`` only when it is a recognized member; else ``fallback``."""
    return value if isinstance(value, str) and value in allowed else fallback


def _bounded_float(value, minimum: float, maximum: float):
    """A finite real number inside the closed range, or ``None`` (unknown).

    Booleans, strings, NaN, infinities, and out-of-range values all fail closed
    rather than being coerced into a plausible target. Whole numbers stored as
    ``int`` are accepted: SQLite will hand back ``0`` for a REAL column holding
    exactly zero, and that is still an answered rate of 0 kg per week.
    """
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number if minimum <= number <= maximum else None


def _bounded_int(value, minimum: int, maximum: int):
    """A whole number inside the closed range, or ``None`` (unknown).

    Booleans, floats with a fractional part, strings, NaN, and out-of-range
    values all fail closed rather than being coerced into a plausible number.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")) or value != int(value):
            return None
        value = int(value)
    if not isinstance(value, int):
        return None
    return value if minimum <= value <= maximum else None


def normalize_list_items(values):
    """Trim, drop blanks, case-insensitively deduplicate, and bound a list.

    ``None`` stays ``None`` (not answered). A list stays a list — including the
    empty list, which means "reviewed, none" and must never become ``None``.
    """
    if values is None:
        return None
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            continue
        item = raw.strip()[:MAX_LIST_ITEM_LENGTH].strip()
        if not item:
            continue
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(item)
        if len(normalized) >= MAX_LIST_ITEMS:
            break
    return normalized


def parse_stored_list(raw):
    """Decode a stored JSON list column, failing closed to ``None`` (unknown).

    Anything that is not a JSON array of strings — a truncated write, a dict, a
    bare string, a number, or a list with a non-string member — is reported as
    unknown rather than partially trusted.
    """
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        decoded = list(raw)
    else:
        if not isinstance(raw, str):
            return None
        try:
            decoded = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if not isinstance(decoded, list):
        return None
    if any(not isinstance(item, str) for item in decoded):
        return None
    return normalize_list_items(decoded)


def serialize_list(values):
    """``None`` stays SQL ``NULL``; a list (including ``[]``) becomes JSON."""
    normalized = normalize_list_items(values)
    return None if normalized is None else json.dumps(normalized)


def normalize_note(value, *, keep: bool) -> str:
    """A bounded note, kept only for the affirmative state that justifies it."""
    if not keep or not isinstance(value, str):
        return ""
    return value.strip()[:MAX_NOTE_LENGTH].strip()


def row_to_profile(row) -> dict | None:
    """Map one stored revision row to a normalized, fail-closed profile dict."""
    data = dict(row)
    try:
        parsed_effective_date = date.fromisoformat(str(data.get("effective_date") or ""))
        effective_date = parsed_effective_date.isoformat()
    except (TypeError, ValueError):
        # A revision without a Python/API-representable effective date cannot
        # safely govern coaching. Treat the entire stored snapshot as absent.
        return None
    timeline_kind = _enum_or(data.get("timeline_kind"), TIMELINE_KINDS, "unknown")
    target_date = data.get("target_date") or None
    if target_date is not None:
        try:
            parsed_target_date = date.fromisoformat(str(target_date))
            target_date = parsed_target_date.isoformat()
        except (TypeError, ValueError):
            # Corrupt/directly-written dates cannot make timeline eligibility
            # look complete merely because they are non-empty strings.
            target_date = None
    if timeline_kind != "target_date":
        # A dangling target date from a superseded answer never survives.
        target_date = None
    pain_status = _enum_or(data.get("pain_injury_status"), PAIN_INJURY_STATUSES, "unknown")
    nutrition_status = _enum_or(
        data.get("nutrition_safety_status"), NUTRITION_SAFETY_STATUSES, "unknown"
    )
    return {
        "revision_id": data.get("id"),
        "request_id": data.get("request_id"),
        "effective_date": effective_date,
        "primary_goal": _enum_or(data.get("primary_goal"), PRIMARY_GOALS, None),
        "timeline_kind": timeline_kind,
        "target_date": target_date,
        "training_age_months": _bounded_int(
            data.get("training_age_months"), MIN_TRAINING_AGE_MONTHS, MAX_TRAINING_AGE_MONTHS
        ),
        "available_days_per_week": _bounded_int(
            data.get("available_days_per_week"),
            MIN_AVAILABLE_DAYS_PER_WEEK,
            MAX_AVAILABLE_DAYS_PER_WEEK,
        ),
        "session_duration_minutes": _bounded_int(
            data.get("session_duration_minutes"),
            MIN_SESSION_DURATION_MINUTES,
            MAX_SESSION_DURATION_MINUTES,
        ),
        "equipment": parse_stored_list(data.get("equipment_json")),
        "exercise_preferences": parse_stored_list(data.get("exercise_preferences_json")),
        "constraints": parse_stored_list(data.get("constraints_json")),
        "weight_direction": _enum_or(data.get("weight_direction"), WEIGHT_DIRECTIONS, "unknown"),
        # Optional own target. Not tracked in PROFILE_FIELDS: these are targets
        # the owner may set, not questions coaching eligibility waits on, so an
        # unanswered rate never opens a gate or changes a reason code.
        "target_rate_kg_per_week": _bounded_float(
            data.get("target_rate_kg_per_week"),
            MIN_TARGET_RATE_KG_PER_WEEK,
            MAX_TARGET_RATE_KG_PER_WEEK,
        ),
        "goal_weight_kg": _bounded_float(
            data.get("goal_weight_kg"), MIN_GOAL_WEIGHT_KG, MAX_GOAL_WEIGHT_KG
        ),
        "pain_injury_status": pain_status,
        "pain_injury_note": normalize_note(data.get("pain_injury_note"), keep=pain_status == "present"),
        "nutrition_safety_status": nutrition_status,
        "nutrition_safety_note": normalize_note(
            data.get("nutrition_safety_note"), keep=nutrition_status == "concern"
        ),
        "source": _enum_or(data.get("source"), PROFILE_SOURCES, "user"),
        "created_at": data.get("created_at"),
    }


# --------------------------------------------------------------------------- #
# Known/unknown accounting and eligibility
# --------------------------------------------------------------------------- #

def field_is_known(profile, field: str) -> bool:
    """Is one tracked field affirmatively answered in this profile?"""
    if profile is None:
        return False
    if field == "timeline":
        kind = profile.get("timeline_kind", "unknown")
        if kind == "unknown":
            return False
        # A target-date timeline without the date is still an open question.
        return kind != "target_date" or bool(profile.get("target_date"))
    if field in LIST_FIELDS:
        # [] is an answer ("reviewed, none"); only NULL is unanswered.
        return profile.get(field) is not None
    if field in ("weight_direction", "pain_injury_status", "nutrition_safety_status"):
        return profile.get(field, "unknown") != "unknown"
    return profile.get(field) is not None


def _lane_reasons(profile, fields) -> list[str]:
    """Ordered reason codes for one eligibility lane."""
    if profile is None:
        return [REASON_PROFILE_MISSING]
    reasons: list[str] = []
    for field in PROFILE_FIELDS:
        if field not in fields:
            continue
        if not field_is_known(profile, field):
            reasons.append(FIELD_UNKNOWN_REASONS[field])
            continue
        if field == "pain_injury_status" and profile.get("pain_injury_status") == "present":
            reasons.append(REASON_PAIN_INJURY_PRESENT)
        elif field == "nutrition_safety_status" and profile.get("nutrition_safety_status") == "concern":
            reasons.append(REASON_NUTRITION_SAFETY_CONCERN)
    return reasons


def evaluate_eligibility(profile) -> dict:
    """Separate, deterministic training and nutrition eligibility verdicts."""
    training = _lane_reasons(profile, TRAINING_ELIGIBILITY_FIELDS)
    nutrition = _lane_reasons(profile, NUTRITION_ELIGIBILITY_FIELDS)
    return {
        "training": {"eligible": not training, "reasons": training},
        "nutrition": {"eligible": not nutrition, "reasons": nutrition},
    }


def safety_flags(profile) -> dict:
    """Which existing advice an *affirmative* concern suppresses.

    Unknown never suppresses: a missing or unanswered profile preserves the
    existing bounded Today behavior exactly, and no output may imply that
    safety or readiness was checked.
    """
    if profile is None:
        return {"suppress_training_gap": False, "suppress_nutrition_targets": False}
    return {
        "suppress_training_gap": profile.get("pain_injury_status") == "present",
        "suppress_nutrition_targets": profile.get("nutrition_safety_status") == "concern",
    }


def build_profile_view(profile, *, as_of) -> dict:
    """The full read model returned by ``GET /api/coaching/profile``."""
    known = [field for field in PROFILE_FIELDS if field_is_known(profile, field)]
    unknown = [field for field in PROFILE_FIELDS if field not in known]
    return {
        "profile": profile,
        "known": known,
        "unknown": unknown,
        "eligibility": evaluate_eligibility(profile),
        "safety": safety_flags(profile),
        "provenance": {
            "as_of": as_of,
            "revision_id": profile["revision_id"] if profile else None,
            "effective_date": profile["effective_date"] if profile else None,
            "created_at": profile["created_at"] if profile else None,
            "source": profile["source"] if profile else None,
            "summary": PROVENANCE,
        },
    }


def context_profile_summary(view) -> dict:
    """The compact profile provenance/eligibility block for the coaching context.

    Deliberately omits the free-text notes: the coaching context is a general
    read model, and a pain/eating note is only needed where it was entered.
    """
    return {
        "revision_id": view["provenance"]["revision_id"],
        "effective_date": view["provenance"]["effective_date"],
        "source": view["provenance"]["source"],
        "known": list(view["known"]),
        "unknown": list(view["unknown"]),
        "eligibility": {
            lane: {"eligible": verdict["eligible"], "reasons": list(verdict["reasons"])}
            for lane, verdict in view["eligibility"].items()
        },
        "provenance": PROVENANCE,
    }
