"""Endpoint tests: GET /api/activity-calendar (issue #41 v52 correction).

Strictly read-only, authenticated, no-store/private, bounded to the 12-week
window computed by app.activity_calendar (see that module's docstring for the
architecture decision). Uses far-future/isolated dates so this suite does not
depend on or pollute other tests' workout rows.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app.main import app
from app.db import connect
from app import activity_calendar as ac
from test_api import auth_headers, client
from app.clock import server_today


def _post_workout(as_of_date: str, headers: dict) -> None:
    response = client.post(
        "/api/workouts",
        json={
            "date": as_of_date,
            "title": f"Calendar test {uuid.uuid4().hex[:6]}",
            "sets": [{"exercise": "Bench", "set_index": 1, "reps": 5, "weight_kg": 60}],
        },
        headers=headers,
    )
    assert response.status_code == 200


def test_requires_authentication():
    anon = TestClient(app)
    response = anon.get("/api/activity-calendar?date=2099-03-01")
    assert response.status_code == 401
    assert response.headers.get("cache-control") == "no-store, private"


def test_authenticated_response_is_private_no_store():
    headers = auth_headers()
    response = client.get("/api/activity-calendar?date=2099-03-01", headers=headers)
    assert response.status_code == 200
    cache_control = response.headers.get("cache-control", "")
    assert "no-store" in cache_control
    assert "private" in cache_control


def test_window_matches_the_pure_calendar_module():
    headers = auth_headers()
    as_of = date(2099, 3, 5)  # Thursday, isolated far-future anchor
    response = client.get(f"/api/activity-calendar?date={as_of.isoformat()}", headers=headers)
    assert response.status_code == 200
    data = response.json()
    start, end = ac.calendar_window(as_of)
    assert data["start_date"] == start.isoformat()
    assert data["end_date"] == end.isoformat()
    assert data["as_of"] == as_of.isoformat()
    assert data["weeks"] == 12
    assert len(data["days"]) == 84


def test_defaults_to_server_local_date_when_date_is_omitted():
    headers = auth_headers()
    response = client.get("/api/activity-calendar", headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["as_of"] == server_today().isoformat()


def test_malformed_date_query_param_is_rejected():
    headers = auth_headers()
    response = client.get("/api/activity-calendar?date=not-a-date", headers=headers)
    assert response.status_code == 422


def test_extreme_date_returns_422_not_500():
    headers = auth_headers()
    response = client.get("/api/activity-calendar?date=0001-01-01", headers=headers)
    assert response.status_code == 422


def test_same_day_multiple_sessions_counted_truthfully_within_the_window():
    headers = auth_headers()
    as_of = date(2099, 6, 10)
    workout_date = (as_of - timedelta(days=3)).isoformat()
    _post_workout(workout_date, headers)
    _post_workout(workout_date, headers)

    response = client.get(f"/api/activity-calendar?date={as_of.isoformat()}", headers=headers)
    assert response.status_code == 200
    data = response.json()
    day = next(d for d in data["days"] if d["date"] == workout_date)
    assert day["sessions"] == 2
    assert day["future"] is False
    assert data["total_sessions"] >= 2


def test_workouts_outside_the_twelve_week_window_are_not_counted():
    headers = auth_headers()
    as_of = date(2099, 9, 1)
    far_past = (as_of - timedelta(days=400)).isoformat()
    _post_workout(far_past, headers)

    response = client.get(f"/api/activity-calendar?date={as_of.isoformat()}", headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert all(d["date"] != far_past for d in data["days"])


def test_future_workout_rows_within_the_window_are_reported_as_zero_and_future():
    headers = auth_headers()
    as_of = date(2099, 11, 5)
    future_in_window = (as_of + timedelta(days=2)).isoformat()
    _post_workout(future_in_window, headers)

    response = client.get(f"/api/activity-calendar?date={as_of.isoformat()}", headers=headers)
    assert response.status_code == 200
    data = response.json()
    day = next(d for d in data["days"] if d["date"] == future_in_window)
    assert day["future"] is True
    assert day["sessions"] == 0


def test_endpoint_is_strictly_read_only():
    tables = [
        "app_settings", "nutrition_days", "nutrition_entries", "workouts",
        "workout_sets", "body_metrics",
    ]

    def _counts(conn):
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}

    headers = auth_headers()
    with connect() as conn:
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
        before = _counts(conn)

    for _ in range(3):
        response = client.get("/api/activity-calendar?date=2099-03-01", headers=headers)
        assert response.status_code == 200

    with connect() as conn:
        schema_after = conn.execute("PRAGMA schema_version").fetchone()[0]
        after = _counts(conn)

    assert schema_before == schema_after
    assert before == after


def test_does_not_depend_on_the_recent_logs_display_cap():
    # Prove the architecture decision holds: log more than 8 workouts spread
    # across the 12-week window and confirm the calendar still reports every
    # one of them, unlike GET /api/history?limit=8 which would truncate.
    headers = auth_headers()
    as_of = date(2099, 12, 20)
    dates = [(as_of - timedelta(days=7 * i)).isoformat() for i in range(10)]
    for d in dates:
        _post_workout(d, headers)

    response = client.get(f"/api/activity-calendar?date={as_of.isoformat()}", headers=headers)
    assert response.status_code == 200
    data = response.json()
    by_date = {d["date"]: d["sessions"] for d in data["days"]}
    for d in dates:
        assert by_date.get(d) == 1, f"{d} missing from the 12-week calendar despite being within the window"
    # >= rather than == : other tests in this isolated far-future range may
    # also land inside this 12-week window without colliding on these exact
    # weekly-spaced dates. The point under test is that none of the 10 are
    # dropped, not that the window contains nothing else.
    assert data["total_sessions"] >= 10
    assert data["logged_day_count"] >= 10

    history_response = client.get("/api/history?limit=8", headers=headers)
    assert history_response.status_code == 200
    assert len(history_response.json()["workouts"]) <= 8
