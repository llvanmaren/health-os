"""Bounded, read-only Today Plan tests (issue #63).

Two layers, mirroring ``tests/test_coaching.py``:

* Pure unit tests over ``app.today_plan.build_plan`` covering deterministic
  ranking, the 0-4 cap, the safety/conservative preemption rule, and the
  invariant that missing/stale signals stay unknown/stale rather than being
  invented as zero or current.
* Endpoint tests over ``GET /api/today/plan`` proving auth is required, the
  read model is local-date/as-of aware (never leaking future records), sparse
  days return no invented action, repeated GETs are strictly read-only, and
  the response is never cached.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app import main
from app import nutrition_knowledge as nk
from app import today_plan
from app import auth
from app.today_plan import build_plan
from test_api import auth_headers, client


# --------------------------------------------------------------------------- #
# Pure unit tests over build_plan
# --------------------------------------------------------------------------- #

def _plan(**over):
    base = dict(
        date="2026-08-07",
        goals={},
        nutrition_today=None,
        workouts_7d=0,
        last_workout=None,
        days_since_workout=None,
        recent_weights=[],
        nutrition_source=None,
    )
    base.update(over)
    return build_plan(**base)


def test_sparse_no_data_returns_no_invented_action():
    assert _plan() == []


def test_all_candidates_fire_in_deterministic_priority_order():
    actions = _plan(
        goals={"calorie_target": 2000, "protein_target_g": 150, "workouts_per_week": 4},
        nutrition_today={"calories": 2100, "protein_g": 140},
        workouts_7d=1,
        last_workout={"date": "2026-08-05", "title": "Push"},
        days_since_workout=2,
        recent_weights=[
            {"date": "2026-08-07", "weight_kg": 78.0},
            {"date": "2026-08-06", "weight_kg": 80.5},
        ],
        nutrition_source="entries",
    )
    assert len(actions) == 3
    assert [item["id"] for item in actions] == [
        "weight_data_caution",
        "nutrition_conflict_caution",
        "training_gap",

    ]


def test_build_plan_is_deterministic():
    kwargs = dict(
        goals={"calorie_target": 2000, "workouts_per_week": 4},
        nutrition_today={"calories": 1000, "protein_g": 50},
        workouts_7d=1,
        last_workout={"date": "2026-08-05", "title": "Push"},
        days_since_workout=2,
        recent_weights=[],
        nutrition_source=None,
    )
    assert _plan(**kwargs) == _plan(**kwargs)


def test_plan_never_exceeds_four_actions_cap():
    actions = _plan(
        goals={"calorie_target": 2000, "protein_target_g": 150, "workouts_per_week": 4},
        nutrition_today={"calories": 2100, "protein_g": 140},
        workouts_7d=1,
        last_workout={"date": "2026-08-05", "title": "Push"},
        days_since_workout=2,
        recent_weights=[
            {"date": "2026-08-07", "weight_kg": 78.0},
            {"date": "2026-08-06", "weight_kg": 80.5},
        ],
        nutrition_source="entries",
    )
    assert len(actions) <= today_plan.MAX_ACTIONS


# ---- Safety/conservative preemption ---- #

def test_nutrition_conflict_caution_preempts_plain_protein_action():
    actions = _plan(
        goals={"calorie_target": 2000, "protein_target_g": 150},
        nutrition_today={"calories": 2100, "protein_g": 100},
    )
    ids = [item["id"] for item in actions]
    assert "nutrition_conflict_caution" in ids
    assert "nutrition_gap" not in ids


def test_nutrition_gap_fires_when_calorie_budget_still_open():
    actions = _plan(
        goals={"calorie_target": 2000, "protein_target_g": 150},
        nutrition_today={"calories": 1000, "protein_g": 60},
    )
    ids = [item["id"] for item in actions]
    assert "nutrition_gap" in ids
    assert "nutrition_conflict_caution" not in ids


def test_safety_caution_ranks_before_ordinary_actions_when_both_present():
    actions = _plan(
        goals={"workouts_per_week": 5},
        workouts_7d=0,
        last_workout={"date": "2026-08-01", "title": "Legs"},
        days_since_workout=6,
        recent_weights=[
            {"date": "2026-08-07", "weight_kg": 90.0},
            {"date": "2026-08-05", "weight_kg": 87.5},
        ],
    )
    assert [item["id"] for item in actions] == ["weight_data_caution", "training_gap"]


def test_small_weight_change_is_not_flagged_as_anomaly():
    actions = _plan(
        recent_weights=[
            {"date": "2026-08-07", "weight_kg": 80.2},
            {"date": "2026-08-06", "weight_kg": 80.0},
        ]
    )
    assert actions == []


def test_large_weight_change_over_many_days_is_not_flagged_as_anomaly():
    # A real trend spread across weeks is not a short-window data anomaly.
    actions = _plan(
        recent_weights=[
            {"date": "2026-08-07", "weight_kg": 76.0},
            {"date": "2026-07-01", "weight_kg": 80.0},
        ]
    )
    assert actions == []


def test_stale_large_weight_change_is_not_called_todays_scale_reading():
    actions = _plan(
        recent_weights=[
            {"date": "2026-08-05", "weight_kg": 78.0},
            {"date": "2026-08-04", "weight_kg": 80.5},
        ]
    )
    assert actions == []


# ---- Missing/stale stays unknown/stale, never zero/current ---- #

def test_training_gap_with_no_workout_ever_is_unknown_not_invented_date():
    actions = _plan(goals={"workouts_per_week": 3}, workouts_7d=0, last_workout=None, days_since_workout=None)
    assert len(actions) == 1
    action = actions[0]
    assert action["id"] == "training_gap"
    assert action["freshness"]["signal_date"] is None
    assert action["freshness"]["status"] == "unknown"
    assert "no workout logged yet" in action["why"]


def test_training_gap_with_old_last_workout_is_stale_not_current():
    actions = _plan(
        goals={"workouts_per_week": 5},
        workouts_7d=1,
        last_workout={"date": "2026-08-01", "title": "Legs"},
        days_since_workout=6,
    )
    action = actions[0]
    assert action["freshness"]["status"] == "stale"
    assert action["freshness"]["signal_date"] == "2026-08-01"


def test_no_calorie_target_never_invents_a_nutrition_action():
    actions = _plan(nutrition_today={"calories": 500, "protein_g": 20})
    assert actions == []


def test_no_workouts_target_never_invents_a_training_action():
    actions = _plan(workouts_7d=0, last_workout=None, days_since_workout=None)
    assert actions == []


def test_progression_is_deliberately_not_a_today_plan_action():
    assert "exercise_progression_followup" not in today_plan.PLAN_ACTION_IDS


@pytest.mark.parametrize(
    ("source", "expected"),
    [("entries", "food entries"), ("manual_summary", "manual summary")],
)
def test_nutrition_confidence_names_intake_source_and_settings_targets(source, expected):
    action = _plan(
        goals={"calorie_target": 2000},
        nutrition_today={"calories": 1000, "protein_g": 50},
        nutrition_source=source,
    )[0]
    reason = action["confidence"]["reason"]
    assert expected in reason
    assert "targets come from settings" in reason

def test_zero_goals_are_treated_as_unset_like_status_and_coaching():
    actions = _plan(goals={"calorie_target": 0, "workouts_per_week": 0}, nutrition_today={"calories": 500, "protein_g": 20})
    assert actions == []


def test_every_action_carries_the_full_contract_shape():
    actions = _plan(goals={"workouts_per_week": 3}, workouts_7d=0)
    assert actions
    for action in actions:
        for key in ("id", "action", "why", "freshness", "confidence", "tradeoff", "next_feedback"):
            assert key in action
        assert set(action["freshness"]) == {"as_of", "signal_date", "status"}
        assert action["freshness"]["status"] in ("current", "stale", "unknown")
        assert set(action["confidence"]) == {"level", "reason"}
        assert action["confidence"]["level"] in ("high", "medium", "low")


# ---- Pain abstention names the answer it actually read ---- #

def _pain_plan(**over):
    """A plan whose only training candidate is an open rolling workout gap."""
    base = dict(goals={"workouts_per_week": 3}, workouts_7d=0)
    base.update(over)
    actions = _plan(**base)
    return next((a for a in actions if a["id"] == "pain_injury_abstain"), None)


def _checkin(**over):
    base = {"date": "2026-08-07", "revision_id": 12, "pain_status": "present"}
    base.update(over)
    return base


def test_profile_sourced_pain_abstention_cites_the_profile_as_an_undated_answer():
    action = _pain_plan(profile_safety={"suppress_training_gap": True})
    assert "coaching profile" in action["why"].lower()
    assert "check-in" not in action["why"].lower()
    # A standing profile answer is not an observation of this particular day.
    assert action["freshness"] == {"as_of": "2026-08-07", "signal_date": None, "status": "unknown"}


def test_checkin_sourced_pain_abstention_cites_the_dated_checkin():
    action = _pain_plan(readiness=_checkin())
    assert "check-in" in action["why"].lower()
    assert "coaching profile" not in action["why"].lower()
    assert action["why"] == ("Today's readiness check-in reports current pain."
                             " Health OS cannot assess or clear an injury, so it is not nudging you toward more training.")
    assert action["freshness"] == {"as_of": "2026-08-07", "signal_date": "2026-08-07", "status": "current"}
    assert "check-in" in action["confidence"]["reason"].lower()


def test_both_sources_are_named_together_and_prefer_the_dated_signal():
    action = _pain_plan(profile_safety={"suppress_training_gap": True}, readiness=_checkin())
    why = action["why"].lower()
    assert "coaching profile" in why and "check-in" in why
    assert action["freshness"] == {"as_of": "2026-08-07", "signal_date": "2026-08-07", "status": "current"}


def test_checkin_pain_from_another_day_never_governs_this_plan():
    ids = [a["id"] for a in _plan(goals={"workouts_per_week": 3}, workouts_7d=0, readiness=_checkin(date="2026-08-06"))]
    assert "pain_injury_abstain" not in ids
    assert "training_gap" in ids


def test_pain_abstention_prescribes_nothing_regardless_of_source():
    for action in (
        _pain_plan(profile_safety={"suppress_training_gap": True}),
        _pain_plan(readiness=_checkin()),
        _pain_plan(profile_safety={"suppress_training_gap": True}, readiness=_checkin()),
    ):
        blob = json.dumps(action).lower()
        for prescription in ("rest ", "deload", "rehab", "stretch", "ice ", "alternate workout"):
            assert prescription not in blob
        assert "clinician" in blob or "physio" in blob
        assert action["confidence"]["level"] == "high"


def test_checkin_without_pain_leaves_the_training_gap_untouched():
    baseline = _plan(goals={"workouts_per_week": 3}, workouts_7d=0)
    for value in (_checkin(pain_status="none"), _checkin(pain_status=None)):
        assert _plan(goals={"workouts_per_week": 3}, workouts_7d=0, readiness=value) == baseline


# --------------------------------------------------------------------------- #
# Endpoint tests (read-only) over the shared authenticated client
# --------------------------------------------------------------------------- #

@pytest.fixture(autouse=True)
def isolate_today_plan_rows():
    """Restore singleton goals and remove every row seeded by this module."""
    init_db()
    tables = ("workout_sets", "workouts", "body_metrics", "nutrition_entries", "nutrition_days")
    with connect() as conn:
        original_goals = conn.execute(
            "SELECT value, updated_at FROM app_settings WHERE key = 'goals'"
        ).fetchone()
        original_ids = {
            table: {row[0] for row in conn.execute(f"SELECT rowid FROM {table}").fetchall()}
            for table in tables
        }
    try:
        yield
    finally:
        with connect() as conn:
            for table in tables:
                ids = original_ids[table]
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    conn.execute(f"DELETE FROM {table} WHERE rowid NOT IN ({placeholders})", tuple(ids))
                else:
                    conn.execute(f"DELETE FROM {table}")
            if original_goals is None:
                conn.execute("DELETE FROM app_settings WHERE key = 'goals'")
            else:
                conn.execute(
                    "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (original_goals["value"], original_goals["updated_at"]),
                )

def test_today_plan_requires_auth():
    anon = TestClient(app)  # fresh cookie jar, never logged in
    assert anon.get("/api/today/plan").status_code == 401


def test_today_plan_returns_grounded_shape_and_no_store_private():
    resp = client.get("/api/today/plan", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert "date" in payload and "actions" in payload
    assert isinstance(payload["actions"], list)
    assert len(payload["actions"]) <= 4
    assert resp.headers["cache-control"] == "no-store, private"


def test_today_plan_sparse_day_returns_no_invented_action():
    with connect() as conn:
        # Reset the single shared goals row so this assertion is deterministic
        # regardless of what an earlier test in the full suite left behind.
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', '{}', CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP"
        )
    resp = client.get("/api/today/plan?date=2031-04-09", headers=auth_headers())
    assert resp.status_code == 200
    ids = [item["id"] for item in resp.json()["actions"]]
    # With no goals and nothing logged/trained/progressed on this day, none of
    # the goal- or log-grounded actions can fire. (The unrelated weight-data
    # caution is covered in isolation by the pure build_plan tests above; this
    # endpoint-level assertion stays independent of whatever other suites
    # leave in the shared accumulating body_metrics table.)
    assert "training_gap" not in ids
    assert "nutrition_gap" not in ids
    assert "nutrition_conflict_caution" not in ids


def test_today_plan_is_read_only():
    headers = auth_headers()
    with connect() as conn:
        before = (
            conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM body_metrics").fetchone()[0],
        )
    for _ in range(3):
        assert client.get("/api/today/plan", headers=headers).status_code == 200
    with connect() as conn:
        after = (
            conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM body_metrics").fetchone()[0],
        )
    assert before == after


def test_today_plan_get_never_calls_schema_initializing_helpers(monkeypatch):
    headers = auth_headers()

    def forbidden(*args, **kwargs):
        raise AssertionError("read-only plan endpoint invoked an initializing helper")

    monkeypatch.setattr(main, "init_db", forbidden)
    monkeypatch.setattr(auth, "init_db", forbidden)
    monkeypatch.setattr(main, "load_goals", forbidden)
    monkeypatch.setattr(main, "exercise_progression", forbidden)
    with connect() as conn:
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
    response = client.get("/api/today/plan?date=2038-03-02", headers=headers)
    assert response.status_code == 200
    with connect() as conn:
        schema_after = conn.execute("PRAGMA schema_version").fetchone()[0]
    assert schema_after == schema_before


def test_today_plan_bounded_as_of_date_excludes_future_records():
    # A dedicated, otherwise-unused date range (2040) so this assertion cannot
    # collide with other suites' seeded rows in the shared accumulating test DB.
    with connect() as conn:
        past_workout = conn.execute("INSERT INTO workouts(date, title) VALUES ('2040-05-20', 'Past')").lastrowid
        future_workout = conn.execute("INSERT INTO workouts(date, title) VALUES ('2040-06-05', 'Future')").lastrowid
        conn.execute(
            "INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg) VALUES (?, 'Deadlift', 1, 5, 120)",
            (past_workout,),
        )
        conn.execute(
            "INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg) VALUES (?, 'Deadlift', 1, 5, 200)",
            (future_workout,),
        )
        conn.execute("INSERT INTO body_metrics(date, weight_kg) VALUES ('2040-05-28', 82)")
        conn.execute("INSERT INTO body_metrics(date, weight_kg) VALUES ('2040-06-02', 60)")
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
            ('{"workouts_per_week": 5}',),
        )
    resp = client.get("/api/today/plan?date=2040-05-30", headers=auth_headers())
    assert resp.status_code == 200
    actions = resp.json()["actions"]
    # The future body-metrics jump (82 -> 60) must never surface as a caution
    # for an earlier as-of date, and the future workout must not count toward
    # the rolling 7-day/last-workout signals.
    ids = [item["id"] for item in actions]
    assert "weight_data_caution" not in ids
    training_actions = [item for item in actions if item["id"] == "training_gap"]
    assert training_actions
    assert "2040-06-05" not in training_actions[0]["why"]


def test_today_plan_does_not_use_goals_that_start_after_the_requested_date():
    """The gate is the stored effective_date, not the UTC updated_at stamp."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, '2041-06-02 12:00:00') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ('{"workouts_per_week": 14, "calorie_target": 9999, "effective_date": "2041-06-02"}',),
        )
    actions = client.get(
        "/api/today/plan?date=2041-06-01", headers=auth_headers()
    ).json()["actions"]
    assert actions == []


def test_today_plan_entry_totals_override_manual_summary_and_keep_provenance():
    day = "2042-02-01"
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, '2042-01-01') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ('{"calorie_target": 2000}',),
        )
        conn.execute(
            "INSERT INTO nutrition_days(date, calories, protein_g) VALUES (?, 1900, 10)", (day,)
        )
        entry_id = conn.execute(
            "INSERT INTO nutrition_entries(date, meal, food_name, serving, calories, protein_g, carbs_g, fat_g, fiber_g) "
            "VALUES (?, 'Lunch', 'provenance test', '1', 500, 20, 0, 0, 0)",
            (day,),
        ).lastrowid
        nk.store(
            conn,
            "entry",
            entry_id,
            nk.from_explicit_values({"calories": 500, "protein_g": 20}),
        )
    action = client.get(f"/api/today/plan?date={day}", headers=auth_headers()).json()["actions"][0]
    assert "1500 kcal left" in action["why"]
    assert "food entries" in action["confidence"]["reason"]
    assert "targets come from settings" in action["confidence"]["reason"]


def test_today_plan_manual_summary_provenance_when_no_entries():
    day = "2042-02-02"
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, '2042-01-01') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ('{"calorie_target": 2000}',),
        )
        conn.execute(
            "INSERT INTO nutrition_days(date, calories, protein_g) VALUES (?, 800, 30)", (day,)
        )
        nk.store(
            conn,
            "day_summary",
            day,
            nk.from_explicit_values({"calories": 800, "protein_g": 30}),
        )
    action = client.get(f"/api/today/plan?date={day}", headers=auth_headers()).json()["actions"][0]
    assert "manual summary" in action["confidence"]["reason"]
    assert "targets come from settings" in action["confidence"]["reason"]


def test_today_plan_rejects_date_without_window_and_disables_cache():
    headers = auth_headers()
    bad = client.get("/api/today/plan?date=0001-01-01", headers=headers)
    assert bad.status_code == 422
    good = client.get("/api/today/plan?date=2038-03-01", headers=headers)
    assert good.status_code == 200
    assert good.headers["cache-control"] == "no-store, private"


def test_today_plan_reflects_logged_food_conflict_case():
    headers = auth_headers()
    day = "2038-04-01"
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
            ('{"calorie_target": 500, "protein_target_g": 150}',),
        )
    entry = {
        "date": day, "meal": "Lunch", "food_name": "PlanTest Bowl", "serving": "1 bowl",
        "calories": 900, "protein_g": 40, "carbs_g": 60, "fat_g": 15, "fiber_g": 8,
        "sugar_g": 5, "saturated_fat_g": 3, "sodium_mg": 200, "notes": "",
    }
    assert client.post(f"/api/nutrition/{day}/entries", json=entry, headers=headers).status_code == 200
    actions = client.get(f"/api/today/plan?date={day}", headers=headers).json()["actions"]
    ids = [item["id"] for item in actions]
    assert "nutrition_conflict_caution" in ids
    assert "nutrition_gap" not in ids


def test_today_plan_malformed_nonfinite_stored_goals_fall_back_without_500():
    day = "2038-04-02"
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
            ('{"protein_target_g": 1e309, "body_weight_target_kg": 1e309}',),
        )
    response = client.get(f"/api/today/plan?date={day}", headers=auth_headers())
    assert response.status_code == 200
    # Non-finite stored targets fall back to unset (None), so no target-bound
    # action can fire; only a data-quality caution is grounded independently
    # of goals, so it is the one action id this assertion does not rule out.
    ids = [item["id"] for item in response.json()["actions"]]
    assert "training_gap" not in ids
    assert "nutrition_gap" not in ids
    assert "nutrition_conflict_caution" not in ids


@pytest.mark.parametrize("checkin", [
    _checkin(), _checkin(pain_status="none", intent="rest"),
    _checkin(pain_status="none", available_time_minutes=0),
    _checkin(pain_status="none", available_time_minutes=45, intent="train"),
])
def test_readiness_user_copy_has_no_revision_jargon(checkin):
    actions = _plan(goals={"workouts_per_week": 3}, readiness=checkin)
    assert actions
    for action in actions:
        assert "revision" not in action["why"].lower()
        assert "revision" not in action["confidence"]["reason"].lower()
    assert checkin["revision_id"] == 12
