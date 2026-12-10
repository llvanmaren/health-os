"""Text producer contracts; every database is freshly created synthetic data."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from app import nutrition_knowledge as nk
from app.db_schema import SCHEMA

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/nutrition_checkin.py"
DAY = "2045-01-02"


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "synthetic #nutrition.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, ?)",
                     (json.dumps({"calorie_target": 2000, "protein_target_g": 120}), DAY))
    return path


def entry(path, calories=1500, protein=80, fat=None):
    with sqlite3.connect(path) as conn:
        row_id = conn.execute(
            "INSERT INTO nutrition_entries(date, meal, food_name, calories, protein_g, fat_g) "
            "VALUES (?, 'Dinner', 'Synthetic', ?, ?, ?)", (DAY, calories or 0, protein or 0, fat or 0),
        ).lastrowid
        nk.store(conn, "entry", row_id, nk.from_explicit_values(
            {"calories": calories, "protein_g": protein, "fat_g": fat}))


def run(path, *args):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(path), "--date", DAY, *args],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert len(result.stdout.splitlines()) <= 5
    return result.stdout


def test_no_food(database):
    assert run(database) == ""


def test_missing_db(tmp_path):
    path = tmp_path / "absent.db"
    assert run(path) == ""
    assert not path.exists()


def test_concern(database):
    entry(database)
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO coaching_profile_revisions(request_id, effective_date, nutrition_safety_status) "
                     "VALUES ('synthetic-concern', ?, 'concern')", (DAY,))
    assert run(database) == ""


def test_under_protein(database):
    entry(database)
    assert run(database) == (
        "Evening check-in — Mon 2 Jan\n"
        "Calories: 1500 / 2000 kcal (500 left)\n"
        "Protein: 80 / 120 g (40 to go)\n"
        "Fat: unknown g\n"
        "If useful, a protein-forward snack: Greek yogurt, cottage cheese, or a shake with about 40 g protein.\n"
    )


def test_rounding_is_display_only():
    from copy import deepcopy
    from scripts.nutrition_checkin import format_checkin

    guidance = {
        "date": DAY, "missing": [],
        "evidence": {
            "source": "entries",
            "nutrients": {"calories": {"value": 1518.3}, "protein_g": {"value": 81.7}, "fat_g": {"value": None}},
            "targets": {"calories": 2000.4, "protein_g": 132.4},
            "remaining": {"calories": 482.1, "protein_g": 50.7, "fat_g": None},
        },
    }
    original = deepcopy(guidance)
    assert format_checkin(guidance).splitlines() == [
        "Evening check-in — Mon 2 Jan",
        "Calories: 1518 / 2000 kcal (482 left)",
        "Protein: 82 / 132 g (51 to go)",
        "Fat: unknown g",
        "Still room for a proper meal — build it around ~51 g protein (chicken, fish, eggs, tofu or Greek yogurt).",
    ]
    assert guidance == original


def test_rounded_zero_gap_is_met(database):
    entry(database, 1999.6, 119.6)
    output = run(database)
    assert "Calories: 2000 / 2000 kcal (on target)" in output
    assert "Protein: 120 / 120 g (target met)" in output
    assert "Targets met. Nothing to fix tonight." in output


@pytest.mark.parametrize("calories,status", [
    (1899, "101 left"), (1900, "on target"), (1955, "on target"),
    (2045, "on target"), (2100, "on target"), (2100.4, "on target"),
    (2100.6, "101 over"), (2150, "150 over"),
])
def test_calorie_tolerance(database, calories, status):
    entry(database, calories, 120)
    output = run(database)
    assert f"kcal ({status})" in output
    assert ("compensate" in output) == ("over" in status)


def test_small_excess_with_low_protein_preserves_abstention(database):
    entry(database, 2045, 80)
    output = run(database)
    assert "compensate" not in output
    assert "(" not in output
    assert "snack" not in output
    assert "proper meal" not in output


@pytest.mark.parametrize("calories,protein,kind,gap", [
    (1400, 100, "meal", 20), (1401, 100, "snack", 20),
    (1500, 70, "meal", 50), (1500, 71, "snack", 49),
    (1500, 80.3, "snack", 40), (1400.4, 100.4, "calories", 20),
    (1500, 70.4, "meal", 50), (1400, 100.6, "calories", 19),
])
def test_suggestion_sizing(database, calories, protein, kind, gap):
    entry(database, calories, protein)
    suggestion = run(database).splitlines()[-1]
    if kind == "meal":
        assert suggestion == (
            f"Still room for a proper meal — build it around ~{gap} g protein "
            "(chicken, fish, eggs, tofu or Greek yogurt)."
        )
    elif kind == "snack":
        assert "protein-forward snack" in suggestion
        assert f"about {gap} g protein." in suggestion
    else:
        assert "Add roughly 600 kcal" in suggestion
        assert f"{gap} g protein" in suggestion


@pytest.mark.parametrize("protein", [100, 101, 120])
def test_protein_boundaries(database, protein):
    entry(database, protein=protein)
    output = run(database)
    if protein == 100:
        assert "about 20 g protein" in output
    elif protein == 101:
        assert "Add roughly 500 kcal" in output
        assert "19 g protein" in output
    else:
        assert "target met" in output
        assert "snack" not in output


def test_over_calories(database):
    entry(database, 2200, 130)
    output = run(database)
    assert "200 over" in output
    assert "target met" in output
    assert "No need to compensate; tomorrow is a normal day." in output


def test_conflicting(database):
    entry(database, 2200, 80)
    output = run(database)
    assert "Protein: 80 / 120 g\n" in output
    assert "Calories: 2200 / 2000 kcal\n" in output
    assert "protein for tomorrow’s first meal" in output
    assert "(" not in output
    assert "snack" not in output


@pytest.mark.parametrize("calories,protein", [(None, 80), (1500, None)])
def test_incomplete(database, calories, protein):
    entry(database, calories, protein)
    output = run(database)
    assert "Some logged nutrition is incomplete" in output
    assert "unknown" in output
    assert "(" not in output
    assert "snack" not in output


def test_missing_targets(database):
    entry(database)
    with sqlite3.connect(database) as conn:
        conn.execute("DELETE FROM app_settings WHERE key = 'goals'")
    output = run(database)
    assert "Calories: 1500 kcal\nProtein: 80 g\n" in output
    assert "(" not in output
    assert "snack" not in output


@pytest.mark.parametrize("goals,expected", [
    ({"protein_target_g": 120}, "Calories: 1500 kcal\nProtein: 80 / 120 g (40 to go)"),
    ({"calorie_target": 2000}, "Calories: 1500 / 2000 kcal (500 left)\nProtein: 80 g"),
])
def test_one_missing_target(database, goals, expected):
    entry(database)
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE app_settings SET value = ? WHERE key = 'goals'", (json.dumps(goals),))
    output = run(database)
    assert expected in output
    assert "snack" not in output


def test_future_goals_are_not_used(database):
    """Goals that start tomorrow are not quoted today; the gate is effective_date."""
    entry(database)
    with sqlite3.connect(database) as conn:
        conn.execute(
            "UPDATE app_settings SET value = ? WHERE key = 'goals'",
            (json.dumps({"calorie_target": 2000, "protein_target_g": 120, "effective_date": "2045-01-03"}),),
        )
    assert "Calories: 1500 kcal\nProtein: 80 g\n" in run(database)


def test_a_goal_saved_in_the_evening_still_applies_to_that_local_day(database):
    """A UTC updated_at stamped tomorrow must not hide the targets (audit slice 3)."""
    entry(database)
    with sqlite3.connect(database) as conn:
        conn.execute(
            "UPDATE app_settings SET value = ?, updated_at = '2045-01-03 02:00:00' WHERE key = 'goals'",
            (json.dumps({"calorie_target": 2000, "protein_target_g": 120, "effective_date": DAY}),),
        )
    assert "Calories: 1500 / 2000 kcal (500 left)" in run(database)


def test_manual_summary(database):
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO nutrition_days(date, calories, protein_g) VALUES (?, 2000, 120)", (DAY,))
        nk.store(conn, "day_summary", DAY, nk.from_explicit_values({"calories": 2000, "protein_g": 120}))
    assert "Targets met. Nothing to fix tonight." in run(database)


def test_on_target(database):
    entry(database, 2000, 120)
    output = run(database)
    assert "on target" in output
    assert "Targets met. Nothing to fix tonight." in output


def test_read_only(database, monkeypatch, capsys):
    from scripts import nutrition_checkin as checkin
    entry(database)
    before = (database.stat().st_mtime_ns, hashlib.sha256(database.read_bytes()).digest())
    original = checkin.load_daily_guidance

    def inspect_connection(conn, day, phase):
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM nutrition_entries")
        assert phase == "evening"
        return original(conn, day, phase)

    monkeypatch.setattr(checkin, "load_daily_guidance", inspect_connection)
    assert checkin.main(["--db", str(database), "--date", DAY]) == 0
    assert capsys.readouterr().out.startswith("Evening check-in")
    assert before == (database.stat().st_mtime_ns, hashlib.sha256(database.read_bytes()).digest())


def test_default_date_is_vancouver(database, monkeypatch, capsys):
    from scripts import nutrition_checkin as checkin

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert str(tz) == "America/Vancouver"
            return datetime(2045, 1, 3, 2, tzinfo=timezone.utc).astimezone(tz)

    entry(database)
    monkeypatch.setattr(checkin, "datetime", FrozenDatetime)
    monkeypatch.setenv("HEALTH_OS_DB", str(database))
    assert checkin.main([]) == 0
    assert capsys.readouterr().out.startswith("Evening check-in — Mon 2 Jan\n")


@pytest.mark.parametrize("fat_goal", [None, 80])
def test_real_calorie_gap(database, fat_goal):
    from app.main import Goals
    goals = Goals(calorie_target=2800, protein_target_g=180, fat_g=fat_goal)
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE app_settings SET value = ? WHERE key = 'goals'",
                     (goals.model_dump_json(),))
    entry(database, 2232, 161, 40)
    output = run(database)
    assert "568 left" in output
    assert "Fat: 40" + (" / 80 g" if fat_goal else " g") in output
    suggestion = output.splitlines()[-1]
    assert "Add roughly 568 kcal" in suggestion
    assert "19 g protein" in suggestion
    assert "peanut butter toast" in suggestion
    assert ("fat is below target" in suggestion) == (fat_goal is not None)
    assert "nothing to fix" not in output.lower()


@pytest.mark.parametrize("calorie_gap", [150, 151, 150.1, 150.01])
@pytest.mark.parametrize("protein_gap", [0, 19, 20])
def test_close_enough_requires_both_boundaries(database, calorie_gap, protein_gap):
    entry(database, 2000 - calorie_gap, 120 - protein_gap)
    output = run(database)
    close = "nothing to fix" in output.lower()
    assert close == (calorie_gap <= 150 and protein_gap < 20)
    if calorie_gap > 150 and protein_gap < 20:
        assert f"Add roughly {round(calorie_gap)} kcal" in output
        assert "peanut butter toast" in output
    if protein_gap == 20:
        assert "20 g protein" in output


def test_missing_goals_do_not_claim_nothing_to_fix(database):
    entry(database, 1500, 101)
    with sqlite3.connect(database) as conn:
        conn.execute("DELETE FROM app_settings WHERE key = 'goals'")
    assert "nothing to fix" not in run(database).lower()
