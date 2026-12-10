"""Estimated maintenance calories for the weekly review (S47).

A small, transparent energy-balance model with its uncertainty stated:

    maintenance = mean daily intake - (weight trend in kg/day x 7700 kcal/kg)

It is context only. Nothing here reads or writes a target, and the weekly
suggestion never sees this number: it is shown beside the suggestion, never fed
into it.

Data rule (agreed with the owner, 15 Nov 2026; do not loosen):

* the window holds at least ``MIN_DAYS`` (14) days,
* at least 80 % of those days are *logged*, and
* at least ``MIN_WEIGH_INS`` (6) days carry a weigh-in.

A day counts as logged when its calories are complete under the review's own
per-day rule (``weekly_review._nutrient_source_state``): the canonical record for
the day (diary entries first, else the daily summary) has at least one food with
known calories and none whose calories are unknown or unverified. A day with two
conflicting summaries, or with nothing logged, does not count.

The window is the longest run of the most recent 14-28 days, ending on the
reviewed week's Sunday, that meets the rule. It never starts before the first
day that carries any food or weight record, so the days before someone started
logging are not counted against them. Weight is the server's canonical one
weigh-in per date (highest id wins), as everywhere else in the review.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

from . import weekly_review as wr

LOOKBACK_DAYS = 28
MIN_DAYS = 14
# 80 % as an exact fraction, so the boundary is integer arithmetic.
MIN_LOGGED_NUMERATOR = 4
MIN_LOGGED_DENOMINATOR = 5
MIN_WEIGH_INS = 6
KCAL_PER_KG = 7700
# A stated allowance for food-log error: the average intake could be off by
# this share either way (labels, portions, a forgotten snack).
LOGGING_ALLOWANCE_SHARE = 0.05
ROUND_KCAL = 50
# Outside this the inputs do not describe a believable maintenance (a missing
# meal pattern or a scale change), so no number is shown at all.
PLAUSIBLE_KCAL = (1000, 6000)

STATES = ("estimated", "not_enough_data", "implausible")
GATES = ("days", "logged_days", "weigh_ins")
DERIVATION = "intake_minus_least_squares_weight_trend_v1"


def _logged_need(days: int) -> int:
    """The fewest logged days that make ``days`` at least 80 % logged."""
    return -(-days * MIN_LOGGED_NUMERATOR // MIN_LOGGED_DENOMINATOR)


def day_calories(days, *, start: date, end: date) -> dict[str, float | None]:
    """Per date in [start, end]: the day's complete calories, or None.

    Same precedence and completeness as the review's seven daily source rows:
    diary entries outrank a daily summary; more than one candidate of the chosen
    kind is a conflict and does not count; only complete calories count.
    """
    by_day: dict[str, list[dict]] = {}
    for item in days or ():
        if not isinstance(item, dict):
            continue
        day = wr._parse_or_none(item.get("date"))
        if day is None or not start.isoformat() <= day <= end.isoformat():
            continue
        by_day.setdefault(day, []).append(item)
    result: dict[str, float | None] = {}
    for day, candidates in by_day.items():
        entries = [item for item in candidates if item.get("source") == "entries"]
        selected = entries if entries else candidates
        value = None
        if len(selected) == 1 and selected[0].get("source") in {"entries", "summary"}:
            item = selected[0]
            if wr._nutrient_source_state(item, "calories") == "complete":
                value = wr._finite_number_or_none(item["nutrient_knowledge"]["calories"].get("value"))
        result[day] = value
    return result


def canonical_weights(observations, *, start: date, end: date) -> dict[str, float]:
    """One weigh-in per date: the highest-id finite positive weight wins."""
    latest: dict[str, tuple[int, float]] = {}
    for item in observations or ():
        if not isinstance(item, dict):
            continue
        day = wr._parse_or_none(item.get("date"))
        if day is None or not start.isoformat() <= day <= end.isoformat():
            continue
        weight = wr._finite_number_or_none(item.get("weight_kg"))
        if weight is None or weight <= 0:
            continue
        row_id = item.get("id")
        row_id = row_id if isinstance(row_id, int) and not isinstance(row_id, bool) else 0
        current = latest.get(day)
        if current is None or row_id >= current[0]:
            latest[day] = (row_id, weight)
    return {day: value for day, (_, value) in latest.items()}


def least_squares_trend(points) -> tuple[float, float]:
    """Slope (kg/day) and its standard error for ``[(day_index, kg), ...]``.

    Ordinary least squares, so every weigh-in counts and one odd morning moves
    the line far less than it moves a first-minus-last difference. Needs three
    or more points on two or more distinct days; the rule guarantees six.
    """
    n = len(points)
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    sxx = sum((x - mean_x) ** 2 for x, _ in points)
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in points)
    slope = sxy / sxx
    intercept = mean_y - slope * mean_x
    residual = sum((y - (intercept + slope * x)) ** 2 for x, y in points)
    standard_error = math.sqrt(residual / (n - 2) / sxx)
    return slope, standard_error


def days_before(day: date, count: int) -> date:
    """``day - count`` days, held at ``date.min`` instead of overflowing."""
    try:
        return day - timedelta(days=count)
    except OverflowError:
        return date.min


def _window(end: date, length: int, first_record: date | None) -> tuple[date, int]:
    start = days_before(end, length - 1)
    if first_record is None:
        return end + timedelta(days=1), 0
    if first_record > start:
        start = first_record
    return start, (end - start).days + 1


def _gates(start: date, days: int, calories, weights) -> dict:
    dates = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    logged = [d for d in dates if calories.get(d) is not None]
    weighed = [d for d in dates if d in weights]
    return {
        "dates": dates, "logged": logged, "weighed": weighed,
        "missing": [
            gate for gate, ok in (
                ("days", days >= MIN_DAYS),
                ("logged_days", days > 0 and len(logged) * MIN_LOGGED_DENOMINATOR
                 >= days * MIN_LOGGED_NUMERATOR),
                ("weigh_ins", len(weighed) >= MIN_WEIGH_INS),
            ) if not ok
        ],
    }


def _round_down(value: float) -> int:
    return int(math.floor(value / ROUND_KCAL) * ROUND_KCAL)


def _round_up(value: float) -> int:
    return int(math.ceil(value / ROUND_KCAL) * ROUND_KCAL)


def _rule() -> dict:
    return {
        "lookback_days": LOOKBACK_DAYS, "min_days": MIN_DAYS,
        "min_logged_share": MIN_LOGGED_NUMERATOR / MIN_LOGGED_DENOMINATOR,
        "min_weigh_ins": MIN_WEIGH_INS, "kcal_per_kg": KCAL_PER_KG,
        "logging_allowance_share": LOGGING_ALLOWANCE_SHARE, "round_kcal": ROUND_KCAL,
    }


def estimate_maintenance(nutrition_days, weight_observations, *, end) -> dict:
    """The maintenance range for the window ending on ``end``, or why not.

    ``nutrition_days`` is the review's canonical nutrition read (with the
    nutrient-knowledge sidecar) and ``weight_observations`` its body-metrics
    read, both covering at least the ``LOOKBACK_DAYS`` ending on ``end``.
    """
    last = wr._as_date(end, "end")
    first = days_before(last, LOOKBACK_DAYS - 1)
    calories = day_calories(nutrition_days, start=first, end=last)
    weights = canonical_weights(weight_observations, start=first, end=last)
    recorded = sorted(set(calories) | set(weights))
    first_record = date.fromisoformat(recorded[0]) if recorded else None

    chosen = None
    for length in range(LOOKBACK_DAYS, MIN_DAYS - 1, -1):
        start, days = _window(last, length, first_record)
        gates = _gates(start, days, calories, weights)
        if not gates["missing"]:
            chosen = (start, days, gates)
            break

    base = {"rule": _rule(), "derivation": DERIVATION, "changes_targets": False}
    if chosen is None:
        # Report the shortest window the rule allows: the most recent 14 days
        # (or fewer, if logging started less than 14 days ago).
        start, days = _window(last, MIN_DAYS, first_record)
        gates = _gates(start, days, calories, weights)
        have = {"days": days, "logged_days": len(gates["logged"]),
                "weigh_ins": len(gates["weighed"])}
        need = {"days": MIN_DAYS, "logged_days": _logged_need(days) if days else _logged_need(MIN_DAYS),
                "weigh_ins": MIN_WEIGH_INS}
        return base | {
            "state": "not_enough_data",
            "window": {"start": start.isoformat() if days else None,
                       "end": last.isoformat(), "days": days},
            "logged_days": have["logged_days"], "weigh_ins": have["weigh_ins"],
            "missing": [{"gate": gate, "have": have[gate], "need": need[gate],
                         "of_days": days if gate == "logged_days" else None}
                        for gate in gates["missing"]],
        }

    start, days, gates = chosen
    intake = sum(calories[d] for d in gates["logged"]) / len(gates["logged"])
    points = [((date.fromisoformat(d) - start).days, weights[d]) for d in gates["weighed"]]
    slope, slope_se = least_squares_trend(points)
    central = intake - slope * KCAL_PER_KG
    trend_allowance = slope_se * KCAL_PER_KG
    logging_allowance = intake * LOGGING_ALLOWANCE_SHARE
    # Added, not combined in quadrature: under-logging is a bias, not noise
    # that averages out, so the two allowances are not independent errors.
    half_width = trend_allowance + logging_allowance
    low, high = _round_down(central - half_width), _round_up(central + half_width)
    result = base | {
        "window": {"start": start.isoformat(), "end": last.isoformat(), "days": days},
        "logged_days": len(gates["logged"]),
        "logged_share": round(len(gates["logged"]) / days, 3),
        "weigh_ins": len(gates["weighed"]),
        "average_intake_kcal": round(intake),
        "trend_kg_per_week": round(slope * 7, 3),
        "trend_se_kg_per_week": round(slope_se * 7, 3),
        "trend_allowance_kcal": round(trend_allowance),
        "logging_allowance_kcal": round(logging_allowance),
        "missing": [],
    }
    if not PLAUSIBLE_KCAL[0] <= central <= PLAUSIBLE_KCAL[1]:
        return result | {"state": "implausible", "low_kcal": None, "high_kcal": None}
    return result | {"state": "estimated", "low_kcal": low, "high_kcal": high}
