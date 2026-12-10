"""Bounded, read-only Today Plan (issue #63): 0-4 deterministic ranked actions.

This mirrors the design invariants of ``app.coaching``: pure and side-effect
free, grounded only in already-stored data, and honest about missing/stale
signals. It never invents sleep, HRV, readiness, strain, steps, injury,
device, or recovery signals.

Each returned action is a full contract, not a bare sentence:

- ``action`` — one imperative sentence.
- ``why`` — the grounded evidence sentence behind it.
- ``freshness`` — ``{"as_of", "signal_date", "status"}`` where ``status`` is
  ``"current"``, ``"stale"``, or ``"unknown"``. Missing data always reports
  ``signal_date: None`` and ``status: "unknown"`` — never a fabricated date or
  a "current" label for absent data.
- ``confidence`` — ``{"level", "reason"}`` naming why that confidence applies.
- ``tradeoff`` — one sentence naming the cost/risk of following the action.
- ``next_feedback`` — one short question requesting explicit user feedback.
  Nothing about this feedback question is persisted by this module.

Safety/conservative rules run first and can pre-empt a competing action: an
implausible short-window weight swing is flagged as a data-quality caution
rather than acted on, and a protein gap is never turned into "eat more" advice
when today's calorie budget is already spent — that becomes a distinct lean
conservative caution instead of the plain nutrition action.
"""

from __future__ import annotations

from datetime import date as date_cls

MAX_ACTIONS = 4
WEIGHT_ANOMALY_KG = 2.0
WEIGHT_ANOMALY_MAX_DAYS = 3
TRAINING_FRESH_DAYS = 1

PLAN_ACTION_IDS = (
    "weight_data_caution",
    "pain_injury_abstain",
    "nutrition_safety_abstain",
    "nutrition_conflict_caution",
    "readiness_rest_intent",
    "readiness_time_conflict",
    "training_gap",
    "nutrition_gap",
)


def _fmt_num(value) -> str:
    """Trim a trailing ``.0`` so 2000.0 -> "2000" and 77.5 -> "77.5"."""
    number = float(value)
    if number == int(number):
        return str(int(number))
    return str(round(number, 2))


def _round1(value):
    return None if value is None else round(value, 1)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _positive_goal(value):
    """Match Today/coaching: zero and negative goal values mean the goal is unset."""
    return value if value is not None and value > 0 else None


def _pain_injury_abstain_action(date, *, from_profile, checkin_revision_id=None, from_checkin=False):
    """Replace the training-gap nudge with an honest abstention.

    This names the boundary and points outward. It deliberately prescribes
    nothing — no rest, no rehab, no deload, no alternate workout — because
    Health OS cannot assess or clear an injury.

    Two different stored answers can trigger this, so the action must name the
    one it actually read. Telling the user their *profile* reports pain when
    the answer really came from today's check-in sends them to a Settings
    screen that contradicts the claim.

    A standing profile answer is not an observation of this particular day, so
    it stays ``unknown`` freshness. An exact-date check-in is a dated signal
    and reports the day it belongs to.
    """
    boundary = (
        " Health OS cannot assess or clear an injury, so it is not nudging you toward more training."
    )
    if from_profile and from_checkin:
        why = "Your saved coaching profile and today's readiness check-in both report current pain or injury."
        reason = "This comes from your own saved profile answer and today's check-in, not from any measurement or assessment."
        tradeoff = "Training guidance stays paused here until those answers change."
    elif from_checkin:
        why = "Today's readiness check-in reports current pain."
        reason = "This comes from your own same-day check-in answer, not from any measurement or assessment."
        tradeoff = "Training guidance stays paused here until today's check-in answer changes."
    else:
        why = "Your saved coaching profile reports current pain or injury."
        reason = "This comes from your own saved profile answer, not from any measurement or assessment."
        tradeoff = "Training guidance stays paused here until you update that profile answer."
    return {
        "id": "pain_injury_abstain",
        "action": "Health OS is not suggesting training changes while you have pain or an injury.",
        "why": why + boundary,
        "freshness": (
            {"as_of": date, "signal_date": date, "status": "current"}
            if from_checkin
            else {"as_of": date, "signal_date": None, "status": "unknown"}
        ),
        "confidence": {"level": "high", "reason": reason},
        "tradeoff": tradeoff,
        "next_feedback": "If you want this assessed, a qualified clinician or physio is the right place.",
    }


def _nutrition_safety_abstain_action(date):
    """Replace target-driven nutrition advice with an honest abstention.

    No restriction, compensation, catch-up, weight-loss, or adherence framing:
    the calorie/protein target conversation simply stops here.
    """
    return {
        "id": "nutrition_safety_abstain",
        "action": "Health OS is not giving calorie or protein target advice right now.",
        "why": (
            "Your coaching profile reports a nutrition or eating concern. Health OS is not "
            "equipped to support that, so it is not pushing intake targets."
        ),
        "freshness": {"as_of": date, "signal_date": None, "status": "unknown"},
        "confidence": {
            "level": "high",
            "reason": "This comes from your own saved profile answer, not from any measurement or assessment.",
        },
        "tradeoff": "Target-based nutrition guidance stays paused here until you update that answer.",
        "next_feedback": "A qualified clinician or registered dietitian can support this properly.",
    }


def _weight_anomaly_action(date, recent_weights):
    """A short-window weight swing large enough to be a likely data/measurement
    artifact rather than a real trend. Requires two logged, dated weights."""
    if not recent_weights or len(recent_weights) < 2:
        return None
    latest, previous = recent_weights[0], recent_weights[1]
    latest_weight, previous_weight = latest.get("weight_kg"), previous.get("weight_kg")
    latest_date, previous_date = latest.get("date"), previous.get("date")
    if latest_weight is None or previous_weight is None or not latest_date or not previous_date:
        return None
    if latest_date != date:
        return None
    try:
        days_between = (date_cls.fromisoformat(latest_date) - date_cls.fromisoformat(previous_date)).days
    except (TypeError, ValueError):
        return None
    if days_between <= 0 or days_between > WEIGHT_ANOMALY_MAX_DAYS:
        return None
    delta = latest_weight - previous_weight
    if abs(delta) < WEIGHT_ANOMALY_KG:
        return None
    return {
        "id": "weight_data_caution",
        "action": "Recheck today's scale reading before trusting this weight trend.",
        "why": (
            f"Weight moved {delta:+.1f} kg between {previous_date} and {latest_date} "
            f"({_plural(days_between, 'day')} apart)."
        ),
        "freshness": {"as_of": date, "signal_date": latest_date, "status": "current"},
        "confidence": {
            "level": "medium",
            "reason": "A change this size over this few days is more consistent with hydration or "
            "measurement variance than real fat or muscle change.",
        },
        "tradeoff": "Treating this jump as a real trend risks an unnecessary diet or training swing.",
        "next_feedback": "Confirm which weigh-in looks off, or log a same-conditions re-weigh.",
    }


def _nutrition_conflict_action(date, nutrition):
    """Preempt a plain "eat more protein" action when the calorie budget is
    already spent: recommend a lean, high-protein choice instead of volume."""
    if not nutrition["logged"]:
        return None
    calories_remaining = nutrition["calories_remaining"]
    protein_remaining = nutrition["protein_remaining_g"]
    if calories_remaining is None or protein_remaining is None:
        return None
    if calories_remaining > 0 or protein_remaining <= 0:
        return None
    over_text = "at" if calories_remaining == 0 else "over"
    return {
        "id": "nutrition_conflict_caution",
        "action": "Favor a lean, high-protein choice instead of extra volume.",
        "why": (
            f"{_fmt_num(protein_remaining)} g protein remaining but already {over_text} your "
            f"{_fmt_num(nutrition['calorie_target'])} kcal target today."
        ),
        "freshness": {"as_of": date, "signal_date": date, "status": "current"},
        "confidence": {
            "level": "high",
            "reason": nutrition["confidence_reason"],
        },
        "tradeoff": "Closing the protein gap with typical food adds calories on top of an already-met target.",
        "next_feedback": "Was a lean/high-protein option realistic today, or should the calorie target flex?",
    }


def _training_gap_action(date, training):
    """Only fires against an explicit weekly target — never an implied one."""
    target = training["workouts_per_week_target"]
    if target is None:
        return None
    count = training["workouts_7d"]
    if count >= target:
        return None
    days_since = training["days_since_last"]
    last_date = training["last_workout_date"]
    if last_date is None:
        status, signal_date = "unknown", None
        why = f"{count} of {target} workouts in the last 7 days; no workout logged yet."
    else:
        status = "current" if (days_since is not None and days_since <= TRAINING_FRESH_DAYS) else "stale"
        signal_date = last_date
        last_clause = "last workout today" if days_since == 0 else f"last workout {_plural(days_since, 'day')} ago"
        why = f"{count} of {target} workouts in the last 7 days; {last_clause}."
    return {
        "id": "training_gap",
        "action": "Schedule your next workout to close the rolling 7-day gap.",
        "why": why,
        "freshness": {"as_of": date, "signal_date": signal_date, "status": status},
        "confidence": {
            "level": "high",
            "reason": "The rolling 7-day count and last-workout date come directly from logged workouts.",
        },
        "tradeoff": "Squeezing in another session during this rolling window competes with recovery time between sessions.",
        "next_feedback": "Is the rolling 7-day workout target still realistic, or should it change?",
    }


def _readiness_training_action(plan_date, training, readiness):
    """Respect explicit same-day intent/time without interpreting subjective scores.

    This never changes a template, prescribes a replacement workout, or infers
    recovery from energy/soreness. It only prevents a generic training-gap nudge
    from contradicting the user's explicit current plan or available time.
    """
    generic_action = _training_gap_action(plan_date, training)
    if generic_action is None:
        return None
    if not readiness or readiness.get("date") != plan_date:
        return generic_action
    intent = readiness.get("intent")
    available = readiness.get("available_time_minutes")
    if intent == "rest":
        return {
            "id": "readiness_rest_intent",
            "action": "Your Rest intent conflicts with the open rolling workout gap; review which one should govern today.",
            "why": "Today's readiness check-in explicitly says Rest, while logged workouts still show an open rolling target gap.",
            "freshness": {"as_of": plan_date, "signal_date": plan_date, "status": "current"},
            "confidence": {
                "level": "high",
                "reason": "This reflects your explicit same-day intent; Health OS is not inferring recovery or prescribing rest.",
            },
            "tradeoff": "Keeping rest selected may leave the rolling workout target open for another day.",
            "next_feedback": "Does Rest still match what you intend today?",
        }
    if available == 0:
        return {
            "id": "readiness_time_conflict",
            "action": "Resolve the zero-minute training constraint before scheduling a workout today.",
            "why": "Today's readiness check-in records 0 available workout minutes.",
            "freshness": {"as_of": plan_date, "signal_date": plan_date, "status": "current"},
            "confidence": {
                "level": "high",
                "reason": "The time constraint is a direct same-day user entry, not an inferred readiness score.",
            },
            "tradeoff": "Changing the time entry or moving the session affects when the rolling workout gap can close.",
            "next_feedback": "Is zero minutes still accurate, or should the check-in be revised?",
        }
    action = generic_action
    if available is not None:
        action = dict(action)
        action["action"] = (
            f"Choose a workout that fits your recorded {available}-minute window."
            if intent == "train" else
            f"If you train today, choose a workout that fits your recorded {available}-minute window."
        )
        action["why"] += f" Today's readiness check-in records {available} available minutes."
        action["confidence"] = {
            "level": "high",
            "reason": "The rolling workout gap comes from logged sessions; the time limit comes from your explicit same-day readiness check-in.",
        }
        action["tradeoff"] = "Fitting the session to the available window may require choosing a shorter existing workout; no template is changed automatically."
        action["next_feedback"] = "Did the selected workout fit the available time without rushing?"
    return action


def _nutrition_gap_action(date, nutrition):
    """A grounded remaining-calorie/protein action. Never fires without a
    stored target, and never fires when the conflict caution already covers
    this exact gap (that check is the caller's responsibility)."""
    target = nutrition["calorie_target"]
    logged = nutrition["logged"]
    if target is None:
        return None
    if not logged:
        return {
            "id": "nutrition_gap",
            "action": f"Log today's food to track your {_fmt_num(target)} kcal target.",
            "why": "No food logged yet today, so nothing is checked against the target.",
            "freshness": {"as_of": date, "signal_date": None, "status": "unknown"},
            "confidence": {"level": "high", "reason": "The target is stored; today's intake is simply unlogged."},
            "tradeoff": "Logging takes a moment now versus reconstructing the day later from memory.",
            "next_feedback": "Does this target still match how today actually went?",
        }
    calories_remaining = nutrition["calories_remaining"]
    protein_remaining = nutrition["protein_remaining_g"]
    if calories_remaining is not None and calories_remaining > 0:
        why = f"{_fmt_num(calories_remaining)} kcal left of your {_fmt_num(target)} kcal target today."
        if protein_remaining is not None and protein_remaining > 0:
            why += f" {_fmt_num(protein_remaining)} g protein still to go."
        action = f"Plan your next meal within the remaining {_fmt_num(calories_remaining)} kcal."
    elif protein_remaining is not None and protein_remaining > 0:
        action = f"Prioritize {_fmt_num(protein_remaining)} g protein in your next meal."
        why = f"{_fmt_num(protein_remaining)} g protein remaining toward today's target."
    else:
        return None
    return {
        "id": "nutrition_gap",
        "action": action,
        "why": why,
        "freshness": {"as_of": date, "signal_date": date, "status": "current"},
        "confidence": {
            "level": "high",
            "reason": nutrition["confidence_reason"],
        },
        "tradeoff": "Optimizing strictly for the remaining number can crowd out food quality/variety choices.",
        "next_feedback": "Does this target still match how today actually went?",
    }


def next_session(*, date, templates, workouts) -> dict | None:
    """Name the saved template that is next, or ``None`` (S41).

    - ``templates`` — the stored workout templates in list order (dicts with
      ``key``, ``title`` and ``exercises``), or an empty list when none are
      saved.
    - ``workouts`` — ``{"title", "date"}`` rows for workouts at or before
      ``date`` (any number per title).

    "Next" is the template done least recently; a template never done comes
    first, and ties keep list order. A workout is matched to a template by
    exact title, the same rule the Workouts tab uses for "last done", so a
    workout whose title matches no template is ignored. A day that already
    has a workout offers no session. Pure and deterministic: nothing here is
    inferred beyond those stored rows.
    """
    if not templates:
        return None
    last_by_title: dict[str, str] = {}
    for row in workouts:
        title, day = row.get("title"), row.get("date")
        if not isinstance(day, str) or day > date:
            continue
        if day == date:
            return None
        if isinstance(title, str) and day > last_by_title.get(title, ""):
            last_by_title[title] = day
    best = None
    for index, template in enumerate(templates):
        last_done = last_by_title.get(template["title"])
        rank = (last_done is not None, last_done or "", index)
        if best is None or rank < best[0]:
            best = (rank, template, last_done)
    _, template, last_done = best
    names = [
        str(item.get("name", "")).strip()
        for item in template.get("exercises") or []
        if str(item.get("name", "")).strip()
    ]
    return {
        "template_key": template["key"],
        "title": template["title"],
        "last_done": last_done,
        "exercise_count": len(names),
        "lead_exercises": names[:2],
    }


def build_plan(
    *,
    date,
    goals,
    nutrition_today,
    workouts_7d,
    last_workout,
    days_since_workout,
    recent_weights,
    nutrition_source=None,
    readiness=None,
    profile_safety=None,
) -> list[dict]:
    """Assemble 0-4 deterministic, ranked, read-only actions for one local ``date``.

    Inputs are already-read stored values, mirroring ``app.coaching.build_context``:

    - ``goals`` — the loaded goals dict (targets may be ``None``).
    - ``nutrition_today`` — today's diary totals dict (``calories``/``protein_g``)
      or ``None`` when nothing is logged for the day.
    - ``workouts_7d`` — rolling seven-day workout count (an integer, may be 0).
    - ``last_workout`` — ``{"date", "title"}`` of the most recent workout at or
      before ``date``, or ``None``.
    - ``days_since_workout`` — whole days from ``last_workout`` to ``date``, or
      ``None``.
    - ``recent_weights`` — up to two most recent ``{"date", "weight_kg"}`` rows
      at or before ``date``, newest first, or an empty list.
    - ``nutrition_source`` — explicit ``"entries"`` or ``"manual_summary"``
      provenance when intake is logged; targets always come from settings.
    - ``readiness`` — the exact-date normalized readiness revision, or ``None``.
      Only explicit ``intent``, ``available_time_minutes``, and an affirmative
      ``pain_status`` affect this plan; subjective scores remain facts for
      later validated policies and are not interpreted here. A revision dated
      any other day is stale and governs nothing.
    - ``profile_safety`` — ``{"suppress_training_gap", "suppress_nutrition_targets"}``
      from the coaching profile in effect (issue #74), or ``None``. Only an
      *affirmative* concern suppresses anything: a missing profile or an
      unanswered safety question leaves this plan exactly as it was before the
      profile existed, and nothing here ever implies safety was checked.

    Pain can be reported in the profile, in today's check-in, or both. The
    resulting abstention names whichever answer it actually read rather than
    attributing every pause to the profile.

    Safety/conservative rules run first: a weight-data caution and a
    nutrition conflict caution are evaluated before the plain training and
    nutrition actions, and the conflict caution replaces (never coexists
    with) the plain nutrition-gap action for the same day.
    """
    safety = profile_safety or {}
    suppress_nutrition = bool(safety.get("suppress_nutrition_targets"))
    # Either stored answer can pause training guidance, but only an
    # exact-date check-in speaks for this day: yesterday's pain answer is
    # stale and must not govern today's plan.
    profile_pain = bool(safety.get("suppress_training_gap"))
    checkin_pain = bool(
        readiness
        and readiness.get("date") == date
        and readiness.get("pain_status") == "present"
    )
    suppress_training = profile_pain or checkin_pain
    calorie_target = _positive_goal(goals.get("calorie_target"))
    protein_target_g = _positive_goal(goals.get("protein_target_g"))
    workouts_target = _positive_goal(goals.get("workouts_per_week"))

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
        "calorie_target": calorie_target,
        "calories_remaining": calories_remaining,
        "protein_remaining_g": protein_remaining_g,
        "confidence_reason": (
            "Intake comes from today's food entries; calorie/protein targets come from settings."
            if nutrition_source == "entries"
            else "Intake comes from today's manual summary; calorie/protein targets come from settings."
        ),
    }
    training = {
        "workouts_7d": workouts_7d,
        "workouts_per_week_target": workouts_target,
        "days_since_last": days_since_workout,
        "last_workout_date": last_workout["date"] if last_workout else None,
    }

    actions: list[dict] = []

    # A weight *data-quality* caution is not target-driven advice, so it
    # survives both suppressions.
    weight_action = _weight_anomaly_action(date, recent_weights)
    if weight_action:
        actions.append(weight_action)

    if suppress_nutrition:
        actions.append(_nutrition_safety_abstain_action(date))
    if suppress_training:
        actions.append(_pain_injury_abstain_action(
            date,
            from_profile=profile_pain,
            from_checkin=checkin_pain,
            checkin_revision_id=readiness.get("revision_id") if checkin_pain else None,
        ))

    conflict_action = None if suppress_nutrition else _nutrition_conflict_action(date, nutrition)
    if conflict_action:
        actions.append(conflict_action)

    if not suppress_training:
        training_action = _readiness_training_action(date, training, readiness)
        if training_action:
            actions.append(training_action)

    if conflict_action is None and not suppress_nutrition:
        gap_action = _nutrition_gap_action(date, nutrition)
        if gap_action:
            actions.append(gap_action)

    return actions[:MAX_ACTIONS]
