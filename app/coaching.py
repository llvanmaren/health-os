"""Grounded coaching context read model (issue #26, queued in issue #50 Release 2).

This is the *read contract* the coaching loop is built on: a single, local-date
aware view that combines what is already stored — goals, today's diary totals,
weight trend, the most recent workout, rolling training volume, and one exercise
progression highlight — plus an explicit account of which inputs and derived
signals are *unknown* right now. It may also derive one short, prioritized
``note`` action when that adds interpretation beyond Today's visible metrics.

Design invariants (see issue #26/#28 boundaries and issue #50 delivery rules):

- Pure and side-effect free. Every number is passed in from stored rows; the
  FastAPI endpoint only reads the database. Nothing here writes, and no schema is
  required.
- Coaching uses only stored/logged data. It never invents or infers sleep, HRV,
  recovery, strain, steps, or readiness — those signals are simply absent.
- Missing data is reported as *unknown*, never zero or failure. An unset goal or
  an unlogged day appears in ``unknown``; it is not silently rendered as 0.
- The ``note`` uses logged facts only and makes no medical claim or diagnosis.
  When it cannot add a specific action, it is ``None`` so the caller stays quiet.
"""

from __future__ import annotations

# Every coaching input we track presence/absence for. Anything present lands in
# ``known``; anything missing lands in ``unknown`` so a consumer can see exactly
# which signals are grounded versus simply not logged yet.
CONTEXT_FIELDS = (
    "calorie_target",
    "protein_target_g",
    "workouts_per_week_target",
    "body_weight_target_kg",
    "food_today",
    "latest_weight",
    "prior_weight",
    "recent_workout",
    "days_since_workout",
    "workouts_7d",
    "exercise_progression",
)

PROVENANCE = "Logged food, workouts, weight and goals only; missing is not zero."
COACHING_PHASES = ("morning", "midday", "evening")


def _fmt_num(value) -> str:
    """Trim a trailing ``.0`` so 2000.0 -> "2000" and 77.5 -> "77.5"."""
    number = float(value)
    if number == int(number):
        return str(int(number))
    return str(round(number, 2))


def _round1(value):
    """Round to 0.1, preserving ``None`` (an unknown value stays unknown)."""
    return None if value is None else round(value, 1)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _nutrition_clause(nut: dict):
    """One grounded clause about today's food versus the calorie target, or None.

    Only reports what is logged: a remaining/at/over-target phrasing when both the
    target and today's intake exist, a plan-ahead phrasing when the target exists
    but nothing is logged, or a bare logged total when there is no target. Never
    fabricates a target or a zero intake.
    """
    target = nut["calorie_target"]
    logged = nut["logged"]
    if target is not None and logged and nut["calories_remaining"] is not None:
        remaining = nut["calories_remaining"]
        if remaining > 0:
            clause = f"{_fmt_num(remaining)} kcal left of your {_fmt_num(target)} target"
        elif remaining == 0:
            clause = f"right on your {_fmt_num(target)} kcal target"
        else:
            clause = f"{_fmt_num(-remaining)} kcal over your {_fmt_num(target)} target"
        protein_remaining = nut["protein_remaining_g"]
        if protein_remaining is not None:
            if protein_remaining > 0:
                clause += f", {_fmt_num(protein_remaining)} g protein to go"
            else:
                clause += ", protein target met"
        return clause
    if target is not None and not logged:
        return f"no food logged yet — {_fmt_num(target)} kcal to plan"
    if logged and nut["calories"] is None:
        protein_remaining = nut["protein_remaining_g"]
        if protein_remaining is not None:
            return f"calorie remaining unavailable; {_fmt_num(protein_remaining)} g protein to go"
        return "food logged; calorie remaining unavailable"
    if logged and target is None:
        return f"{_fmt_num(nut['calories'])} kcal logged so far today"
    return None


def _training_clause(training: dict):
    """One grounded clause about rolling 7-day training volume, or None.

    The count is an honest rolling seven-day figure (not a calendar week); it is
    compared with the weekly target only as context, never presented as a
    calendar-week total.
    """
    count = training["workouts_7d"]
    target = training["workouts_per_week_target"]
    if target is not None:
        return f"{count} of {target} workouts in the last 7 days"
    if count > 0:
        return _plural(count, "workout") + " in the last 7 days"
    return None


def _build_note(nutrition: dict, training: dict, phase: str, *, suppress_nutrition=False):
    """Return one phase-aware action grounded only in today's stored facts."""
    # Every note below is target-driven nutrition advice. When the profile in
    # effect reports a nutrition/eating concern (issue #74), Health OS stays
    # quiet here rather than nudging intake — no restriction, compensation,
    # catch-up, weight-loss, or adherence framing.
    if suppress_nutrition:
        return None
    # Today already shows the empty-day prompt and remaining metrics. Only surface
    # a note when logged food supports a specific next action.
    if not nutrition["logged"]:
        return None
    protein_remaining = nutrition["protein_remaining_g"]
    if protein_remaining is not None and protein_remaining > 0:
        amount = _fmt_num(protein_remaining)
        if training["workout_today"]:
            if phase == "evening":
                return f"Workout logged — you have {amount} g protein remaining if you eat again tonight."
            return f"Workout logged — prioritize {amount} g protein in your next meal."
        if phase == "morning":
            return f"Keep {amount} g protein in view as you plan the rest of today."
        if phase == "evening":
            return f"You have {amount} g protein remaining if you eat again tonight."
        return f"Prioritize {amount} g protein in your next meal."
    calories_remaining = nutrition["calories_remaining"]
    if calories_remaining is not None and calories_remaining > 0:
        amount = _fmt_num(calories_remaining)
        if phase == "morning":
            return f"Keep the remaining {amount} kcal in view as you plan today."
        if phase == "evening":
            return f"You have {amount} kcal remaining for the evening."
        return f"Plan your next meal within the remaining {amount} kcal."
    if (
        phase == "evening"
        and calories_remaining is not None
        and calories_remaining <= 0
        and protein_remaining is not None
        and protein_remaining <= 0
    ):
        return "Today's logged calorie and protein targets are covered; no catch-up is needed."
    return None


def _positive_goal(value):
    """Match Today: zero and negative goal values mean the goal is unset."""
    return value if value is not None and value > 0 else None


def build_context(
    *,
    date,
    phase="midday",
    goals,
    nutrition_today,
    workouts_7d,
    last_workout,
    days_since_workout,
    weight_latest,
    weight_previous,
    top_exercise,
    profile=None,
    profile_safety=None,
) -> dict:
    """Assemble the grounded coaching context for one local ``date``.

    Inputs are already-read stored values:

    - ``goals`` — the loaded goals dict (targets may be ``None``).
    - ``nutrition_today`` — today's diary totals dict (``calories``/``protein_g``)
      or ``None`` when nothing is logged for the day.
    - ``workouts_7d`` — rolling seven-day workout count (an integer, may be 0).
    - ``last_workout`` — ``{"date", "title"}`` of the most recent workout, or None.
    - ``days_since_workout`` — whole days from ``last_workout`` to ``date``, or None.
    - ``weight_latest`` / ``weight_previous`` — the two most recent weights, or None.
    - ``top_exercise`` — one progression highlight dict, or None.
    - ``profile`` — the compact coaching-profile provenance/eligibility summary
      in effect on ``date`` (issue #74), or ``None`` when no profile applies.
      It is reported, never used as a substitute for a logged fact.
    - ``profile_safety`` — ``{"suppress_training_gap", "suppress_nutrition_targets"}``
      from that profile. Only an affirmative concern suppresses advice; unknown
      preserves the existing note behavior exactly and never implies a check.
    """
    if phase not in COACHING_PHASES:
        raise ValueError(f"phase must be one of: {', '.join(COACHING_PHASES)}")

    calorie_target = _positive_goal(goals.get("calorie_target"))
    protein_target_g = _positive_goal(goals.get("protein_target_g"))
    workouts_target = _positive_goal(goals.get("workouts_per_week"))
    weight_target = _positive_goal(goals.get("body_weight_target_kg"))

    logged = nutrition_today is not None
    calories = (
        int(nutrition_today["calories"])
        if logged and nutrition_today.get("calories") is not None else None
    )
    protein_g = (
        _round1(nutrition_today["protein_g"])
        if logged and nutrition_today.get("protein_g") is not None else None
    )
    calories_remaining = (
        calorie_target - calories if (calorie_target is not None and calories is not None) else None
    )
    protein_remaining_g = (
        _round1(protein_target_g - protein_g)
        if (protein_target_g is not None and protein_g is not None)
        else None
    )
    nutrition = {
        "logged": logged,
        "calories": calories,
        "protein_g": protein_g,
        "calorie_target": calorie_target,
        "protein_target_g": protein_target_g,
        "calories_remaining": calories_remaining,
        "protein_remaining_g": protein_remaining_g,
    }

    training = {
        "workouts_7d": workouts_7d,
        "workouts_per_week_target": workouts_target,
        "days_since_last": days_since_workout,
        "last_workout_date": last_workout["date"] if last_workout else None,
        "last_workout_title": last_workout["title"] if last_workout else None,
        "workout_today": bool(last_workout and str(last_workout["date"]) == str(date)),
    }

    delta_kg = (
        _round1(weight_latest - weight_previous)
        if (weight_latest is not None and weight_previous is not None)
        else None
    )
    to_goal_kg = (
        _round1(weight_latest - weight_target)
        if (weight_latest is not None and weight_target is not None)
        else None
    )
    body_weight = {
        "latest_kg": weight_latest,
        "previous_kg": weight_previous,
        "delta_kg": delta_kg,
        "target_kg": weight_target,
        "to_goal_kg": to_goal_kg,
    }

    present = {
        "calorie_target": calorie_target is not None,
        "protein_target_g": protein_target_g is not None,
        "workouts_per_week_target": workouts_target is not None,
        "body_weight_target_kg": weight_target is not None,
        "food_today": logged,
        "latest_weight": weight_latest is not None,
        "prior_weight": weight_previous is not None,
        "recent_workout": last_workout is not None,
        "days_since_workout": days_since_workout is not None,
        "workouts_7d": workouts_7d is not None,
        "exercise_progression": top_exercise is not None,
    }
    known = [field for field in CONTEXT_FIELDS if present[field]]
    unknown = [field for field in CONTEXT_FIELDS if not present[field]]

    return {
        "date": date,
        "phase": phase,
        "nutrition": nutrition,
        "training": training,
        "body_weight": body_weight,
        "top_exercise": top_exercise,
        "known": known,
        "unknown": unknown,
        "profile": profile,
        "note": _build_note(
            nutrition,
            training,
            phase,
            suppress_nutrition=bool((profile_safety or {}).get("suppress_nutrition_targets")),
        ),
        "provenance": PROVENANCE,
    }
