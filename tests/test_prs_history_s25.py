"""Personal-record detection over stored sets (S25 / backlog B8).

Synthetic sets only. Three facts are under test here:

* ``/api/exercises`` carries the per-rep-count bests the live session badge
  needs, so a volume day can light it up at all;
* ``GET /api/workouts/{id}`` reports which exercises in a *stored* session beat
  the owner's whole logged history, by the same three claims the badge makes;
* the Cut Review only calls a week a new best when it beat all of that history,
  never when it merely beat the fortnight the card compares.
"""
from datetime import timedelta

import pytest

from app import db
from app import main
from app import weekly_review as wr
from app.clock import server_today
from app.workout_review import session_records
from tests.test_api import auth_headers, client

URL = "/api/coaching/weekly-review"


def _log(name, date, sets, title="S25 synthetic"):
    response = client.post("/api/workouts", headers=auth_headers(), json={
        "date": date, "title": title, "sets": [
            {"exercise": name, "set_index": index, "weight_kg": weight, "reps": reps}
            for index, (weight, reps) in enumerate(sets, 1)]})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _records(workout_id):
    response = client.get(f"/api/workouts/{workout_id}", headers=auth_headers())
    assert response.status_code == 200, response.text
    return response.json()["workout"]["records"]


def _library(name):
    exercises = client.get("/api/exercises", headers=auth_headers()).json()["exercises"]
    return next(item for item in exercises if item["name"] == name)


def test_the_library_carries_the_heaviest_load_for_each_rep_count():
    name = "S25 rep bests press"
    _log(name, "2026-02-01", [(140, 1), (100, 8)])
    _log(name, "2026-02-08", [(100, 9)])
    exercise = _library(name)
    assert exercise["rep_bests"] == {"1": 140, "8": 100, "9": 100}
    # The two all-time numbers are unchanged by the addition, which is the
    # whole point: neither of them can see the ninth rep at 100 kg.
    assert exercise["best_weight_kg"] == 140
    assert exercise["best_e1rm_kg"] == 144.7


def test_a_volume_day_is_a_record_the_two_all_time_numbers_cannot_see():
    name = "S25 volume day squat"
    first = _log(name, "2026-02-01", [(140, 1), (100, 8)])
    volume = _log(name, "2026-02-08", [(140, 1), (100, 9)])
    assert _records(first) == []  # nothing logged before it
    record = _records(volume)[0]
    assert record["exercise"] == name
    assert record["claims"] == ["reps"]
    assert record["metric"] == "e1rm"


def test_a_heavier_single_claims_the_load_and_the_estimate():
    name = "S25 heavier single deadlift"
    _log(name, "2026-02-01", [(140, 1)])
    heavier = _log(name, "2026-02-08", [(145, 1)])
    record = _records(heavier)[0]
    # The heaviest load yet is the heaviest at every rep count too, so the rep
    # claim is not restated beside it.
    assert record["claims"] == ["load", "e1rm"]
    assert (record["weight_kg"], record["reps"], record["e1rm_kg"]) == (145, 1, 149.8)
    assert record["previous_best"] == 144.7


def test_a_repeated_session_sets_no_record():
    name = "S25 repeated row"
    _log(name, "2026-02-01", [(100, 8)])
    repeated = _log(name, "2026-02-08", [(100, 8)])
    assert _records(repeated) == []


def test_a_first_exposure_is_a_first_time_and_never_a_personal_best():
    name = "S25 first ever curl"
    assert _records(_log(name, "2026-02-01", [(30, 10)])) == []


def test_bodyweight_records_are_counted_in_reps_and_never_crossed_with_load():
    name = "S25 bodyweight pull-up"
    _log(name, "2026-02-01", [(0, 10)])
    more = _log(name, "2026-02-08", [(None, 12)])
    record = _records(more)[0]
    assert (record["metric"], record["reps"], record["previous_best"]) == ("reps", 12, 10)
    assert record["weight_kg"] is None and record["e1rm_kg"] is None
    # A weighted session afterwards has no loaded history to beat, so it is a
    # first time for that metric rather than a record against rep counts.
    assert _records(_log(name, "2026-02-15", [(20, 5)])) == []


def test_the_second_session_of_one_day_compares_against_the_first():
    name = "S25 same day press"
    _log(name, "2026-02-01", [(100, 5)])
    second = _log(name, "2026-02-01", [(105, 5)])
    assert _records(second)[0]["claims"] == ["load", "e1rm"]


def test_a_record_is_derived_on_every_read_and_never_stored():
    name = "S25 edited session fly"
    _log(name, "2026-02-01", [(100, 5)])
    later = _log(name, "2026-02-08", [(105, 5)])
    assert _records(later)[0]["claims"] == ["load", "e1rm"]
    response = client.put(f"/api/workouts/{later}", headers=auth_headers(), json={
        "date": "2026-02-08", "title": "S25 synthetic", "sets": [
            {"exercise": name, "set_index": 1, "weight_kg": 100, "reps": 5}]})
    assert response.status_code == 200, response.text
    # Editing the load away removes the record with it; nothing was kept.
    assert _records(later) == []


@pytest.mark.parametrize("sets", [[(0, 0)], [(None, 0)]])
def test_a_session_with_nothing_performed_claims_nothing(sets):
    name = f"S25 unperformed {len(sets)} {sets[0][1]}"
    _log(name, "2026-02-01", [(100, 5)])
    assert _records(_log(name, "2026-02-08", sets)) == []


def test_session_records_without_history_make_no_claim():
    rows = [{"exercise": "Bench", "weight_kg": 100, "reps": 5}]
    assert session_records(rows, None) == []
    assert session_records(rows, {}) == []
    # A rep best is only a claim once some rep count has been recorded.
    assert session_records(rows, {"bench": {
        "weight_kg": 100, "e1rm_kg": 116.7, "reps": None, "rep_bests": {}}}) == []


def test_key_lifts_claim_a_new_best_only_against_all_of_history():
    window = {"start": "2026-10-19", "end": "2026-10-25"}
    rows = [{"exercise": "Bench", "weight_kg": 100, "reps": 5,
             "date": "2026-10-12", "workout_id": 1},
            {"exercise": "Bench", "weight_kg": 105, "reps": 5,
             "date": "2026-10-20", "workout_id": 2}]
    # Up against the compared fortnight, but the owner has pressed 120 kg
    # before, so the week is not a new best and the card must not say so.
    beaten = wr.summarize_key_lifts(rows, window=window, prior_bests={
        "bench": {"weight_kg": 120, "e1rm_kg": 140.0, "reps": None, "rep_bests": {"5": 120}}})
    assert beaten[0]["status"] == "up"
    assert beaten[0]["record"] is None
    best = wr.summarize_key_lifts(rows, window=window, prior_bests={
        "bench": {"weight_kg": 100, "e1rm_kg": 116.7, "reps": None, "rep_bests": {"5": 100}}})
    assert best[0]["record"]["claims"] == ["load", "e1rm"]
    # A caller that cannot supply history says nothing rather than guessing.
    assert wr.summarize_key_lifts(rows, window=window)[0]["record"] is None


def test_the_weekly_review_carries_the_record_it_can_prove(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "s25-key-lifts.db")
    db.init_db()
    as_of = server_today()
    window = wr.week_windows(as_of)["current_week"]
    start = main.date.fromisoformat(window["start"])
    _log("Synthetic squat", (start - timedelta(days=40)).isoformat(), [(100, 5)])
    _log("Synthetic squat", window["start"], [(105, 5)])
    lift = client.get(URL, headers=auth_headers()).json()["cut_review"]["key_lifts"][0]
    assert lift["exercise"] == "Synthetic squat"
    assert lift["record"]["claims"] == ["load", "e1rm"]
    # The prior session is outside the compared fortnight, so "up" was never
    # available to describe it — only the all-time comparison can.
    assert lift["status"] == "new"


def test_prior_bests_survive_a_database_without_workout_storage(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / "empty.db") as conn:
        conn.row_factory = sqlite3.Row
        assert main.prior_exercise_bests(conn, ["bench"], before_date="2026-01-01") == {}
    assert main.prior_exercise_bests(None, [], before_date="2026-01-01") == {}
