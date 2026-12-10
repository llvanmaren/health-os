"""Create a demo database filled with made-up data, so you can try Health OS locally.

Usage:
    python scripts/seed_demo.py demo/health-os-demo.db

It writes four weeks of synthetic weigh-ins, meals and workouts through the app's
own API (so every row passes the same validation as a real entry), then writes
the settings to start the server against it next to the database
(demo/health-os-demo.env). Every value comes
from a fixed random seed below; nothing here is anyone's real data.

The script refuses to touch a file that already exists, so it cannot overwrite
a real database by accident.
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import warnings
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo-password-123"  # local demo only; never reuse it on a server

MEALS = {
    "Breakfast": [
        ("Oatmeal with banana", "1 bowl", 380, 12, 68, 7, 8),
        ("Greek yogurt and berries", "250 g", 290, 24, 30, 8, 4),
        ("Eggs on toast", "2 eggs, 2 slices", 420, 22, 36, 20, 4),
    ],
    "Lunch": [
        ("Chicken rice bowl", "1 bowl", 640, 45, 72, 16, 5),
        ("Tuna sandwich", "1 sandwich", 480, 32, 46, 16, 5),
        ("Lentil soup and bread", "1 bowl", 520, 26, 78, 10, 14),
    ],
    "Dinner": [
        ("Salmon, potatoes, greens", "1 plate", 690, 42, 60, 28, 7),
        ("Pasta with turkey sauce", "1 plate", 720, 44, 88, 18, 8),
        ("Tofu stir-fry with rice", "1 plate", 610, 30, 80, 18, 9),
    ],
    "Snacks": [
        ("Protein shake", "1 scoop", 130, 25, 4, 2, 1),
        ("Apple and peanut butter", "1 apple, 1 tbsp", 200, 4, 28, 9, 5),
    ],
}

WORKOUTS = [
    ("Upper A", [("Bench Press", 60.0, 8), ("Barbell Row", 55.0, 8), ("Overhead Press", 35.0, 8)]),
    ("Lower A", [("Back Squat", 80.0, 6), ("Romanian Deadlift", 70.0, 8), ("Leg Press", 120.0, 10)]),
    ("Full Body", [("Deadlift", 100.0, 5), ("Pull-up", 0.0, 6), ("Incline Dumbbell Press", 22.0, 10)]),
]


def local_timezone_name() -> str:
    """This machine's IANA time zone, so the demo's "today" matches your browser's."""
    candidates = [os.environ.get("HEALTH_OS_TIMEZONE"), os.environ.get("TZ")]
    try:
        link = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in link:
            candidates.append(link.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    for name in candidates:
        if not name:
            continue
        try:
            ZoneInfo(name)
            return name
        except Exception:
            continue
    return "UTC"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("db", type=Path, help="path of the new demo database (must not exist yet)")
    parser.add_argument("--days", type=int, default=28, help="days of history to create (default 28)")
    args = parser.parse_args()

    db_path = args.db.expanduser().resolve()
    if db_path.exists():
        print(f"Refusing to write: {db_path} already exists. Pick a new path.", file=sys.stderr)
        return 1
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # app.db reads HEALTH_OS_DB at import time, so set it before importing anything from app.
    os.environ["HEALTH_OS_DB"] = str(db_path)
    from app.auth import hash_password  # noqa: E402

    password_hash = hash_password(DEMO_PASSWORD)
    os.environ["HEALTH_OS_ADMIN_USERNAME"] = DEMO_USERNAME
    os.environ["HEALTH_OS_ADMIN_PASSWORD_HASH"] = password_hash
    os.environ["HEALTH_OS_COOKIE_SECURE"] = "false"
    timezone_name = local_timezone_name()
    os.environ["HEALTH_OS_TIMEZONE"] = timezone_name
    # The seeder drives the app through Starlette's test client; its httpx notice is not actionable here.
    warnings.filterwarnings("ignore", message=".*starlette.testclient.*")

    from fastapi.testclient import TestClient  # noqa: E402
    from app.clock import server_today  # noqa: E402
    from app.main import app  # noqa: E402

    rng = random.Random(20261209)
    today = server_today()
    start = today - timedelta(days=args.days - 1)

    with TestClient(app) as client:  # runs the app's startup, which creates the schema
        login = client.post("/api/auth/login", json={"username": DEMO_USERNAME, "password": DEMO_PASSWORD})
        login.raise_for_status()
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}

        def send(method: str, url: str, body: dict) -> None:
            response = client.request(method, url, json=body, headers=headers)
            if response.status_code >= 400:
                raise SystemExit(f"{method} {url} failed: {response.status_code} {response.text[:300]}")

        send("PUT", "/api/goals", {"calorie_target": 2300, "protein_target_g": 150})

        weight = 78.0
        counts = {"weigh-ins": 0, "meals": 0, "workouts": 0}
        for offset in range(args.days):
            day = start + timedelta(days=offset)
            iso = day.isoformat()

            if rng.random() < 0.85:  # most mornings have a weigh-in
                weight += rng.uniform(-0.35, 0.25)
                send("POST", "/api/body-metrics", {
                    "date": iso, "weight_kg": round(weight, 1), "notes": "",
                    "idempotency_key": f"demo-body-{iso}",
                })
                counts["weigh-ins"] += 1

            if rng.random() < 0.9:  # most days have meals logged
                for meal, options in MEALS.items():
                    if meal == "Snacks" and rng.random() < 0.5:
                        continue
                    name, serving, kcal, protein, carbs, fat, fiber = rng.choice(options)
                    send("POST", f"/api/nutrition/{iso}/entries", {
                        "date": iso, "meal": meal, "food_name": name, "serving": serving,
                        "calories": kcal, "protein_g": protein, "carbs_g": carbs,
                        "fat_g": fat, "fiber_g": fiber, "notes": "",
                    })
                    counts["meals"] += 1

            if day.weekday() in (0, 2, 4) and day < today:  # Mon/Wed/Fri training
                title, lifts = WORKOUTS[(offset // 2) % len(WORKOUTS)]
                progress = 1 + 0.01 * (offset // 7)
                sets = []
                for exercise, load, reps in lifts:
                    for index in range(1, 4):
                        sets.append({
                            "exercise": exercise, "set_index": index, "reps": reps,
                            "weight_kg": round(load * progress / 2.5) * 2.5, "rpe": 7.5,
                        })
                send("POST", "/api/workouts", {"date": iso, "title": title, "sets": sets})
                counts["workouts"] += 1

    env_path = db_path.with_suffix(".env")
    env_path.write_text(
        "# Local demo settings written by scripts/seed_demo.py. Synthetic data only.\n"
        f"HEALTH_OS_DB={db_path}\n"
        f"HEALTH_OS_ADMIN_USERNAME={DEMO_USERNAME}\n"
        f"HEALTH_OS_ADMIN_PASSWORD_HASH={password_hash}\n"
        "HEALTH_OS_COOKIE_SECURE=false\n"
        f"HEALTH_OS_TIMEZONE={timezone_name}\n",
        encoding="utf-8",
    )

    summary = ", ".join(f"{count} {name}" for name, count in counts.items())
    print(f"Demo database ready: {db_path}")
    print(f"Synthetic data from {start} to {today} ({timezone_name}): {summary}.")
    print(f"Settings written to: {env_path}")
    print()
    print("Start the app against it with:")
    print(f"  uvicorn app.main:app --env-file '{env_path}' --host 127.0.0.1 --port 8000")
    print()
    print(f"Then open http://127.0.0.1:8000 and sign in as {DEMO_USERNAME} / {DEMO_PASSWORD}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(main())
