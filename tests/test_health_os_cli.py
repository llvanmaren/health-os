import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "health_os_cli.py"


def run_cli(db_path: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HEALTH_OS_DB": db_path}
    return subprocess.run([sys.executable, str(SCRIPT), *args], text=True, capture_output=True, env=env, check=False)


def test_health_os_cli_logs_and_reports_status():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "health.db")

        weight = run_cli(db_path, "log-weight", "82.4", "--date", "2026-06-23", "--notes", "morning")
        nutrition = run_cli(
            db_path,
            "log-nutrition",
            "--date",
            "2026-06-23",
            "--calories",
            "2400",
            "--protein",
            "180",
            "--carbs",
            "250",
            "--fat",
            "70",
            "--fiber",
            "35",
        )
        workout = run_cli(db_path, "log-workout", "--date", "2026-06-23", "--title", "Upper A", "--set", "Bench Press,5,80,8")
        status = run_cli(db_path, "status")

    assert weight.returncode == 0, weight.stderr
    assert "Logged weight: 82.4 kg" in weight.stdout
    assert nutrition.returncode == 0, nutrition.stderr
    assert "Logged nutrition" in nutrition.stdout
    assert workout.returncode == 0, workout.stderr
    assert "with 1 set" in workout.stdout
    assert status.returncode == 0, status.stderr
    assert "Latest weight: 82.4 kg" in status.stdout
    assert "Upper A" in status.stdout


# --------------------------------------------------------------------------
# A Telegram typo must not reach the database (audit slice 3)
# --------------------------------------------------------------------------

def _row_counts(db_path: str) -> dict:
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("body_metrics", "nutrition_days", "workouts")
        }


@pytest.mark.parametrize("bad", ["10/30/2026", "2026-13-01", "2026-10-32", "today", "20261030", ""])
def test_a_non_iso_date_is_refused_and_writes_nothing(bad):
    """A bare string reached the date column and broke /api/today/plan."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "health.db")
        assert run_cli(db_path, "log-weight", "82.4").returncode == 0
        before = _row_counts(db_path)

        result = run_cli(db_path, "log-weight", "82.4", "--date", bad)

        assert result.returncode != 0
        assert "YYYY-MM-DD" in result.stderr
        assert _row_counts(db_path) == before


@pytest.mark.parametrize("bad", ["0", "-1", "0.0", "nan", "inf", "-inf", "1000"])
def test_an_impossible_body_weight_is_refused_and_writes_nothing(bad):
    """A zero weight reached a division in the weekly review."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "health.db")
        assert run_cli(db_path, "log-weight", "82.4").returncode == 0
        before = _row_counts(db_path)

        result = run_cli(db_path, "log-weight", bad)

        assert result.returncode != 0
        assert _row_counts(db_path) == before


def test_a_plausible_weight_is_still_accepted():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "health.db")

        result = run_cli(db_path, "log-weight", "82.4", "--date", "2026-10-30")

        assert result.returncode == 0, result.stderr
        assert _row_counts(db_path)["body_metrics"] == 1


@pytest.mark.parametrize("command", ["status", "log-weight", "log-nutrition", "log-workout"])
def test_every_dated_command_validates_its_date(command):
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "health.db")
        extra = {
            "log-weight": ["82.4"],
            "log-nutrition": ["--calories", "2000", "--protein", "150", "--carbs", "200", "--fat", "60"],
            "log-workout": ["Session"],
        }.get(command, [])

        result = run_cli(db_path, command, *extra, "--date", "30-10-2026")

        assert result.returncode != 0
        assert "YYYY-MM-DD" in result.stderr


def test_the_default_date_is_the_owners_local_day():
    """The VPS runs in UTC, so date.today() rolls over at 17:00 local."""
    from app.clock import server_today

    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "health.db")

        assert run_cli(db_path, "log-weight", "82.4").returncode == 0

        import sqlite3

        with sqlite3.connect(db_path) as conn:
            stored = conn.execute("SELECT date FROM body_metrics").fetchone()[0]
        assert stored == server_today().isoformat()
