"""One definition of "today" for the whole application.

The server runs in UTC, so a naive ``date.today()`` rolls over at 17:00 local
time. Every date this app reasons about — a logged day, a goal's start, a
"future date" refusal — is a calendar day in the owner's own timezone, so it
must be derived from that zone and nowhere else.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "America/Vancouver"


def app_timezone_name() -> str:
    return os.environ.get("HEALTH_OS_TIMEZONE") or DEFAULT_TIMEZONE


def app_timezone():
    """The configured zone, or UTC when the host carries no tz database.

    Falling back is deliberate: a missing zoneinfo must degrade to the old
    behaviour rather than make every dated read raise.
    """
    try:
        return ZoneInfo(app_timezone_name())
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def server_now() -> datetime:
    return datetime.now(app_timezone())


def server_today() -> date:
    """The current calendar day where the owner lives."""
    return server_now().date()
