"""One shared definition of today, in the owner's timezone rather than UTC."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app import clock


def test_the_default_zone_is_where_the_owner_lives(monkeypatch):
    monkeypatch.delenv("HEALTH_OS_TIMEZONE", raising=False)

    assert clock.DEFAULT_TIMEZONE == "America/Vancouver"
    assert clock.app_timezone_name() == "America/Vancouver"


def test_the_zone_is_configurable(monkeypatch):
    monkeypatch.setenv("HEALTH_OS_TIMEZONE", "Europe/Zurich")

    assert clock.app_timezone_name() == "Europe/Zurich"
    assert clock.app_timezone() == ZoneInfo("Europe/Zurich")


def test_an_unknown_zone_degrades_to_utc_instead_of_raising(monkeypatch):
    """A missing tz database must not make every dated read fail."""
    monkeypatch.setenv("HEALTH_OS_TIMEZONE", "Mars/Olympus_Mons")

    assert clock.app_timezone() is timezone.utc
    assert isinstance(clock.server_today(), date)


def test_server_now_is_in_the_configured_zone():
    now = clock.server_now()

    assert now.tzinfo is not None
    assert now.utcoffset() == datetime.now(ZoneInfo(clock.app_timezone_name())).utcoffset()


def test_server_today_is_the_local_day_after_utc_has_rolled_over(monkeypatch):
    """19:00 on 31 Oct in Vancouver is 02:00 on 1 Nov in UTC."""
    evening = datetime(2026, 10, 31, 19, 0, tzinfo=ZoneInfo("America/Vancouver"))
    assert evening.astimezone(timezone.utc).date() == date(2026, 11, 1)
    monkeypatch.setattr(clock, "server_now", lambda: evening)

    assert clock.server_today() == date(2026, 10, 31)


@pytest.mark.parametrize("zone,expected", [("Pacific/Kiritimati", 14), ("Pacific/Niue", -11)])
def test_the_zone_actually_shifts_the_reported_day(monkeypatch, zone, expected):
    """A real offset is applied, not merely read back from the environment."""
    monkeypatch.setenv("HEALTH_OS_TIMEZONE", zone)
    instant = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)

    local = instant.astimezone(clock.app_timezone())

    assert local.utcoffset().total_seconds() / 3600 == expected
    assert local.date() == (date(2026, 11, 1) if expected > 11 else date(2026, 10, 31))


# --------------------------------------------------------------------------
# The endpoints that default to "today" read this one definition
# --------------------------------------------------------------------------

def test_endpoints_defaulting_to_today_follow_server_today(monkeypatch):
    """Proves the wiring, not just the helper: no route keeps its own clock.

    Runs against the shared temporary database from ``tests/conftest.py``; the
    assertions are about which day each route reports, not about its contents.
    """
    from fastapi.testclient import TestClient

    from app import main

    pinned = date(2026, 3, 14)
    monkeypatch.setattr(main, "server_today", lambda: pinned)
    with TestClient(main.app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200
        calendar = client.get("/api/activity-calendar")
        status = client.get("/api/status")
        plan = client.get("/api/today/plan")

    assert calendar.json()["as_of"] == pinned.isoformat()
    assert status.json()["today"] == pinned.isoformat()
    assert plan.json()["date"] == pinned.isoformat()
