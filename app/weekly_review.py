"""Weekly adaptive review v1 (issue #29, #50 Release 1 / roadmap Phase 3).

This module assembles one *read-only* weekly review out of facts Health OS has
already stored. It exists so the app can say, once a week, what the last two
complete weeks actually contained, what the one prior recommendation cycle the
user explicitly confirmed said, and what the current stored proposal is — with
every number traceable to a row someone already wrote.

Three boundaries are deliberate:

- **Two complete Monday–Sunday weeks, never a rolling window.** A partial
  current week would let a Tuesday look like a collapse and a Sunday like a
  triumph. The review therefore starts at the latest week that has fully
  elapsed before the requested local date's own Monday.
- **Observation, never efficacy.** A completed cycle is reported as
  ``observation_only``. Nothing in this module may say a recommendation worked,
  failed, helped, or was effective: one week of one person's logs cannot
  support a causal claim, and adherence is not efficacy.
- **Unknown stays unknown.** Missing days are gaps, not zeros; a malformed or
  non-finite stored value is dropped rather than rendered as a plausible
  number; and a gap is never read as non-adherence.

Design invariants mirror ``coaching_eligibility.py``,
``recommendation_outcomes.py``, and ``recommendation_followthrough.py``: pure,
side-effect free, no SQLite, every value passed in, stable machine codes, and
fail-closed normalization.
"""

from __future__ import annotations

import math
import re
from datetime import date, timedelta
from decimal import Decimal

from app import recommendation_followthrough as ft
from app import recommendation_evaluation
from app import weekly_training_recommendation as wtr

SCHEMA_VERSION = 1

# The review compares exactly two complete weeks: the latest finished one and
# the one before it. More would be a trend claim this slice cannot support.
REVIEW_WEEKS = 2
WEEK_DAYS = 7

# A browser reports its own local date, which can legitimately sit one day ahead
# of the server's UTC date (real offsets reach UTC+14). Matches
# ``recommendation_followthrough.MAX_LOCAL_DATE_SKEW_DAYS``; a test pins them.
MAX_LOCAL_DATE_SKEW_DAYS = 1

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# --------------------------------------------------------------------------- #
# Date helpers
# --------------------------------------------------------------------------- #

def _as_date(value, label: str) -> date:
    """Accept a ``date`` or a strict ISO ``YYYY-MM-DD`` string; else ValueError."""
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD)")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD)") from None
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD)")
    return parsed


def week_windows(local_date) -> dict:
    """The two complete Monday–Sunday windows before ``local_date``'s own week.

    ``current_week`` is the latest week that has fully elapsed: it ends on the
    Sunday immediately before the requested date's Monday, so the partial
    running week is never summarized. ``comparison_week`` is the week before
    that one.

    Raises ``ValueError`` for a malformed date and ``OverflowError`` when the
    windows are not representable; the caller converts both into an explicit
    unavailable review rather than a guess.
    """
    anchor = _as_date(local_date, "date")
    monday = anchor - timedelta(days=anchor.weekday())
    # timedelta arithmetic raises OverflowError near date.min; that propagates.
    current_start = monday - timedelta(days=WEEK_DAYS)
    comparison_start = monday - timedelta(days=WEEK_DAYS * REVIEW_WEEKS)
    return {
        "current_week": _window(current_start),
        "comparison_week": _window(comparison_start),
    }


def windows_for_week(week_start) -> dict:
    """The two windows of a review whose ``current_week`` is ``week_start``.

    The inverse of :func:`week_windows` for one already-reviewed week, so a
    decision about that week can be checked against exactly the same two
    windows the card was rendered from.
    """
    start = _as_date(week_start, "week_start")
    if start.weekday() != 0:
        raise ValueError("week_start must be a Monday")
    return {
        "current_week": _window(start),
        "comparison_week": _window(start - timedelta(days=WEEK_DAYS)),
    }


def resolve_review_date(claimed, *, server_today: date) -> date:
    """The user's local date, bounded forward by physical timezone skew.

    Health OS treats the browser's local date as authoritative for "today", and
    a real offset can legitimately put it one day ahead of the server's UTC
    date. Anything further ahead is not a timezone, it is a claim — and a claim
    must never mark a week or an outcome window complete before it has actually
    elapsed. Past dates are honest history and stay unclamped, so an early
    calendar date still reaches the explicit "not representable" answer instead
    of being silently moved.
    """
    if claimed is None:
        return server_today
    local = _as_date(claimed, "date")
    try:
        latest = server_today + timedelta(days=MAX_LOCAL_DATE_SKEW_DAYS)
    except (OverflowError, ValueError):
        latest = date.max
    return min(local, latest)


def _window(start: date) -> dict:
    return {
        "start": start.isoformat(),
        "end": (start + timedelta(days=WEEK_DAYS - 1)).isoformat(),
        "calendar_days": WEEK_DAYS,
    }


def _window_bounds(window) -> tuple[str, str]:
    """The inclusive ISO bounds of one reviewed week, validated."""
    if not isinstance(window, dict):
        raise ValueError("window must be an object")
    start = _as_date(window.get("start"), "window.start").isoformat()
    end = _as_date(window.get("end"), "window.end").isoformat()
    if start > end:
        raise ValueError("window.start must not be later than window.end")
    return start, end


def _parse_or_none(value):
    """A stored date that cannot be parsed is dropped, never counted."""
    try:
        return _as_date(value, "date").isoformat()
    except (ValueError, TypeError):
        return None


def _positive_int_or_none(raw):
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return None
    return raw


def _finite_number_or_none(raw):
    """A stored metric is usable only if it is a real, finite number.

    ``bool`` is excluded on purpose: ``True`` is not one gram of protein.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    return value if math.isfinite(value) else None


def _mean(values) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


# --------------------------------------------------------------------------- #
# Completed workout sessions
# --------------------------------------------------------------------------- #

WORKOUT_SOURCE_TYPE = "workouts"
WORKOUT_DERIVATION = "count_completed_workout_sessions_v1"


def summarize_workouts(sessions, *, window) -> dict:
    """Count completed workout sessions inside one reviewed week.

    The unit is the workout **row**, matching the unit the weekly training
    target is expressed in: two workouts logged on one date are two sessions,
    and the same workout offered twice is one. ``sessions`` must already be the
    canonical *completed* rows the caller read (a workout with no performed set
    is excluded there, not here), so a zero here is a known zero.
    """
    start, end = _window_bounds(window)
    inside: dict[int, str] = {}
    for item in sessions or ():
        if not isinstance(item, dict):
            continue
        workout_id = _positive_int_or_none(item.get("id"))
        if workout_id is None:
            continue
        logged_on = _parse_or_none(item.get("date"))
        if logged_on is None or not start <= logged_on <= end:
            continue
        inside.setdefault(workout_id, logged_on)
    session_ids = sorted(inside)
    # Preserve positional alignment with session_ids for read-only source disclosure.
    session_dates = [inside[session_id] for session_id in session_ids]
    return {
        "status": "known",
        "completed_sessions": len(session_ids),
        "session_ids": session_ids,
        "session_dates": session_dates,
        "days_with_a_session": len(set(session_dates)),
        "source_type": WORKOUT_SOURCE_TYPE,
        "derivation": WORKOUT_DERIVATION,
    }


# --------------------------------------------------------------------------- #
# Logged cardio sessions
# --------------------------------------------------------------------------- #

CARDIO_SOURCE_TYPE = "cardio_sessions"
CARDIO_DERIVATION = "sum_logged_cardio_minutes_v1"


def summarize_cardio(sessions, *, window) -> dict:
    """Total logged cardio minutes inside one reviewed week.

    Minutes are what the owner typed, summed; nothing is estimated, scaled or
    inferred from distance. The denominator is the sessions actually logged, so
    a zero here is "no cardio logged", which for a week with no rows is the
    same statement the week itself makes.

    ``total_minutes`` is rounded to whole minutes once, at the end, so a week
    of half-minute entries cannot drift by repeated rounding — and half a
    minute rounds up, because ``round`` would send 52.5 down to 52 and nobody
    reading their own week expects a half to disappear downwards.
    """
    start, end = _window_bounds(window)
    inside: dict[int, tuple[str, float]] = {}
    for item in sessions or ():
        if not isinstance(item, dict):
            continue
        session_id = _positive_int_or_none(item.get("id"))
        if session_id is None or session_id in inside:
            continue
        logged_on = _parse_or_none(item.get("date"))
        if logged_on is None or not start <= logged_on <= end:
            continue
        minutes = _finite_number_or_none(item.get("duration_min"))
        if minutes is None or minutes <= 0:
            continue
        inside[session_id] = (logged_on, float(minutes))
    dates = [logged_on for logged_on, _ in inside.values()]
    return {
        "status": "known",
        "total_minutes": int(sum(minutes for _, minutes in inside.values()) + 0.5),
        "session_count": len(inside),
        "days_with_a_session": len(set(dates)),
        "source_type": CARDIO_SOURCE_TYPE,
        "derivation": CARDIO_DERIVATION,
    }


# --------------------------------------------------------------------------- #
# Daily checklist
# --------------------------------------------------------------------------- #

CHECKLIST_SOURCE_TYPE = "checklist_completions"
CHECKLIST_DERIVATION = "checklist_ticks_over_active_item_days_v1"


def summarize_checklist(items, completions, *, window) -> dict:
    """What the owner's daily checklist did inside one reviewed week.

    The denominator is the one thing worth being careful about. It is not "the
    items that exist today": an item written on Friday was not missed on
    Monday, and an item archived on Wednesday was not missed on Thursday. For
    each day of the week this counts the items that were actually on the list
    that day — ``start_date <= day`` and not yet archived — and that sum is
    what the percentage divides by. A week with no items on the list any day is
    ``status: "no_items"`` and carries no percentage at all, because 0 out of 0
    is not 0 %.

    ``days_complete`` counts the days where every item on the list that day was
    ticked. A day with no items on the list is not complete and not incomplete;
    it is not counted either way, and ``days_with_items`` says how many days
    the "N/7" was actually available on.
    """
    start, end = _window_bounds(window)
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    week = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
    usable = {}
    for item in items or ():
        if not isinstance(item, dict):
            continue
        item_id = _positive_int_or_none(item.get("id"))
        started = _parse_or_none(item.get("start_date"))
        if item_id is None or started is None or item_id in usable:
            continue
        usable[item_id] = (started, _parse_or_none(item.get("archived_on")))
    ticks = set()
    for tick in completions or ():
        if not isinstance(tick, dict):
            continue
        item_id = _positive_int_or_none(tick.get("item_id"))
        ticked_on = _parse_or_none(tick.get("date"))
        if item_id is None or ticked_on is None or item_id not in usable:
            continue
        ticks.add((item_id, ticked_on))
    expected = 0
    done = 0
    days_with_items = 0
    days_complete = 0
    for day in week:
        iso = day.isoformat()
        on_the_list = [
            item_id for item_id, (started, archived_on) in usable.items()
            if started <= iso and (archived_on is None or iso < archived_on)
        ]
        if not on_the_list:
            continue
        ticked = sum((item_id, iso) in ticks for item_id in on_the_list)
        expected += len(on_the_list)
        done += ticked
        days_with_items += 1
        days_complete += ticked == len(on_the_list)
    if not expected:
        return {
            "status": "no_items",
            "percent_done": None,
            "items_expected": 0,
            "items_done": 0,
            "days_complete": 0,
            "days_with_items": 0,
            "days_in_week": len(week),
            "source_type": CHECKLIST_SOURCE_TYPE,
            "derivation": CHECKLIST_DERIVATION,
        }
    return {
        "status": "known",
        # Rounded once, at the end, and half rounds up: nobody reading their own
        # week expects 50 % of their ticks to disappear downwards.
        "percent_done": int(100 * done / expected + 0.5),
        "items_expected": expected,
        "items_done": done,
        "days_complete": days_complete,
        "days_with_items": days_with_items,
        "days_in_week": len(week),
        "source_type": CHECKLIST_SOURCE_TYPE,
        "derivation": CHECKLIST_DERIVATION,
    }


# --------------------------------------------------------------------------- #
# Logged nights of sleep
# --------------------------------------------------------------------------- #

SLEEP_SOURCE_TYPE = "sleep_nights"
SLEEP_DERIVATION = "average_logged_sleep_minutes_v1"


def summarize_sleep(nights, *, window) -> dict:
    """Average logged sleep across one reviewed week.

    The denominator is the nights actually logged, never seven: a week with two
    nights in it reports the average of those two and says it counted two, so
    the number is never diluted by mornings the owner did not record. A week
    with no nights reports no average at all rather than a zero, because "did
    not log" and "did not sleep" are different statements.

    A night belongs to the week its **wake date** falls in, which is the date
    the owner attributed it to. Minutes come from ``app.sleep.duration_minutes``
    over the two stored clock times, so a night across midnight needs no
    special case. The mean is rounded to whole minutes once, at the end, and a
    half rounds up — ``round`` would send 7h 30.5m down, and nobody reading
    their own week expects a half minute to disappear downwards.
    """
    start, end = _window_bounds(window)
    inside: dict[int, float] = {}
    for item in nights or ():
        if not isinstance(item, dict):
            continue
        night_id = _positive_int_or_none(item.get("id"))
        if night_id is None or night_id in inside:
            continue
        woke_on = _parse_or_none(item.get("wake_date"))
        if woke_on is None or not start <= woke_on <= end:
            continue
        minutes = _finite_number_or_none(item.get("duration_min"))
        if minutes is None or minutes <= 0:
            continue
        inside[night_id] = float(minutes)
    nights_logged = len(inside)
    return {
        "status": "known",
        "nights_logged": nights_logged,
        "average_duration_min": (
            int(sum(inside.values()) / nights_logged + 0.5) if nights_logged else None
        ),
        "source_type": SLEEP_SOURCE_TYPE,
        "derivation": SLEEP_DERIVATION,
    }


# --------------------------------------------------------------------------- #
# Nutrition
# --------------------------------------------------------------------------- #

# Same precedence the canonical `/api/status` and `/api/history` reads already
# use: a date's diary entries are the source of truth when present, and the
# legacy whole-day summary only speaks for dates that have no entries.
NUTRITION_PRECEDENCE = "diary_entries_over_daily_totals"
_ENTRY_SOURCE = "entries"


def _review_dates(window):
    start, end = _window_bounds(window)
    first = _as_date(start, "window.start")
    if (_as_date(end, "window.end") - first).days != WEEK_DAYS - 1:
        raise ValueError("review source window must be seven days")
    return [(first + timedelta(days=index)).isoformat() for index in range(WEEK_DAYS)]


def _nutrient_source_state(item, key):
    knowledge = item.get("nutrient_knowledge")
    fact = knowledge.get(key) if isinstance(knowledge, dict) else None
    if not isinstance(fact, dict):
        return "incomplete"
    counts = [fact.get(name) for name in ("known_count", "unknown_count", "unverified_count")]
    if any(isinstance(n, bool) or not isinstance(n, int) or n < 0 for n in counts):
        return "conflict"
    value = _finite_number_or_none(fact.get("value"))
    if counts[0] is not None and counts[0] > 0 and counts[1] == counts[2] == 0 and value is not None:
        return "complete"
    return "incomplete"


def nutrition_source_rows(days, *, window) -> list[dict]:
    """Exactly seven small disclosure rows; never emit raw nutrition/sidecar data."""
    dates = _review_dates(window)
    by_day: dict[str, list[dict]] = {day: [] for day in dates}
    for item in days or ():
        if isinstance(item, dict) and item.get("date") in by_day:
            by_day[item["date"]].append(item)
    result = []
    for day in dates:
        candidates = by_day[day]
        entries = [item for item in candidates if item.get("source") == _ENTRY_SOURCE]
        selected = entries if entries else candidates
        if not selected:
            result.append({"date": day, "provenance": "none", "calories": "unknown", "protein": "unknown"})
        elif len(selected) != 1 or selected[0].get("source") not in {_ENTRY_SOURCE, "summary"}:
            result.append({"date": day, "provenance": "conflict", "calories": "conflict", "protein": "conflict"})
        else:
            item = selected[0]
            result.append({
                "date": day,
                "provenance": "diary_entries" if entries else "daily_summary",
                "calories": _nutrient_source_state(item, "calories"),
                "protein": _nutrient_source_state(item, "protein_g"),
            })
    return result


def summarize_nutrition(days, *, window) -> dict:
    """Neutral averages over the days that actually carry canonical nutrition.

    Coverage is reported next to the averages (``known_days`` out of
    ``calendar_days``) because an average over one recorded day is not a
    description of a week. A recorded zero is a *known* zero and is averaged in;
    an unlogged day is missing and is never counted as zero, which would make an
    unlogged week look like a fasted one.
    """
    start, end = _window_bounds(window)
    canonical: dict[str, dict] = {}
    for item in days or ():
        if not isinstance(item, dict):
            continue
        day = _parse_or_none(item.get("date"))
        if day is None or not start <= day <= end:
            continue
        existing = canonical.get(day)
        if existing is not None and existing.get("source") == _ENTRY_SOURCE:
            continue
        canonical[day] = item

    calories: list[float] = []
    protein: list[float] = []
    verified_calories: list[float] = []
    verified_protein: list[float] = []
    incomplete_calorie_days = 0
    incomplete_protein_days = 0
    envelope_seen = False
    known_days = 0
    for item in canonical.values():
        day_calories = _finite_number_or_none(item.get("calories"))
        day_protein = _finite_number_or_none(item.get("protein_g"))
        if day_calories is not None:
            calories.append(day_calories)
        if day_protein is not None:
            protein.append(day_protein)
        if day_calories is not None or day_protein is not None:
            known_days += 1

        knowledge = item.get("nutrient_knowledge")
        if isinstance(knowledge, dict):
            envelope_seen = True
            for key, values, incomplete_name in (
                ("calories", verified_calories, "calories"),
                ("protein_g", verified_protein, "protein"),
            ):
                fact = knowledge.get(key)
                fact_value = _finite_number_or_none(fact.get("value")) if isinstance(fact, dict) else None
                complete = (
                    isinstance(fact, dict)
                    and fact_value is not None
                    and isinstance(fact.get("known_count"), int)
                    and fact.get("known_count", 0) > 0
                    and fact.get("unknown_count") == 0
                    and fact.get("unverified_count") == 0
                )
                if complete and fact_value is not None:
                    values.append(fact_value)
                elif incomplete_name == "calories":
                    incomplete_calorie_days += 1
                else:
                    incomplete_protein_days += 1

    result = {
        "known_days": known_days,
        "calendar_days": WEEK_DAYS,
        "calorie_days": len(calories),
        "protein_days": len(protein),
        "average_calories": _mean(calories),
        "average_protein_g": _mean(protein),
        "source_precedence": NUTRITION_PRECEDENCE,
    }
    if envelope_seen:
        result.update({
            "verified_average_calories": _mean(verified_calories),
            "verified_average_protein_g": _mean(verified_protein),
            "verified_calorie_days": len(verified_calories),
            "verified_protein_days": len(verified_protein),
            "incomplete_calorie_days": incomplete_calorie_days,
            "incomplete_protein_days": incomplete_protein_days,
        })
    return result


# --------------------------------------------------------------------------- #
# Body weight
# --------------------------------------------------------------------------- #

def _canonical_weights_per_day(observations, *, window) -> dict[str, tuple[int, float]]:
    """One weight per date inside ``window``: the highest-id row wins a date, and
    only finite, positive weights are usable (the app's canonical precedence)."""
    start, end = _window_bounds(window)
    latest_per_day: dict[str, tuple[int, float]] = {}
    for item in observations or ():
        if not isinstance(item, dict):
            continue
        day = _parse_or_none(item.get("date"))
        if day is None or not start <= day <= end:
            continue
        weight = _finite_number_or_none(item.get("weight_kg"))
        if weight is None or weight <= 0:
            continue
        row_id = item.get("id")
        row_id = row_id if isinstance(row_id, int) and not isinstance(row_id, bool) else 0
        current = latest_per_day.get(day)
        if current is None or row_id >= current[0]:
            latest_per_day[day] = (row_id, weight)
    return latest_per_day


def weigh_in_days(observations, *, window) -> list[float]:
    """The canonical weight of each weigh-in day in ``window``, oldest first.

    Feeds :func:`summarize_cut_review`'s week-average rule; it is not part of the
    payload. Same precedence as :func:`summarize_body_weight`.
    """
    latest_per_day = _canonical_weights_per_day(observations, window=window)
    return [latest_per_day[day][1] for day in sorted(latest_per_day)]


def summarize_body_weight(observations, *, window) -> dict:
    """The first and last *observed* weights of one week, and their difference.

    This is a comparison of two recorded numbers, not a body-composition trend:
    a week of water weight is not fat loss, so nothing here is labelled progress
    and body-fat/waist are deliberately not folded in. Canonical precedence
    matches the rest of the app — the highest-id row wins for a given date, and
    only finite, positive weights are usable.
    """
    latest_per_day = _canonical_weights_per_day(observations, window=window)
    days = sorted(latest_per_day)
    if not days:
        return {
            "status": "unknown",
            "observations": 0,
            "earliest": None,
            "latest": None,
            "observed_change_kg": None,
            "unit": "kg",
        }
    earliest = {"date": days[0], "weight_kg": latest_per_day[days[0]][1]}
    latest = {"date": days[-1], "weight_kg": latest_per_day[days[-1]][1]}
    change = (
        round(latest["weight_kg"] - earliest["weight_kg"], 2) if len(days) > 1 else None
    )
    return {
        "status": "known",
        "observations": len(days),
        "earliest": earliest,
        "latest": latest,
        "observed_change_kg": change,
        "unit": "kg",
    }


# Weeks of recorded weigh-ins the review's chart draws, and the trailing window
# the smoothed line averages over. Eight weeks is two reviewed weeks plus six of
# context, which is enough to see a direction without implying a longer claim.
WEIGHT_CHART_WEEKS = 8
WEIGHT_TREND_DAYS = 7


def summarize_weight_series(observations, *, end, weeks=WEIGHT_CHART_WEEKS) -> list[dict]:
    """Recorded weights per day for the chart, plus a trailing-mean trend value.

    Same canonical precedence as :func:`summarize_body_weight` — the highest-id
    row wins for a date, and only finite positive weights are usable. Only days
    that actually carry a weigh-in are emitted: a missing day is a gap in the
    line, never an interpolated or carried-forward number. ``trend_kg`` is the
    mean of the recorded weights in the ``WEIGHT_TREND_DAYS`` window ending on
    that day, so it smooths the scale without predicting anything.
    """
    last = _as_date(end, "end")
    first = last - timedelta(days=weeks * WEEK_DAYS - 1)
    latest_per_day: dict[str, tuple[int, float]] = {}
    for item in observations or ():
        if not isinstance(item, dict):
            continue
        day = _parse_or_none(item.get("date"))
        if day is None or not first.isoformat() <= day <= last.isoformat():
            continue
        weight = _finite_number_or_none(item.get("weight_kg"))
        if weight is None or weight <= 0:
            continue
        row_id = item.get("id")
        row_id = row_id if isinstance(row_id, int) and not isinstance(row_id, bool) else 0
        current = latest_per_day.get(day)
        if current is None or row_id >= current[0]:
            latest_per_day[day] = (row_id, weight)

    days = sorted(latest_per_day)
    series = []
    for day in days:
        window_start = (_as_date(day, "day") - timedelta(days=WEIGHT_TREND_DAYS - 1)).isoformat()
        window = [latest_per_day[other][1] for other in days if window_start <= other <= day]
        # Kept at three decimals rather than the review's usual one: this value
        # is only ever a y coordinate, and 0.1 kg steps would make the line
        # visibly staircase on a phone.
        series.append({"date": day, "weight_kg": round(latest_per_day[day][1], 2),
                       "trend_kg": round(sum(window) / len(window), 3)})
    return series


# --------------------------------------------------------------------------- #
# Readiness and safety
# --------------------------------------------------------------------------- #

# The three scale signals the weekly training policy already reads, plus hunger
# as neutral observational context. No policy acts on hunger or stress.
READINESS_SCALES = ("sleep_quality", "energy", "soreness", "hunger")
READINESS_SCALE_MIN = 1
READINESS_SCALE_MAX = 5

PAIN_STATES = ("none_recorded", "reported")


def readiness_source_rows(checkins, *, window) -> list[dict]:
    """Expose only canonical revision identity and answered field names."""
    dates = _review_dates(window)
    by_day: dict[str, list[dict]] = {day: [] for day in dates}
    for item in checkins or ():
        if isinstance(item, dict) and item.get("date") in by_day:
            by_day[item["date"]].append(item)
    result = []
    fields = (*READINESS_SCALES, "stress", "pain_status", "available_time_minutes", "intent")
    for day in dates:
        candidates = by_day[day]
        if not candidates:
            result.append({"date": day, "revision_id": None, "answered_fields": []})
            continue
        if len(candidates) != 1 or _positive_int_or_none(candidates[0].get("revision_id")) is None or candidates[0].get("source_conflict"):
            result.append({"date": day, "revision_id": None, "answered_fields": [], "state": "conflict"})
            continue
        item = candidates[0]
        answered = []
        for name in fields:
            value = item.get(name)
            if name in (*READINESS_SCALES, "stress"):
                valid = _scale_value(value) is not None
            elif name == "available_time_minutes":
                valid = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 600
            elif name == "pain_status":
                valid = value in ("none", "present")
            else:
                valid = value in ("train", "rest", "unsure")
            if valid:
                answered.append(name)
        result.append({"date": day, "revision_id": item["revision_id"], "answered_fields": answered})
    return result


def observe_recovery_week(checkins, *, window) -> dict:
    """Paired recorded energy/soreness, never a recovery or treatment verdict."""
    source_rows = readiness_source_rows(checkins, window=window)
    dates = set(_review_dates(window))
    by_date = {item["date"]: item for item in checkins or ()
               if isinstance(item, dict) and item.get("date") in dates}
    sources = []
    values = {"energy": [], "soreness": []}
    conflict = False
    pain = False
    for source in source_rows:
        if source.get("state") == "conflict":
            conflict = True
            continue
        item = by_date.get(source["date"])
        if item is None:
            continue
        if item.get("pain_status") == "present":
            pain = True
        energy = _scale_value(item.get("energy"))
        soreness = _scale_value(item.get("soreness"))
        if energy is None or soreness is None:
            continue
        sources.append({"date": source["date"], "revision_id": source["revision_id"]})
        values["energy"].append(energy)
        values["soreness"].append(soreness)
    return {
        "observed_days": len(sources), "calendar_days": WEEK_DAYS,
        "sources": sources, "means": {name: _mean(items) for name, items in values.items()},
        "conflict": conflict, "pain_reported": pain,
    }


def compare_recovery_weeks(weeks, *, windows, safety) -> dict:
    """Require paired coverage in both complete weeks; abstain on unsafe evidence."""
    observations = {name: weeks[name]["readiness"]["recovery_signals"]
                    for name in ("comparison_week", "current_week")}
    coverage = {name: {key: item[key] for key in ("observed_days", "calendar_days")}
                for name, item in observations.items()}
    sources = {name: item["sources"] for name, item in observations.items()}
    if "readiness_pain_reported" in safety["reason_codes"] or any(
        item["pain_reported"] for item in observations.values()
    ):
        reason = "pain_reported"
    elif any(item["conflict"] for item in observations.values()):
        reason = "source_conflict"
    elif any(item["observed_days"] < 4 for item in observations.values()):
        reason = "insufficient_coverage"
    else:
        reason = None
    signals = None
    if reason is None:
        signals = {}
        for name in ("energy", "soreness"):
            before = observations["comparison_week"]["means"][name]
            after = observations["current_week"]["means"][name]
            signals[name] = {
                "comparison_mean": before, "current_mean": after,
                "direction": "higher" if after > before else "lower" if after < before else "same",
            }
    return {
        "state": "abstained" if reason else "observation_only", "reason_code": reason,
        "coverage": coverage, "sources": sources, "signals": signals,
        "windows": {name: {"start": windows[name]["start"], "end": windows[name]["end"]}
                    for name in ("comparison_week", "current_week")},
        "limitations": "Recorded check-ins only; no clinical recovery or recommendation-outcome inference.",
    }

SAFETY_REASONS = ("readiness_pain_reported", "nutrition_safety_concern")

_SAFETY_COPY = {
    "readiness_pain_reported": (
        "You recorded pain in a check-in during these weeks, so Health OS is not "
        "summarizing training or nutrition targets for them. A qualified clinician "
        "is the right place for that."
    ),
    "nutrition_safety_concern": (
        "Your coaching profile records a nutrition concern, so Health OS does not "
        "report calorie or protein guidance here. A qualified clinician or "
        "registered dietitian can support this properly."
    ),
}

SAFETY_CLEAR_COPY = (
    "No pain check-in or recorded nutrition concern applies to these two weeks."
)


def _scale_value(raw):
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if READINESS_SCALE_MIN <= raw <= READINESS_SCALE_MAX else None


def summarize_readiness(checkins, *, window) -> dict:
    """Counts and neutral averages over the check-ins that actually exist.

    A day without a check-in is a day nobody answered for, not a neutral score,
    so it is absent from every count. Pain is reported as a count and a state,
    never as a scale value to optimize against.
    """
    start, end = _window_bounds(window)
    per_day: dict[str, dict] = {}
    for item in checkins or ():
        if not isinstance(item, dict):
            continue
        day = _parse_or_none(item.get("date"))
        if day is None or not start <= day <= end:
            continue
        # The caller already resolved one canonical revision per date; a second
        # row for the same date would be a duplicate, not a second check-in.
        per_day.setdefault(day, item)

    scales: dict[str, list[int]] = {name: [] for name in READINESS_SCALES}
    pain_days = 0
    for item in per_day.values():
        for name in READINESS_SCALES:
            value = _scale_value(item.get(name))
            if value is not None:
                scales[name].append(value)
        if item.get("pain_status") == "present":
            pain_days += 1

    summary = {
        "known_days": len(per_day),
        "calendar_days": WEEK_DAYS,
        "pain_reported_days": pain_days,
        "pain_status": "reported" if pain_days else "none_recorded",
    }
    for name in READINESS_SCALES:
        summary[name] = {"days": len(scales[name]), "average": _mean(scales[name])}
    return summary


def build_safety(readiness_summaries, *, nutrition_safety_status) -> dict:
    """Whether either reviewed week must abstain from optimization language.

    Abstention is a statement about Health OS, not about the user: recorded pain
    or a recorded nutrition concern means this view stops summarizing targets,
    not that anything was done wrong.
    """
    reasons: list[str] = []
    for summary in readiness_summaries or ():
        if isinstance(summary, dict) and summary.get("pain_reported_days"):
            reasons.append("readiness_pain_reported")
            break
    if nutrition_safety_status == "concern":
        reasons.append("nutrition_safety_concern")

    if not reasons:
        return {"state": "clear", "reason_codes": [], "summary": SAFETY_CLEAR_COPY}
    return {
        "state": "abstained",
        "reason_codes": reasons,
        "summary": " ".join(_SAFETY_COPY[code] for code in reasons),
    }


# --------------------------------------------------------------------------- #
# The exact prior loop for the reviewed week
# --------------------------------------------------------------------------- #

# The weekly training policy stores exactly one row per Monday anchor under a
# deterministic request key, and that row's fixed seven-day outcome window *is*
# that Monday-to-Sunday week. So the reviewed week names one loop, not "some
# recent recommendation": a generic proposal, another week's proposal, or an
# unrelated history row can never be presented as this week's cycle.
def review_request_key(window) -> str:
    """The weekly-policy request key whose outcome window is this exact week."""
    start, _ = _window_bounds(window)
    return wtr.request_key(_as_date(start, "window.start"))


PRIOR_CYCLE_EVALUATIONS = ("observation_only", "abstained")

PRIOR_CYCLE_REASONS = (
    "no_recommendation_for_reviewed_week",
    "recommendation_unreadable",
    "recommendation_window_mismatch",
    "no_decision_recorded",
    "decision_under_discussion",
    "decision_rejected",
    "decision_unreadable",
    "no_followthrough_recorded",
    "followthrough_unreadable",
    "followthrough_window_mismatch",
    "followthrough_predates_current_decision",
    "followthrough_recommendation_mismatch",
)

_PRIOR_CYCLE_COPY = {
    "no_recommendation_for_reviewed_week": (
        "No weekly training proposal is stored for {start} to {end}, so there is no "
        "prior loop to reconnect."
    ),
    "recommendation_unreadable": (
        "The stored proposal for {start} to {end} could not be read, so no prior loop "
        "is shown."
    ),
    "recommendation_window_mismatch": (
        "The stored proposal does not describe {start} to {end}, so it is not shown as "
        "this week's prior loop."
    ),
    "no_decision_recorded": (
        "No decision is recorded on the proposal for {start} to {end}, so the loop is "
        "still open."
    ),
    "decision_under_discussion": (
        "That proposal is still marked for discussion, so the loop is open rather than "
        "complete."
    ),
    "decision_rejected": (
        "You rejected that proposal. A rejected proposal has nothing to follow through "
        "on, and it is not recorded as unfollowed."
    ),
    "decision_unreadable": (
        "The decision on the proposal for {start} to {end} could not be read, so no "
        "prior loop is shown."
    ),
    "no_followthrough_recorded": (
        "You have not recorded what you did in {start} to {end}. A missing answer is a "
        "gap in the record, not a record of what you did."
    ),
    "followthrough_unreadable": (
        "The stored answer for {start} to {end} could not be read, so no prior loop is "
        "shown."
    ),
    "followthrough_window_mismatch": (
        "The stored answer describes a different week, so it is not shown for {start} "
        "to {end}."
    ),
    "followthrough_predates_current_decision": (
        "Your recorded answer belongs to an earlier decision on this proposal. It stays "
        "in the record, and the current decision has no answer yet."
    ),
    "followthrough_recommendation_mismatch": (
        "The stored answer belongs to a different proposal, so it is not shown for "
        "{start} to {end}."
    ),
}

PRIOR_CYCLE_PROVENANCE = (
    "One stored weekly proposal, the decision recorded on it, and the answer recorded "
    "against that decision, next to the logs for the same fixed week. It reports what "
    "was recorded; it is not a judgement of the proposal."
)


def build_prior_cycle(
    *,
    review_window,
    recommendation,
    found_recommendation_row: bool,
    decision,
    has_decision_row: bool,
    followthrough,
    has_followthrough_row: bool,
    current_observed,
) -> dict:
    """Reconnect exactly one completed recommendation → decision → answer loop.

    ``observation_only`` is reached only when all three parts are present, valid
    and bound to each other: the exact weekly proposal for this week, its
    *current* actionable decision (``accept``, ``modify`` or ``keep``), and the
    *current* follow-through head recorded against that same decision. Every
    other outcome is ``abstained`` with a stable reason code — a gap, never a
    verdict, and never "not followed".
    """
    start, end = _window_bounds(review_window)

    if recommendation is None:
        reason = (
            "recommendation_unreadable" if found_recommendation_row
            else "no_recommendation_for_reviewed_week"
        )
        return _prior_cycle(start, end, reason)

    try:
        window = ft.outcome_window(recommendation.get("as_of_date"))
    except (TypeError, ValueError, OverflowError):
        return _prior_cycle(start, end, "recommendation_unreadable")
    if window["start"] != start or window["end"] != end:
        return _prior_cycle(start, end, "recommendation_window_mismatch")

    revision_id = recommendation.get("revision_id")
    content = recommendation.get("recommendation") or {}
    target = ft.target_from_evidence(recommendation.get("evidence"))
    known = {
        "recommendation_revision_id": revision_id,
        "as_of_date": recommendation.get("as_of_date"),
        "window": window,
        "recommendation_code": content.get("code"),
        "target_sessions_per_week": target,
        "policy_id": recommendation.get("policy_id"),
        "policy_version": recommendation.get("policy_version"),
    }

    applicability = ft.decision_applicability(decision, has_decision_row)
    if applicability["state"] != "actionable":
        return _prior_cycle(start, end, applicability["reason_code"], **known)

    known["decision"] = {
        "decision": applicability["decision"],
        "decision_revision_id": applicability["decision_revision_id"],
        "recorded_at": (decision or {}).get("created_at"),
    }

    if followthrough is None:
        reason = (
            "followthrough_unreadable" if has_followthrough_row
            else "no_followthrough_recorded"
        )
        return _prior_cycle(start, end, reason, **known)
    if followthrough.get("outcome_window") != {"start": start, "end": end}:
        return _prior_cycle(start, end, "followthrough_window_mismatch", **known)
    if followthrough.get("recommendation_revision_id") != revision_id:
        return _prior_cycle(start, end, "followthrough_recommendation_mismatch", **known)
    if followthrough.get("decision_revision_id") != applicability["decision_revision_id"]:
        # The decision moved after the answer was recorded. That answer is
        # history about a different decision, not this loop's confirmation.
        return _prior_cycle(
            start, end, "followthrough_predates_current_decision", **known
        )

    frozen = followthrough.get("observed_at_confirmation")
    changed = bool(current_observed is not None and frozen != current_observed)
    known["confirmation"] = {
        "followthrough_revision_id": followthrough.get("followthrough_revision_id"),
        "reported_status": followthrough.get("reported_status"),
        "note": followthrough.get("note", ""),
        "recorded_at": followthrough.get("created_at"),
    }
    outcome_evaluation = None
    if recommendation.get("policy_version") == "1.1.0":
        outcome_evaluation = recommendation_evaluation.evaluate_training_execution(
            recommendation=recommendation,
            decision=decision,
            followthrough=followthrough,
            current_observed=current_observed,
            as_of=window["evaluable_on"],
        )
    return _prior_cycle(
        start, end, None,
        evidence_at_confirmation=frozen,
        current_evidence=current_observed,
        evidence_changed_since_confirmation=changed,
        outcome_evaluation=outcome_evaluation,
        **known,
    )


def _prior_cycle(start: str, end: str, reason_code, **known) -> dict:
    cycle = {
        "evaluation": "abstained" if reason_code else "observation_only",
        "reason_code": reason_code,
        "reviewed_window": {"start": start, "end": end},
        "recommendation_revision_id": None,
        "as_of_date": None,
        "window": None,
        "recommendation_code": None,
        "target_sessions_per_week": None,
        "policy_id": None,
        "policy_version": None,
        "decision": None,
        "confirmation": None,
        "evidence_at_confirmation": None,
        "current_evidence": None,
        "evidence_changed_since_confirmation": None,
        "outcome_evaluation": None,
        "provenance": {"summary": PRIOR_CYCLE_PROVENANCE},
    }
    cycle.update(known)
    cycle["summary"] = (
        _PRIOR_CYCLE_COPY[reason_code].format(start=start, end=end) if reason_code
        else _observation_summary(cycle)
    )
    return cycle


def _observation_summary(cycle: dict) -> str:
    """One neutral paragraph: recorded target, recorded decision, recorded answer.

    Deliberately three statements of record and no fourth sentence connecting
    them. Whether the week went well is not something these rows can say.
    """
    window = cycle["window"]
    target = cycle["target_sessions_per_week"]
    target_text = (
        f"the recorded weekly target was {_sessions(target)}" if target is not None
        else "the recorded weekly target is unknown"
    )
    current = cycle.get("current_evidence") or {}
    observed = current.get("observed_sessions")
    logs_text = (
        f"The logs for that week show {_sessions(observed)}."
        if isinstance(observed, int) else "The logs for that week are unavailable."
    )
    parts = [
        f"For {window['start']} to {window['end']}, {target_text}.",
        f"You recorded the decision \"{cycle['decision']['decision']}\" and then "
        f"recorded \"{cycle['confirmation']['reported_status']}\".",
        logs_text,
    ]
    if cycle.get("evidence_changed_since_confirmation"):
        frozen = (cycle.get("evidence_at_confirmation") or {}).get("observed_sessions")
        if isinstance(frozen, int):
            parts.append(
                f"The logs for that week changed after you confirmed: "
                f"{_sessions(frozen)} at that moment, {_sessions(observed)} now. "
                f"Your answer is kept exactly as you recorded it."
            )
        else:
            parts.append(
                "The logs for that week changed after you confirmed. Your answer is "
                "kept exactly as you recorded it."
            )
    parts.append("This is an observation of what was recorded, for this week only.")
    return " ".join(parts)


def _sessions(count) -> str:
    return f"{count} session" if count == 1 else f"{count} sessions"


# --------------------------------------------------------------------------- #
# The current proposal and the one neutral comparison this slice will make
# --------------------------------------------------------------------------- #

TARGET_CHANGES = ("keep", "increase_one", "decrease_one", "other_change")

PROPOSAL_STATES = ("stored", "available", "abstained")

COMPARISON_GAPS = (
    "proposal_not_stored",
    "proposal_abstained",
    "proposal_target_unavailable",
    "prior_target_unavailable",
)

# The Weekly review never owns a decision control. Keep / Approve / Modify /
# Discuss already exist on the Weekly recommendation card, and duplicating them
# would create a second way to write the same append-only decision.
CTA_TARGET_REGION = "weekly-recommendation"


def _target_or_none(raw):
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return raw


def classify_target_change(prior_target, current_target):
    """Name the difference between two recorded weekly targets. Nothing more.

    This is arithmetic on two stored numbers. It deliberately cannot say why the
    target moved, whether the earlier one was followed, or whether either one
    was any good — those would be claims the data does not carry.
    """
    prior = _target_or_none(prior_target)
    current = _target_or_none(current_target)
    if prior is None or current is None:
        return None
    if current == prior:
        return "keep"
    if current == prior + 1:
        return "increase_one"
    if current == prior - 1:
        return "decrease_one"
    return "other_change"


def build_current_proposal(
    *,
    proposal_state,
    anchor,
    recommendation_revision_id=None,
    recommendation_code=None,
    target_sessions_per_week=None,
    abstention_reasons=None,
    prior_target_sessions_per_week=None,
    proposal_readable=True,
    current_nutrition_safety_status=None,
    current_profile_pain_status=None,
    current_readiness_pain_status=None,
) -> dict:
    """The current stored weekly proposal, plus at most one neutral comparison.

    The state, code, target and abstention reasons all come from the existing
    weekly-recommendation read model; this adds no second workflow. A proposal
    only gets an active control when there is actually a stored recommendation
    whose existing decision buttons the control can move focus to.
    """
    target = _target_or_none(target_sessions_per_week)
    stored = proposal_state == "stored" and recommendation_revision_id is not None
    current_safety_reasons = []
    if current_profile_pain_status == "present":
        current_safety_reasons.append("pain_injury_present")
    if current_readiness_pain_status == "present":
        current_safety_reasons.append("readiness_pain_present")
    if current_nutrition_safety_status == "concern":
        current_safety_reasons.append("nutrition_safety_concern")
    current_safety_clear = not current_safety_reasons
    actionable_stored = stored and proposal_readable is True and current_safety_clear

    if proposal_state == "abstained":
        comparison = _comparison_gap("proposal_abstained")
    elif not stored:
        comparison = _comparison_gap("proposal_not_stored")
    elif not actionable_stored:
        comparison = _comparison_gap("proposal_unreadable")
    elif target is None:
        comparison = _comparison_gap("proposal_target_unavailable")
    elif _target_or_none(prior_target_sessions_per_week) is None:
        comparison = _comparison_gap("prior_target_unavailable")
    else:
        comparison = {
            "state": "classified",
            "category": classify_target_change(prior_target_sessions_per_week, target),
            "reason_code": None,
        }

    return {
        "state": proposal_state,
        "anchor": anchor,
        "recommendation_revision_id": recommendation_revision_id if stored else None,
        "recommendation_code": recommendation_code,
        "target_sessions_per_week": target,
        "prior_target_sessions_per_week": _target_or_none(prior_target_sessions_per_week),
        "abstention_reasons": list(abstention_reasons) if abstention_reasons else None,
        "comparison": comparison,
        "current_safety": {
            "state": "clear" if current_safety_clear else "abstained",
            "reason_codes": current_safety_reasons,
        },
        "cta": {"supported": actionable_stored, "target_region": CTA_TARGET_REGION},
    }


def _comparison_gap(reason_code: str) -> dict:
    return {"state": "unavailable", "category": None, "reason_code": reason_code}


# --------------------------------------------------------------------------- #
# The assembled review
# --------------------------------------------------------------------------- #

REVIEW_STATES = ("ready", "unavailable")
UNAVAILABLE_REASONS = ("window_unrepresentable", "storage_unavailable")

PROVENANCE = (
    "Weekly Review summarizes two complete Monday-to-Sunday weeks of your own stored "
    "logs, the one weekly proposal recorded for the later week, and the current stored "
    "proposal. Every number comes from a row you already recorded. It reports what was "
    "logged and what you confirmed; it does not judge a recommendation."
)

_UNAVAILABLE_COPY = {
    "window_unrepresentable": (
        "The two complete weeks before this date cannot be represented, so no review "
        "is shown."
    ),
    "storage_unavailable": (
        "The stored records this review reads are not available, so no review is shown."
    ),
}


def build_weekly_review(*, as_of, windows, weeks, safety, prior_cycle, current_proposal,
                        key_lifts=None, weight_direction="unknown",
                        weight_series=None, target_rate_kg_per_week=None,
                        goal_weight_kg=None, suggestion=None,
                        last_decision=None, week_weigh_ins=None) -> dict:
    """Assemble the read-only weekly review from parts that are already truthful.

    Nothing is computed here beyond joining the pieces: each summary, the safety
    verdict, the prior loop and the current proposal have already decided for
    themselves what they know and what they cannot say.
    """
    as_of_date = _as_date(as_of, "as_of").isoformat()
    return {
        "schema_version": SCHEMA_VERSION,
        "state": "ready",
        "reason_code": None,
        "as_of_date": as_of_date,
        "review_weeks": REVIEW_WEEKS,
        "weeks": {
            name: {
                **windows[name], **weeks[name],
                "readiness": {key: value for key, value in weeks[name]["readiness"].items()
                              if key != "recovery_signals"},
            }
            for name in ("current_week", "comparison_week")
        },
        "cut_review": summarize_cut_review(weeks["current_week"], safety=safety,
                                          key_lifts=key_lifts,
                                          weight_direction=weight_direction,
                                          weight_series=weight_series,
                                          target_rate_kg_per_week=target_rate_kg_per_week,
                                          goal_weight_kg=goal_weight_kg,
                                          week_weigh_ins=week_weigh_ins)
        # The one weekly coaching suggestion and last week's recorded decision
        # are joined here, already decided by app/coaching_suggestion.py.
        | {"suggestion": suggestion, "last_decision": last_decision},
        "recovery_observation": compare_recovery_weeks(weeks, windows=windows, safety=safety),
        "safety": safety,
        "prior_cycle": prior_cycle,
        "current_proposal": current_proposal,
        "summary": (
            f"Two complete weeks reviewed: {windows['comparison_week']['start']} to "
            f"{windows['comparison_week']['end']} and {windows['current_week']['start']} "
            f"to {windows['current_week']['end']}."
        ),
        "provenance": {"summary": PROVENANCE},
    }


def unavailable_review(*, as_of, reason_code: str) -> dict:
    """An explicit "no review" answer, so a bad date can never become a fake one."""
    return {
        "schema_version": SCHEMA_VERSION,
        "state": "unavailable",
        "reason_code": reason_code,
        "as_of_date": as_of if isinstance(as_of, str) else str(as_of),
        "review_weeks": REVIEW_WEEKS,
        "weeks": None,
        "recovery_observation": None,
        "safety": None,
        "prior_cycle": None,
        "current_proposal": None,
        "summary": _UNAVAILABLE_COPY.get(
            reason_code, "No Weekly Review is available for this date."
        ),
        "provenance": {"summary": PROVENANCE},
    }


# --------------------------------------------------------------------------- #
# Weekly weight-change bands, one row per goal
# --------------------------------------------------------------------------- #
#
# This is the single documented place the review's weight bands live. They are
# descriptive of observed scale movement against the goal the owner chose in
# their coaching profile (``weight_direction``); they are not a target Health OS
# sets, and they are not evidence about body composition.
#
# Each band is expressed as inclusive bounds on the *signed* weekly change in
# percent of body weight, so a consumer can quote it directly: negative is
# weight lost, positive is weight gained.
#
#   lose      -1.0 .. -0.25 %/week   the original Cut Review band, unchanged
#   gain      +0.25 .. +0.5 %/week   lean bulk
#   maintain  -0.25 .. +0.25 %/week  either direction counts as steady
#   unknown   no band at all: the pace is shown and no verdict is invented
GOAL_REVIEW_BANDS = {
    "lose": (-1.0, -0.25),
    "gain": (0.25, 0.5),
    "maintain": (-0.25, 0.25),
    "unknown": None,
}

# The headline noun for each goal, so one review can name itself honestly.
GOAL_REVIEW_TITLES = {
    "lose": "Cut Review",
    "gain": "Lean-bulk Review",
    "maintain": "Maintenance Review",
    "unknown": "Weekly Review",
}

# When the owner has set his own weekly rate, that number replaces the goal's
# generic percent window and the band becomes target +/- this tolerance, in
# kilograms per week. 0.1 kg/week is roughly the smallest weekly difference a
# home scale plus a seven-day trend can actually distinguish, so a narrower band
# would be reporting noise as a miss.
TARGET_RATE_TOLERANCE_KG_PER_WEEK = 0.1

# Retained spelling of the loss band as the Cut Review shipped it: the two
# positive *loss* thresholds, slow below the first and fast above the second.
CUT_REVIEW_BANDS = (-GOAL_REVIEW_BANDS["lose"][1], -GOAL_REVIEW_BANDS["lose"][0])
# Inclusive percent variation in loaded best e1RM treated as holding steady.
KEY_LIFT_HOLDING_PCT = 2.5


def summarize_key_lifts(set_rows, *, window, prior_bests=None):
    """Top three current-week exercises versus the preceding 14 calendar days.

    Rows carry workout_id/date and are ordered oldest to newest within a day
    (workout and set id break ties). Latest performed spelling is displayed.
    Only compatible loaded or bodyweight bests are compared.

    ``prior_bests`` is optional all-time history — the best logged performance
    per lowercased exercise name *before* the reviewed week, in the shape
    :func:`workout_review.prior_exercise_bests` returns. Supplied, a lift whose
    week beat all of it carries a ``record``; absent, ``record`` is ``None``,
    because a week cannot be called a new best by a card that has only seen a
    fortnight.
    """
    from .workout_review import _best_bodyweight, _best_loaded, _performed, session_records

    start = _as_date(window["start"], "start")
    prior_start = (start - timedelta(days=14)).isoformat()
    current_start = start.isoformat()
    end = _as_date(window["end"], "end").isoformat()
    current, prior = {}, {}
    for row in sorted(_performed(set_rows), key=lambda item: item["date"]):
        name = (row.get("exercise") or "").strip()
        if not name or not prior_start <= row["date"] <= end:
            continue
        groups = current if row["date"] >= current_start else prior
        groups.setdefault(name.lower(), []).append(row)
    ranked = sorted(current, key=lambda name: (
        -len({row["workout_id"] for row in current[name]}), -len(current[name]), name))
    lifts = []
    for name in ranked[:3]:
        rows = current[name]
        best = _best_loaded(rows)
        metric = "e1rm" if best is not None else "reps"
        pick = _best_loaded if metric == "e1rm" else _best_bodyweight
        best = best if best is not None else pick(rows)
        previous = pick(prior.get(name, []))
        status = "new"
        if previous is not None:
            field = "e1rm_kg" if metric == "e1rm" else "reps"
            delta = Decimal(str(best[field])) - Decimal(str(previous[field]))
            holding = (abs(delta) * 100 <= Decimal(str(previous[field]))
                       * Decimal(str(KEY_LIFT_HOLDING_PCT))) if metric == "e1rm" else delta == 0
            status = "holding" if holding else "up" if delta > 0 else "down"
        # One point per day actually trained, over the compared window, so the
        # status label can be read as a shape. Nothing is interpolated: a day
        # without a compatible performed set simply has no point.
        field = "e1rm_kg" if metric == "e1rm" else "reps"
        by_day: dict[str, list[dict]] = {}
        for row in prior.get(name, []) + rows:
            by_day.setdefault(row["date"], []).append(row)
        series = []
        for day in sorted(by_day):
            day_best = pick(by_day[day])
            if day_best is None:
                continue
            series.append({"date": day, "value": float(day_best[field]),
                           "in_week": day >= current_start})
        # A new best is a strictly stronger claim than "up": it beats every
        # set logged before this week, not just the fortnight compared above.
        records = session_records(rows, prior_bests) if prior_bests else []
        lifts.append({"exercise": rows[-1]["exercise"].strip(),
                      "sessions": len({row["workout_id"] for row in rows}),
                      "sets": len(rows), "metric": metric, "best": best,
                      "previous_best": previous, "status": status,
                      "record": records[0] if records else None,
                      "series": series})
    return lifts


def _strength_verdict(key_lifts):
    statuses = [lift["status"] for lift in key_lifts
                if lift["status"] in {"up", "holding", "down"}]
    if not statuses:
        return None
    down = statuses.count("down")
    if down >= 2:
        return "down"
    if down == 1:
        return "mixed"
    return "up" if all(status == "up" for status in statuses) else "holding"



def cut_weight_verdict(loss_pct):
    """Classify unrounded weekly percent loss; zero/gain is not losing."""
    if loss_pct <= 0:
        return "Not losing"
    if loss_pct < CUT_REVIEW_BANDS[0]:
        return "Slow"
    if loss_pct <= CUT_REVIEW_BANDS[1]:
        return "On pace"
    return "Fast, watch strength"


# Plain, non-alarmist words per goal. "met" means inside the goal's own band;
# everything else is "watch", which the view colours amber and always labels in
# text. Nothing here is red, and nothing here blames the owner.
_GOAL_VERDICT_STATUS = {
    "Not losing": "watch", "Slow": "watch", "On pace": "met",
    "Fast, watch strength": "watch",
    "Not gaining": "watch", "Gaining slowly": "watch",
    "Gaining on pace": "met", "Gaining fast, watch fat gain": "watch",
    "Steady": "met", "Drifting up": "watch", "Drifting down": "watch",
    # Own-target words. The target already says which way the weight should
    # move, so these name only how the week's speed compared with it. "Below"
    # and "above" are kept for a target of exactly zero, where there is no
    # direction to be faster or slower than.
    "On your target pace": "met",
    "Faster than your target pace": "watch",
    "Slower than your target pace": "watch",
    "Below your target pace": "watch",
    "Above your target pace": "watch",
}


def goal_weight_verdict(change_pct, *, weight_direction):
    """Classify an unrounded signed weekly percent change against its goal band.

    ``change_pct`` is negative for weight lost and positive for weight gained,
    matching ``change_pct_per_week``. An unrecognized or unanswered direction has
    no band, so it returns ``None``: the review still shows the observed pace and
    simply does not judge it.
    """
    band = GOAL_REVIEW_BANDS.get(weight_direction)
    if band is None:
        return None
    if weight_direction == "lose":
        return cut_weight_verdict(-change_pct)
    if weight_direction == "gain":
        slow, fast = band
        if change_pct <= 0:
            return "Not gaining"
        if change_pct < slow:
            return "Gaining slowly"
        return "Gaining on pace" if change_pct <= fast else "Gaining fast, watch fat gain"
    low, high = band
    if low <= change_pct <= high:
        return "Steady"
    return "Drifting up" if change_pct > high else "Drifting down"


def goal_review_band(weight_direction):
    """The band a consumer may quote, or ``None`` when the goal is unanswered."""
    band = GOAL_REVIEW_BANDS.get(weight_direction)
    if band is None:
        return None
    return {"direction": weight_direction, "unit": "percent_body_weight_per_week",
            "on_pace_min": band[0], "on_pace_max": band[1]}


def target_rate_band(target_rate_kg_per_week):
    """The owner's own band in kg/week: his rate +/- the documented tolerance.

    ``None`` when no rate is set, which is what leaves the review on the generic
    ``GOAL_REVIEW_BANDS`` row for the direction he chose.
    """
    rate = _finite_number_or_none(target_rate_kg_per_week)
    if rate is None:
        return None
    tolerance = Decimal(str(TARGET_RATE_TOLERANCE_KG_PER_WEEK))
    exact = Decimal(str(rate))
    return (float(exact - tolerance), float(exact + tolerance))


def target_rate_verdict(rate_kg_per_week, *, target_rate_kg_per_week):
    """Name an observed kg/week against the owner's own target band.

    The comparison happens in the unit the target is written in, so the verdict
    never depends on a percent conversion. ``None`` when either number is
    missing: the pace is still reported and simply not judged.

    The band is signed, so which edge a week fell outside of is not by itself
    the word for it: a cut target of -0.5 kg/week that the owner beat sits
    *below* the band while losing *faster* than he planned, and "below your
    target pace" reads as too slow (visual review p56/p58). The word therefore
    names speed against the target's own direction. A target of exactly zero
    has no direction to be faster than, so it keeps the signed words.
    """
    band = target_rate_band(target_rate_kg_per_week)
    observed = _finite_number_or_none(rate_kg_per_week)
    if band is None or observed is None:
        return None
    # Decimal keeps the tolerance edges exact for decimal weight inputs, so a
    # pace sitting precisely on an edge counts as on target.
    low, high = Decimal(str(band[0])), Decimal(str(band[1]))
    exact = Decimal(str(observed))
    if low <= exact <= high:
        return "On your target pace"
    target = Decimal(str(_finite_number_or_none(target_rate_kg_per_week)))
    if target == 0:
        return "Below your target pace" if exact < low else "Above your target pace"
    overshot = exact < low if target < 0 else exact > high
    return ("Faster than your target pace" if overshot
            else "Slower than your target pace")


def band_position(value, band):
    """Where one observation sits relative to an inclusive band.

    ``"in"``, ``"below"`` or ``"above"`` on the signed axis the band is written
    on, or ``None`` when either side is unknown. This is the single place the
    weekly suggestion reads "which side of the band was this week on".
    """
    observed = _finite_number_or_none(value)
    if observed is None or not band:
        return None
    low, high = _finite_number_or_none(band[0]), _finite_number_or_none(band[1])
    if low is None or high is None:
        return None
    low, high = min(low, high), max(low, high)
    exact = Decimal(str(observed))
    if exact < Decimal(str(low)):
        return "below"
    if exact > Decimal(str(high)):
        return "above"
    return "in"


# A pace this small is indistinguishable from a flat week on a home scale, so it
# cannot carry a "weeks to goal" estimate.
GOAL_WEIGHT_MIN_PACE_KG_PER_WEEK = 0.02
# Within this much of the goal weight, the goal is simply reached: dividing a
# rounding-sized remainder by a weekly rate would invent a precise countdown.
GOAL_WEIGHT_REACHED_KG = 0.1

GOAL_WEIGHT_STATES = ("estimated", "reached", "no_estimate")
GOAL_WEIGHT_NO_ESTIMATE_REASONS = ("pace_near_zero", "wrong_direction", "no_weight")


def goal_weight_progress(goal_weight_kg, *, current_weight_kg, rate_kg_per_week):
    """Weeks to the owner's goal weight at the week's own observed pace.

    Deliberately refuses to guess. A pace near zero or pointing away from the
    goal returns an explicit ``no_estimate`` with its reason rather than a large
    or negative number of weeks, and nothing here is a prediction: it is the
    arithmetic of this one week's pace, restated.
    """
    goal = _finite_number_or_none(goal_weight_kg)
    if goal is None or goal <= 0:
        return None
    current = _finite_number_or_none(current_weight_kg)
    if current is None:
        return {"goal_weight_kg": goal, "current_weight_kg": None, "remaining_kg": None,
                "state": "no_estimate", "reason": "no_weight", "weeks": None}
    remaining = float(Decimal(str(goal)) - Decimal(str(current)))
    base = {"goal_weight_kg": goal, "current_weight_kg": current, "remaining_kg": remaining}
    if abs(remaining) <= GOAL_WEIGHT_REACHED_KG:
        return {**base, "state": "reached", "reason": None, "weeks": 0}
    rate = _finite_number_or_none(rate_kg_per_week)
    if rate is None or abs(rate) < GOAL_WEIGHT_MIN_PACE_KG_PER_WEEK:
        return {**base, "state": "no_estimate", "reason": "pace_near_zero", "weeks": None}
    if (rate > 0) != (remaining > 0):
        return {**base, "state": "no_estimate", "reason": "wrong_direction", "weeks": None}
    weeks = int(-(-abs(remaining) // abs(rate)))  # ceiling: a part week still counts
    return {**base, "state": "estimated", "reason": None, "weeks": weeks}


def review_band(weight_direction, *, target_rate_kg_per_week=None, reference_weight_kg=None):
    """The one band this review judges the week against, ready to quote.

    Two sources, named in the payload so a consumer never has to guess:

    ``target_rate``
        The owner set his own weekly rate, so the band is that rate +/- the
        documented :data:`TARGET_RATE_TOLERANCE_KG_PER_WEEK`, in kilograms. The
        percent edges are projected from ``reference_weight_kg`` -- the same
        first observed weight ``change_pct_per_week`` is measured against -- so
        the pace rail and the verdict always agree. With no reference weight
        there is no pace either, so the percent edges are simply ``None``.

    ``goal_direction``
        No own rate, so the band is the published :data:`GOAL_REVIEW_BANDS` row
        for the direction, returned exactly as ``goal_review_band`` does. An
        unanswered direction has no band at all and this returns ``None``.
    """
    kg_band = target_rate_band(target_rate_kg_per_week)
    if kg_band is None:
        return goal_review_band(weight_direction)
    reference = _finite_number_or_none(reference_weight_kg)
    pct = [None, None]
    if reference is not None and reference > 0:
        pct = [float(Decimal(str(edge)) / Decimal(str(reference)) * 100) for edge in kg_band]
    return {
        "direction": weight_direction,
        "unit": "percent_body_weight_per_week",
        "on_pace_min": pct[0],
        "on_pace_max": pct[1],
        # Additive: an older consumer reads the two percent edges exactly as
        # before and ignores everything below.
        "source": "target_rate",
        "target_rate_kg_per_week": _finite_number_or_none(target_rate_kg_per_week),
        "tolerance_kg_per_week": TARGET_RATE_TOLERANCE_KG_PER_WEEK,
        "on_pace_min_kg": kg_band[0],
        "on_pace_max_kg": kg_band[1],
        "reference_weight_kg": reference,
    }


def summarize_cut_goals(days, *, window, goals):
    """Compare verified daily totals with current explicitly saved goals.

    Goals have no historical revision here: never imply these were the goals
    at the time, and never substitute application defaults for an absent goal.
    Reuse canonical nutrition precedence and nutrient completeness per day.
    """
    goals = goals if isinstance(goals, dict) else {}
    targets = {}
    for key in ("calorie_target", "protein_target_g"):
        value = _finite_number_or_none(goals.get(key))
        targets[key] = value if value is not None and value > 0 else None
    met = 0
    # One row per calendar day, so the view can show seven marks instead of a
    # sentence. A day with no canonical nutrition is "none" and stays a gap; a
    # day that is logged but whose protein is not fully verified is "logged",
    # which makes no claim about hitting the goal. Only a verified total
    # compared with an explicitly saved goal can be met or under.
    day_marks = []
    for day in _review_dates(window):
        daily = summarize_nutrition(days, window={"start": day, "end": day})
        protein = daily.get("verified_average_protein_g")
        logged = daily.get("known_days", 0) > 0
        status = "logged" if logged else "none"
        if targets["protein_target_g"] is not None and protein is not None:
            hit = protein >= targets["protein_target_g"]
            met += hit
            status = "protein_met" if hit else "protein_under"
        day_marks.append({"date": day, "logged": logged,
                          "verified_protein_g": protein, "status": status})
    return {**targets, "protein_goal_days": met if targets["protein_target_g"] else None,
            "days": day_marks}


WEEK_AVERAGE_MIN_DAYS = 2


def _week_average_change(week_weigh_ins):
    """(reviewed mean − comparison mean, comparison mean) in Decimal, or None.

    None whenever either week has fewer than ``WEEK_AVERAGE_MIN_DAYS`` usable
    weigh-in days, which sends the caller to the first-to-last fallback.
    """
    if not isinstance(week_weigh_ins, dict):
        return None
    means = []
    for name in ("current_week", "comparison_week"):
        weights = [Decimal(str(value)) for value in (week_weigh_ins.get(name) or ())
                   if _finite_number_or_none(value) is not None and value > 0]
        if len(weights) < WEEK_AVERAGE_MIN_DAYS:
            return None
        means.append(sum(weights) / len(weights))
    current_mean, comparison_mean = means
    return current_mean - comparison_mean, comparison_mean


def summarize_cut_review(week, *, safety, key_lifts=None, weight_direction="unknown",
                         weight_series=None, target_rate_kg_per_week=None,
                         goal_weight_kg=None, week_weigh_ins=None):
    """The week's weight change: week average against the week before's average.

    S53 rule (default, pending the owner's confirmation): when the reviewed week
    and the comparison week each have at least two weigh-in days,
    ``change_kg_per_week`` is the mean of the reviewed week's weigh-ins minus the
    mean of the comparison week's, and percent divides that by the comparison
    week's mean. Two noisy single days can no longer flip the sign. Otherwise it
    falls back to the earlier rule: last minus first observed weight of the
    reviewed week, normalized to seven elapsed days, percent of the first
    weight. ``week_weigh_ins`` is ``{"current_week": [...], "comparison_week":
    [...]}``, the canonical weight of each weigh-in day (:func:`weigh_in_days`:
    highest id wins a date, finite positive weights only); without it the
    fallback applies.

    The week is judged against the band the owner actually set. When he has
    saved his own ``target_rate_kg_per_week`` the band is that rate plus or
    minus the documented tolerance, in kilograms; otherwise it is the published
    band for his ``weight_direction``. An unanswered goal with no own rate
    reports the observed pace with no verdict rather than assuming a cut.

    ``goal_weight_kg`` adds the owner's destination and how many weeks away this
    week's pace puts it. It never changes a verdict, and it refuses an estimate
    rather than inventing one when the pace is flat or pointing the other way.

    Two distinct weight days and four food-logged days gate every verdict.
    Arithmetic stays in Decimal. Do not round before band selection.
    This is scale movement, not evidence of fat loss or recommendation efficacy.
    """
    weight_direction = (weight_direction if weight_direction in GOAL_REVIEW_BANDS
                        else "unknown")
    weight = week.get("body_weight", {})
    nutrition = week.get("nutrition", {})
    sources = nutrition.get("sources")
    food_days = (sum(row.get("provenance") in ("diary_entries", "daily_summary")
                     for row in sources) if isinstance(sources, list)
                 else nutrition.get("known_days", 0))
    missing = []
    if weight.get("observations", 0) < 2:
        missing.append("Log weight 2+ times next week")
    if food_days < 4:
        missing.append("Log food on 4+ days")
    rate = pct = verdict = None
    reference_weight = None
    first, last = weight.get("earliest"), weight.get("latest")
    own_target = _finite_number_or_none(target_rate_kg_per_week)
    averaged = _week_average_change(week_weigh_ins)
    if weight.get("observations", 0) >= 2 and first and last:
        elapsed = (_as_date(last["date"], "last") - _as_date(first["date"], "first")).days
        decimal_rate = start_weight = None
        if averaged is not None:
            decimal_rate, start_weight = averaged
        elif elapsed > 0:
            # Decimal preserves exact band boundaries from decimal weight inputs.
            start_weight = Decimal(str(first["weight_kg"]))
            decimal_rate = (Decimal(str(last["weight_kg"])) - start_weight) * 7 / elapsed
        if decimal_rate is not None:
            rate = float(decimal_rate)
            pct = float(decimal_rate / start_weight * 100)
            reference_weight = float(start_weight)
            if not missing and safety.get("state") == "clear":
                # The owner's own rate outranks the generic direction band: he
                # said how fast, so that is what the week is measured against.
                verdict = (target_rate_verdict(rate, target_rate_kg_per_week=own_target)
                           if own_target is not None
                           else goal_weight_verdict(pct, weight_direction=weight_direction))
    series = [point for point in (weight_series or []) if isinstance(point, dict)]
    bands = review_band(weight_direction, target_rate_kg_per_week=own_target,
                        reference_weight_kg=reference_weight)
    # Which side of the band the week sat on, on the axis the band is written
    # in. One place computes it; the weekly suggestion and the view both read it.
    if own_target is not None:
        position = band_position(rate, target_rate_band(own_target))
    else:
        position = band_position(pct, GOAL_REVIEW_BANDS.get(weight_direction))
    return {"key_lifts": key_lifts or [], "strength_verdict": _strength_verdict(key_lifts or []),
            "food_days": food_days, "missing": missing,
            # Observed weigh-ins and the server's own trailing mean, nothing
            # else: the goal's band is quoted once, by `bands`, on its own axis.
            "weight_chart": {"unit": "kg", "weeks": WEIGHT_CHART_WEEKS,
                             "trend_days": WEIGHT_TREND_DAYS, "points": series},
            "change_kg_per_week": rate, "change_pct_per_week": pct,
            "verdict": verdict,
            "verdict_status": _GOAL_VERDICT_STATUS.get(verdict),
            "goal": weight_direction,
            "goal_title": GOAL_REVIEW_TITLES[weight_direction],
            "bands": bands,
            "band_position": position,
            # The owner's own numbers, echoed so the card can quote them without
            # reading the coaching profile itself. Both stay None when unset.
            "target_rate_kg_per_week": own_target,
            "goal_weight": goal_weight_progress(
                goal_weight_kg,
                current_weight_kg=(last or {}).get("weight_kg") if last else None,
                rate_kg_per_week=rate,
            ),
            "has_reviewed_week": bool(food_days or weight.get("observations")
                                      or week.get("workouts", {}).get("completed_sessions"))}
