"""Pre-workout "Suggested next" target tests (issue #50 Release 1 follow-up).

Two layers, mirroring the post-workout review tests:

* Pure unit tests over ``app.workout_review.build_targets`` covering the
  unavailable/first-time case, loaded (e1RM) and bodyweight (rep) targets, the
  "match then add a rep" vs "build back toward your best" rationale, the strict
  loaded/bodyweight separation (most-recent exposure fixes the metric), the
  capped recent window, de-duplication, and order preservation.
* Endpoint tests over ``GET /api/workouts/targets`` proving auth is required,
  targets are grounded in strictly-prior logged sets, a future-dated entry never
  leaks in, unknown exercises are honestly unavailable, and — critically — the
  endpoint is read-only: it never adds rows or mutates templates.

Integration tests reuse the shared authenticated client/DB from ``test_api`` and
use unique exercise names so prior-exposure history stays deterministic in the
accumulating test database.
"""

from pathlib import Path
import shutil
import subprocess

from fastapi.testclient import TestClient

from app.db import connect
from app.main import app
from app.workout_review import (
    MAX_PRIOR_EXPOSURES,
    TARGET_PROVENANCE,
    build_targets,
    estimated_one_rep_max,
)
from test_api import auth_headers, client


# --------------------------------------------------------------------------- #
# Pure unit tests
# --------------------------------------------------------------------------- #

def _prior(reps, weight=None, workout_id=1, date="2026-07-13"):
    return {"workout_id": workout_id, "date": date, "reps": reps, "weight_kg": weight}


def _only(names, priors):
    """build_targets for a single exercise, returning that exercise's target."""
    result = build_targets(names if isinstance(names, list) else [names], priors)
    return result["targets"][0]


def test_unavailable_when_no_history():
    target = _only("Bench", {})
    assert target["available"] is False
    assert target["metric"] is None
    assert target["target"] is None
    assert target["history_count"] == 0
    assert "No comparable history" in target["rationale"]


def test_unavailable_when_only_empty_sets():
    # Prior rows exist but nothing was performed (zero / missing reps): there is
    # no comparable top set, so the target is honestly unavailable, not a guess.
    priors = {"bench": [_prior(0, 80, workout_id=9), _prior(None, 80, workout_id=8)]}
    target = _only("Bench", priors)
    assert target["available"] is False
    assert target["history_count"] == 0


def test_loaded_target_adds_exactly_one_rep_at_same_load_when_at_best():
    priors = {"squat": [_prior(5, 100, workout_id=9, date="2026-07-18")]}
    target = _only("Squat", priors)
    assert target["available"] is True
    assert target["metric"] == "e1rm"
    assert target["target"] == {"weight_kg": 100, "reps": 6}
    assert target["target_display"] == "100 kg × 6"
    assert target["kind"] == "progress"
    assert target["source"]["date"] == "2026-07-18"
    assert target["source"]["e1rm_kg"] == estimated_one_rep_max(100, 5)
    assert target["history_count"] == 1
    assert "100 kg × 6" in target["rationale"]
    assert "plus exactly one rep" in target["rationale"]


def test_bodyweight_target_uses_rep_metric():
    priors = {"pull-up": [_prior(10, None, workout_id=9, date="2026-07-18")]}
    target = _only("Pull-up", priors)
    assert target["metric"] == "reps"
    assert target["target"] == {"weight_kg": None, "reps": 11}
    assert target["target_display"] == "11 reps"
    assert target["source"]["weight_kg"] is None
    assert target["source"]["e1rm_kg"] is None
    assert "11 reps" in target["rationale"]


def test_zero_kg_is_bodyweight_target_not_zero_load():
    # An explicit 0 kg is bodyweight: the target must be reps, never a 0 kg load.
    priors = {"plank-pushup": [_prior(12, 0, workout_id=9)]}
    target = _only("Plank-pushup", priors)
    assert target["metric"] == "reps"
    assert target["target"] == {"weight_kg": None, "reps": 13}
    assert target["target_display"] == "13 reps"


def test_below_window_best_builds_back_toward_best():
    priors = {
        "bench": [
            _prior(5, 77.5, workout_id=9, date="2026-07-18"),  # most recent
            _prior(5, 82.5, workout_id=8, date="2026-07-11"),  # window best
        ]
    }
    target = _only("Bench", priors)
    # The target still anchors on the last real top set — never an invented jump.
    assert target["target"] == {"weight_kg": 77.5, "reps": 5}
    assert target["history_count"] == 2
    assert target["best"]["weight_kg"] == 82.5
    assert "Repeat your latest top set of 77.5 kg × 5" in target["rationale"]
    assert "rebuild toward your best of 82.5 kg × 5" in target["rationale"]


def test_most_recent_at_or_above_best_says_match_and_add_rep():
    priors = {
        "bench": [
            _prior(5, 85, workout_id=9, date="2026-07-18"),   # most recent + best
            _prior(5, 80, workout_id=8, date="2026-07-11"),
        ]
    }
    target = _only("Bench", priors)
    assert target["target"] == {"weight_kg": 85, "reps": 6}
    assert "85 kg × 6" in target["rationale"]
    assert "build back" not in target["rationale"]


def test_metric_follows_most_recent_exposure_and_separates_histories():
    # Most recent exposure is bodyweight; an older exposure was loaded. The
    # target must follow the most recent (reps) and only count compatible
    # bodyweight history — never mix a loaded top set into a rep target.
    priors = {
        "dip": [
            _prior(15, None, workout_id=9, date="2026-07-18"),  # most recent, bodyweight
            _prior(5, 40, workout_id=8, date="2026-07-11"),     # older, loaded
        ]
    }
    target = _only("Dip", priors)
    assert target["metric"] == "reps"
    assert target["target"] == {"weight_kg": None, "reps": 16}
    assert target["history_count"] == 1  # the loaded exposure is incompatible


def test_loaded_most_recent_ignores_older_bodyweight():
    priors = {
        "row": [
            _prior(5, 60, workout_id=9, date="2026-07-18"),     # most recent, loaded
            _prior(20, None, workout_id=8, date="2026-07-11"),  # older, bodyweight
        ]
    }
    target = _only("Row", priors)
    assert target["metric"] == "e1rm"
    assert target["target"] == {"weight_kg": 60, "reps": 6}
    assert target["history_count"] == 1


def test_recent_window_is_capped_and_best_ignores_older_heavy():
    # Five recent light exposures plus one very old heavy one. The heavy lift
    # falls outside the capped window, so it neither counts nor becomes "best".
    recent = [
        _prior(5, 70, workout_id=100 - i, date=f"2026-07-{18 - i:02d}")
        for i in range(MAX_PRIOR_EXPOSURES)
    ]
    oldest_heavy = _prior(5, 120, workout_id=1, date="2026-06-01")
    target = _only("Bench", {"bench": recent + [oldest_heavy]})
    assert target["history_count"] == MAX_PRIOR_EXPOSURES
    assert target["best"]["weight_kg"] == 70  # the old heavy is out of the window
    assert target["target"] == {"weight_kg": 70, "reps": 6}


def test_dedupes_case_insensitively_and_preserves_order():
    priors = {
        "squat": [_prior(5, 100, workout_id=9)],
        "bench": [_prior(5, 80, workout_id=8)],
    }
    result = build_targets(["Squat", "Bench", "squat", "  ", ""], priors)
    assert [t["exercise"] for t in result["targets"]] == ["Squat", "Bench"]
    assert result["provenance"] == TARGET_PROVENANCE
    assert "never auto-filled" in TARGET_PROVENANCE


# --------------------------------------------------------------------------- #
# Endpoint tests (read-only) over the shared authenticated client
# --------------------------------------------------------------------------- #

def _log_workout(date, title, sets):
    resp = client.post(
        "/api/workouts", json={"date": date, "title": title, "sets": sets}, headers=auth_headers()
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def _targets(*exercises, as_of="2026-07-23"):
    params = [("date", as_of), *(("exercise", name) for name in exercises)]
    resp = client.get("/api/workouts/targets", params=params, headers=auth_headers())
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_targets_endpoint_requires_auth():
    anon = TestClient(app)  # fresh cookie jar, never logged in
    assert anon.get("/api/workouts/targets", params={"date": "2026-07-23", "exercise": "Bench"}).status_code == 401


def test_targets_endpoint_grounds_in_prior_top_set():
    ex = "TargetProgBench"
    _log_workout("2026-05-01", "W0", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 80}])
    _log_workout("2026-05-08", "W1", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 82.5}])
    data = _targets(ex)
    target = data["targets"][0]
    assert target["available"] is True
    assert target["metric"] == "e1rm"
    assert target["source"]["date"] == "2026-05-08"  # the most recent exposure
    assert target["target"] == {"weight_kg": 82.5, "reps": 6}
    assert data["provenance"] == TARGET_PROVENANCE
    assert target["kind"] == "progress"
    _log_workout("2026-05-15", "W2", [{"exercise": ex, "set_index": 1, "reps": 4, "weight_kg": 80}])
    assert _targets(ex)["targets"][0]["kind"] == "rebuild"


def test_targets_endpoint_excludes_future_dated_entries():
    ex = "TargetFutureGuard"
    _log_workout("2026-05-01", "Past", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 60}])
    _log_workout("2999-01-01", "Future", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 200}])
    target = _targets(ex)["targets"][0]
    assert target["history_count"] == 1  # the future entry does not leak in
    assert target["source"]["date"] == "2026-05-01"
    assert target["target"] == {"weight_kg": 60, "reps": 6}


def test_targets_endpoint_uses_backdated_as_of_and_excludes_same_date():
    ex = "TargetBackdatedGuard"
    _log_workout("2026-04-30", "Prior", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 50}])
    _log_workout("2026-05-01", "Same day", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 70}])
    _log_workout("2026-05-02", "Later", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 90}])
    target = _targets(ex, as_of="2026-05-01")["targets"][0]
    assert target["history_count"] == 1
    assert target["source"]["date"] == "2026-04-30"
    assert target["target"] == {"weight_kg": 50, "reps": 6}


def test_targets_endpoint_requires_valid_date_and_rejects_overlong_name():
    missing = client.get("/api/workouts/targets", params={"exercise": "Bench"}, headers=auth_headers())
    invalid = client.get("/api/workouts/targets", params={"date": "not-a-date", "exercise": "Bench"}, headers=auth_headers())
    overlong = client.get("/api/workouts/targets", params={"date": "2026-07-23", "exercise": "x" * 81}, headers=auth_headers())
    assert missing.status_code == invalid.status_code == overlong.status_code == 422


def test_targets_endpoint_unknown_exercise_is_unavailable():
    target = _targets("NeverLoggedExerciseXYZ")["targets"][0]
    assert target["available"] is False
    assert target["history_count"] == 0


def test_targets_endpoint_dedupes_and_preserves_order():
    a, b = "TargetOrderA", "TargetOrderB"
    _log_workout("2026-05-01", "A", [{"exercise": a, "set_index": 1, "reps": 5, "weight_kg": 40}])
    _log_workout("2026-05-01", "B", [{"exercise": b, "set_index": 1, "reps": 5, "weight_kg": 50}])
    targets = _targets(a, b, a.lower())["targets"]
    assert [t["exercise"] for t in targets] == [a, b]


def test_targets_endpoint_is_read_only_and_never_mutates():
    ex = "TargetNoMutate"
    _log_workout("2026-04-01", "A", [{"exercise": ex, "set_index": 1, "reps": 5, "weight_kg": 50}])
    templates_before = client.get("/api/workout-templates", headers=auth_headers()).json()
    with connect() as conn:
        workouts_before = conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0]
        sets_before = conn.execute("SELECT COUNT(*) FROM workout_sets").fetchone()[0]

    for _ in range(3):
        assert client.get(
            "/api/workouts/targets", params={"date": "2026-07-23", "exercise": ex}, headers=auth_headers()
        ).status_code == 200

    with connect() as conn:
        workouts_after = conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0]
        sets_after = conn.execute("SELECT COUNT(*) FROM workout_sets").fetchone()[0]
    templates_after = client.get("/api/workout-templates", headers=auth_headers()).json()

    assert (workouts_after, sets_after) == (workouts_before, sets_before)
    assert templates_after == templates_before


def test_targets_success_is_private_and_not_stored():
    response = client.get(
        "/api/workouts/targets",
        params={"date": "2026-07-23", "exercise": "CacheTarget"},
        headers=auth_headers(),
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"


def test_targets_endpoint_retains_thirty_exercise_cap():
    names = [f"TargetCap{i}" for i in range(35)]
    assert len(_targets(*names)["targets"]) == 30


def test_suggested_targets_executable_dom_harness_passes():
    node = shutil.which("node")
    assert node, "node runtime required for Suggested-next DOM harness"
    harness = Path(__file__).parent / "assets" / "workout_targets_dom_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=Path(__file__).parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Suggested-next DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_target_kind_rebuild():
    target = _only("Bench", {"bench": [_prior(5, 80, 2, "2026-07-18"), _prior(5, 100)]})
    assert target["kind"] == "rebuild"
