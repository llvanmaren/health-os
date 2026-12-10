"""Goals apply from the local day they were saved, not the UTC day.

The database and credentials come from ``tests/conftest.py``: ``app.db`` binds
``DB_PATH`` at import time, so a module-level override here would be dead code.
Every test leaves the shared settings row as it found it.
"""
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import main
from app.clock import server_today
from app.db import connect, init_db
from app.main import app

GOALS = {"calorie_target": 2800, "protein_target_g": 180, "fat_g": 80}


def _store_goals(goals: dict, *, updated_at: str) -> None:
    init_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (json.dumps(goals), updated_at),
        )


def _stored_goals() -> dict:
    with connect() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = 'goals'").fetchone()
    return json.loads(row["value"])


@pytest.fixture(autouse=True)
def no_leftover_goals():
    """Keep the one shared settings row out of every other test module."""
    with connect() as conn:
        before = conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'goals'").fetchone()
        saved = (before["value"], before["updated_at"]) if before else None
    yield
    with connect() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = 'goals'")
        if saved:
            conn.execute(
                "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, ?)", saved
            )


@pytest.fixture
def client():
    with TestClient(app) as instance:
        login = instance.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200
        instance.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        yield instance


def _targets(client, day: date) -> dict:
    response = client.get("/api/coaching/daily-nutrition", params={"date": day.isoformat()})
    assert response.status_code == 200, response.text
    return response.json()["guidance"]["evidence"]["targets"]


# --------------------------------------------------------------------------
# The reported defect: an evening save with a UTC timestamp a day ahead
# --------------------------------------------------------------------------

def test_an_evening_save_still_applies_to_the_same_local_day(client):
    """19:00 in Vancouver is already tomorrow in UTC; the targets must not vanish."""
    today = server_today()
    tomorrow_utc = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(sep=" ")
    _store_goals({**GOALS, "effective_date": today.isoformat()}, updated_at=tomorrow_utc)

    assert _targets(client, today)["calories"] == 2800


def test_goals_saved_before_this_field_existed_are_always_effective(client):
    """The one existing settings row carries no start date, so it must not be hidden."""
    tomorrow_utc = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(sep=" ")
    _store_goals(GOALS, updated_at=tomorrow_utc)
    today = server_today()

    assert _targets(client, today)["calories"] == 2800
    assert _targets(client, today - timedelta(days=30))["calories"] == 2800


def test_a_goal_that_starts_tomorrow_is_not_quoted_today(client):
    """A backdated read must never cite a target that did not exist yet."""
    today = server_today()
    _store_goals(
        {**GOALS, "effective_date": (today + timedelta(days=1)).isoformat()},
        updated_at=(datetime.now(timezone.utc) - timedelta(days=5)).isoformat(sep=" "),
    )

    assert _targets(client, today)["calories"] is None


def test_a_goal_is_not_quoted_for_days_before_it_was_set(client):
    today = server_today()
    _store_goals({**GOALS, "effective_date": today.isoformat()}, updated_at="2000-01-01 00:00:00")

    assert _targets(client, today)["calories"] == 2800
    assert _targets(client, today - timedelta(days=1))["calories"] is None


# --------------------------------------------------------------------------
# The write path stamps the local day
# --------------------------------------------------------------------------

def test_saving_goals_stamps_todays_local_date(client):
    response = client.put("/api/goals", json={"calorie_target": 2500, "protein_target_g": 170})

    assert response.status_code == 200, response.text
    assert _stored_goals()["effective_date"] == server_today().isoformat()


def test_saving_goals_uses_the_local_day_even_when_utc_has_rolled_over(client, monkeypatch):
    """Proves the stamp comes from server_today(), not from the UTC clock."""
    monkeypatch.setattr(main, "server_today", lambda: date(2026, 10, 31))

    assert client.put("/api/goals", json={"calorie_target": 2500}).status_code == 200
    assert _stored_goals()["effective_date"] == "2026-10-31"


def test_the_effective_date_is_not_part_of_the_goals_payload(client):
    """GET /api/goals keeps its shape; the start date is storage, not a target."""
    client.put("/api/goals", json={"calorie_target": 2500})
    goals = client.get("/api/goals").json()["goals"]

    assert "effective_date" not in goals
    assert goals["calorie_target"] == 2500


# --------------------------------------------------------------------------
# The shared helper, directly
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "effective,day,applies",
    [
        (None, "2026-01-01", True),
        ("2026-10-31", "2026-10-31", True),
        ("2026-10-31", "2026-11-01", True),
        ("2026-10-31", "2026-10-30", False),
        ("", "2026-10-31", True),
        (12345, "2026-10-31", True),
    ],
)
def test_goals_in_effect_gates_only_on_the_stored_start_date(effective, day, applies):
    stored = dict(GOALS)
    if effective is not None:
        stored["effective_date"] = effective
    row = {"value": json.dumps(stored), "updated_at": "2030-01-01 00:00:00"}

    result = main.goals_in_effect(row, day)

    assert (result is not None and result["calorie_target"] == 2800) == applies


def test_goals_in_effect_tolerates_a_missing_or_corrupt_row():
    assert main.goals_in_effect(None, "2026-10-31") is None
    assert main.goals_in_effect({"value": "{not json", "updated_at": ""}, "2026-10-31") is None
    assert main.goals_in_effect({"value": "[]", "updated_at": ""}, "2026-10-31") is None
