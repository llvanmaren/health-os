"""S41: ``GET /api/today/plan`` names the next saved session.

Two layers, like ``tests/test_today_plan.py``:

* Pure unit tests over ``app.today_plan.next_session``: never-done first in
  list order, otherwise least recent, ties by list order, a workout today or
  no templates gives ``None``, and a workout whose title matches no template
  is ignored.
* Endpoint tests: the field is additive (``actions`` unchanged), read only,
  bounded to the plan date, and only stored templates count.
"""

import json

import pytest

from app.db import connect, init_db
from app.today_plan import next_session
from test_api import auth_headers, client


def _template(key, title, *names):
    return {"key": key, "title": title, "exercises": [{"name": name, "sets": 3} for name in names]}


UPPER_A = _template("upper-a", "Upper A", "Bench press", "Barbell row", "Overhead press")
LOWER_A = _template("lower-a", "Lower A", "Back squat", "Romanian deadlift", "Leg curl")
UPPER_B = _template("upper-b", "Upper B", "Incline press", "Pull-up")
LOWER_B = _template("lower-b", "Lower B", "Deadlift")
TEMPLATES = [UPPER_A, LOWER_A, UPPER_B, LOWER_B]


def _pick(workouts, templates=TEMPLATES, date="2026-11-15"):
    return next_session(date=date, templates=templates, workouts=workouts)


# --------------------------------------------------------------------------- #
# Pure selection
# --------------------------------------------------------------------------- #

def test_never_done_templates_come_first_in_list_order():
    session = _pick([
        {"title": "Upper A", "date": "2026-11-10"},
        {"title": "Lower A", "date": "2026-11-11"},
    ])
    assert session == {
        "template_key": "upper-b",
        "title": "Upper B",
        "last_done": None,
        "exercise_count": 2,
        "lead_exercises": ["Incline press", "Pull-up"],
    }


def test_no_workouts_at_all_gives_the_first_template():
    assert _pick([])["template_key"] == "upper-a"


def test_least_recent_wins_once_every_template_is_done():
    session = _pick([
        {"title": "Upper A", "date": "2026-11-12"},
        {"title": "Lower A", "date": "2026-11-13"},
        {"title": "Upper B", "date": "2026-11-09"},
        {"title": "Lower B", "date": "2026-11-10"},
    ])
    assert session["template_key"] == "upper-b"
    assert session["last_done"] == "2026-11-09"


def test_last_done_is_the_newest_workout_with_that_title():
    session = _pick([
        {"title": "Upper A", "date": "2026-11-01"},
        {"title": "Upper A", "date": "2026-11-12"},
        {"title": "Lower A", "date": "2026-11-11"},
        {"title": "Upper B", "date": "2026-11-13"},
        {"title": "Lower B", "date": "2026-11-14"},
    ])
    # Upper A's newest is 12 Nov, so Lower A (11 Nov) is the least recent.
    assert session["template_key"] == "lower-a"
    assert session["last_done"] == "2026-11-11"
    assert session["lead_exercises"] == ["Back squat", "Romanian deadlift"]
    assert session["exercise_count"] == 3


def test_ties_keep_list_order():
    same_day = [{"title": t["title"], "date": "2026-11-10"} for t in TEMPLATES]
    assert _pick(same_day)["template_key"] == "upper-a"
    assert _pick(same_day, templates=[LOWER_B, UPPER_A])["template_key"] == "lower-b"


def test_a_workout_dated_today_gives_none():
    assert _pick([{"title": "Upper A", "date": "2026-11-15"}]) is None
    # Even one whose title matches no template: the day is trained.
    assert _pick([{"title": "Easy run", "date": "2026-11-15"}]) is None


def test_no_templates_gives_none():
    assert _pick([], templates=[]) is None
    assert _pick([{"title": "Upper A", "date": "2026-11-10"}], templates=[]) is None


def test_a_workout_whose_title_matches_no_template_is_ignored():
    base = _pick([{"title": "Upper A", "date": "2026-11-10"}])
    noisy = _pick([
        {"title": "Upper A", "date": "2026-11-10"},
        {"title": "upper b", "date": "2026-11-12"},  # case differs: no match
        {"title": "Mobility", "date": "2026-11-13"},
    ])
    assert base == noisy
    assert noisy["template_key"] == "lower-a"


def test_rows_after_the_plan_date_are_ignored():
    session = _pick([{"title": "Upper A", "date": "2026-11-20"}])
    assert session["template_key"] == "upper-a"
    assert session["last_done"] is None


def test_one_exercise_and_no_exercises():
    assert _pick([], templates=[LOWER_B])["lead_exercises"] == ["Deadlift"]
    empty = _pick([], templates=[_template("empty", "Empty")])
    assert empty["lead_exercises"] == [] and empty["exercise_count"] == 0


def test_selection_is_deterministic_and_pure():
    workouts = [{"title": "Upper A", "date": "2026-11-10"}]
    templates = json.loads(json.dumps(TEMPLATES))
    first = _pick(workouts, templates=templates)
    assert first == _pick(workouts, templates=templates)
    assert templates == TEMPLATES and workouts == [{"title": "Upper A", "date": "2026-11-10"}]


# --------------------------------------------------------------------------- #
# Endpoint
# --------------------------------------------------------------------------- #

@pytest.fixture(autouse=True)
def isolate_session_rows():
    init_db()
    with connect() as conn:
        original = conn.execute(
            "SELECT value, updated_at FROM app_settings WHERE key = 'workout_templates'"
        ).fetchone()
        workout_ids = {row[0] for row in conn.execute("SELECT id FROM workouts").fetchall()}
    try:
        yield
    finally:
        with connect() as conn:
            for (workout_id,) in conn.execute("SELECT id FROM workouts").fetchall():
                if workout_id not in workout_ids:
                    conn.execute("DELETE FROM workout_sets WHERE workout_id = ?", (workout_id,))
                    conn.execute("DELETE FROM workouts WHERE id = ?", (workout_id,))
            if original is None:
                conn.execute("DELETE FROM app_settings WHERE key = 'workout_templates'")
            else:
                conn.execute(
                    "INSERT INTO app_settings(key, value, updated_at) VALUES ('workout_templates', ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (original["value"], original["updated_at"]),
                )


def _save_templates(templates):
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('workout_templates', ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
            (json.dumps({"templates": templates}),),
        )


def _clear_templates():
    with connect() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = 'workout_templates'")


def _add_workout(date, title):
    with connect() as conn:
        conn.execute("INSERT INTO workouts(date, title) VALUES (?, ?)", (date, title))


def _plan(date):
    response = client.get(f"/api/today/plan?date={date}", headers=auth_headers())
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, private"
    return response.json()


# Titles unique to this module, so rows other suites leave in the shared
# test DB can never match them.
S41_TEMPLATES = [
    _template("s41-upper", "S41 Upper", "Bench press", "Barbell row"),
    _template("s41-lower", "S41 Lower", "Back squat", "Romanian deadlift", "Leg curl"),
]


def test_endpoint_names_the_least_recent_saved_template():
    _save_templates(S41_TEMPLATES)
    _add_workout("2045-03-01", "S41 Upper")
    _add_workout("2045-03-02", "S41 Lower")
    _add_workout("2045-03-03", "S41 Upper")
    payload = _plan("2045-03-05")
    assert payload["session"] == {
        "template_key": "s41-lower",
        "title": "S41 Lower",
        "last_done": "2045-03-02",
        "exercise_count": 3,
        "lead_exercises": ["Back squat", "Romanian deadlift"],
    }
    assert set(payload) == {"date", "actions", "session"}


def test_endpoint_is_bounded_to_the_plan_date():
    _save_templates(S41_TEMPLATES)
    _add_workout("2045-04-01", "S41 Upper")
    _add_workout("2045-04-09", "S41 Lower")  # after the plan date
    session = _plan("2045-04-05")["session"]
    assert session["template_key"] == "s41-lower"
    assert session["last_done"] is None


def test_endpoint_gives_null_after_a_workout_today():
    _save_templates(S41_TEMPLATES)
    _add_workout("2045-05-05", "Anything at all")
    assert _plan("2045-05-05")["session"] is None
    assert _plan("2045-05-06")["session"] is not None


def test_endpoint_gives_null_without_saved_templates():
    # The built-in starter templates are not the owner's: they never count.
    _clear_templates()
    assert _plan("2045-06-05")["session"] is None


def test_endpoint_gives_null_for_an_unreadable_templates_row():
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('workout_templates', 'not json', CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP"
        )
    assert _plan("2045-06-06")["session"] is None


def test_actions_are_unchanged_by_the_session_field():
    _clear_templates()
    _add_workout("2045-07-01", "S41 Upper")
    without = _plan("2045-07-04")
    _save_templates(S41_TEMPLATES)
    with_session = _plan("2045-07-04")
    assert with_session["session"]["template_key"] == "s41-lower"
    assert with_session["actions"] == without["actions"]
    assert with_session["date"] == without["date"]


def test_endpoint_stays_read_only():
    _save_templates(S41_TEMPLATES)
    with connect() as conn:
        before = (
            conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0],
            conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'workout_templates'").fetchone()[:],
        )
    for _ in range(3):
        _plan("2045-08-01")
    with connect() as conn:
        after = (
            conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0],
            conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'workout_templates'").fetchone()[:],
        )
    assert before == after
