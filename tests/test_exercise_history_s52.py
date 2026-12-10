"""One lift's recent history, read-only (S52).

The promises these tests hold:

* **It is the owner's.** ``GET /api/exercises/history`` is a 401 when logged
  out, like every other read of private training data, and it never writes.
* **Newest first, bounded.** Sessions come back newest date first (a second
  session on one date after the first), five by default, ``limit``/``offset``
  page through the rest and ``has_more`` says whether there is a next page.
  ``limit`` is capped so one URL cannot ask for an unbounded read.
* **One formula.** Every estimated 1RM in the reply is
  :func:`app.workout_review.estimated_one_rep_max` of the set it describes:
  per session for that session's best loaded set, and overall for the best set
  ever logged. Nothing here computes Epley a second time.
* **Matching is by name, the way the session matches it.** Trimmed and
  case-folded, so "  bench press " and "Bench Press" are one lift.
* **Bodyweight is not a 0 kg 1RM.** A lift with no load reports its most reps
  and no estimate.

Every workout here is synthetic and saved into pytest's temporary database.
"""
from __future__ import annotations

import pytest

from app.workout_review import estimated_one_rep_max
from test_api import auth_headers, client

HISTORY = "/api/exercises/history"
LIFT = "S52 Synthetic Bench"


def _save(headers, day: str, sets: list[tuple], *, title: str = "S52 synthetic session", exercise: str = LIFT) -> int:
    body = {
        "date": day,
        "title": title,
        "sets": [
            {"exercise": exercise, "set_index": index, "weight_kg": weight, "reps": reps}
            for index, (weight, reps) in enumerate(sets, start=1)
        ],
    }
    response = client.post("/api/workouts", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.fixture(scope="module")
def seeded():
    headers = auth_headers()
    ids = {
        "oldest": _save(headers, "2025-01-06", [(60, 8), (60, 8)]),
        "best": _save(headers, "2025-01-13", [(70, 5), (80, 3), (62.5, 8)]),
        "mid": _save(headers, "2025-01-20", [(65, 6), (65, 6)]),
        "same_day_first": _save(headers, "2025-01-27", [(66, 5)]),
        "same_day_second": _save(headers, "2025-01-27", [(67.5, 5)], title="S52 evening"),
        "recent": _save(headers, "2025-02-03", [(70, 4), (50, 0)]),
        "latest": _save(headers, "2025-02-10", [(72.5, 3), (72.5, 2)], exercise="  s52 synthetic bench "),
    }
    return headers, ids


def test_logged_out_is_401_and_says_so():
    client.cookies.clear()
    response = client.get(HISTORY, params={"exercise": LIFT})
    assert response.status_code == 401, response.text
    assert response.json()["detail"] == "Authentication required"
    assert response.headers["Cache-Control"] == "no-store, private"


def test_sessions_are_newest_first_and_five_by_default(seeded):
    _, ids = seeded
    response = client.get(HISTORY, params={"exercise": LIFT})
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store, private"
    data = response.json()
    assert [item["workout_id"] for item in data["sessions"]] == [
        ids["latest"], ids["recent"], ids["same_day_second"], ids["same_day_first"], ids["mid"],
    ]
    assert [item["date"] for item in data["sessions"]] == [
        "2025-02-10", "2025-02-03", "2025-01-27", "2025-01-27", "2025-01-20",
    ]
    assert data["limit"] == 5 and data["offset"] == 0
    assert data["total_sessions"] == 7
    assert data["has_more"] is True
    # The name the owner last logged it under, trimmed.
    assert data["exercise"] == "s52 synthetic bench"


def test_limit_and_offset_page_through_the_rest(seeded):
    _, ids = seeded
    data = client.get(HISTORY, params={"exercise": LIFT, "limit": 5, "offset": 5}).json()
    assert [item["workout_id"] for item in data["sessions"]] == [ids["best"], ids["oldest"]]
    assert data["has_more"] is False
    two = client.get(HISTORY, params={"exercise": LIFT, "limit": 2}).json()
    assert [item["workout_id"] for item in two["sessions"]] == [ids["latest"], ids["recent"]]
    assert two["has_more"] is True


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 201}, {"offset": -1}, {"exercise": "   "}, {"exercise": "x" * 81}])
def test_out_of_range_requests_are_refused(seeded, params):
    response = client.get(HISTORY, params={"exercise": LIFT, **params})
    assert response.status_code == 422, response.text


def test_sets_are_listed_as_logged_and_unperformed_sets_are_left_out(seeded):
    data = client.get(HISTORY, params={"exercise": LIFT, "limit": 2}).json()
    latest, recent = data["sessions"]
    assert [(item["set_index"], item["weight_kg"], item["reps"]) for item in latest["sets"]] == [(1, 72.5, 3), (2, 72.5, 2)]
    # A 0-rep row was not a set that happened.
    assert [(item["weight_kg"], item["reps"]) for item in recent["sets"]] == [(70, 4)]
    assert recent["title"] == "S52 synthetic session"


def test_every_estimate_is_the_existing_epley_helper(seeded):
    data = client.get(HISTORY, params={"exercise": LIFT, "limit": 200}).json()
    for session in data["sessions"]:
        loaded = [s for s in session["sets"] if s["weight_kg"]]
        expected = max(estimated_one_rep_max(s["weight_kg"], s["reps"]) for s in loaded)
        assert session["e1rm_kg"] == expected
        assert session["best_set"]["e1rm_kg"] == expected
        assert estimated_one_rep_max(session["best_set"]["weight_kg"], session["best_set"]["reps"]) == expected
    # 80 x 3 -> 88.0 beats 70 x 5 -> 81.7 and 72.5 x 3 -> 79.8.
    assert data["best_set"] == {
        "weight_kg": 80, "reps": 3, "e1rm_kg": estimated_one_rep_max(80, 3),
        "date": "2025-01-13", "workout_id": seeded[1]["best"],
    }
    assert data["estimated_1rm_kg"] == estimated_one_rep_max(80, 3) == 88.0


def test_the_overall_best_does_not_depend_on_the_page(seeded):
    page = client.get(HISTORY, params={"exercise": LIFT, "limit": 1}).json()
    assert page["best_set"]["workout_id"] == seeded[1]["best"]


def test_bodyweight_lift_reports_reps_and_no_estimate():
    headers = auth_headers()
    _save(headers, "2025-03-03", [(None, 8), (0, 10)], exercise="S52 Synthetic Pull-up")
    data = client.get(HISTORY, params={"exercise": "s52 synthetic pull-up"}).json()
    (session,) = data["sessions"]
    assert session["e1rm_kg"] is None
    assert session["best_set"] == {"weight_kg": None, "reps": 10, "e1rm_kg": None}
    assert data["best_set"]["reps"] == 10 and data["best_set"]["e1rm_kg"] is None
    assert data["estimated_1rm_kg"] is None


def test_an_unlogged_lift_is_an_empty_history_not_a_404():
    auth_headers()
    data = client.get(HISTORY, params={"exercise": "S52 never logged"}).json()
    assert data["sessions"] == [] and data["total_sessions"] == 0
    assert data["best_set"] is None and data["estimated_1rm_kg"] is None
    assert data["has_more"] is False
    assert data["exercise"] == "S52 never logged"
