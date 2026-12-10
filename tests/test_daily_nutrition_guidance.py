"""Synthetic, server-only daily nutrition guidance contract."""
import json

import pytest
from fastapi.testclient import TestClient

from app import auth, main, nutrition_knowledge as nk
from app.daily_nutrition_guidance import build_guidance
from app.db import connect
from app.main import app
from test_api import auth_headers, client

URL = "/api/coaching/daily-nutrition"


@pytest.fixture(autouse=True)
def restore_goals():
    with connect() as conn:
        original = conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'goals'").fetchone()
        original = tuple(original) if original else None
    yield
    with connect() as conn:
        if original is None:
            conn.execute("DELETE FROM app_settings WHERE key = 'goals'")
        else:
            conn.execute("INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES ('goals', ?, ?)", original)


def _get(day, phase="midday"):
    return client.get(f"{URL}?date={day}&phase={phase}", headers=auth_headers())


def _entry(conn, day, values):
    row_id = conn.execute(
        "INSERT INTO nutrition_entries(date, meal, food_name, calories, protein_g) VALUES (?, 'Lunch', 'Synthetic', ?, ?)",
        (day, values.get("calories") or 0, values.get("protein_g") or 0),
    ).lastrowid
    nk.store(conn, "entry", row_id, nk.from_explicit_values(values))


def test_auth_validation_and_no_store():
    anon = TestClient(app).get(f"{URL}?date=2045-01-01")
    assert anon.status_code == 401
    assert "no-store" in anon.headers["cache-control"]
    assert _get("invalid").status_code == 422
    assert client.get(URL, headers=auth_headers()).status_code == 422  # phone supplies local date
    assert _get("2045-01-01", "night").status_code == 422
    response = _get("2045-01-01")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, private"


def test_missing_partial_and_known_zero_are_distinct():
    empty = _get("2045-01-02").json()["guidance"]
    assert empty["evidence"]["source"] is None
    assert empty["evidence"]["nutrients"]["calories"]["value"] is None
    assert "food_log" in empty["missing"]
    assert "yet" not in empty["message"].lower()  # could be a historical date
    with connect() as conn:
        _entry(conn, "2045-01-03", {"calories": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0, "fiber_g": 0})
        _entry(conn, "2045-01-04", {"calories": 300, "protein_g": 20})
        _entry(conn, "2045-01-04", {"protein_g": 10})
    zero = _get("2045-01-03").json()["guidance"]
    assert zero["evidence"]["nutrients"]["calories"]["value"] == 0
    assert "food_log" not in zero["missing"]
    partial = _get("2045-01-04").json()["guidance"]
    calories = partial["evidence"]["nutrients"]["calories"]
    assert calories["value"] is None and calories["known_total"] == 300
    assert calories["unknown_count"] == 1
    assert "calories_incomplete" in partial["missing"]
    assert partial["evidence"]["nutrients"]["protein_g"]["value"] == 30
    assert "300" not in partial["message"]  # a subtotal is not a complete daily value
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES ('goals', ?, '2045-01-01 00:00:00')",
            (json.dumps({"calorie_target": 2000, "protein_target_g": 120}),),
        )
    with_targets = _get("2045-01-04").json()["guidance"]
    assert with_targets["evidence"]["targets"] == {"calories": 2000, "protein_g": 120}
    assert with_targets["evidence"]["remaining"]["calories"] is None
    assert with_targets["evidence"]["remaining"]["protein_g"] is None


def test_entries_preempt_summary_and_unverified_is_not_zero():
    day = "2045-01-05"
    with connect() as conn:
        conn.execute("INSERT INTO nutrition_days(date, calories, protein_g) VALUES (?, 900, 60)", (day,))
        nk.store(conn, "day_summary", day, nk.from_explicit_values({"calories": 900, "protein_g": 60}))
        _entry(conn, day, {"calories": 100, "protein_g": 0})
        conn.execute("INSERT INTO nutrition_entries(date, meal, food_name, calories, protein_g) VALUES (?, 'Dinner', 'Legacy', 800, 40)", (day,))
    result = _get(day).json()["guidance"]
    assert result["evidence"]["source"] == "entries"
    assert result["evidence"]["nutrients"]["calories"]["value"] is None
    assert result["evidence"]["nutrients"]["calories"]["unverified_count"] == 1


def test_phase_asof_safety_and_repeated_get_are_read_only(monkeypatch):
    day = "2045-01-06"
    with connect() as conn:
        _entry(conn, day, {"calories": 500, "protein_g": 30})
        # Goals that start the day *after* this one. The gate is the stored
        # effective_date, not the UTC updated_at stamp, so an evening save
        # cannot hide the owner's own targets for the rest of their local day.
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES ('goals', ?, '2045-01-07 00:00:00')",
            (json.dumps({"calorie_target": 2000, "protein_target_g": 120, "effective_date": "2045-01-07"}),),
        )
    for phase in ("morning", "midday", "evening"):
        result = _get(day, phase).json()["guidance"]
        assert result["phase"] == phase
        assert result["evidence"]["targets"]["calories"] is None
        assert result["evidence"]["targets"]["protein_g"] is None
        assert result["evidence"]["remaining"]["calories"] is None
        assert result["evidence"]["remaining"]["protein_g"] is None
    assert len({_get("2045-01-08", p).json()["guidance"]["message"] for p in ("morning", "midday", "evening")}) == 3
    def forbidden(*args, **kwargs):
        raise AssertionError("GET invoked schema initialization")
    monkeypatch.setattr(main, "init_db", forbidden)
    monkeypatch.setattr(auth, "init_db", forbidden)
    monkeypatch.setattr(main, "load_goals", forbidden)
    with connect() as conn:
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
        rows_before = conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0]
    one = _get(day).json()
    assert _get(day).json() == one
    with connect() as conn:
        assert conn.execute("PRAGMA schema_version").fetchone()[0] == schema_before
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == rows_before


def test_affirmative_concern_preempts_numerical_advice(monkeypatch):
    day = "2045-01-09"
    with connect() as conn:
        _entry(conn, day, {"calories": 500, "protein_g": 30})
        conn.execute("INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES ('goals', ?, '2045-01-08 00:00:00')", (json.dumps({"calorie_target": 2000, "protein_target_g": 120}),))
    normal = _get(day).json()["guidance"]
    assert normal["evidence"]["remaining"]["protein_g"] == 90
    assert normal["evidence"]["remaining"]["calories"] == 1500
    assert normal["evidence"]["remaining"]["carbs_g"] is None
    monkeypatch.setattr(main, "coaching_profile_as_of", lambda conn, as_of: {"nutrition_safety_status": "concern"})
    paused = _get(day).json()["guidance"]
    assert paused["evidence"]["remaining"]["calories"] is None
    assert paused["evidence"]["remaining"]["protein_g"] is None
    assert "target" not in paused["message"].lower() or "not giving" in paused["message"].lower()
    assert "nutrition_concern" in paused["missing"]


def test_conflicting_targets_and_caller_selected_phase_do_not_prompt_extra_intake():
    known = {key: {"value": value} for key, value in {
        "calories": 2500, "protein_g": 30, "carbs_g": 250,
        "fat_g": 80, "fiber_g": 20,
    }.items()}
    for phase in ("morning", "midday", "evening"):
        result = build_guidance(
            day="2045-01-01", phase=phase, source="entries", knowledge=known,
            goals={"calorie_target": 2000, "protein_target_g": 120},
            nutrition_concern=False,
        )
        message = result["message"].lower()
        assert result["evidence"]["remaining"]["calories"] is None
        assert result["evidence"]["remaining"]["protein_g"] is None
        assert result["evidence"]["nutrients"]["calories"]["value"] == 2500
        assert result["evidence"]["nutrients"]["protein_g"]["value"] == 30
        assert "calor" in message and "protein" in message
        assert not any(phrase in message for phrase in (
            "next meal", "tonight", "so far", "today", "catch-up",
        ))


@pytest.mark.parametrize("incomplete", ("calories", "protein_g"))
def test_incomplete_primary_nutrient_suppresses_both_structured_remainders(incomplete):
    known = {key: {"value": value} for key, value in {
        "calories": 500, "protein_g": 30, "carbs_g": None,
        "fat_g": None, "fiber_g": None,
    }.items()}
    known[incomplete] = {"value": None, "known_total": 100, "unknown_count": 1}
    result = build_guidance(
        day="2045-01-01", phase="midday", source="entries", knowledge=known,
        goals={"calorie_target": 2000, "protein_target_g": 120},
        nutrition_concern=False,
    )
    assert result["evidence"]["remaining"]["calories"] is None
    assert result["evidence"]["remaining"]["protein_g"] is None
    assert result["evidence"]["nutrients"][incomplete]["unknown_count"] == 1
    assert f"{incomplete}_incomplete" in result["missing"]
    assert "review the entries" in result["message"].lower()


@pytest.mark.parametrize("fat_goal", [None, 80])
def test_optional_fat_goal_round_trip_and_guidance(fat_goal):
    response = client.put("/api/goals", headers=auth_headers(), json={
        "calorie_target": 2800, "protein_target_g": 180, "fat_g": fat_goal,
    })
    assert response.status_code == 200, response.text
    assert client.get("/api/goals", headers=auth_headers()).json()["goals"]["fat_g"] == fat_goal
    day = "2045-02-01"
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries WHERE date = ?", (day,))
        _entry(conn, day, {"calories": 2232, "protein_g": 161, "fat_g": 40})
    evidence = _get(day).json()["guidance"]["evidence"]
    assert evidence["targets"].get("fat_g") == fat_goal
    assert evidence["remaining"]["fat_g"] == (40 if fat_goal is not None else None)


@pytest.mark.parametrize("fat", [-1, "NaN", "Infinity"])
def test_invalid_fat_goal_is_rejected(fat):
    response = client.put("/api/goals", headers=auth_headers(), json={"fat_g": fat})
    assert response.status_code == 422


def test_legacy_goals_save_preserves_fat_but_explicit_null_clears_it():
    headers = auth_headers()
    assert client.put("/api/goals", headers=headers, json={"fat_g": 80}).status_code == 200
    saved = client.put("/api/goals", headers=headers, json={"calorie_target": 2800})
    assert saved.status_code == 200
    assert saved.json()["goals"]["fat_g"] == 80
    assert client.get("/api/goals").json()["goals"]["fat_g"] == 80
    cleared = client.put("/api/goals", headers=headers, json={"fat_g": None})
    assert cleared.status_code == 200
    assert client.get("/api/goals").json()["goals"]["fat_g"] is None
