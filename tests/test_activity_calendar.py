"""Pure, side-effect-free 12-week training-activity calendar aggregation (issue #41 v52 correction).

Owner feedback on v51: the Trends training view showed only the latest eight
workout records as if the user trains every day. This module answers a
different, truthful question: "for each day in a fixed 12-week window ending
today, how many sessions were actually logged?" It never infers, smooths, or
extrapolates -- days without a logged workout are reported as zero sessions,
not omitted or guessed.

Layer 1 (this file): pure calendar-window arithmetic and aggregation over
app.activity_calendar. Layer 2: tests/test_api_activity_calendar.py exercises
the authenticated read-only endpoint built on top of it.
"""
from __future__ import annotations

from datetime import date

import pytest

from app import activity_calendar as ac


def test_window_is_twelve_weeks_ending_on_the_sunday_of_the_as_of_week():
    # 2026-08-27 is a Thursday.
    window = ac.calendar_window(date(2026, 8, 27))
    assert window == (date(2026, 6, 8), date(2026, 8, 30))


def test_window_start_is_always_a_monday_and_end_is_always_a_sunday():
    for d in (date(2026, 1, 1), date(2026, 3, 15), date(2026, 12, 31)):
        start, end = ac.calendar_window(d)
        assert start.weekday() == 0
        assert end.weekday() == 6


def test_window_spans_exactly_84_days():
    start, end = ac.calendar_window(date(2026, 8, 27))
    assert (end - start).days == 83


def test_extreme_dates_raise_overflow_rather_than_wrapping():
    with pytest.raises(OverflowError):
        ac.calendar_window(date.min)
    with pytest.raises(OverflowError):
        ac.calendar_window(date.max)


def test_empty_workout_dates_produce_a_fully_neutral_truthful_grid():
    result = ac.build_activity_calendar([], date(2026, 8, 27))
    assert result["total_sessions"] == 0
    assert result["logged_day_count"] == 0
    assert len(result["days"]) == 84
    assert all(day["sessions"] == 0 for day in result["days"])
    # 2026-08-27 is a Thursday, so the window's final Fri/Sat/Sun (Aug 28-30)
    # have not happened yet and must be explicitly marked future.
    future_dates = {day["date"] for day in result["days"] if day["future"]}
    assert future_dates == {"2026-08-28", "2026-08-29", "2026-08-30"}


def test_every_day_in_the_window_is_represented_even_with_gaps():
    # Only two logged days across a sparse window; every other day must still
    # appear explicitly as a truthful zero, never omitted.
    result = ac.build_activity_calendar(["2026-06-10", "2026-07-04"], date(2026, 8, 27))
    dates = [day["date"] for day in result["days"]]
    assert dates[0] == "2026-06-08"
    assert dates[-1] == "2026-08-30"
    assert len(dates) == len(set(dates)) == 84
    by_date = {day["date"]: day["sessions"] for day in result["days"]}
    assert by_date["2026-06-10"] == 1
    assert by_date["2026-07-04"] == 1
    non_zero = [d for d, s in by_date.items() if s > 0]
    assert sorted(non_zero) == ["2026-06-10", "2026-07-04"]


def test_same_day_multiple_sessions_are_counted_truthfully_not_merged():
    result = ac.build_activity_calendar(
        ["2026-08-20", "2026-08-20", "2026-08-20"], date(2026, 8, 27)
    )
    by_date = {day["date"]: day["sessions"] for day in result["days"]}
    assert by_date["2026-08-20"] == 3
    assert result["total_sessions"] == 3
    assert result["logged_day_count"] == 1


def test_future_days_are_marked_and_forced_to_zero_sessions_even_if_data_present():
    as_of = date(2026, 8, 27)
    # A date after as_of should never happen from the bounded SQL query, but
    # the pure aggregator stays defensive and never trusts it.
    result = ac.build_activity_calendar(["2026-08-29"], as_of)
    future_day = next(d for d in result["days"] if d["date"] == "2026-08-29")
    assert future_day["future"] is True
    assert future_day["sessions"] == 0
    assert result["total_sessions"] == 0
    past_day = next(d for d in result["days"] if d["date"] == "2026-08-27")
    assert past_day["future"] is False


def test_dates_outside_the_window_are_ignored_defensively():
    result = ac.build_activity_calendar(["2020-01-01", "2026-08-20"], date(2026, 8, 27))
    assert result["total_sessions"] == 1
    by_date = {day["date"]: day["sessions"] for day in result["days"]}
    assert by_date["2026-08-20"] == 1


def test_malformed_date_strings_are_ignored_not_raised():
    result = ac.build_activity_calendar(
        [None, "", "not-a-date", "2026-02-30", "2026-13-01", "2026-08-20"],
        date(2026, 8, 27),
    )
    assert result["total_sessions"] == 1


def test_result_carries_exact_period_and_totals():
    result = ac.build_activity_calendar(["2026-08-20", "2026-08-20"], date(2026, 8, 27))
    assert result["start_date"] == "2026-06-08"
    assert result["end_date"] == "2026-08-30"
    assert result["as_of"] == "2026-08-27"
    assert result["weeks"] == 12
    assert result["total_sessions"] == 2
    assert result["logged_day_count"] == 1
