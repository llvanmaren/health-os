"""Weekly adaptive review v1 — pure policy (issue #29, #50 Release 1 / Phase 3).

The review is an *observation*: two complete Monday–Sunday weeks of stored
logs, one exact prior recommendation/decision/follow-through cycle, and the
current stored proposal. Nothing here generates, stores, applies, or evaluates
anything, and no sentence it produces may claim a recommendation caused a
result.
"""

import json
from datetime import date, timedelta

import pytest

from app import recommendation_followthrough as ft
from app import weekly_review as wr
from app import weekly_training_recommendation as wtr


# --------------------------------------------------------------------------- #
# Two complete Monday–Sunday weeks, never a rolling window
# --------------------------------------------------------------------------- #

def test_the_two_weeks_are_the_completed_calendar_weeks_before_the_current_one():
    # 2026-08-29 is a Saturday; its own week (Mon 2026-08-24) is still running.
    windows = wr.week_windows(date(2026, 8, 29))

    assert windows == {
        "current_week": {"start": "2026-08-17", "end": "2026-08-23", "calendar_days": 7},
        "comparison_week": {"start": "2026-08-10", "end": "2026-08-16", "calendar_days": 7},
    }


@pytest.mark.parametrize("day", [
    "2026-08-24",  # Monday: the week that just started is excluded entirely
    "2026-08-25", "2026-08-26", "2026-08-27", "2026-08-28", "2026-08-29",
    "2026-08-30",  # Sunday: still the running week, still excluded
])
def test_every_day_of_the_running_week_reviews_the_same_two_finished_weeks(day):
    # A rolling seven-day window would move with the request date. This one
    # must not: the same finished weeks are reported all week long.
    assert wr.week_windows(day) == wr.week_windows(date(2026, 8, 24))


def test_the_reviewed_weeks_are_contiguous_and_strictly_before_the_current_monday():
    windows = wr.week_windows("2026-01-01")
    current = windows["current_week"]
    comparison = windows["comparison_week"]

    assert date.fromisoformat(current["start"]).weekday() == 0
    assert date.fromisoformat(current["end"]).weekday() == 6
    assert date.fromisoformat(comparison["start"]).weekday() == 0
    assert date.fromisoformat(comparison["end"]).weekday() == 6
    # Contiguous, and the reviewed week ends before the requested week begins.
    assert date.fromisoformat(current["start"]) - date.fromisoformat(comparison["end"]) == (
        timedelta(days=1)
    )
    assert current["end"] < "2025-12-29"


@pytest.mark.parametrize("bad", [
    "2026-13-99", "2026-08-29T00:00:00", "29-08-2026", "2026-8-29", "", "today", None, 5, 2026.0,
])
def test_a_malformed_local_date_fails_closed_instead_of_being_guessed(bad):
    with pytest.raises(ValueError):
        wr.week_windows(bad)


def test_windows_that_are_not_representable_fail_closed_rather_than_wrapping():
    # date.min is a Monday: its own Monday minus 14 days does not exist.
    with pytest.raises((OverflowError, ValueError)):
        wr.week_windows(date.min)
    with pytest.raises((OverflowError, ValueError)):
        wr.week_windows("0001-01-05")
    # The upper bound stays representable: the reviewed weeks are in the past.
    assert wr.week_windows(date.max)["current_week"]["end"] < date.max.isoformat()


# --------------------------------------------------------------------------- #
# The browser's local date is authoritative, but cannot claim the future
# --------------------------------------------------------------------------- #

def test_the_review_date_is_the_browser_local_date_bounded_by_real_timezone_skew():
    server = date(2026, 8, 29)

    assert wr.resolve_review_date(None, server_today=server) == server
    assert wr.resolve_review_date("2026-08-30", server_today=server) == date(2026, 8, 30)
    assert wr.resolve_review_date("2026-08-28", server_today=server) == date(2026, 8, 28)
    # A far-future claim must never mark an unelapsed week or outcome window
    # complete, so it is clamped to the largest real timezone offset.
    assert wr.resolve_review_date("2099-01-01", server_today=server) == date(2026, 8, 30)
    assert wr.resolve_review_date(date.max, server_today=server) == date(2026, 8, 30)
    # Past dates are honest history and are not clamped.
    assert wr.resolve_review_date("2020-01-01", server_today=server) == date(2020, 1, 1)
    assert wr.resolve_review_date(date.min, server_today=server) == date.min
    # Clamping itself must survive the edge of the calendar.
    assert wr.resolve_review_date(None, server_today=date.max) == date.max
    assert wr.resolve_review_date(date.max, server_today=date.max) == date.max


@pytest.mark.parametrize("bad", ["2026-13-99", "nonsense", "", 5, "2026-08-29T00:00:00"])
def test_a_malformed_review_date_is_rejected(bad):
    with pytest.raises(ValueError):
        wr.resolve_review_date(bad, server_today=date(2026, 8, 29))


# --------------------------------------------------------------------------- #
# Completed workout sessions: the unit is the workout row, not the day
# --------------------------------------------------------------------------- #

WEEK = {"start": "2026-08-17", "end": "2026-08-23", "calendar_days": 7}


def test_sessions_are_counted_by_workout_id_so_two_on_one_day_are_two_sessions():
    summary = wr.summarize_workouts(
        [
            {"id": 4, "date": "2026-08-18"},
            {"id": 5, "date": "2026-08-18"},   # same date, distinct workout row
            {"id": 6, "date": "2026-08-23"},
        ],
        window=WEEK,
    )

    assert summary == {
        "status": "known",
        "completed_sessions": 3,
        "session_ids": [4, 5, 6],
        "session_dates": ["2026-08-18", "2026-08-18", "2026-08-23"],
        "days_with_a_session": 2,
        "source_type": "workouts",
        "derivation": "count_completed_workout_sessions_v1",
    }


def test_the_same_workout_offered_twice_is_still_one_session():
    summary = wr.summarize_workouts(
        [{"id": 4, "date": "2026-08-18"}, {"id": 4, "date": "2026-08-18"}], window=WEEK
    )
    assert summary["completed_sessions"] == 1
    assert summary["session_ids"] == [4]


def test_sessions_outside_the_reviewed_week_are_excluded_at_both_boundaries():
    summary = wr.summarize_workouts(
        [
            {"id": 1, "date": "2026-08-16"},   # Sunday before: excluded
            {"id": 2, "date": "2026-08-17"},   # Monday: included
            {"id": 3, "date": "2026-08-23"},   # Sunday: included
            {"id": 4, "date": "2026-08-24"},   # next Monday: excluded
        ],
        window=WEEK,
    )
    assert summary["session_ids"] == [2, 3]


@pytest.mark.parametrize("row", [
    {"id": 0, "date": "2026-08-18"},
    {"id": -3, "date": "2026-08-18"},
    {"id": True, "date": "2026-08-18"},
    {"id": "7", "date": "2026-08-18"},
    {"id": None, "date": "2026-08-18"},
    {"id": 7, "date": "2026-13-99"},
    {"id": 7, "date": None},
    {"id": 7, "date": "2026-08-18T00:00:00"},
    {"id": 7},
    "not-a-row",
    None,
])
def test_a_malformed_session_row_is_dropped_rather_than_counted(row):
    # An empty (started-but-never-performed) session never reaches this helper;
    # the canonical read excludes it. A corrupt row must not become a session.
    assert wr.summarize_workouts([row], window=WEEK)["completed_sessions"] == 0


def test_a_week_with_no_sessions_reports_a_known_zero_not_a_gap():
    summary = wr.summarize_workouts([], window=WEEK)
    assert summary["status"] == "known"
    assert summary["completed_sessions"] == 0
    assert summary["session_ids"] == []


# --------------------------------------------------------------------------- #
# Nutrition: diary entries outrank legacy day totals; known zero is not missing
# --------------------------------------------------------------------------- #

def _day(date_, source, calories, protein):
    return {"date": date_, "source": source, "calories": calories, "protein_g": protein}


def test_nutrition_source_rows_precedence_completeness_and_conflict():
    window = {"start": "2026-08-17", "end": "2026-08-23"}
    def fact(value, known=1, unknown=0, unverified=0):
        return {"value": value, "known_count": known, "unknown_count": unknown,
                "unverified_count": unverified}
    rows = [
        {"date": "2026-08-17", "source": "summary", "calories": 999, "protein_g": 999},
        {"date": "2026-08-17", "source": "entries", "calories": 0, "protein_g": 30,
         "nutrient_knowledge": {"calories": fact(0), "protein_g": fact(30, unknown=1)}},
        {"date": "2026-08-18", "source": "summary", "calories": 0, "protein_g": 0,
         "nutrient_knowledge": {"calories": fact(0), "protein_g": fact(0)}},
    ]
    sources = wr.nutrition_source_rows(rows, window=window)
    assert len(sources) == 7
    assert sources[0] == {"date": "2026-08-17", "provenance": "diary_entries",
                          "calories": "complete", "protein": "incomplete"}
    assert sources[1] == {"date": "2026-08-18", "provenance": "daily_summary",
                          "calories": "complete", "protein": "complete"}
    assert sources[2]["provenance"] == "none"
    assert sources[2]["calories"] == "unknown"
    assert wr.nutrition_source_rows(rows + [dict(rows[1])], window=window)[0]["provenance"] == "conflict"
    assert wr.nutrition_source_rows([dict(rows[1], source="<script>")], window=window)[0]["provenance"] == "conflict"


def test_readiness_source_rows_current_revision_and_sparse_unknown():
    window = {"start": "2026-08-17", "end": "2026-08-23"}
    rows = [{"date": "2026-08-17", "revision_id": 2, "energy": 0, "hunger": 3,
             "sleep_quality": None, "soreness": None}]
    sources = wr.readiness_source_rows(rows, window=window)
    assert sources[0] == {"date": "2026-08-17", "revision_id": 2,
                          "answered_fields": ["hunger"]}
    assert sources[1] == {"date": "2026-08-18", "revision_id": None,
                          "answered_fields": []}
    assert wr.readiness_source_rows(rows + rows, window=window)[0]["revision_id"] is None


def test_a_diary_day_outranks_the_legacy_daily_total_for_the_same_date():
    summary = wr.summarize_nutrition(
        [
            _day("2026-08-18", "entries", 2000, 150),
            _day("2026-08-18", "summary", 9999, 999),   # legacy row, same date
        ],
        window=WEEK,
    )

    assert summary["known_days"] == 1
    assert summary["average_calories"] == 2000.0
    assert summary["average_protein_g"] == 150.0
    assert summary["source_precedence"] == "diary_entries_over_daily_totals"


def test_a_legacy_daily_total_still_counts_on_a_date_with_no_diary_entries():
    summary = wr.summarize_nutrition(
        [_day("2026-08-18", "entries", 2000, 150), _day("2026-08-19", "summary", 2400, 130)],
        window=WEEK,
    )
    assert summary["known_days"] == 2
    assert summary["average_calories"] == 2200.0
    assert summary["average_protein_g"] == 140.0


def test_a_recorded_zero_is_a_known_day_and_a_missing_day_is_not_a_zero():
    known_zero = wr.summarize_nutrition([_day("2026-08-18", "entries", 0, 0)], window=WEEK)
    assert known_zero["known_days"] == 1
    assert known_zero["average_calories"] == 0.0
    assert known_zero["average_protein_g"] == 0.0

    # Six unlogged days must not drag the average toward zero, and the coverage
    # count must state how few days were actually recorded.
    partial = wr.summarize_nutrition([_day("2026-08-18", "entries", 2000, 150)], window=WEEK)
    assert partial["known_days"] == 1
    assert partial["calendar_days"] == 7
    assert partial["average_calories"] == 2000.0

    nothing = wr.summarize_nutrition([], window=WEEK)
    assert nothing == {
        "known_days": 0,
        "calendar_days": 7,
        "calorie_days": 0,
        "protein_days": 0,
        "average_calories": None,
        "average_protein_g": None,
        "source_precedence": "diary_entries_over_daily_totals",
    }


@pytest.mark.parametrize("bad", [None, "2000", float("nan"), float("inf"), float("-inf"), True])
def test_a_non_finite_or_malformed_metric_is_unknown_rather_than_a_plausible_value(bad):
    summary = wr.summarize_nutrition(
        [_day("2026-08-18", "entries", bad, bad), _day("2026-08-19", "entries", 2000, 150)],
        window=WEEK,
    )
    assert summary["calorie_days"] == 1
    assert summary["protein_days"] == 1
    assert summary["average_calories"] == 2000.0
    assert summary["average_protein_g"] == 150.0


def test_calories_and_protein_are_counted_independently_when_only_one_is_known():
    summary = wr.summarize_nutrition(
        [_day("2026-08-18", "entries", 2000, None), _day("2026-08-19", "entries", None, 150)],
        window=WEEK,
    )
    assert summary["known_days"] == 2
    assert summary["calorie_days"] == 1
    assert summary["protein_days"] == 1
    assert summary["average_calories"] == 2000.0
    assert summary["average_protein_g"] == 150.0


def test_nutrition_outside_the_window_or_with_a_malformed_date_is_ignored():
    summary = wr.summarize_nutrition(
        [
            _day("2026-08-16", "entries", 5000, 500),
            _day("2026-08-24", "entries", 5000, 500),
            _day("2026-13-99", "entries", 5000, 500),
            _day(None, "entries", 5000, 500),
            "not-a-row",
            _day("2026-08-17", "entries", 2000, 150),
        ],
        window=WEEK,
    )
    assert summary["known_days"] == 1
    assert summary["average_calories"] == 2000.0


# --------------------------------------------------------------------------- #
# Body weight: observed earliest -> latest, never an inferred composition trend
# --------------------------------------------------------------------------- #

def _weigh(date_, weight, id_=1):
    return {"id": id_, "date": date_, "weight_kg": weight}


def test_body_weight_reports_the_observed_first_and_last_values_and_their_difference():
    summary = wr.summarize_body_weight(
        [_weigh("2026-08-22", 79.8, 3), _weigh("2026-08-17", 80.4, 1)], window=WEEK
    )

    assert summary == {
        "status": "known",
        "observations": 2,
        "earliest": {"date": "2026-08-17", "weight_kg": 80.4},
        "latest": {"date": "2026-08-22", "weight_kg": 79.8},
        "observed_change_kg": -0.6,
        "unit": "kg",
    }


def test_a_single_observation_reports_no_change_rather_than_a_trend():
    summary = wr.summarize_body_weight([_weigh("2026-08-17", 80.4)], window=WEEK)
    assert summary["observations"] == 1
    assert summary["observed_change_kg"] is None
    assert summary["earliest"] == summary["latest"] == {"date": "2026-08-17", "weight_kg": 80.4}


def test_a_week_with_no_weigh_in_is_unknown_not_zero_kilograms():
    summary = wr.summarize_body_weight([], window=WEEK)
    assert summary["status"] == "unknown"
    assert summary["observations"] == 0
    assert summary["earliest"] is None
    assert summary["latest"] is None
    assert summary["observed_change_kg"] is None


def test_the_latest_row_for_one_date_wins_and_counts_once():
    # Matches the canonical highest-id-per-date precedence used everywhere else.
    summary = wr.summarize_body_weight(
        [_weigh("2026-08-17", 80.4, 1), _weigh("2026-08-17", 80.1, 9)], window=WEEK
    )
    assert summary["observations"] == 1
    assert summary["latest"] == {"date": "2026-08-17", "weight_kg": 80.1}


@pytest.mark.parametrize("bad", [None, 0, -5, float("nan"), float("inf"), "80.4", True])
def test_an_invalid_weight_is_omitted_rather_than_plotted(bad):
    summary = wr.summarize_body_weight(
        [_weigh("2026-08-17", bad, 1), _weigh("2026-08-20", 79.9, 2)], window=WEEK
    )
    assert summary["observations"] == 1
    assert summary["latest"] == {"date": "2026-08-20", "weight_kg": 79.9}


def test_weights_outside_the_window_or_with_unusable_dates_are_excluded():
    summary = wr.summarize_body_weight(
        [
            _weigh("2026-08-16", 90.0, 1), _weigh("2026-08-24", 70.0, 2),
            _weigh("2026-13-99", 75.0, 3), _weigh(None, 75.0, 4), "not-a-row",
            _weigh("2026-08-18", 80.0, 5),
        ],
        window=WEEK,
    )
    assert summary["observations"] == 1
    assert summary["earliest"] == {"date": "2026-08-18", "weight_kg": 80.0}


# --------------------------------------------------------------------------- #
# Readiness: only actual stored check-ins, and pain is a safety abstention
# --------------------------------------------------------------------------- #

def _checkin(date_, **fields):
    base = {
        "date": date_, "sleep_quality": None, "energy": None, "soreness": None,
        "hunger": None, "stress": None, "pain_status": None,
        "available_time_minutes": None, "intent": None,
    }
    base.update(fields)
    return base


def test_readiness_averages_only_the_days_that_were_actually_checked_in():
    summary = wr.summarize_readiness(
        [
            _checkin("2026-08-17", sleep_quality=4, energy=4, soreness=2),
            _checkin("2026-08-19", sleep_quality=3, energy=2, soreness=3),
        ],
        window=WEEK,
    )

    assert summary["known_days"] == 2
    assert summary["calendar_days"] == 7
    assert summary["sleep_quality"] == {"days": 2, "average": 3.5}
    assert summary["energy"] == {"days": 2, "average": 3.0}
    assert summary["soreness"] == {"days": 2, "average": 2.5}
    assert summary["pain_reported_days"] == 0
    assert summary["pain_status"] == "none_recorded"


def test_a_signal_missing_from_a_check_in_lowers_its_own_count_not_its_average():
    summary = wr.summarize_readiness(
        [
            _checkin("2026-08-17", sleep_quality=4, energy=4),
            _checkin("2026-08-19", soreness=3),
        ],
        window=WEEK,
    )
    assert summary["known_days"] == 2
    assert summary["sleep_quality"] == {"days": 1, "average": 4.0}
    assert summary["soreness"] == {"days": 1, "average": 3.0}


def test_hunger_uses_its_own_observed_check_in_denominator():
    summary = wr.summarize_readiness(
        [
            _checkin("2026-08-17", energy=5, hunger=2),
            _checkin("2026-08-18", energy=4),
            _checkin("2026-08-19", soreness=3, hunger=4),
        ],
        window=WEEK,
    )

    assert summary["known_days"] == 3
    assert summary["energy"] == {"days": 2, "average": 4.5}
    assert summary["hunger"] == {"days": 2, "average": 3.0}


@pytest.mark.parametrize("bad", [None, 0, 6, -1, 2.5, "4", True, float("nan")])
def test_missing_or_malformed_hunger_remains_unknown(bad):
    summary = wr.summarize_readiness(
        [_checkin("2026-08-17", energy=4, hunger=bad)],
        window=WEEK,
    )

    assert summary["known_days"] == 1
    assert summary["hunger"] == {"days": 0, "average": None}


def test_a_week_without_check_ins_reports_unknown_rather_than_neutral_scores():
    summary = wr.summarize_readiness([], window=WEEK)
    assert summary["known_days"] == 0
    assert summary["sleep_quality"] == {"days": 0, "average": None}
    assert summary["energy"] == {"days": 0, "average": None}
    assert summary["soreness"] == {"days": 0, "average": None}
    assert summary["hunger"] == {"days": 0, "average": None}
    assert summary["pain_reported_days"] == 0


@pytest.mark.parametrize("bad", [0, 6, -1, 2.5, "4", True, None, float("nan")])
def test_an_out_of_range_or_malformed_scale_value_is_dropped(bad):
    summary = wr.summarize_readiness(
        [_checkin("2026-08-17", sleep_quality=bad), _checkin("2026-08-19", sleep_quality=3)],
        window=WEEK,
    )
    assert summary["sleep_quality"] == {"days": 1, "average": 3.0}


def test_recorded_pain_is_surfaced_as_a_safety_abstention_not_as_advice():
    summary = wr.summarize_readiness(
        [_checkin("2026-08-18", pain_status="present", energy=2)], window=WEEK
    )
    assert summary["pain_reported_days"] == 1
    assert summary["pain_status"] == "reported"

    safety = wr.build_safety([summary], nutrition_safety_status="no_concern")
    assert safety["state"] == "abstained"
    assert safety["reason_codes"] == ["readiness_pain_reported"]
    # Copy states the abstention; it must not prescribe, diagnose, or optimize.
    lowered = safety["summary"].lower()
    assert "pain" in lowered
    for banned in ("rest ", "ice ", "stretch", "should ", "you must", "worked", "failed"):
        assert banned not in lowered


def test_a_recorded_nutrition_safety_concern_also_abstains():
    clear_week = wr.summarize_readiness([], window=WEEK)
    safety = wr.build_safety([clear_week], nutrition_safety_status="concern")
    assert safety["state"] == "abstained"
    assert safety["reason_codes"] == ["nutrition_safety_concern"]


def test_both_safety_signals_are_reported_together_in_a_stable_order():
    painful = wr.summarize_readiness(
        [_checkin("2026-08-18", pain_status="present")], window=WEEK
    )
    safety = wr.build_safety([painful], nutrition_safety_status="concern")
    assert safety["reason_codes"] == ["readiness_pain_reported", "nutrition_safety_concern"]


def test_a_clear_week_is_explicitly_clear():
    clear_week = wr.summarize_readiness(
        [_checkin("2026-08-18", pain_status="none", energy=4)], window=WEEK
    )
    safety = wr.build_safety([clear_week], nutrition_safety_status="no_concern")
    assert safety == {"state": "clear", "reason_codes": [], "summary": safety["summary"]}
    assert clear_week["pain_reported_days"] == 0


# --------------------------------------------------------------------------- #
# The exact prior loop: the weekly-policy row whose own window IS the reviewed
# week, its current correction head, its current decision, its current answer
# --------------------------------------------------------------------------- #

def test_the_reviewed_week_names_exactly_one_weekly_policy_request_key():
    # The weekly policy stores one row per Monday anchor under a deterministic
    # key, and that row's seven-day outcome window is exactly that week. The
    # review must reconstruct that one loop, never "some recent recommendation".
    assert wr.review_request_key(WEEK) == "hosweekly-training-1-2026-08-17"
    assert wr.review_request_key(WEEK) == wtr.request_key(date(2026, 8, 17))
    assert ft.outcome_window("2026-08-17")["end"] == WEEK["end"]


def _recommendation(
    target=4, as_of="2026-08-17", revision_id=11,
    code="training_frequency_add_one_session", policy_version="1.0.0",
):
    return {
        "revision_id": revision_id,
        "request_id": "hosweekly-training-1-2026-08-17",
        "supersedes_recommendation_revision_id": None,
        "as_of_date": as_of,
        "domain": "training",
        "observation": {"schema_version": 1, "window": {"start": as_of, "end": as_of},
                        "summary": "s", "known": [], "unknown": [], "conflicts": []},
        "recommendation": {
            "schema_version": 1, "code": code, "summary": "s", "rationale": "r",
            "tradeoffs": [], "confidence": {"level": "low", "reason": "r"},
            "requires_review": True,
        },
        "evidence": [{
            "signal": "training_target_sessions_per_week", "status": "known",
            "source_type": "coaching_profile_revision", "freshness": "current",
            "value": target, "unit": "count", "observed_on": None,
            "window_start": None, "window_end": None, "source_revision_id": None,
            "derivation": None,
        }] + ([
            {
                "signal": "training_baseline_sessions_per_week", "status": "known",
                "source_type": "workouts", "freshness": "current", "value": 2,
                "unit": "count", "observed_on": None, "window_start": None,
                "window_end": None, "source_revision_id": None,
                "derivation": "count_completed_workout_sessions_v1",
            },
            {
                "signal": "training_proposed_sessions_for_outcome_window", "status": "known",
                "source_type": "health_os_rule", "freshness": "current", "value": 3,
                "unit": "count", "observed_on": None, "window_start": as_of,
                "window_end": "2026-08-23", "source_revision_id": None,
                "derivation": "weekly_training_frequency_action_v1",
            },
        ] if policy_version == "1.1.0" else []),
        "producer_type": "health_os_rule",
        "policy_id": "hosweekly-training-1",
        "policy_version": policy_version,
        "content_schema_version": 1,
        "created_at": "2026-08-17T09:00:00Z",
    }


def _decision(decision="accept", revision_id=31):
    return {
        "decision_revision_id": revision_id, "request_id": "d",
        "recommendation_revision_id": 11, "supersedes_decision_revision_id": None,
        "decision": decision, "modification": None, "reason": "",
        "source": "user", "created_at": "2026-08-18T09:00:00Z",
    }


def _observed(sessions=3, ids=(4, 5, 6), target=4):
    return ft.build_observed_followthrough(
        as_of="2026-08-17",
        today="2026-08-24",
        sessions=[{"id": i, "date": "2026-08-18"} for i in list(ids)[:sessions]],
        target_sessions_per_week=target,
    )


def _confirmation(status="followed", decision_revision_id=31, observed=None, note=""):
    return {
        "followthrough_revision_id": 71, "request_id": "ft",
        "recommendation_revision_id": 11, "decision_revision_id": decision_revision_id,
        "supersedes_followthrough_revision_id": None,
        "outcome_window": {"start": WEEK["start"], "end": WEEK["end"]},
        "reported_status": status, "note": note,
        "observed_at_confirmation": observed if observed is not None else _observed(),
        "source": "user", "content_schema_version": 1,
        "created_at": "2026-08-24T08:00:00Z",
    }


def _cycle(**over):
    base = {
        "review_window": WEEK,
        "recommendation": _recommendation(),
        "found_recommendation_row": True,
        "decision": _decision(),
        "has_decision_row": True,
        "followthrough": _confirmation(),
        "has_followthrough_row": True,
        "current_observed": _observed(),
    }
    base.update(over)
    return wr.build_prior_cycle(**base)


def test_a_complete_prior_loop_is_observation_only_and_quotes_every_bound_fact():
    cycle = _cycle()

    assert cycle["evaluation"] == "observation_only"
    assert cycle["reason_code"] is None
    assert cycle["recommendation_revision_id"] == 11
    assert cycle["window"] == {"start": "2026-08-17", "end": "2026-08-23",
                               "calendar_days": 7, "evaluable_on": "2026-08-24"}
    assert cycle["target_sessions_per_week"] == 4
    assert cycle["recommendation_code"] == "training_frequency_add_one_session"
    assert cycle["decision"]["decision"] == "accept"
    assert cycle["decision"]["decision_revision_id"] == 31
    assert cycle["confirmation"]["reported_status"] == "followed"
    assert cycle["evidence_at_confirmation"]["observed_sessions"] == 3
    assert cycle["current_evidence"]["observed_sessions"] == 3
    assert cycle["evidence_changed_since_confirmation"] is False
    assert cycle["outcome_evaluation"] is None


def test_a_new_policy_cycle_exposes_the_deterministic_execution_evaluation():
    cycle = _cycle(recommendation=_recommendation(policy_version="1.1.0"))
    result = cycle["outcome_evaluation"]
    assert result["state"] == "evaluated"
    assert result["classification"] == "met_action"
    assert result["expected_sessions"] == 3
    assert result["observed_sessions"] == 3
    assert result["refinement_permission"] == "hold"


@pytest.mark.parametrize("decision,code", [
    ("discuss", "decision_under_discussion"),
    ("reject", "decision_rejected"),
])
def test_discuss_and_reject_are_gaps_and_are_never_recorded_as_not_followed(decision, code):
    cycle = _cycle(decision=_decision(decision), followthrough=None, has_followthrough_row=False)
    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == code
    assert cycle["confirmation"] is None
    assert "not followed" not in cycle["summary"].lower()


def test_no_decision_at_all_is_a_gap_not_a_failure():
    cycle = _cycle(decision=None, has_decision_row=False,
                   followthrough=None, has_followthrough_row=False)
    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == "no_decision_recorded"


def test_an_unreadable_decision_row_is_its_own_reason():
    cycle = _cycle(decision=None, has_decision_row=True,
                   followthrough=None, has_followthrough_row=False)
    assert cycle["reason_code"] == "decision_unreadable"


def test_a_confirmation_tied_to_an_earlier_decision_is_not_the_current_answer():
    # The decision moved after the answer was recorded. That answer is history,
    # not the current cycle's confirmation, and it is not "not followed".
    cycle = _cycle(decision=_decision(revision_id=44),
                   followthrough=_confirmation(decision_revision_id=31))
    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == "followthrough_predates_current_decision"
    assert cycle["confirmation"] is None


def test_a_missing_or_unreadable_confirmation_abstains_with_distinct_reasons():
    assert _cycle(followthrough=None, has_followthrough_row=False)["reason_code"] == (
        "no_followthrough_recorded"
    )
    assert _cycle(followthrough=None, has_followthrough_row=True)["reason_code"] == (
        "followthrough_unreadable"
    )


def test_a_confirmation_about_a_different_window_cannot_be_borrowed():
    other = _confirmation()
    other["outcome_window"] = {"start": "2026-08-10", "end": "2026-08-16"}
    cycle = _cycle(followthrough=other)
    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == "followthrough_window_mismatch"


def test_a_missing_or_unreadable_recommendation_is_reported_distinctly():
    assert _cycle(recommendation=None, found_recommendation_row=False)["reason_code"] == (
        "no_recommendation_for_reviewed_week"
    )
    assert _cycle(recommendation=None, found_recommendation_row=True)["reason_code"] == (
        "recommendation_unreadable"
    )


def test_a_recommendation_whose_window_is_not_the_reviewed_week_is_refused():
    cycle = _cycle(recommendation=_recommendation(as_of="2026-08-18"))
    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == "recommendation_window_mismatch"


def test_an_unreadable_prior_target_does_not_become_a_guessed_number():
    rec = _recommendation()
    rec["evidence"] = [dict(rec["evidence"][0], status="unknown", value=None)]
    cycle = _cycle(recommendation=rec)
    assert cycle["target_sessions_per_week"] is None
    # Everything else still binds; only the number is missing.
    assert cycle["evaluation"] == "observation_only"


def test_frozen_evidence_is_never_rewritten_when_the_logs_change_afterwards():
    frozen = _observed(sessions=2, ids=(4, 5))
    cycle = _cycle(
        followthrough=_confirmation(observed=frozen),
        current_observed=_observed(sessions=3, ids=(4, 5, 6)),
    )

    assert cycle["evaluation"] == "observation_only"
    assert cycle["evidence_changed_since_confirmation"] is True
    assert cycle["evidence_at_confirmation"]["observed_sessions"] == 2
    assert cycle["evidence_at_confirmation"]["observed_session_ids"] == [4, 5]
    assert cycle["current_evidence"]["observed_sessions"] == 3
    # The frozen record is returned byte-identical to what was confirmed.
    assert cycle["evidence_at_confirmation"] == frozen
    lowered = cycle["summary"].lower()
    assert "changed" in lowered
    for banned in ("worked", "failed", "effective", "helped", "success"):
        assert banned not in lowered


def test_no_prior_cycle_state_ever_claims_causal_efficacy():
    variants = [
        _cycle(),
        _cycle(decision=_decision("keep")),
        _cycle(decision=_decision("modify")),
        _cycle(followthrough=_confirmation(status="not_followed")),
        _cycle(followthrough=_confirmation(status="partially_followed")),
        _cycle(followthrough=_confirmation(status="unknown")),
        _cycle(decision=_decision("reject"), followthrough=None, has_followthrough_row=False),
        _cycle(recommendation=None, found_recommendation_row=False),
    ]
    for cycle in variants:
        blob = repr(cycle).lower()
        for banned in ("worked", "failed", "effective", "helped", "caused", "proves",
                       "success", "improved because"):
            assert banned not in blob, (cycle["reason_code"], banned)


# --------------------------------------------------------------------------- #
# The current proposal: a neutral target comparison, never an inferred reason
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("prior,current,category", [
    (4, 4, "keep"),
    (4, 5, "increase_one"),
    (4, 3, "decrease_one"),
    (4, 6, "other_change"),
    (4, 2, "other_change"),
    (0, 1, "increase_one"),
    (1, 0, "decrease_one"),
    (0, 0, "keep"),
])
def test_the_target_comparison_states_the_change_and_only_the_change(prior, current, category):
    assert wr.classify_target_change(prior, current) == category


@pytest.mark.parametrize("prior,current", [
    (None, 4), (4, None), (None, None), ("4", 4), (4, "4"), (True, 4), (4, True), (-1, 4), (4, -1),
])
def test_an_unusable_target_on_either_side_yields_no_comparison(prior, current):
    assert wr.classify_target_change(prior, current) is None


def _proposal(**over):
    base = {
        "proposal_state": "stored",
        "anchor": "2026-08-24",
        "recommendation_revision_id": 12,
        "recommendation_code": "training_hold_on_track",
        "target_sessions_per_week": 5,
        "abstention_reasons": None,
        "prior_target_sessions_per_week": 4,
    }
    base.update(over)
    return wr.build_current_proposal(**base)


def test_a_stored_proposal_is_compared_with_the_prior_target_without_a_rationale():
    proposal = _proposal()

    assert proposal["state"] == "stored"
    assert proposal["target_sessions_per_week"] == 5
    assert proposal["comparison"] == {
        "state": "classified", "category": "increase_one", "reason_code": None,
    }
    assert proposal["cta"] == {
        "supported": True, "target_region": "weekly-recommendation",
    }
    # It says what changed, never why, and never that anything was effective.
    blob = repr(proposal).lower()
    for banned in ("because", "worked", "failed", "effective", "helped", "since it"):
        assert banned not in blob


def test_a_proposal_that_was_never_stored_states_that_exact_gap_and_offers_no_cta():
    proposal = _proposal(proposal_state="available", recommendation_revision_id=None,
                         target_sessions_per_week=None)
    assert proposal["state"] == "available"
    assert proposal["comparison"] == {
        "state": "unavailable", "category": None, "reason_code": "proposal_not_stored",
    }
    assert proposal["cta"]["supported"] is False


def test_an_abstained_proposal_quotes_the_existing_machine_reasons_verbatim():
    proposal = _proposal(proposal_state="abstained", recommendation_revision_id=None,
                         recommendation_code=None, target_sessions_per_week=None,
                         abstention_reasons=["readiness_pain_recent_week", "prior_decision_pending"])
    assert proposal["state"] == "abstained"
    assert proposal["abstention_reasons"] == [
        "readiness_pain_recent_week", "prior_decision_pending",
    ]
    assert proposal["comparison"] == {
        "state": "unavailable", "category": None, "reason_code": "proposal_abstained",
    }
    assert proposal["cta"]["supported"] is False


def test_a_stored_proposal_without_a_usable_prior_target_is_not_compared():
    proposal = _proposal(prior_target_sessions_per_week=None)
    assert proposal["comparison"] == {
        "state": "unavailable", "category": None, "reason_code": "prior_target_unavailable",
    }
    # The proposal itself is still shown, and its own CTA still works.
    assert proposal["cta"]["supported"] is True


def test_a_stored_proposal_without_a_readable_target_is_not_compared():
    proposal = _proposal(target_sessions_per_week=None)
    assert proposal["comparison"] == {
        "state": "unavailable", "category": None, "reason_code": "proposal_target_unavailable",
    }


def test_an_unrecognized_proposal_state_fails_closed_to_no_cta():
    proposal = _proposal(proposal_state="something_new")
    assert proposal["state"] == "something_new"
    assert proposal["cta"]["supported"] is False
    assert proposal["comparison"]["state"] == "unavailable"


# --------------------------------------------------------------------------- #
# The assembled review
# --------------------------------------------------------------------------- #

COMPARISON = {"start": "2026-08-10", "end": "2026-08-16", "calendar_days": 7}


def _week_summary(window, sessions=3):
    return {
        "workouts": wr.summarize_workouts(
            [{"id": i, "date": window["start"]} for i in range(1, sessions + 1)], window=window
        ),
        "nutrition": wr.summarize_nutrition(
            [_day(window["start"], "entries", 2000, 150)], window=window
        ),
        "body_weight": wr.summarize_body_weight(
            [_weigh(window["start"], 80.0, 1)], window=window
        ),
        "readiness": wr.summarize_readiness(
            [_checkin(window["start"], sleep_quality=4)], window=window
        ) | {"recovery_signals": wr.observe_recovery_week(
            [_checkin(window["start"], sleep_quality=4)], window=window
        )},
    }


def _review(**over):
    base = {
        "as_of": "2026-08-29",
        "windows": {"current_week": WEEK, "comparison_week": COMPARISON},
        "weeks": {
            "current_week": _week_summary(WEEK, 3),
            "comparison_week": _week_summary(COMPARISON, 2),
        },
        "safety": wr.build_safety([], nutrition_safety_status="no_concern"),
        "prior_cycle": _cycle(),
        "current_proposal": _proposal(),
    }
    base.update(over)
    return wr.build_weekly_review(**base)


def test_the_assembled_review_reports_both_weeks_with_their_exact_dates():
    review = _review()

    assert review["state"] == "ready"
    assert review["reason_code"] is None
    assert review["schema_version"] == 1
    assert review["as_of_date"] == "2026-08-29"
    assert review["weeks"]["current_week"]["start"] == "2026-08-17"
    assert review["weeks"]["current_week"]["end"] == "2026-08-23"
    assert review["weeks"]["comparison_week"]["start"] == "2026-08-10"
    assert review["weeks"]["comparison_week"]["end"] == "2026-08-16"
    assert review["weeks"]["current_week"]["workouts"]["completed_sessions"] == 3
    assert review["weeks"]["comparison_week"]["workouts"]["completed_sessions"] == 2
    assert review["prior_cycle"]["evaluation"] == "observation_only"
    assert review["current_proposal"]["comparison"]["category"] == "increase_one"
    assert review["safety"]["state"] == "clear"
    assert "provenance" in review


def test_an_unrepresentable_review_is_explicitly_unavailable_rather_than_invented():
    review = wr.unavailable_review(as_of="0001-01-05", reason_code="window_unrepresentable")

    assert review["state"] == "unavailable"
    assert review["reason_code"] == "window_unrepresentable"
    assert review["weeks"] is None
    assert review["prior_cycle"] is None
    assert review["current_proposal"] is None
    assert review["schema_version"] == 1
    assert isinstance(review["summary"], str) and review["summary"]


def test_the_review_payload_is_json_safe_and_deterministic_by_construction():
    first = json.dumps(_review(), sort_keys=True, allow_nan=False)
    second = json.dumps(_review(), sort_keys=True, allow_nan=False)
    assert first == second
    assert "NaN" not in first and "Infinity" not in first


def test_no_assembled_state_ever_claims_a_recommendation_caused_a_result():
    variants = [
        _review(),
        _review(prior_cycle=_cycle(followthrough=None, has_followthrough_row=False)),
        _review(prior_cycle=_cycle(decision=_decision("reject"), followthrough=None,
                                   has_followthrough_row=False)),
        _review(current_proposal=_proposal(proposal_state="abstained",
                                           abstention_reasons=["readiness_pain_recent_week"])),
        _review(safety=wr.build_safety(
            [wr.summarize_readiness([_checkin("2026-08-18", pain_status="present")], window=WEEK)],
            nutrition_safety_status="concern")),
        wr.unavailable_review(as_of="0001-01-05", reason_code="window_unrepresentable"),
    ]
    for review in variants:
        blob = json.dumps(review).lower()
        for banned in ("worked", "failed", "effective", "helped", "caused", "proves",
                       "success", "on track because", "you should"):
            assert banned not in blob, banned


@pytest.mark.parametrize("loss,expected", [(-0.1, "Not losing"), (0, "Not losing"),
    (0.0001, "Slow"), (0.24999, "Slow"), (0.25, "On pace"),
    (1.0, "On pace"), (1.00001, "Fast, watch strength")])
def test_cut_review_band_edges(loss, expected):
    assert wr.cut_weight_verdict(loss) == expected
    assert wr.goal_weight_verdict(-loss, weight_direction="lose") == expected


@pytest.mark.parametrize("weights,food,missing", [(1, 6, "Log weight 2+ times next week"),
    (2, 3, "Log food on 4+ days")])
def test_cut_review_gaps_suppress_verdict(weights, food, missing):
    week = {"body_weight": {"observations": weights,
        "earliest": {"date": "2026-10-19", "weight_kg": 82},
        "latest": {"date": "2026-10-25", "weight_kg": 81.4}},
        "nutrition": {"known_days": food}}
    result = wr.summarize_cut_review(week, safety={"state": "clear"}, weight_direction="lose")
    assert missing in result["missing"]
    assert result["verdict"] is None


def test_cut_review_rate_and_safety():
    week = {"body_weight": {"observations": 2,
        "earliest": {"date": "2026-10-19", "weight_kg": 82},
        "latest": {"date": "2026-10-25", "weight_kg": 81.4}},
        "nutrition": {"known_days": 6}}
    result = wr.summarize_cut_review(week, safety={"state": "clear"}, weight_direction="lose")
    assert result["change_kg_per_week"] == pytest.approx(-0.7)
    assert result["verdict"] == "On pace"
    for safety in ({}, {"state": "abstained"}):
        assert wr.summarize_cut_review(week, safety=safety, weight_direction="lose")["verdict"] is None
    assert not wr.summarize_cut_review({}, safety={})["has_reviewed_week"]


def test_cut_review_goals_are_never_invented():
    window = {"start": "2026-10-19", "end": "2026-10-25"}
    # The seven day marks are part of the same guarantee: with no nutrition and
    # no saved goal every day is an explicit gap, never a zero and never a miss.
    unlogged = [{"date": day, "logged": False, "verified_protein_g": None, "status": "none"}
                for day in wr._review_dates(window)]
    for goals in ({}, None, {"calorie_target": 0, "protein_target_g": -1}):
        assert wr.summarize_cut_goals([], window=window, goals=goals) == {
            "calorie_target": None, "protein_target_g": None, "protein_goal_days": None,
            "days": unlogged}


@pytest.mark.parametrize("last,verdict", [(83.820001, "Slow"), (83.82, "On pace"),
    (83.28, "On pace"), (83.279999, "Fast, watch strength")])
def test_cut_review_observed_decimal_edges(last, verdict):
    # Six elapsed days at 84kg: 0.18kg = 0.25%/week; 0.72kg = 1%.
    week = {"body_weight": {"observations": 2,
        "earliest": {"date": "2026-10-19", "weight_kg": 84},
        "latest": {"date": "2026-10-25", "weight_kg": last}},
        "nutrition": {"known_days": 4}}
    assert wr.summarize_cut_review(week, safety={"state": "clear"},
                                   weight_direction="lose")["verdict"] == verdict


def test_cut_review_verified_protein_goal_boundary():
    window = {"start": "2026-10-19", "end": "2026-10-25"}
    days = [{"date": "2026-10-19", "calories": 2100, "protein_g": 150,
             "nutrient_knowledge": {"protein_g": {"value": 150, "known_count": 1,
                 "unknown_count": 0, "unverified_count": 0}}}]
    assert wr.summarize_cut_goals(days, window=window, goals={"protein_target_g": 150})["protein_goal_days"] == 1
    days[0]["nutrient_knowledge"]["protein_g"]["unverified_count"] = 1
    assert wr.summarize_cut_goals(days, window=window, goals={"protein_target_g": 150})["protein_goal_days"] == 0


def test_cut_review_food_logging_does_not_require_known_nutrients():
    week = {"nutrition": {"known_days": 0, "sources": [
        {"provenance": "diary_entries", "calories": "unknown", "protein": "unknown"}
        for _ in range(4)]}}
    result = wr.summarize_cut_review(week, safety={"state": "clear"})
    assert result["food_days"] == 4
    assert result["missing"] == ["Log weight 2+ times next week"]


# --------------------------------------------------------------------------- #
# Goal-aware weekly review: one review, judged against the goal actually set
# --------------------------------------------------------------------------- #

def _goal_week(last_kg, *, observations=2, food_days=6):
    """A week whose first and last weigh-ins sit exactly seven days apart."""
    return {"body_weight": {"observations": observations,
                            "earliest": {"date": "2026-10-19", "weight_kg": 80},
                            "latest": {"date": "2026-10-26", "weight_kg": last_kg}},
            "nutrition": {"known_days": food_days}}


@pytest.mark.parametrize("direction,last,verdict", [
    # 80 kg: 0.16 kg = 0.2 %/wk, 0.32 = 0.4 %, 0.4 = 0.5 %, 0.48 = 0.6 %,
    # 0.64 = 0.8 %, 0.96 = 1.2 %.
    ("lose", 79.84, "Slow"),
    ("lose", 79.52, "On pace"),
    ("lose", 79.04, "Fast, watch strength"),
    ("lose", 80.48, "Not losing"),
    ("gain", 80.16, "Gaining slowly"),
    ("gain", 80.32, "Gaining on pace"),
    ("gain", 80.64, "Gaining fast, watch fat gain"),
    ("gain", 79.52, "Not gaining"),
    ("maintain", 80.16, "Steady"),
    ("maintain", 80.4, "Drifting up"),
    ("maintain", 79.6, "Drifting down"),
    ("unknown", 79.52, None),
])
def test_goal_bands_judge_each_direction_below_inside_and_above(direction, last, verdict):
    result = wr.summarize_cut_review(_goal_week(last), safety={"state": "clear"},
                                     weight_direction=direction)
    assert result["verdict"] == verdict
    assert result["goal"] == direction
    assert result["goal_title"] == wr.GOAL_REVIEW_TITLES[direction]
    # The observed pace is reported for every goal, including an unanswered one.
    assert result["change_kg_per_week"] is not None
    assert result["change_pct_per_week"] is not None


@pytest.mark.parametrize("direction,boundaries", [
    # Inclusive band edges, chosen before any rounding.
    ("lose", {79.8: "On pace", 79.800001: "Slow", 79.2: "On pace", 79.199999: "Fast, watch strength"}),
    ("gain", {80.2: "Gaining on pace", 80.199999: "Gaining slowly",
              80.4: "Gaining on pace", 80.400001: "Gaining fast, watch fat gain"}),
    ("maintain", {80.2: "Steady", 80.200001: "Drifting up",
                  79.8: "Steady", 79.799999: "Drifting down"}),
])
def test_goal_band_edges_are_inclusive(direction, boundaries):
    for last, verdict in boundaries.items():
        result = wr.summarize_cut_review(_goal_week(last), safety={"state": "clear"},
                                         weight_direction=direction)
        assert result["verdict"] == verdict, (direction, last)


def test_unknown_goal_shows_pace_without_a_band_or_verdict():
    result = wr.summarize_cut_review(_goal_week(79.52), safety={"state": "clear"},
                                     weight_direction="unknown")
    assert (result["verdict"], result["verdict_status"], result["bands"]) == (None, None, None)
    assert result["goal_title"] == "Weekly Review"
    # An unanswered goal is the default: nothing here may assume a cut.
    assert wr.summarize_cut_review(_goal_week(79.52), safety={"state": "clear"})["goal"] == "unknown"
    # A stored value outside the vocabulary fails closed to unanswered.
    for bogus in ("recomp", "", None, 3):
        assert wr.summarize_cut_review(_goal_week(79.52), safety={"state": "clear"},
                                       weight_direction=bogus)["goal"] == "unknown"


@pytest.mark.parametrize("direction", ["lose", "gain", "maintain", "unknown"])
def test_missing_weight_data_invents_no_verdict_for_any_goal(direction):
    for week in (_goal_week(79.52, observations=1), _goal_week(79.52, food_days=3),
                 {"body_weight": {"observations": 2}, "nutrition": {"known_days": 6}},
                 {}):
        result = wr.summarize_cut_review(week, safety={"state": "clear"},
                                         weight_direction=direction)
        assert result["verdict"] is None
        assert result["verdict_status"] is None
        assert result["goal"] == direction
    # Safety abstention also suppresses the verdict, whatever the goal is.
    assert wr.summarize_cut_review(_goal_week(79.52), safety={"state": "abstained"},
                                   weight_direction=direction)["verdict"] is None


@pytest.mark.parametrize("direction,status", [
    ("lose", {"On pace": "met", "Slow": "watch", "Fast, watch strength": "watch",
              "Not losing": "watch"}),
    ("gain", {"Gaining on pace": "met", "Gaining slowly": "watch",
              "Gaining fast, watch fat gain": "watch", "Not gaining": "watch"}),
    ("maintain", {"Steady": "met", "Drifting up": "watch", "Drifting down": "watch"}),
])
def test_every_verdict_word_has_a_muted_status_and_is_never_alarmist(direction, status):
    for verdict, expected in status.items():
        assert wr._GOAL_VERDICT_STATUS[verdict] == expected
        assert verdict.lower() == verdict.lower().strip()
        for banned in ("bad", "fail", "wrong", "too fat", "danger", "alert"):
            assert banned not in verdict.lower(), verdict


def test_bands_are_published_once_and_quotable():
    # The published band is the signed weekly percent window a consumer may quote.
    assert wr.goal_review_band("lose") == {
        "direction": "lose", "unit": "percent_body_weight_per_week",
        "on_pace_min": -1.0, "on_pace_max": -0.25}
    assert wr.goal_review_band("gain")["on_pace_min"] == 0.25
    assert wr.goal_review_band("gain")["on_pace_max"] == 0.5
    assert wr.goal_review_band("maintain")["on_pace_min"] == -0.25
    assert wr.goal_review_band("unknown") is None
    # The Cut Review's original two positive loss thresholds are unchanged.
    assert wr.CUT_REVIEW_BANDS == (0.25, 1.0)
    assert set(wr.GOAL_REVIEW_BANDS) == set(wr.GOAL_REVIEW_TITLES)
    from app.coaching_profile import WEIGHT_DIRECTIONS
    assert set(wr.GOAL_REVIEW_BANDS) == set(WEIGHT_DIRECTIONS)


# --------------------------------------------------------------------------- #
# S12b: the numbers the visual review draws
# --------------------------------------------------------------------------- #

def _weighins(pairs):
    return [{"id": index + 1, "date": day, "weight_kg": weight}
            for index, (day, weight) in enumerate(pairs)]


def test_weight_series_keeps_gaps_and_the_highest_row_per_day():
    observations = _weighins([("2026-10-19", 80.0), ("2026-10-21", 79.9),
                              ("2026-10-21", 79.6), ("2026-10-25", 79.4)])
    series = wr.summarize_weight_series(observations, end="2026-10-25")
    assert [point["date"] for point in series] == ["2026-10-19", "2026-10-21", "2026-10-25"]
    # The later row for a date wins, exactly as summarize_body_weight picks it.
    assert series[1]["weight_kg"] == 79.6
    # The trailing mean only averages days that were actually recorded.
    assert series[0]["trend_kg"] == 80.0
    assert series[1]["trend_kg"] == round((80.0 + 79.6) / 2, 3)
    # Three decimals, not the review's usual one: this is only a y coordinate.
    assert series[2]["trend_kg"] == round((80.0 + 79.6 + 79.4) / 3, 3)


def test_weight_series_window_is_the_documented_number_of_weeks():
    days = [(date(2026, 10, 25) - timedelta(days=offset)).isoformat() for offset in range(70)]
    series = wr.summarize_weight_series(
        _weighins([(day, 80.0) for day in days]), end="2026-10-25")
    assert len(series) == wr.WEIGHT_CHART_WEEKS * 7
    assert series[0]["date"] == (date(2026, 10, 25)
                                 - timedelta(days=wr.WEIGHT_CHART_WEEKS * 7 - 1)).isoformat()
    assert series[-1]["date"] == "2026-10-25"


@pytest.mark.parametrize("value", [None, 0, -1, "80", float("nan"), float("inf")])
def test_weight_series_refuses_unusable_weights(value):
    assert wr.summarize_weight_series(
        [{"id": 1, "date": "2026-10-20", "weight_kg": value}], end="2026-10-25") == []


def test_cut_review_carries_the_chart_without_changing_any_existing_field():
    week = {"body_weight": {"observations": 2,
                            "earliest": {"date": "2026-10-19", "weight_kg": 80.0},
                            "latest": {"date": "2026-10-25", "weight_kg": 79.5}},
            "nutrition": {"known_days": 5}}
    series = wr.summarize_weight_series(
        _weighins([("2026-10-19", 80.0), ("2026-10-25", 79.5)]), end="2026-10-25")
    plain = wr.summarize_cut_review(week, safety={"state": "clear"}, weight_direction="lose")
    charted = wr.summarize_cut_review(week, safety={"state": "clear"},
                                      weight_direction="lose", weight_series=series)
    assert {key: value for key, value in charted.items() if key != "weight_chart"} == \
        {key: value for key, value in plain.items() if key != "weight_chart"}
    chart = charted["weight_chart"]
    assert chart["unit"] == "kg" and chart["weeks"] == wr.WEIGHT_CHART_WEEKS
    assert chart["trend_days"] == wr.WEIGHT_TREND_DAYS
    assert chart["points"] == series
    # The chart carries observations only: the goal band is quoted once, by
    # `bands`, on the percent-per-week axis it is expressed in.
    assert "band" not in chart
    assert charted["bands"] == wr.goal_review_band("lose")
    # No series at all is an empty chart, never an invented one.
    assert plain["weight_chart"] == {"unit": "kg", "weeks": wr.WEIGHT_CHART_WEEKS,
                                     "trend_days": wr.WEIGHT_TREND_DAYS,
                                     "points": []}


def test_food_day_marks_name_each_day_without_inventing_a_miss():
    window = {"start": "2026-10-19", "end": "2026-10-25"}
    days = [
        {"date": "2026-10-19", "source": "entries", "calories": 2200, "protein_g": 160,
         "nutrient_knowledge": {"calories": {"value": 2200, "known_count": 1, "unknown_count": 0, "unverified_count": 0},
                                "protein_g": {"value": 160, "known_count": 1, "unknown_count": 0, "unverified_count": 0}}},
        {"date": "2026-10-20", "source": "entries", "calories": 2200, "protein_g": 120,
         "nutrient_knowledge": {"calories": {"value": 2200, "known_count": 1, "unknown_count": 0, "unverified_count": 0},
                                "protein_g": {"value": 120, "known_count": 1, "unknown_count": 0, "unverified_count": 0}}},
        {"date": "2026-10-21", "source": "entries", "calories": 2200, "protein_g": 150,
         "nutrient_knowledge": {"calories": {"value": 2200, "known_count": 1, "unknown_count": 0, "unverified_count": 0},
                                "protein_g": {"value": None, "known_count": 0, "unknown_count": 1, "unverified_count": 0}}},
    ]
    marks = wr.summarize_cut_goals(days, window=window,
                                   goals={"protein_target_g": 150})["days"]
    assert [mark["status"] for mark in marks] == [
        "protein_met", "protein_under", "logged", "none", "none", "none", "none"]
    assert [mark["date"] for mark in marks] == wr._review_dates(window)
    # An unverified protein day is logged but makes no claim about the goal.
    assert marks[2]["logged"] is True and marks[2]["verified_protein_g"] is None
    # With no saved protein goal a logged day stays "logged": nothing is missed.
    without = wr.summarize_cut_goals(days, window=window, goals={})["days"]
    assert [mark["status"] for mark in without[:3]] == ["logged", "logged", "logged"]


def test_key_lift_series_is_one_point_per_trained_day():
    rows = [
        {"workout_id": 1, "date": "2026-10-12", "exercise": "Back Squat", "reps": 5, "weight_kg": 100},
        {"workout_id": 1, "date": "2026-10-12", "exercise": "Back Squat", "reps": 5, "weight_kg": 102.5},
        {"workout_id": 2, "date": "2026-10-20", "exercise": "Back Squat", "reps": 5, "weight_kg": 105},
        {"workout_id": 3, "date": "2026-10-23", "exercise": "Back Squat", "reps": 5, "weight_kg": 107.5},
        {"workout_id": 3, "date": "2026-10-23", "exercise": "Pull-up", "reps": 10, "weight_kg": None},
    ]
    lifts = wr.summarize_key_lifts(rows, window={"start": "2026-10-19", "end": "2026-10-25"})
    squat = next(lift for lift in lifts if lift["exercise"] == "Back Squat")
    assert [point["date"] for point in squat["series"]] == [
        "2026-10-12", "2026-10-20", "2026-10-23"]
    # The best set of the day, and whether the day is inside the reviewed week.
    assert [point["in_week"] for point in squat["series"]] == [False, True, True]
    assert squat["series"][0]["value"] == squat["previous_best"]["e1rm_kg"]
    assert squat["series"][-1]["value"] == squat["best"]["e1rm_kg"]
    # A bodyweight lift is compared, and plotted, in reps.
    pullup = next(lift for lift in lifts if lift["exercise"] == "Pull-up")
    assert pullup["metric"] == "reps"
    assert pullup["series"] == [{"date": "2026-10-23", "value": 10.0, "in_week": True}]


def test_a_week_without_a_verdict_still_charts_the_weigh_ins_it_has():
    """Fewer than two weigh-ins in the week: no verdict, but the shape stays."""
    week = {"body_weight": {"observations": 1,
                            "earliest": {"date": "2026-10-19", "weight_kg": 80.0},
                            "latest": {"date": "2026-10-19", "weight_kg": 80.0}},
            "nutrition": {"known_days": 5}}
    series = wr.summarize_weight_series(
        _weighins([("2026-10-12", 81.0), ("2026-10-19", 80.0)]), end="2026-10-25")
    cut = wr.summarize_cut_review(week, safety={"state": "clear"},
                                  weight_direction="lose", weight_series=series)
    assert cut["verdict"] is None
    assert len(cut["weight_chart"]["points"]) == 2


# --------------------------------------------------------------------------- #
# The owner's own target rate and goal weight (S13)
# --------------------------------------------------------------------------- #

def _own_target_week(first_kg, last_kg, *, days=6, food_days=6):
    return {
        "body_weight": {
            "observations": 4,
            "earliest": {"date": "2026-10-19", "weight_kg": first_kg},
            "latest": {"date": (date(2026, 10, 19) + timedelta(days=days)).isoformat(),
                       "weight_kg": last_kg},
        },
        "nutrition": {"known_days": food_days},
    }


def test_an_own_target_band_is_the_rate_plus_or_minus_one_documented_tolerance():
    assert wr.TARGET_RATE_TOLERANCE_KG_PER_WEEK == 0.1
    assert wr.target_rate_band(0.2) == (0.1, 0.3)
    assert wr.target_rate_band(-0.5) == (-0.6, -0.4)
    assert wr.target_rate_band(0) == (-0.1, 0.1)
    # No own rate is not a rate of zero.
    assert wr.target_rate_band(None) is None
    assert wr.target_rate_band("0.2") is None
    assert wr.target_rate_band(float("nan")) is None


@pytest.mark.parametrize("rate,verdict,status", [
    (0.09, "Slower than your target pace", "watch"),
    (0.10, "On your target pace", "met"),      # exactly on the lower edge
    (0.20, "On your target pace", "met"),
    (0.30, "On your target pace", "met"),      # exactly on the upper edge
    (0.31, "Faster than your target pace", "watch"),
    (-0.4, "Slower than your target pace", "watch"),
])
def test_an_own_target_is_judged_in_kilograms_against_its_own_edges(rate, verdict, status):
    assert wr.target_rate_verdict(rate, target_rate_kg_per_week=0.2) == verdict
    assert wr._GOAL_VERDICT_STATUS[verdict] == status


@pytest.mark.parametrize("rate,verdict", [
    # A cut target is negative, so beating it sits *below* the band and has to
    # be named "faster", not "below" (visual review p56/p58, S24 / B11).
    (-0.8, "Faster than your target pace"),
    (-0.5, "On your target pace"),
    (-0.2, "Slower than your target pace"),
    (0.4, "Slower than your target pace"),
])
def test_a_cut_beating_its_own_target_reads_as_faster_not_below(rate, verdict):
    assert wr.target_rate_verdict(rate, target_rate_kg_per_week=-0.5) == verdict
    assert wr._GOAL_VERDICT_STATUS[verdict] == ("met" if "On your" in verdict else "watch")


@pytest.mark.parametrize("rate,verdict", [
    # A target of exactly zero has no direction to be faster than, so the
    # signed words are the only truthful ones left.
    (-0.3, "Below your target pace"),
    (0.0, "On your target pace"),
    (0.3, "Above your target pace"),
])
def test_a_zero_target_keeps_the_signed_words(rate, verdict):
    assert wr.target_rate_verdict(rate, target_rate_kg_per_week=0) == verdict
    assert wr._GOAL_VERDICT_STATUS[verdict] == ("met" if "On your" in verdict else "watch")


def test_no_own_rate_and_no_observed_rate_both_refuse_to_judge():
    assert wr.target_rate_verdict(0.2, target_rate_kg_per_week=None) is None
    assert wr.target_rate_verdict(None, target_rate_kg_per_week=0.2) is None


def test_the_own_target_band_outranks_the_goal_band_and_names_its_source():
    # 71.0 to 71.6 over six days is 0.7 kg a week: above a +0.2 target, but
    # still inside the generic lean-bulk percent window would be a different
    # answer, so the source has to be visible.
    week = _own_target_week(71.0, 71.6)
    own = wr.summarize_cut_review(week, safety={"state": "clear"},
                                  weight_direction="gain",
                                  target_rate_kg_per_week=0.2)
    assert own["verdict"] == "Faster than your target pace"
    assert own["verdict_status"] == "watch"
    assert own["band_position"] == "above"
    assert own["target_rate_kg_per_week"] == 0.2
    bands = own["bands"]
    assert bands["source"] == "target_rate"
    assert (bands["on_pace_min_kg"], bands["on_pace_max_kg"]) == (0.1, 0.3)
    assert bands["tolerance_kg_per_week"] == 0.1
    assert bands["reference_weight_kg"] == 71.0
    # The percent edges are projected from the same first weigh-in the percent
    # itself is measured against, so the rail and the verdict cannot disagree.
    assert bands["on_pace_min"] == pytest.approx(0.1 / 71.0 * 100)
    assert bands["on_pace_max"] == pytest.approx(0.3 / 71.0 * 100)
    # Same week, no own rate: the published goal band and its words return.
    generic = wr.summarize_cut_review(week, safety={"state": "clear"},
                                      weight_direction="gain")
    assert generic["bands"] == wr.goal_review_band("gain")
    assert "source" not in generic["bands"]
    assert generic["verdict"] == "Gaining fast, watch fat gain"
    assert generic["target_rate_kg_per_week"] is None


def test_an_own_rate_with_no_measurable_week_quotes_kilograms_and_no_percent():
    band = wr.review_band("gain", target_rate_kg_per_week=0.2, reference_weight_kg=None)
    assert (band["on_pace_min"], band["on_pace_max"]) == (None, None)
    assert (band["on_pace_min_kg"], band["on_pace_max_kg"]) == (0.1, 0.3)
    assert band["reference_weight_kg"] is None


@pytest.mark.parametrize("value,band,position", [
    (0.2, (0.1, 0.3), "in"),
    (0.1, (0.1, 0.3), "in"),
    (0.05, (0.1, 0.3), "below"),
    (0.4, (0.1, 0.3), "above"),
    (-0.5, (-1.0, -0.25), "in"),
    (0.0, (-1.0, -0.25), "above"),
    (None, (0.1, 0.3), None),
    (0.2, None, None),
])
def test_band_position_is_one_signed_comparison_in_one_place(value, band, position):
    assert wr.band_position(value, band) == position


def test_the_goal_weight_estimate_is_this_weeks_arithmetic_and_nothing_more():
    progress = wr.goal_weight_progress(75.0, current_weight_kg=71.7, rate_kg_per_week=0.2)
    assert progress["state"] == "estimated"
    assert progress["remaining_kg"] == pytest.approx(3.3)
    # 3.3 / 0.2 = 16.5 weeks; a part week still counts as a week.
    assert progress["weeks"] == 17
    assert progress["reason"] is None


@pytest.mark.parametrize("rate,reason", [
    (0.0, "pace_near_zero"),
    (0.01, "pace_near_zero"),
    (None, "pace_near_zero"),
    (-0.3, "wrong_direction"),
])
def test_a_flat_or_wrong_way_pace_refuses_an_estimate_instead_of_inventing_one(rate, reason):
    progress = wr.goal_weight_progress(75.0, current_weight_kg=71.7, rate_kg_per_week=rate)
    assert progress["state"] == "no_estimate"
    assert progress["reason"] == reason
    assert progress["weeks"] is None


def test_a_reached_goal_and_an_unmeasured_week_are_both_explicit():
    assert wr.goal_weight_progress(75.0, current_weight_kg=75.05,
                                   rate_kg_per_week=0.2)["state"] == "reached"
    unmeasured = wr.goal_weight_progress(75.0, current_weight_kg=None, rate_kg_per_week=None)
    assert (unmeasured["state"], unmeasured["reason"]) == ("no_estimate", "no_weight")
    assert unmeasured["remaining_kg"] is None
    # No goal weight at all means no block, never a zero.
    assert wr.goal_weight_progress(None, current_weight_kg=71.7, rate_kg_per_week=0.2) is None
    assert wr.goal_weight_progress(0, current_weight_kg=71.7, rate_kg_per_week=0.2) is None


def test_a_losing_owner_counts_down_to_a_lower_goal_weight():
    progress = wr.goal_weight_progress(70.0, current_weight_kg=74.0, rate_kg_per_week=-0.5)
    assert (progress["state"], progress["weeks"]) == ("estimated", 8)
    assert progress["remaining_kg"] == -4.0


def test_the_goal_weight_block_rides_along_without_touching_a_verdict():
    # Seven elapsed days, so the observed rate is exactly the 0.2 kg gained.
    week = _own_target_week(71.0, 71.2, days=7)
    with_goal = wr.summarize_cut_review(week, safety={"state": "clear"},
                                        weight_direction="gain",
                                        target_rate_kg_per_week=0.2,
                                        goal_weight_kg=75.0)
    without = wr.summarize_cut_review(week, safety={"state": "clear"},
                                      weight_direction="gain",
                                      target_rate_kg_per_week=0.2)
    assert with_goal["verdict"] == without["verdict"] == "On your target pace"
    assert without["goal_weight"] is None
    assert with_goal["goal_weight"]["goal_weight_kg"] == 75.0
    # Measured from the latest weigh-in, at the week's own pace.
    assert with_goal["goal_weight"]["current_weight_kg"] == 71.2
    assert with_goal["goal_weight"]["state"] == "estimated"


def test_the_suggestion_and_last_decision_keys_are_always_present_and_default_empty():
    review = _review()
    assert review["cut_review"]["suggestion"] is None
    assert review["cut_review"]["last_decision"] is None
    # Joined by the API from stored decisions; the assembler only carries them.
    carried = _review(suggestion={"kind": "no_change"},
                      last_decision={"summary": "Last week: no change"})
    assert carried["cut_review"]["suggestion"] == {"kind": "no_change"}
    assert carried["cut_review"]["last_decision"] == {"summary": "Last week: no change"}
