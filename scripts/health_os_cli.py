#!/usr/bin/env python3
"""Local command helper for Hermes-driven Personal Health OS logging.

This runs on the VPS next to the SQLite DB, so Hermes can fulfill Telegram
requests such as "health status" or "log weight 82.4" without storing app
passwords or bypassing the public web app's browser security model.
"""
from __future__ import annotations

import argparse
import math
import os
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Any

# One definition of "today" for the whole project, including this helper: the
# VPS runs in UTC, so date.today() rolls over at 17:00 where the owner lives.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.clock import server_today  # noqa: E402

DB_PATH = Path(os.environ.get("HEALTH_OS_DB", "/var/lib/personal-health-os/health_os.db"))
SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS nutrition_days (
  date TEXT PRIMARY KEY,
  calories INTEGER NOT NULL DEFAULT 0,
  protein_g REAL NOT NULL DEFAULT 0,
  carbs_g REAL NOT NULL DEFAULT 0,
  fat_g REAL NOT NULL DEFAULT 0,
  fiber_g REAL NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS nutrition_day_revisions (
  entry_date TEXT PRIMARY KEY,
  revision INTEGER NOT NULL CHECK (revision >= 0),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Revisions belong to the database so an exact prior application remains safe.
-- AFTER INSERT does not run for the UPDATE arm of an UPSERT. New identities start
-- at zero; retained identities advance even after hard deletion. No backfill.
CREATE TRIGGER IF NOT EXISTS trg_nutrition_days_revision_insert
AFTER INSERT ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(entry_date,revision) VALUES (NEW.date,0)
    ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_days_revision_update
AFTER UPDATE ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(entry_date,revision) VALUES (OLD.date,1)
    ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1,updated_at=CURRENT_TIMESTAMP;
  INSERT INTO nutrition_day_revisions(entry_date,revision)
    SELECT NEW.date,1 WHERE NEW.date IS NOT OLD.date
    ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_days_revision_delete
AFTER DELETE ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(entry_date,revision) VALUES (OLD.date,1)
    ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;

CREATE TABLE IF NOT EXISTS body_metrics (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date TEXT NOT NULL,
  weight_kg REAL,
  body_fat_pct REAL,
  waist_cm REAL,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS workouts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date TEXT NOT NULL,
  title TEXT NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  idempotency_key TEXT CHECK (idempotency_key IS NULL OR length(idempotency_key) BETWEEN 8 AND 200)
);
CREATE TABLE IF NOT EXISTS workout_sets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workout_id INTEGER NOT NULL REFERENCES workouts(id) ON DELETE CASCADE,
  exercise TEXT NOT NULL,
  set_index INTEGER NOT NULL,
  reps INTEGER NOT NULL,
  weight_kg REAL,
  rpe REAL,
  notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS workout_revisions (
  workout_id INTEGER PRIMARY KEY,
  revision INTEGER NOT NULL CHECK (revision >= 0),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


MAX_PLAUSIBLE_WEIGHT_KG = 500


def iso_date(value: str) -> str:
    """Accept only a real YYYY-MM-DD day.

    A non-ISO string used to reach the date column unchecked, and
    /api/today/plan raises on it the next time the day is read.
    """
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a date; use YYYY-MM-DD") from None
    if parsed.isoformat() != value:
        raise argparse.ArgumentTypeError(f"{value!r} is not a date; use YYYY-MM-DD")
    return value


def body_weight_kg(value: str) -> float:
    """Accept only a finite, plausible body weight.

    Zero reached a division in the weekly review, whose guard covers only the
    number of elapsed days.
    """
    try:
        weight = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number") from None
    if not math.isfinite(weight) or not 0 < weight <= MAX_PLAUSIBLE_WEIGHT_KG:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a body weight; expected more than 0 and at most {MAX_PLAUSIBLE_WEIGHT_KG} kg"
        )
    return weight


def connect() -> sqlite3.Connection:
    """Open the database for a write command, creating the schema if needed.

    A log command may be the first thing ever to touch the file, so this path
    keeps running the embedded schema copy. Read commands must not: see
    ``connect_read_only`` below (code review #8 residue).
    """
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def connect_read_only() -> sqlite3.Connection | None:
    """Open the database read-only for `status`, or return None if there is none.

    `status` used to run the embedded schema copy like the log commands do, so a
    Telegram "health status" wrote DDL — on the live database the web app owns
    and has since migrated — to answer a question. It now opens the existing
    file with ``mode=ro`` and ``query_only``, and a database that does not exist
    yet reads as "not logged" instead of being brought into existence by a
    question. Only the log commands below may still create the schema.
    """
    if not DB_PATH.exists():
        return None
    # Same read-only opening the web app uses for its own reads (app/db.py).
    uri = DB_PATH.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA query_only = ON")
        return conn
    except BaseException:
        conn.close()
        raise


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row else None


def fmt_num(value: Any, suffix: str = "") -> str:
    if value is None:
        return "not logged"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"{value}{suffix}"


def read_one(conn: sqlite3.Connection | None, table: str, sql: str, parameters: tuple = ()) -> dict[str, Any] | None:
    """Read one row, treating a table the writer has not created yet as empty.

    A read path never creates the table it is about to query, so a database
    older than a feature reports that feature as "not logged".
    """
    if conn is None:
        return None
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return None
    return row_dict(conn.execute(sql, parameters).fetchone())


def cmd_status(args: argparse.Namespace) -> int:
    target_date = args.date or server_today().isoformat()
    conn = connect_read_only()
    try:
        nutrition = read_one(conn, "nutrition_days", "SELECT * FROM nutrition_days WHERE date = ?", (target_date,))
        latest_weight = read_one(conn, "body_metrics", "SELECT * FROM body_metrics WHERE weight_kg IS NOT NULL ORDER BY date DESC, id DESC LIMIT 1")
        latest_workout = read_one(conn, "workouts", "SELECT * FROM workouts ORDER BY date DESC, id DESC LIMIT 1")
    finally:
        if conn is not None:
            conn.close()
    print(f"Health OS status for {target_date}")
    if nutrition:
        print(f"Nutrition: {nutrition['calories']} kcal, P {fmt_num(nutrition['protein_g'], 'g')}, C {fmt_num(nutrition['carbs_g'], 'g')}, F {fmt_num(nutrition['fat_g'], 'g')}, fiber {fmt_num(nutrition['fiber_g'], 'g')}")
    else:
        print("Nutrition: not logged")
    if latest_weight:
        print(f"Latest weight: {fmt_num(latest_weight['weight_kg'], ' kg')} on {latest_weight['date']}")
    else:
        print("Latest weight: not logged")
    if latest_workout:
        print(f"Latest workout: {latest_workout['title']} on {latest_workout['date']}")
    else:
        print("Latest workout: not logged")
    return 0


def cmd_log_weight(args: argparse.Namespace) -> int:
    entry_date = args.date or server_today().isoformat()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO body_metrics(date, weight_kg, body_fat_pct, waist_cm, notes) VALUES (?, ?, ?, ?, ?)",
            (entry_date, args.weight_kg, args.body_fat_pct, args.waist_cm, args.notes or "Logged via Hermes"),
        )
    print(f"Logged weight: {args.weight_kg:g} kg on {entry_date} (body metric #{cur.lastrowid})")
    return 0


def cmd_log_nutrition(args: argparse.Namespace) -> int:
    entry_date = args.date or server_today().isoformat()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO nutrition_days(date, calories, protein_g, carbs_g, fat_g, fiber_g, notes, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(date) DO UPDATE SET
              calories=excluded.calories,
              protein_g=excluded.protein_g,
              carbs_g=excluded.carbs_g,
              fat_g=excluded.fat_g,
              fiber_g=excluded.fiber_g,
              notes=excluded.notes,
              updated_at=CURRENT_TIMESTAMP
            """,
            (entry_date, args.calories, args.protein_g, args.carbs_g, args.fat_g, args.fiber_g, args.notes or "Logged via Hermes"),
        )
        # This standalone writer has no explicit nutrient-completeness contract.
        # Never attach an older summary's verified facts to the replacement values.
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nutrition_knowledge'"
        ).fetchone():
            conn.execute(
                "DELETE FROM nutrition_knowledge WHERE entity_kind='day_summary' AND entity_key=?",
                (entry_date,),
            )
    print(f"Logged nutrition for {entry_date}: {args.calories} kcal, P {args.protein_g:g}g, C {args.carbs_g:g}g, F {args.fat_g:g}g")
    return 0


def parse_set(raw: str, index: int) -> tuple[str, int, int, float | None, float | None, str]:
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) < 3:
        raise argparse.ArgumentTypeError("sets must be 'exercise,reps,weight_kg[,rpe][,notes]'")
    exercise = parts[0]
    reps = int(parts[1])
    weight = float(parts[2]) if parts[2] else None
    rpe = float(parts[3]) if len(parts) > 3 and parts[3] else None
    notes = parts[4] if len(parts) > 4 else ""
    return exercise, index, reps, weight, rpe, notes


def cmd_log_workout(args: argparse.Namespace) -> int:
    entry_date = args.date or server_today().isoformat()
    title = args.title or args.title_opt
    if not title:
        raise SystemExit("log-workout requires a title, either positional or --title")
    parsed_sets = [parse_set(raw, i + 1) for i, raw in enumerate(args.set or [])]
    with connect() as conn:
        cur = conn.execute("INSERT INTO workouts(date, title, notes) VALUES (?, ?, ?)", (entry_date, title, args.notes or "Logged via Hermes"))
        workout_id = cur.lastrowid
        conn.execute("INSERT INTO workout_revisions(workout_id, revision) VALUES (?, 0)", (workout_id,))
        for exercise, set_index, reps, weight_kg, rpe, notes in parsed_sets:
            conn.execute(
                "INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg, rpe, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (workout_id, exercise, set_index, reps, weight_kg, rpe, notes),
            )
    print(f"Logged workout: {title} on {entry_date} with {len(parsed_sets)} set(s) (workout #{workout_id})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Personal Health OS local CLI")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="SQLite DB path")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="Show current Health OS status")
    status.add_argument("--date", type=iso_date, help="YYYY-MM-DD; defaults to today")
    status.set_defaults(func=cmd_status)

    weight = sub.add_parser("log-weight", help="Log body weight")
    weight.add_argument("weight_kg", type=body_weight_kg)
    weight.add_argument("--date", type=iso_date, help="YYYY-MM-DD; defaults to today")
    weight.add_argument("--body-fat-pct", type=float)
    weight.add_argument("--waist-cm", type=float)
    weight.add_argument("--notes", default="")
    weight.set_defaults(func=cmd_log_weight)

    nutrition = sub.add_parser("log-nutrition", help="Upsert one nutrition day")
    nutrition.add_argument("--date", type=iso_date, help="YYYY-MM-DD; defaults to today")
    nutrition.add_argument("--calories", type=int, required=True)
    nutrition.add_argument("--protein-g", "--protein", dest="protein_g", type=float, required=True)
    nutrition.add_argument("--carbs-g", "--carbs", dest="carbs_g", type=float, required=True)
    nutrition.add_argument("--fat-g", "--fat", dest="fat_g", type=float, required=True)
    nutrition.add_argument("--fiber-g", "--fiber", dest="fiber_g", type=float, default=0)
    nutrition.add_argument("--notes", default="")
    nutrition.set_defaults(func=cmd_log_nutrition)

    workout = sub.add_parser("log-workout", help="Log a workout with optional sets")
    workout.add_argument("title", nargs="?")
    workout.add_argument("--title", dest="title_opt")
    workout.add_argument("--date", type=iso_date, help="YYYY-MM-DD; defaults to today")
    workout.add_argument("--notes", default="")
    workout.add_argument("--set", action="append", help="exercise,reps,weight_kg[,rpe][,notes]")
    workout.set_defaults(func=cmd_log_workout)
    return parser


def main(argv: list[str] | None = None) -> int:
    global DB_PATH
    parser = build_parser()
    args = parser.parse_args(argv)
    DB_PATH = args.db
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
