"""Grounded coaching context read model tests (issue #26 + note v0 #28, #50 Release 2).

Two layers:

* Pure unit tests over ``app.coaching.build_context`` covering the derived note
  in every grounded/ungrounded case, the remaining-vs-target math, the
  known/unknown accounting, and the invariant that a missing signal is reported
  as ``unknown`` (``None``) rather than silently zeroed or invented.
* Endpoint tests over ``GET /api/coaching/context`` proving auth is required, the
  read model is local-date aware, an unlogged day is unknown-not-zero, logged
  food flows through, and the endpoint is strictly read-only.

The endpoint tests reuse the shared authenticated client/DB from ``test_api`` and
use far-future isolated dates so per-date presence stays deterministic in the
accumulating test database.
"""

from fastapi.testclient import TestClient

from app.db import connect
from app.main import app
from app import main
from app import nutrition_knowledge as nk
from app import coaching
from app import auth
from app.coaching import build_context
from test_api import auth_headers, client


# --------------------------------------------------------------------------- #
# Pure unit tests over build_context
# --------------------------------------------------------------------------- #

def _ctx(**over):
    base = dict(
        date="2026-07-21",
        phase="midday",
        goals={},
        nutrition_today=None,
        workouts_7d=0,
        last_workout=None,
        days_since_workout=None,
        weight_latest=None,
        weight_previous=None,
        top_exercise=None,
    )
    base.update(over)
    return build_context(**base)


def test_full_context_note_known_unknown_and_remaining_math():
    c = _ctx(
        goals={"calorie_target": 2200, "protein_target_g": 160, "workouts_per_week": 4, "body_weight_target_kg": 78},
        nutrition_today={"calories": 1850, "protein_g": 140.0},
        workouts_7d=3,
        last_workout={"date": "2026-07-20", "title": "Chest"},
        days_since_workout=1,
        weight_latest=80.4,
        weight_previous=80.9,
        top_exercise={"exercise": "Bench"},
    )
    assert c["nutrition"]["calories_remaining"] == 350
    assert c["nutrition"]["protein_remaining_g"] == 20.0
    assert c["note"] == "Prioritize 20 g protein in your next meal."
    assert c["phase"] == "midday"
    # Weight trend and distance-to-goal are computed from the two stored weights.
    assert c["body_weight"]["delta_kg"] == -0.5
    assert c["body_weight"]["to_goal_kg"] == 2.4
    # Everything is grounded, so nothing is unknown.
    assert set(c["known"]) == set(coaching.CONTEXT_FIELDS)
    assert c["unknown"] == []


def test_empty_context_is_all_unknown_and_note_is_hidden():
    c = _ctx()
    # Hide rather than guess: no goals + nothing logged yields no note at all.
    assert c["note"] is None
    # A missing value is unknown (None), never fabricated as zero.
    assert c["nutrition"]["logged"] is False
    assert c["nutrition"]["calories"] is None
    assert c["nutrition"]["calories_remaining"] is None
    assert c["body_weight"]["latest_kg"] is None
    assert c["known"] == ["workouts_7d"]
    assert set(c["unknown"]) == set(coaching.CONTEXT_FIELDS) - {"workouts_7d"}
    # The rolling seven-day count is a legitimate integer zero, not "unknown".
    assert c["training"]["workouts_7d"] == 0


def test_over_calorie_target_reads_as_over_never_a_raw_negative():
    c = _ctx(goals={"calorie_target": 2000}, nutrition_today={"calories": 2200, "protein_g": 90.0})
    assert c["nutrition"]["calories_remaining"] == -200
    assert c["note"] is None


def test_target_without_food_plans_ahead_and_stays_unknown_not_zero():
    c = _ctx(goals={"calorie_target": 2200})
    assert c["nutrition"]["logged"] is False
    assert c["nutrition"]["calories"] is None
    assert c["note"] is None  # Today already owns the empty-day prompt.
    assert "calorie_target" in c["known"]
    assert "food_today" in c["unknown"]


def test_food_logged_without_target_reports_bare_total():
    c = _ctx(nutrition_today={"calories": 1500, "protein_g": 70.0})
    assert c["nutrition"]["calories"] == 1500
    assert c["nutrition"]["calories_remaining"] is None
    assert c["note"] is None  # A bare total would only repeat the snapshot.
    assert "calorie_target" in c["unknown"]
    assert "food_today" in c["known"]


def test_protein_target_met_phrasing():
    c = _ctx(
        goals={"calorie_target": 2000, "protein_target_g": 120},
        nutrition_today={"calories": 1500, "protein_g": 130.0},
    )
    assert c["nutrition"]["protein_remaining_g"] == -10.0
    assert c["note"] == "Plan your next meal within the remaining 500 kcal."


def test_training_metric_alone_does_not_duplicate_visible_snapshot():
    one = _ctx(workouts_7d=1)
    assert one["note"] is None
    two = _ctx(workouts_7d=2)
    assert two["note"] is None


def test_body_weight_partial_data_stays_unknown():
    c = _ctx(weight_latest=80.0)  # only one weight, no target
    assert c["body_weight"]["delta_kg"] is None
    assert c["body_weight"]["to_goal_kg"] is None
    assert "latest_weight" in c["known"]
    assert "prior_weight" in c["unknown"]
    assert "body_weight_target_kg" in c["unknown"]


def test_context_exposes_only_grounded_fields_no_device_signals():
    c = _ctx(goals={"calorie_target": 2000}, nutrition_today={"calories": 1500, "protein_g": 80.0})
    assert set(c.keys()) == {
        "date", "phase", "nutrition", "training", "body_weight",
        "top_exercise", "known", "unknown", "profile", "note", "provenance",
    }
    # The coaching profile (issue #74) is reported provenance, not a signal
    # source: with no profile passed in it stays explicitly absent.
    assert c["profile"] is None
    forbidden = {"hrv", "sleep_score", "readiness", "strain", "steps", "recovery"}
    assert forbidden.isdisjoint(c["nutrition"].keys())
    assert forbidden.isdisjoint(c["training"].keys())
    assert forbidden.isdisjoint(c["body_weight"].keys())
    # Compact provenance identifies the exhaustive source set and missing semantics.
    prov = c["provenance"].lower()
    assert "logged food" in prov and "goals only" in prov and "not zero" in prov


def test_zero_goals_are_consistently_unset_like_today():
    c = _ctx(
        goals={"calorie_target": 0, "protein_target_g": 0, "workouts_per_week": 0, "body_weight_target_kg": 0},
        nutrition_today={"calories": 100, "protein_g": 10},
        weight_latest=80,
    )
    assert c["nutrition"]["calorie_target"] is None
    assert c["nutrition"]["protein_target_g"] is None
    assert c["training"]["workouts_per_week_target"] is None
    assert c["body_weight"]["target_kg"] is None
    assert c["note"] is None
    assert {"calorie_target", "protein_target_g", "workouts_per_week_target", "body_weight_target_kg"} <= set(c["unknown"])


def test_build_context_is_deterministic():
    kwargs = dict(
        date="2026-07-21",
        goals={"calorie_target": 2000, "protein_target_g": 150},
        nutrition_today={"calories": 1800, "protein_g": 120.0},
        workouts_7d=3,
        last_workout={"date": "2026-07-19", "title": "Legs"},
        days_since_workout=2,
        weight_latest=80.0,
        weight_previous=80.5,
        top_exercise=None,
    )
    assert build_context(**kwargs) == build_context(**kwargs)


def test_phase_aware_notes_are_grounded_and_distinct():
    common = {
        "goals": {"calorie_target": 2200, "protein_target_g": 160},
        "nutrition_today": {"calories": 1700, "protein_g": 120.0},
    }
    assert _ctx(phase="morning", **common)["note"] == (
        "Keep 40 g protein in view as you plan the rest of today."
    )
    assert _ctx(phase="midday", **common)["note"] == (
        "Prioritize 40 g protein in your next meal."
    )
    assert _ctx(phase="evening", **common)["note"] == (
        "You have 40 g protein remaining if you eat again tonight."
    )


def test_workout_today_changes_the_next_action_without_inventing_recovery_data():
    c = _ctx(
        phase="midday",
        goals={"calorie_target": 2200, "protein_target_g": 160},
        nutrition_today={"calories": 1700, "protein_g": 120.0},
        last_workout={"date": "2026-07-21", "title": "Back"},
        days_since_workout=0,
    )
    assert c["training"]["workout_today"] is True
    assert c["note"] == "Workout logged — prioritize 40 g protein in your next meal."
    assert all(word not in c["note"].lower() for word in ("recovery", "hrv", "sleep", "readiness"))


def test_evening_closure_only_when_logged_targets_are_covered():
    c = _ctx(
        phase="evening",
        goals={"calorie_target": 2200, "protein_target_g": 160},
        nutrition_today={"calories": 2250, "protein_g": 165.0},
    )
    assert c["note"] == "Today's logged calorie and protein targets are covered; no catch-up is needed."


def test_invalid_phase_is_rejected_by_pure_builder():
    import pytest

    with pytest.raises(ValueError, match="phase"):
        _ctx(phase="overnight")


# --------------------------------------------------------------------------- #
# Endpoint tests (read-only) over the shared authenticated client
# --------------------------------------------------------------------------- #

def test_coaching_context_requires_auth():
    anon = TestClient(app)  # fresh cookie jar, never logged in
    assert anon.get("/api/coaching/context").status_code == 401


def test_coaching_context_returns_grounded_shape():
    resp = client.get("/api/coaching/context", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    ctx = resp.json()["context"]
    for key in ("date", "phase", "nutrition", "training", "body_weight", "known", "unknown", "note", "provenance"):
        assert key in ctx
    assert "not zero" in ctx["provenance"].lower()


def test_coaching_context_accepts_phase_and_rejects_unknown_phase():
    headers = auth_headers()
    good = client.get("/api/coaching/context?date=2031-03-04&phase=evening", headers=headers)
    assert good.status_code == 200
    assert good.json()["context"]["phase"] == "evening"
    bad = client.get("/api/coaching/context?date=2031-03-04&phase=overnight", headers=headers)
    assert bad.status_code == 422


def test_coaching_context_local_date_aware_and_unknown_not_zero():
    # An untouched far-future date has no food logged: report unknown, not zero.
    resp = client.get("/api/coaching/context?date=2031-03-04", headers=auth_headers())
    assert resp.status_code == 200
    ctx = resp.json()["context"]
    assert ctx["date"] == "2031-03-04"
    assert ctx["nutrition"]["logged"] is False
    assert ctx["nutrition"]["calories"] is None  # unknown, never 0
    assert "food_today" in ctx["unknown"]


def test_coaching_context_reflects_logged_food():
    headers = auth_headers()
    day = "2031-03-05"
    entry = {
        "date": day, "meal": "Lunch", "food_name": "CoachTest Bowl", "serving": "1 bowl",
        "calories": 600, "protein_g": 45, "carbs_g": 60, "fat_g": 15, "fiber_g": 8,
        "sugar_g": 5, "saturated_fat_g": 3, "sodium_mg": 200, "notes": "",
    }
    assert client.post(f"/api/nutrition/{day}/entries", json=entry, headers=headers).status_code == 200
    ctx = client.get(f"/api/coaching/context?date={day}", headers=headers).json()["context"]
    assert ctx["nutrition"]["logged"] is True
    assert ctx["nutrition"]["calories"] == 600
    assert "food_today" in ctx["known"]


def test_coaching_context_is_read_only():
    headers = auth_headers()
    with connect() as conn:
        before = (
            conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM body_metrics").fetchone()[0],
        )
    for _ in range(3):
        assert client.get("/api/coaching/context", headers=headers).status_code == 200
    with connect() as conn:
        after = (
            conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM body_metrics").fetchone()[0],
        )
    assert before == after


def test_coaching_nutrition_precedence_matches_status_all_four_cases():
    headers = auth_headers()
    days = ["2038-01-10", "2038-01-11", "2038-01-12", "2038-01-13"]
    with connect() as conn:
        conn.execute("INSERT OR REPLACE INTO nutrition_days(date, calories, protein_g) VALUES (?, 700, 30)", (days[1],))
        nk.store(conn, "day_summary", days[1], nk.from_explicit_values({"calories": 700, "protein_g": 30}))
        entry_only = conn.execute("INSERT INTO nutrition_entries(date, meal, food_name, calories, protein_g) VALUES (?, 'Lunch', 'Entry only', 500, 40)", (days[2],)).lastrowid
        nk.store(conn, "entry", entry_only, nk.from_explicit_values({"calories": 500, "protein_g": 40}))
        conn.execute("INSERT OR REPLACE INTO nutrition_days(date, calories, protein_g) VALUES (?, 900, 20)", (days[3],))
        nk.store(conn, "day_summary", days[3], nk.from_explicit_values({"calories": 900, "protein_g": 20}))
        canonical = conn.execute("INSERT INTO nutrition_entries(date, meal, food_name, calories, protein_g) VALUES (?, 'Dinner', 'Canonical entry', 450, 35)", (days[3],)).lastrowid
        nk.store(conn, "entry", canonical, nk.from_explicit_values({"calories": 450, "protein_g": 35}))
    expected = [(False, None), (True, 700), (True, 500), (True, 450)]
    for day, (logged, calories) in zip(days, expected):
        coaching_ctx = client.get(f"/api/coaching/context?date={day}", headers=headers).json()["context"]
        status_payload = client.get(f"/api/status?date={day}", headers=headers).json()
        assert coaching_ctx["nutrition"]["logged"] is logged
        assert coaching_ctx["nutrition"]["calories"] == calories
        assert (status_payload["nutrition"]["calories"] if status_payload["nutrition"] else None) == calories


def test_coaching_all_signals_are_bounded_as_of_context_date():
    with connect() as conn:
        old_workout = conn.execute("INSERT INTO workouts(date, title) VALUES ('2039-01-01', 'Outside lookback')").lastrowid
        current_workout = conn.execute("INSERT INTO workouts(date, title) VALUES ('2039-05-28', 'As-of workout')").lastrowid
        future_workout = conn.execute("INSERT INTO workouts(date, title) VALUES ('2039-06-02', 'Future workout')").lastrowid
        conn.execute("INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg) VALUES (?, 'Old lift', 1, 5, 100)", (old_workout,))
        conn.execute("INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg) VALUES (?, 'As-of lift', 1, 5, 80)", (current_workout,))
        conn.execute("INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg) VALUES (?, 'Future lift', 1, 5, 120)", (future_workout,))
        conn.execute("INSERT INTO body_metrics(date, weight_kg) VALUES ('2039-05-20', 81)")
        conn.execute("INSERT INTO body_metrics(date, weight_kg) VALUES ('2039-05-29', 80)")
        conn.execute("INSERT INTO body_metrics(date, weight_kg) VALUES ('2039-06-02', 79)")
    ctx = client.get("/api/coaching/context?date=2039-05-30", headers=auth_headers()).json()["context"]
    assert ctx["training"]["last_workout_title"] == "As-of workout"
    assert ctx["training"]["days_since_last"] == 2
    assert ctx["body_weight"]["latest_kg"] == 80
    assert ctx["body_weight"]["previous_kg"] == 81
    assert ctx["top_exercise"]["exercise"] == "As-of lift"


def test_coaching_rejects_date_without_seven_day_window_and_disables_cache():
    headers = auth_headers()
    bad = client.get("/api/coaching/context?date=0001-01-01", headers=headers)
    assert bad.status_code == 422
    assert "7-day" in bad.json()["detail"]
    good = client.get("/api/coaching/context?date=2038-02-01", headers=headers)
    assert good.status_code == 200
    assert good.headers["cache-control"] == "no-store, private"


def test_coaching_get_never_calls_schema_initializing_helpers(monkeypatch):
    headers = auth_headers()

    def forbidden(*args, **kwargs):
        raise AssertionError("read-only coaching endpoint invoked an initializing helper")

    monkeypatch.setattr(main, "init_db", forbidden)
    monkeypatch.setattr(auth, "init_db", forbidden)
    monkeypatch.setattr(main, "load_goals", forbidden)
    monkeypatch.setattr(main, "exercise_progression", forbidden)
    with connect() as conn:
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
    response = client.get("/api/coaching/context?date=2038-02-02", headers=headers)
    assert response.status_code == 200
    with connect() as conn:
        schema_after = conn.execute("PRAGMA schema_version").fetchone()[0]
    assert schema_after == schema_before


def test_coaching_malformed_nonfinite_stored_goals_fall_back_without_500():
    day = "2038-02-03"
    with connect() as conn:
        original = conn.execute("SELECT value FROM app_settings WHERE key = 'goals'").fetchone()
        conn.execute(
            """
            INSERT INTO app_settings(key, value, updated_at)
            VALUES ('goals', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
            """,
            ('{"protein_target_g": 1e309, "body_weight_target_kg": 1e309}',),
        )
        conn.execute(
            "INSERT INTO nutrition_entries(date, meal, food_name, calories, protein_g) VALUES (?, 'Lunch', 'Finite meal', 500, 10)",
            (day,),
        )
    try:
        response = client.get(f"/api/coaching/context?date={day}", headers=auth_headers())
        assert response.status_code == 200
        context = response.json()["context"]
        assert context["nutrition"]["protein_target_g"] is None
        assert context["body_weight"]["target_kg"] is None
        assert context["note"] is None
    finally:
        with connect() as conn:
            if original is None:
                conn.execute("DELETE FROM app_settings WHERE key = 'goals'")
            else:
                conn.execute(
                    "UPDATE app_settings SET value = ?, updated_at = CURRENT_TIMESTAMP WHERE key = 'goals'",
                    (original["value"],),
                )
