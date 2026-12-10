"""Pure, side-effect-free 12-week training-activity calendar aggregation (issue #41 v52 correction).

Owner feedback on v51 ("Currently it's showing as if I train every day, which
is not very useful") traced to a UI-level design flaw, not a data-truthfulness
bug: the training visualization only ever received the latest eight workout
rows from GET /api/history, so a sparse training history was rendered as
though those were the only days that mattered, with every gap between them
invisible. A calendar view needs the opposite property from a recent-log
list: every day in a fixed period must be representable, including the days
with zero sessions.

Architecture decision (see .brain/handoff.md for the full note): rather than
raising GET /api/history's limit and inferring a calendar from a larger but
still-bounded recent-record fetch, this adds one narrowly bounded read-only
endpoint whose window is exactly the 12 calendar weeks (84 days, Monday to
Sunday) ending in the week containing the requested/local date. This keeps
the Recent-logs display cap (limit=8) and the calendar window as two
independent, separately truthful contracts instead of overloading one bounded
fetch to serve both purposes.

Nothing here connects to SQLite, writes, or calls external services. All
input is passed in from already-read data; output is a plain dict.
"""
from __future__ import annotations

from datetime import date, timedelta

WEEKS = 12
WINDOW_DAYS = WEEKS * 7


def calendar_window(as_of: date) -> tuple[date, date]:
    """Return (start_date, end_date): the Monday-Sunday 12-week window ending
    in the calendar week that contains as_of.

    Raises OverflowError (not a wraparound) if either boundary is not
    representable as a date, mirroring app.coaching_eligibility.build_windows.
    """
    week_end = as_of + timedelta(days=6 - as_of.weekday())
    week_start = week_end - timedelta(days=WINDOW_DAYS - 1)
    return week_start, week_end


def build_activity_calendar(workout_dates: list, as_of: date) -> dict:
    """Aggregate raw workout date strings into a truthful 12-week calendar.

    workout_dates: ISO date strings, one entry per logged workout/session.
    Same-day duplicates are counted, never merged. Malformed or
    calendar-impossible strings, and any date outside the computed window,
    are silently ignored -- the caller (a bounded SQL query) should already
    exclude them, but this stays defensive so it is safe to call with
    arbitrary input.
    as_of: the caller-resolved "today" (server-local or explicit ?date=,
    already validated by the FastAPI route). Days after as_of are always
    reported with sessions forced to 0 and future=True, even if the input
    somehow contained one (clock skew, test data) -- a calendar must never
    show a color on a day that has not happened yet.
    """
    start_date, end_date = calendar_window(as_of)

    counts: dict[str, int] = {}
    for raw in workout_dates:
        if not isinstance(raw, str):
            continue
        try:
            parsed = date.fromisoformat(raw)
        except ValueError:
            continue
        if parsed < start_date or parsed > end_date:
            continue
        iso = parsed.isoformat()
        counts[iso] = counts.get(iso, 0) + 1

    days = []
    total_sessions = 0
    logged_day_count = 0
    cursor = start_date
    while cursor <= end_date:
        iso = cursor.isoformat()
        is_future = cursor > as_of
        sessions = 0 if is_future else counts.get(iso, 0)
        if sessions:
            total_sessions += sessions
            logged_day_count += 1
        days.append({"date": iso, "sessions": sessions, "future": is_future})
        cursor += timedelta(days=1)

    return {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "as_of": as_of.isoformat(),
        "weeks": WEEKS,
        "days": days,
        "total_sessions": total_sessions,
        "logged_day_count": logged_day_count,
    }
