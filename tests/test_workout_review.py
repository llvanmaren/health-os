"""Post-workout review v0 tests (issue #27, queued in issue #50 Release 1).

Two layers:

* Pure unit tests over ``app.workout_review.build_review`` covering first-time /
  progress / PR / stall / regression, bodyweight (rep-metric) exercises, skipped
  and empty sets, multi-exercise ordering + summary, and the capped PR window.
* Endpoint tests over ``GET /api/workouts/{id}/review`` proving auth is required,
  missing workouts 404, same-date duplicate sessions respect the strict "earlier
  only" boundary, exercise rename continuity works, and — critically — the review
  is read-only: it never adds rows or mutates templates.

Integration tests reuse the shared authenticated client/DB from ``test_api`` and
use unique exercise names so prior-exposure history stays deterministic in the
accumulating test database.
"""

from pathlib import Path

from fastapi.testclient import TestClient

from app.db import DB_PATH, connect
from app.main import app
from app.workout_review import (
    MAX_PRIOR_EXPOSURES,
    build_review,
    estimated_one_rep_max,
)
from test_api import auth_headers, client


# --------------------------------------------------------------------------- #
# Pure unit tests
# --------------------------------------------------------------------------- #

def _workout(sets, workout_id=1, date="2026-07-20", title="Test"):
    return {"id": workout_id, "date": date, "title": title, "sets": sets}


def _set(exercise, reps, weight=None, set_index=1):
    return {"exercise": exercise, "set_index": set_index, "reps": reps, "weight_kg": weight}


def _prior(reps, weight=None, workout_id=1, date="2026-07-13"):
    return {"workout_id": workout_id, "date": date, "reps": reps, "weight_kg": weight}


def test_estimated_one_rep_max_epley_and_guards():
    assert estimated_one_rep_max(100, 1) == 103.3
    assert estimated_one_rep_max(80, 5) == round(80 * (1 + 5 / 30), 1)
    assert estimated_one_rep_max(None, 5) is None
    assert estimated_one_rep_max(80, 0) is None
    assert estimated_one_rep_max(80, None) is None


def test_first_time_when_no_prior_history():
    review = build_review(_workout([_set("Bench", 5, 80)]), {})
    ex = review["exercises"][0]
    assert ex["observation"] == "first_time"
    assert ex["observation_label"] == "First time logged"
    assert ex["previous"] is None
    assert ex["this_session"]["e1rm_kg"] == estimated_one_rep_max(80, 5)
    assert ex["this_session"]["set_count"] == 1
    assert "Repeat" in ex["suggestion"]
    assert review["summary"]["counts"]["first_time"] == 1


def test_progress_up_vs_last_but_below_window_best():
    priors = {
        "bench": [
            _prior(5, 77.5, workout_id=9, date="2026-07-13"),  # most recent
            _prior(5, 82.5, workout_id=8, date="2026-07-06"),  # window best
        ]
    }
    ex = build_review(_workout([_set("Bench", 5, 80)]), priors)["exercises"][0]
    assert ex["observation"] == "progress"
    assert ex["observation_label"] == "Up vs last session"
    assert ex["metric"] == "e1rm"
    assert ex["previous"]["weight_kg"] == 77.5  # compares to last, not the best
    assert ex["delta_kg"] > 0
    assert "Hold 80 kg" in ex["suggestion"]


def test_pr_when_beating_window_best():
    priors = {
        "bench": [
            _prior(5, 77.5, workout_id=9, date="2026-07-13"),
            _prior(5, 82.5, workout_id=8, date="2026-07-06"),
        ]
    }
    ex = build_review(_workout([_set("Bench", 5, 85)]), priors)["exercises"][0]
    assert ex["observation"] == "pr"
    assert ex["observation_label"] == "Estimated 1RM PR"
    assert "New best" in ex["suggestion"]


def test_stall_matches_last_session():
    priors = {"bench": [_prior(5, 80, workout_id=9)]}
    ex = build_review(_workout([_set("Bench", 5, 80)]), priors)["exercises"][0]
    assert ex["observation"] == "stall"
    assert ex["observation_label"] == "Matched last session"
    assert ex["delta_kg"] == 0.0
    assert "Add one rep" in ex["suggestion"]


def test_regression_down_vs_last_session():
    priors = {"bench": [_prior(5, 82.5, workout_id=9)]}
    ex = build_review(_workout([_set("Bench", 5, 80)]), priors)["exercises"][0]
    assert ex["observation"] == "regression"
    assert ex["observation_label"] == "Down vs last session"
    assert ex["delta_kg"] < 0
    assert "82.5 kg × 5" in ex["suggestion"]  # re-establish the prior top set


def test_bodyweight_uses_rep_metric():
    priors = {"pull-up": [_prior(8, None, workout_id=9)]}
    ex = build_review(_workout([_set("Pull-up", 10, None)]), priors)["exercises"][0]
    assert ex["metric"] == "reps"
    assert ex["observation"] == "pr"
    assert ex["observation_label"] == "Most reps yet"
    assert ex["delta_reps"] == 2
    assert ex["delta_kg"] is None
    assert ex["this_session"]["e1rm_kg"] is None


def test_sets_without_reps_are_ignored():
    review = build_review(
        _workout([_set("Bench", 0, 80), _set("Bench", None, 80, set_index=2)]), {}
    )
    assert review["exercises"] == []
    assert review["summary"]["exercise_count"] == 0
    assert review["summary"]["headline"] == "No comparable exercises yet."


def test_top_set_ignores_empty_rows_but_counts_performed():
    review = build_review(
        _workout(
            [
                _set("Bench", 0, 80),  # empty row, ignored
                _set("Bench", 5, 82.5, set_index=2),  # best by e1RM
                _set("Bench", 3, 80, set_index=3),
            ]
        ),
        {},
    )
    ex = review["exercises"][0]
    assert ex["this_session"]["weight_kg"] == 82.5
    assert ex["this_session"]["reps"] == 5
    assert ex["this_session"]["set_count"] == 2  # empty row not counted


def test_multiple_exercises_preserve_order_and_summarise():
    sets = [
        _set("Squat", 5, 100),
        _set("Bench", 5, 80, set_index=1),
        _set("Bench", 5, 80, set_index=2),
    ]
    priors = {"bench": [_prior(5, 82.5, workout_id=9)]}  # bench regresses; squat is new
    review = build_review(_workout(sets), priors)
    assert [e["exercise"] for e in review["exercises"]] == ["Squat", "Bench"]
    counts = review["summary"]["counts"]
    assert counts["first_time"] == 1
    assert counts["regression"] == 1
    assert "1 down" in review["summary"]["headline"]
    assert "1 new" in review["summary"]["headline"]


def test_pr_window_capped_ignores_exposures_beyond_limit():
    # Five recent light exposures plus one very old heavy one. The heavy lift
    # falls outside the capped window, so a lift above the recent best is a PR.
    recent = [
        _prior(5, 70, workout_id=100 - i, date=f"2026-07-{18 - i:02d}")
        for i in range(MAX_PRIOR_EXPOSURES)
    ]
    oldest_heavy = _prior(5, 120, workout_id=1, date="2026-06-01")
    review = build_review(_workout([_set("Bench", 5, 75)]), {"bench": recent + [oldest_heavy]})
    ex = review["exercises"][0]
    assert ex["observation"] == "pr"
    assert ex["previous"]["weight_kg"] == 70  # most recent in window


def test_zero_kg_is_bodyweight_metric_and_progress():
    # An explicit 0 kg is bodyweight: it must use the rep metric (never a 0.0 kg
    # e1RM) and recognise more reps as improvement. Two priors keep it below the
    # window best so it reads as progress rather than a PR.
    priors = {
        "plank-pushup": [
            _prior(8, 0, workout_id=9, date="2026-07-13"),   # most recent
            _prior(12, 0, workout_id=8, date="2026-07-06"),  # window best
        ]
    }
    ex = build_review(_workout([_set("Plank-pushup", 10, 0)]), priors)["exercises"][0]
    assert ex["metric"] == "reps"
    assert ex["observation"] == "progress"
    assert ex["delta_reps"] == 2
    assert ex["delta_kg"] is None
    # 0 kg is normalised to bodyweight for display, not "0 kg" with e1RM 0.0.
    assert ex["this_session"]["weight_kg"] is None
    assert ex["this_session"]["e1rm_kg"] is None
    assert ex["previous"]["weight_kg"] is None
    assert "reps" in ex["suggestion"]


def test_bodyweight_current_ignores_incompatible_loaded_history():
    # Current set is bodyweight; the only prior exposure was loaded. Comparing 10
    # reps against a loaded 5-rep set would fabricate a rep "PR" with a positive
    # delta. Instead there is no compatible prior -> honest first-time.
    priors = {"pull-up": [_prior(5, 40, workout_id=9)]}  # weighted pull-up
    ex = build_review(_workout([_set("Pull-up", 10, None)]), priors)["exercises"][0]
    assert ex["metric"] == "reps"
    assert ex["observation"] == "first_time"
    assert ex["previous"] is None
    assert ex["delta_reps"] is None


def test_loaded_current_ignores_incompatible_bodyweight_history():
    # Symmetric guard: a loaded set is never compared against bodyweight reps.
    priors = {"dip": [_prior(15, None, workout_id=9)]}  # bodyweight dips
    ex = build_review(_workout([_set("Dip", 5, 60)]), priors)["exercises"][0]
    assert ex["metric"] == "e1rm"
    assert ex["observation"] == "first_time"
    assert ex["previous"] is None
    assert ex["delta_kg"] is None


def test_pr_window_uses_only_compatible_exposures():
    # The most recent exposure is bodyweight (incompatible with today's loaded
    # set) and must be skipped; the PR is measured against the loaded exposure.
    priors = {
        "bench": [
            _prior(20, 0, workout_id=9, date="2026-07-13"),    # most recent, bodyweight
            _prior(5, 82.5, workout_id=8, date="2026-07-06"),  # compatible loaded
        ]
    }
    ex = build_review(_workout([_set("Bench", 5, 85)]), priors)["exercises"][0]
    assert ex["metric"] == "e1rm"
    assert ex["observation"] == "pr"
    assert ex["previous"]["weight_kg"] == 82.5  # not the bodyweight most-recent
    assert ex["delta_kg"] > 0


# --------------------------------------------------------------------------- #
# Endpoint tests (read-only) over the shared authenticated client
# --------------------------------------------------------------------------- #

def test_test_database_is_isolated_not_repo_root():
    # Guards the conftest bootstrap: the test DB must be a temp file, never the
    # repo-root ./health_os.db that a focused run would otherwise leak/pollute.
    repo_root_db = Path(__file__).resolve().parents[1] / "health_os.db"
    assert Path(DB_PATH).resolve() != repo_root_db.resolve()


def _log_workout(date, title, sets):
    resp = client.post(
        "/api/workouts", json={"date": date, "title": title, "sets": sets}, headers=auth_headers()
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def _review_item(workout_id, exercise):
    resp = client.get(f"/api/workouts/{workout_id}/review", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    review = resp.json()["review"]
    return next(e for e in review["exercises"] if e["exercise"] == exercise)


def test_review_endpoint_requires_auth():
    anon = TestClient(app)  # fresh cookie jar, never logged in
    assert anon.get("/api/workouts/1/review").status_code == 401


def test_review_endpoint_404_for_missing_workout():
    resp = client.get("/api/workouts/99999999/review", headers=auth_headers())
    assert resp.status_code == 404


def test_review_end_to_end_progress_below_window_best():
    ex = "ReviewProgBench"
    _log_workout("2026-05-01", "W0", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 85}])
    _log_workout("2026-05-08", "W1", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 77.5}])
    wid = _log_workout("2026-05-15", "W2", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 80}])
    item = _review_item(wid, ex)
    assert item["observation"] == "progress"
    assert item["previous"]["weight_kg"] == 77.5
    assert item["delta_kg"] > 0


def test_review_same_date_duplicate_session_boundary():
    ex = "ReviewDupSquat"
    first = _log_workout("2026-06-01", "A", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 100}])
    second = _log_workout("2026-06-01", "B", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 102.5}])
    # The earlier same-date session has nothing strictly before it.
    assert _review_item(first, ex)["observation"] == "first_time"
    # The later same-date session sees the earlier one as its prior exposure.
    later = _review_item(second, ex)
    assert later["previous"] is not None
    assert later["previous"]["weight_kg"] == 100
    assert later["observation"] == "pr"


def test_review_follows_exercise_rename():
    old_name, new_name = "ReviewRenameOld", "ReviewRenameNew"
    _log_workout("2026-03-01", "A", [{"exercise": old_name, "set_index": 1, "reps": 5, "weight_kg": 60}])
    rename = client.put(
        "/api/exercises/rename",
        json={"old_name": old_name, "new_name": new_name},
        headers=auth_headers(),
    )
    assert rename.status_code == 200, rename.text
    wid = _log_workout("2026-03-08", "B", [{"exercise": new_name, "set_index": 1, "reps": 5, "weight_kg": 62.5}])
    item = _review_item(wid, new_name)
    assert item["previous"] is not None  # renamed history is still matched
    assert item["previous"]["weight_kg"] == 60
    assert item["observation"] == "pr"


def test_review_is_read_only_and_never_mutates():
    ex = "ReviewNoMutate"
    _log_workout("2026-04-01", "A", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 50}])
    wid = _log_workout("2026-04-08", "B", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 52.5}])
    templates_before = client.get("/api/workout-templates", headers=auth_headers()).json()
    with connect() as conn:
        workouts_before = conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0]
        sets_before = conn.execute("SELECT COUNT(*) FROM workout_sets").fetchone()[0]

    for _ in range(3):
        assert client.get(f"/api/workouts/{wid}/review", headers=auth_headers()).status_code == 200

    with connect() as conn:
        workouts_after = conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0]
        sets_after = conn.execute("SELECT COUNT(*) FROM workout_sets").fetchone()[0]
    templates_after = client.get("/api/workout-templates", headers=auth_headers()).json()

    assert (workouts_after, sets_after) == (workouts_before, sets_before)
    assert templates_after == templates_before
