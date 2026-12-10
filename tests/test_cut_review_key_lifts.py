"""Synthetic key-lift comparisons; no application storage needed."""
import sqlite3

import pytest

from app import main
from app import weekly_review as wr

WINDOW = {"start": "2026-10-19", "end": "2026-10-25"}


def row(name="Bench", load=100, reps=30, day="2026-10-19", workout=1):
    return {"exercise": name, "weight_kg": load, "reps": reps, "date": day, "workout_id": workout}


@pytest.mark.parametrize("load,status", [(110, "up"), (90, "down"), (100, "holding"),
                                         (102.5, "holding"), (97.5, "holding")])
def test_loaded_status_and_inclusive_boundary(load, status):
    lifts = wr.summarize_key_lifts([row(load=100, day="2026-10-05"), row(load=load)], window=WINDOW)
    assert lifts[0]["status"] == status
    assert lifts[0]["metric"] == "e1rm"
    assert lifts[0]["previous_best"]["e1rm_kg"] == 200


@pytest.mark.parametrize("reps,status", [(13, "up"), (12, "holding"), (11, "down")])
def test_bodyweight_reps_without_e1rm(reps, status):
    lifts = wr.summarize_key_lifts([row(load=0, reps=12, day="2026-10-18"),
                                   row(load=None, reps=reps)], window=WINDOW)
    lift = lifts[0]
    assert lift["status"] == status
    assert lift["metric"] == "reps"
    assert lift["best"]["e1rm_kg"] is None
    assert lift["previous_best"]["e1rm_kg"] is None
    assert lift["best"]["weight_kg"] is None


@pytest.mark.parametrize("prior,current", [(None, 80), (80, None)])
def test_no_compatible_prior_is_new(prior, current):
    lift = wr.summarize_key_lifts([row(load=prior, day="2026-10-18"),
                                  row(load=current)], window=WINDOW)[0]
    assert lift["status"] == "new"
    assert lift["previous_best"] is None


def test_ranking_cap_grouping_and_latest_spelling():
    rows = [row(" bench "), row("BENCH", workout=2, day="2026-10-25"),
            row("Z", workout=3), row("Z", workout=3), row("Z", workout=3),
            row("Alpha"), row("Beta"), row("Ignored", reps=0)]
    lifts = wr.summarize_key_lifts(rows, window=WINDOW)
    assert [lift["exercise"] for lift in lifts] == ["BENCH", "Z", "Alpha"]
    assert (lifts[0]["sessions"], lifts[0]["sets"]) == (2, 2)


def test_window_and_best_in_entire_prior_fortnight():
    rows = [row(load=999, day="2026-10-04"), row(load=999, day="2026-10-26"),
            row(load=110, day="2026-10-05"), row(load=90, day="2026-10-18"), row(load=100)]
    lift = wr.summarize_key_lifts(rows, window=WINDOW)[0]
    assert lift["status"] == "down"
    assert lift["previous_best"]["weight_kg"] == 110
    assert lift["best"]["weight_kg"] == 100


@pytest.mark.parametrize("statuses,verdict", [([], None), (["new"], None),
    (["up", "new"], "up"), (["holding", "up"], "holding"),
    (["down", "up"], "mixed"), (["down", "down", "new"], "down")])
def test_strength_verdict(statuses, verdict):
    cut = wr.summarize_cut_review({}, safety={}, key_lifts=[{"status": s} for s in statuses])
    assert cut["strength_verdict"] == verdict


def test_no_current_workouts_and_missing_storage():
    assert wr.summarize_key_lifts([row(day="2026-10-18")], window=WINDOW) == []
    cut = wr.summarize_cut_review({}, safety={})
    assert cut["key_lifts"] == [] and cut["strength_verdict"] is None
    with sqlite3.connect(":memory:") as conn:
        assert main._read_review_workout_sets(conn, WINDOW["start"], WINDOW["end"]) == []
