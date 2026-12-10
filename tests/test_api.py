import os
import tempfile

TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEST_DB.close()
os.environ["HEALTH_OS_DB"] = TEST_DB.name
os.environ["HEALTH_OS_ADMIN_USERNAME"] = "owner"
os.environ["HEALTH_OS_ADMIN_PASSWORD_HASH"] = "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7"
os.environ["HEALTH_OS_COOKIE_SECURE"] = "false"

from fastapi.testclient import TestClient
from app.main import app
from app.clock import server_today

client = TestClient(app)


def auth_headers() -> dict[str, str]:
    response = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def test_health_endpoint():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_upsert_nutrition_and_status():
    payload = {
        "date": "2026-06-23",
        "calories": 2400,
        "protein_g": 180,
        "carbs_g": 250,
        "fat_g": 70,
        "fiber_g": 35,
        "notes": "MVP test day"
    }
    response = client.put("/api/nutrition/2026-06-23", json=payload, headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_create_body_metric():
    response = client.post("/api/body-metrics", json={"date":"2026-06-23", "weight_kg":82.4, "body_fat_pct":14.5, "idempotency_key": "api-create-body-01"}, headers=auth_headers())
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["body_metric"]["weight_kg"] == 82.4


def test_body_metric_reviewed_delete_restore_and_legacy_fail_closed():
    headers = auth_headers()
    created = client.post("/api/body-metrics", json={
        "date": "2026-09-11", "weight_kg": 81.2, "body_fat_pct": 14.1,
        "waist_cm": None, "notes": "api synthetic", "idempotency_key": "api-body-create-234",
    }, headers=headers).json()
    metric_id = created["id"]
    legacy = client.delete(f"/api/body-metrics/{metric_id}", headers=headers)
    assert legacy.status_code == 428
    review = client.get(f"/api/body-metrics/{metric_id}/delete-review")
    assert review.status_code == 200 and review.json()["body_metric"]["notes"] == "api synthetic"
    body = {"action": "delete", "expected_revision": 0, "review_fingerprint": review.json()["review_fingerprint"], "idempotency_key": "api-body-delete-234"}
    deleted = client.post(f"/api/body-metrics/{metric_id}/correction", json=body, headers=headers)
    assert deleted.status_code == 200 and deleted.json()["state"] == "deleted"
    restore_review = client.get(f"/api/body-metrics/{metric_id}/restore-review")
    restore_body = {"action": "restore", "expected_revision": 1, "review_fingerprint": restore_review.json()["review_fingerprint"], "idempotency_key": "api-body-restore-234"}
    restored = client.post(f"/api/body-metrics/{metric_id}/correction", json=restore_body, headers=headers)
    assert restored.status_code == 200 and restored.json()["body_metric"]["id"] == metric_id


def test_body_metric_correction_endpoints_enforce_auth_csrf_and_private_cache():
    headers = auth_headers()
    created = client.post(
        "/api/body-metrics",
        json={"date": "2026-09-12", "weight_kg": 80.1, "idempotency_key": "api-security-create-234"},
        headers=headers,
    )
    assert created.status_code == 200
    metric_id = created.json()["id"]

    client.post("/api/auth/logout", headers=headers)
    assert client.get(f"/api/body-metrics/{metric_id}/delete-review").status_code == 401

    headers = auth_headers()
    review = client.get(f"/api/body-metrics/{metric_id}/delete-review")
    assert review.status_code == 200
    assert review.headers["cache-control"] == "no-store, private"
    payload = {
        "action": "delete",
        "expected_revision": review.json()["revision"],
        "review_fingerprint": review.json()["review_fingerprint"],
        "idempotency_key": "api-security-delete-234",
    }
    missing_csrf = client.post(f"/api/body-metrics/{metric_id}/correction", json=payload)
    assert missing_csrf.status_code == 403
    assert missing_csrf.headers["cache-control"] == "no-store, private"


def test_body_metric_correction_updates_history_status_and_trends_once():
    headers = auth_headers()
    clear_health_logs()
    older = client.post(
        "/api/body-metrics",
        json={
            "date": "2026-09-10", "weight_kg": 82.4,
            "idempotency_key": "api-consumer-older-body",
        },
        headers=headers,
    )
    assert older.status_code == 200
    payload = {
        "date": "2026-09-11", "weight_kg": 81.2, "body_fat_pct": 14.1,
        "waist_cm": 82.0, "notes": "consumer synthetic",
        "idempotency_key": "api-consumer-target-body",
    }
    created = client.post("/api/body-metrics", json=payload, headers=headers)
    assert created.status_code == 200
    metric_id = created.json()["id"]
    original = next(
        row for row in client.get("/api/history").json()["body_metrics"] if row["id"] == metric_id
    )
    status = client.get("/api/status").json()
    assert status["latest_weight"]["weight_kg"] == 81.2
    assert status["trends"]["body_weight"] == {
        "latest_kg": 81.2, "previous_kg": 82.4, "delta_kg": -1.2
    }

    review = client.get(f"/api/body-metrics/{metric_id}/delete-review").json()
    deleted = client.post(
        f"/api/body-metrics/{metric_id}/correction",
        json={
            "action": "delete", "expected_revision": review["revision"],
            "review_fingerprint": review["review_fingerprint"],
            "idempotency_key": "api-consumer-delete-body",
        },
        headers=headers,
    )
    assert deleted.status_code == 200
    assert all(
        row["id"] != metric_id for row in client.get("/api/history").json()["body_metrics"]
    )
    status = client.get("/api/status").json()
    assert status["latest_weight"]["weight_kg"] == 82.4
    assert status["trends"]["body_weight"] == {
        "latest_kg": 82.4, "previous_kg": None, "delta_kg": None
    }

    restore_review = client.get(f"/api/body-metrics/{metric_id}/restore-review").json()
    restored = client.post(
        f"/api/body-metrics/{metric_id}/correction",
        json={
            "action": "restore", "expected_revision": restore_review["revision"],
            "review_fingerprint": restore_review["review_fingerprint"],
            "idempotency_key": "api-consumer-restore-body",
        },
        headers=headers,
    )
    assert restored.status_code == 200
    matching = [
        row for row in client.get("/api/history").json()["body_metrics"] if row["id"] == metric_id
    ]
    assert matching == [original | {"revision": 2}]
    status = client.get("/api/status").json()
    assert status["latest_weight"]["weight_kg"] == 81.2
    assert status["trends"]["body_weight"] == {
        "latest_kg": 81.2, "previous_kg": 82.4, "delta_kg": -1.2
    }


def test_create_workout_with_sets():
    response = client.post("/api/workouts", json={
        "date":"2026-06-23",
        "title":"Upper A",
        "sets":[
            {"exercise":"Bench Press", "set_index":1, "reps":5, "weight_kg":80, "rpe":8},
            {"exercise":"Bench Press", "set_index":2, "reps":5, "weight_kg":80, "rpe":8.5}
        ]
    }, headers=auth_headers())
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert len(data["workout"]["sets"]) == 2


def clear_health_logs():
    from app.db import connect

    with connect() as conn:
        conn.execute("DELETE FROM workout_sets")
        conn.execute("DELETE FROM workouts")
        conn.execute("DELETE FROM body_metrics")
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM nutrition_days")


def test_status_accepts_browser_local_calendar_date():
    headers = auth_headers()
    clear_health_logs()
    requested = "2026-07-14"
    next_day = "2026-07-15"

    for entry_date, calories in ((requested, 1400), (next_day, 2500)):
        response = client.put(
            f"/api/nutrition/{entry_date}",
            json={
                "date": entry_date,
                "calories": calories,
                "protein_g": 100,
                "carbs_g": 150,
                "fat_g": 50,
                "fiber_g": 20,
                "notes": "status date test",
            },
            headers=headers,
        )
        assert response.status_code == 200

    response = client.get(f"/api/status?date={requested}")
    assert response.status_code == 200
    data = response.json()
    assert data["today"] == requested
    assert data["nutrition"]["date"] == requested
    assert data["nutrition"]["calories"] == 1400
    assert client.get("/api/status?date=not-a-date").status_code == 422


def test_status_includes_recent_trends():
    from datetime import date, timedelta

    headers = auth_headers()
    clear_health_logs()

    today = server_today()
    yesterday = today - timedelta(days=1)
    six_days_ago = today - timedelta(days=6)
    eight_days_ago = today - timedelta(days=8)

    for entry_date, calories, protein in [
        (today, 2500, 180),
        (yesterday, 2300, 170),
        (six_days_ago, 2100, 160),
        (eight_days_ago, 5000, 20),
    ]:
        payload = {
            "date": entry_date.isoformat(),
            "calories": calories,
            "protein_g": protein,
            "carbs_g": 250,
            "fat_g": 70,
            "fiber_g": 30,
            "notes": "trend test",
        }
        response = client.put(f"/api/nutrition/{entry_date.isoformat()}", json=payload, headers=headers)
        assert response.status_code == 200

    for index, (entry_date, weight) in enumerate([(six_days_ago, 83.0), (yesterday, 82.2), (today, 82.0)]):
        response = client.post(
            "/api/body-metrics",
            json={"date": entry_date.isoformat(), "weight_kg": weight, "idempotency_key": f"api-trend-body-{index}"},
            headers=headers,
        )
        assert response.status_code == 200

    for entry_date, title in [(six_days_ago, "Legs"), (yesterday, "Upper"), (eight_days_ago, "Old workout")]:
        response = client.post(
            "/api/workouts",
            json={"date": entry_date.isoformat(), "title": title, "sets": []},
            headers=headers,
        )
        assert response.status_code == 200

    goals_response = client.put(
        "/api/goals",
        json={
            "calorie_target": 2300,
            "protein_target_g": 200,
            "body_weight_target_kg": 80.0,
            "workouts_per_week": 4,
            "notes": "trend goals",
        },
        headers=headers,
    )
    assert goals_response.status_code == 200

    response = client.get("/api/status")
    assert response.status_code == 200
    data = response.json()

    assert data["trends"]["nutrition_7d"]["days_logged"] == 3
    assert data["trends"]["nutrition_7d"]["avg_calories"] == 2300
    assert data["trends"]["nutrition_7d"]["avg_protein_g"] == 170
    assert data["trends"]["body_weight"]["latest_kg"] == 82.0
    assert data["trends"]["body_weight"]["previous_kg"] == 82.2
    assert data["trends"]["body_weight"]["delta_kg"] == -0.2
    assert data["trends"]["workouts_7d"]["count"] == 2
    assert data["trends"]["goal_adherence_7d"]["calorie_pct"] == 100
    assert data["trends"]["goal_adherence_7d"]["protein_pct"] == 85
    assert data["trends"]["goal_adherence_7d"]["workouts_pct"] == 50
    assert data["trends"]["goal_adherence_7d"]["weight_to_goal_kg"] == 2.0


def test_status_nutrition_trends_prefer_diary_entries_with_summary_fallback():
    from datetime import date, timedelta

    headers = auth_headers()
    clear_health_logs()
    today = server_today()
    yesterday = today - timedelta(days=1)

    # A summary-only day remains part of the canonical trend.
    summary = {
        "date": yesterday.isoformat(),
        "calories": 2000,
        "protein_g": 100,
        "carbs_g": 200,
        "fat_g": 60,
        "fiber_g": 25,
        "notes": "summary fallback",
    }
    assert client.put(
        f"/api/nutrition/{yesterday.isoformat()}", json=summary, headers=headers
    ).status_code == 200

    # If diary entries exist for a date, they are canonical and the legacy day
    # summary for that same date must not be double-counted or preferred.
    conflicting_summary = {**summary, "date": today.isoformat(), "calories": 9999, "protein_g": 999}
    assert client.put(
        f"/api/nutrition/{today.isoformat()}", json=conflicting_summary, headers=headers
    ).status_code == 200
    logged = client.post(
        f"/api/nutrition/{today.isoformat()}/log-food",
        json={
            "meal": "Lunch",
            "quantity": 200,
            "unit": "g",
            "food": {
                "name": "Trend test food",
                "calories_kcal": 500,
                "protein_g": 25,
                "carbs_g": 50,
                "fat_g": 10,
                "fiber_g": 5,
            },
        },
        headers=headers,
    )
    assert logged.status_code == 200

    trends = client.get("/api/status").json()["trends"]["nutrition_7d"]
    assert trends["days_logged"] == 2
    assert trends["avg_calories"] == 1500
    assert trends["avg_protein_g"] == 75.0
    assert trends["avg_carbs_g"] == 150.0
    assert trends["avg_fat_g"] == 40.0
    assert trends["avg_fiber_g"] == 17.5


def test_status_today_nutrition_includes_sugar_saturated_fat_and_sodium():
    from datetime import date

    headers = auth_headers()
    clear_health_logs()
    today = server_today().isoformat()

    # A diary entry carries sugar / saturated fat / sodium; today's status must
    # surface those totals rather than silently reporting zero for them.
    entry = {
        "date": today,
        "meal": "Breakfast",
        "food_name": "Sweetened cereal",
        "serving": "60g",
        "calories": 240,
        "protein_g": 6,
        "carbs_g": 50,
        "fat_g": 3,
        "fiber_g": 4,
        "sugar_g": 22,
        "saturated_fat_g": 1.5,
        "sodium_mg": 180,
        "notes": "",
    }
    assert client.post(f"/api/nutrition/{today}/entries", json=entry, headers=headers).status_code == 200

    nutrition = client.get("/api/status").json()["nutrition"]
    assert nutrition["source"] == "entries"
    assert nutrition["calories"] == 240
    assert nutrition["sugar_g"] == 22.0
    assert nutrition["saturated_fat_g"] == 1.5
    assert nutrition["sodium_mg"] == 180.0


def test_history_requires_authentication():
    client.cookies.clear()
    response = client.get("/api/history")
    assert response.status_code == 401


def test_history_returns_recent_entries():
    headers = auth_headers()
    clear_health_logs()

    for entry_date, calories in [("2026-06-22", 2200), ("2026-06-23", 2400)]:
        payload = {
            "date": entry_date,
            "calories": calories,
            "protein_g": 180,
            "carbs_g": 250,
            "fat_g": 70,
            "fiber_g": 30,
            "notes": "history test",
        }
        response = client.put(f"/api/nutrition/{entry_date}", json=payload, headers=headers)
        assert response.status_code == 200

    response = client.post(
        "/api/body-metrics",
        json={"date": "2026-06-23", "weight_kg": 82.0, "notes": "morning", "idempotency_key": "api-history-body-01"},
        headers=headers,
    )
    assert response.status_code == 200
    response = client.post(
        "/api/workouts",
        json={"date": "2026-06-23", "title": "Upper A", "sets": [{"exercise": "Bench", "set_index": 1, "reps": 5, "weight_kg": 80}]},
        headers=headers,
    )
    assert response.status_code == 200

    response = client.get("/api/history?limit=5")
    assert response.status_code == 200
    data = response.json()

    assert data["nutrition_days"][0]["date"] == "2026-06-23"
    assert data["nutrition_days"][0]["calories"] == 2400
    assert data["body_metrics"][0]["weight_kg"] == 82.0
    assert data["workouts"][0]["title"] == "Upper A"
    assert data["workouts"][0]["set_count"] == 1


def test_history_nutrition_uses_canonical_entry_semantics():
    headers = auth_headers()
    clear_health_logs()

    # Day A: legacy manual day-summary only -> must still surface unchanged.
    summary_a = {
        "date": "2026-06-20",
        "calories": 1800,
        "protein_g": 120,
        "carbs_g": 150,
        "fat_g": 50,
        "fiber_g": 20,
        "notes": "summary only",
    }
    assert client.put("/api/nutrition/2026-06-20", json=summary_a, headers=headers).status_code == 200

    # Day B: diary entries only (no manual summary) -> entry-derived day appears.
    entry_b1 = {
        "date": "2026-06-21",
        "meal": "Lunch",
        "food_name": "Rice bowl",
        "serving": "1",
        "calories": 600,
        "protein_g": 30,
        "carbs_g": 80,
        "fat_g": 15,
        "fiber_g": 8,
        "notes": "",
    }
    entry_b2 = {**entry_b1, "meal": "Dinner", "food_name": "Chicken", "calories": 400, "protein_g": 45, "carbs_g": 5, "fat_g": 18, "fiber_g": 2}
    assert client.post("/api/nutrition/2026-06-21/entries", json=entry_b1, headers=headers).status_code == 200
    assert client.post("/api/nutrition/2026-06-21/entries", json=entry_b2, headers=headers).status_code == 200

    # Day C: BOTH a conflicting manual summary and diary entries -> entries win,
    # the summary is neither preferred nor summed on top (no double counting).
    summary_c = {
        "date": "2026-06-22",
        "calories": 9999,
        "protein_g": 999,
        "carbs_g": 999,
        "fat_g": 999,
        "fiber_g": 999,
        "notes": "should be ignored",
    }
    assert client.put("/api/nutrition/2026-06-22", json=summary_c, headers=headers).status_code == 200
    entry_c = {
        "date": "2026-06-22",
        "meal": "Breakfast",
        "food_name": "Oats",
        "serving": "1",
        "calories": 350,
        "protein_g": 12,
        "carbs_g": 60,
        "fat_g": 7,
        "fiber_g": 10,
        "notes": "",
    }
    assert client.post("/api/nutrition/2026-06-22/entries", json=entry_c, headers=headers).status_code == 200

    days = client.get("/api/history?limit=8").json()["nutrition_days"]

    # Ordering (date DESC) and limit hold across the merged sources.
    assert [d["date"] for d in days] == ["2026-06-22", "2026-06-21", "2026-06-20"]

    day_c, day_b, day_a = days
    # Day C: entry-derived, manual summary ignored (not preferred, not double-counted).
    assert day_c["calories"] == 350
    assert day_c["protein_g"] == 12.0
    assert day_c["source"] == "entries"
    assert day_c["notes"] == ""

    # Day B: sum of both diary entries.
    assert day_b["calories"] == 1000
    assert day_b["protein_g"] == 75.0
    assert day_b["carbs_g"] == 85.0
    assert day_b["source"] == "entries"

    # Day A: legacy manual summary preserved verbatim, with compatible fields.
    assert day_a["calories"] == 1800
    assert day_a["protein_g"] == 120.0
    assert day_a["notes"] == "summary only"
    assert day_a["source"] == "summary"
    assert "updated_at" in day_a


def test_delete_nutrition_and_body_metric():
    headers = auth_headers()
    clear_health_logs()

    payload = {
        "date": "2026-06-23",
        "calories": 2400,
        "protein_g": 180,
        "carbs_g": 250,
        "fat_g": 70,
        "fiber_g": 30,
        "notes": "delete me",
    }
    response = client.put("/api/nutrition/2026-06-23", json=payload, headers=headers)
    assert response.status_code == 200
    response = client.delete("/api/nutrition/2026-06-23", headers=headers)
    assert response.status_code == 428
    assert "Review" in response.json()["detail"]

    response = client.post("/api/body-metrics", json={"date": "2026-06-23", "weight_kg": 82.0, "idempotency_key": "api-delete-body-01"}, headers=headers)
    metric_id = response.json()["id"]
    response = client.delete(f"/api/body-metrics/{metric_id}", headers=headers)
    assert response.status_code == 428

    history = client.get("/api/history").json()
    assert any(row["id"] == metric_id for row in history["body_metrics"])
    assert history["nutrition_days"][0]["date"] == payload["date"]


def test_update_body_metric_and_workout_duplicate_delete():
    headers = auth_headers()
    clear_health_logs()

    response = client.post("/api/body-metrics", json={"date": "2026-06-23", "weight_kg": 82.0, "idempotency_key": "api-update-body-create-01"}, headers=headers)
    metric_id = response.json()["id"]
    response = client.put(
        f"/api/body-metrics/{metric_id}",
        json={"date": "2026-06-24", "weight_kg": 81.8, "body_fat_pct": 14.2, "notes": "updated", "idempotency_key": "api-update-body-put-01", "expected_revision": 0},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["body_metric"]["weight_kg"] == 81.8

    workout = {
        "date": "2026-06-23",
        "title": "Upper A",
        "notes": "original",
        "sets": [{"exercise": "Bench", "set_index": 1, "reps": 5, "weight_kg": 80}],
    }
    response = client.post("/api/workouts", json=workout, headers=headers)
    workout_id = response.json()["id"]

    response = client.get(f"/api/workouts/{workout_id}")
    assert response.status_code == 200
    assert response.json()["workout"]["sets"][0]["exercise"] == "Bench"

    response = client.post("/api/workouts/duplicate-latest", json={"date": "2026-06-24"}, headers=headers)
    assert response.status_code == 200
    duplicate = response.json()
    assert duplicate["workout"]["title"] == "Upper A"
    assert duplicate["workout"]["sets"][0]["exercise"] == "Bench"

    updated_workout = {
        "date": "2026-06-24",
        "title": "Upper A updated",
        "notes": "edited",
        "sets": [{"exercise": "Bench", "set_index": 1, "reps": 6, "weight_kg": 80}],
    }
    response = client.put(f"/api/workouts/{workout_id}", json=updated_workout, headers=headers)
    assert response.status_code == 200
    assert response.json()["workout"]["title"] == "Upper A updated"
    assert response.json()["workout"]["sets"][0]["reps"] == 6

    response = client.delete(f"/api/workouts/{workout_id}", headers=headers)
    assert response.status_code == 428
    assert client.get(f"/api/workouts/{workout_id}").status_code == 200


def test_historical_workout_update_preserves_explicit_facts_without_mutating_templates():
    """The server replaces only the requested workout; completion stays a client concern."""
    headers = auth_headers()
    clear_health_logs()
    templates_before = client.get("/api/workout-templates").json()
    created = client.post(
        "/api/workouts",
        json={"date": "2026-09-13", "title": "Before", "sets": []},
        headers=headers,
    )
    workout_id = created.json()["id"]
    facts = [
        {"exercise": "Pull-up", "set_index": 1, "reps": 0, "weight_kg": None, "rpe": None, "notes": "intentional zero"},
        {"exercise": "Pull-up", "set_index": 2, "reps": 8, "weight_kg": 20, "rpe": 8.5, "notes": "controlled"},
    ]

    response = client.put(
        f"/api/workouts/{workout_id}",
        json={"date": "2026-09-14", "title": "Edited", "notes": "historical", "sets": facts},
        headers=headers,
    )

    assert response.status_code == 200
    saved = client.get(f"/api/workouts/{workout_id}").json()["workout"]
    assert saved["date"] == "2026-09-14"
    assert saved["title"] == "Edited"
    assert saved["notes"] == "historical"
    assert saved["sets"] == facts
    assert client.get("/api/workout-templates").json() == templates_before


def test_workout_put_uses_optimistic_revision_and_durable_idempotency():
    from app.db import connect

    headers = auth_headers()
    clear_health_logs()
    created = client.post(
        "/api/workouts",
        json={
            "date": "2026-09-13",
            "title": "Before",
            "sets": [{"exercise": "Row", "set_index": 1, "reps": 5, "weight_kg": 60}],
        },
        headers=headers,
    )
    workout_id = created.json()["id"]
    fetched = client.get(f"/api/workouts/{workout_id}")
    assert fetched.status_code == 200
    assert fetched.json()["workout"]["revision"] == 0

    intent = {
        "date": "2026-09-14",
        "title": "After",
        "notes": "edited once",
        "sets": [{"exercise": "Row", "set_index": 1, "reps": 6, "weight_kg": 62.5}],
    }
    update_url = (
        f"/api/workouts/{workout_id}?expected_revision=0"
        "&idempotency_key=api-workout-update-242"
    )
    updated = client.put(update_url, json=intent, headers=headers)
    assert updated.status_code == 200
    assert updated.json()["revision"] == 1
    assert updated.json()["workout"]["revision"] == 1

    with connect() as conn:
        first_set_ids = [
            row["id"] for row in conn.execute(
                "SELECT id FROM workout_sets WHERE workout_id=? ORDER BY id", (workout_id,)
            ).fetchall()
        ]
        assert conn.execute(
            "SELECT COUNT(*) AS count FROM workout_update_operations WHERE idempotency_key=?",
            ("api-workout-update-242",),
        ).fetchone()["count"] == 1

    replay = client.put(update_url, json=intent, headers=headers)
    assert replay.status_code == 200
    assert replay.json() == updated.json()
    assert _workout_revision(workout_id) == 1
    with connect() as conn:
        assert [
            row["id"] for row in conn.execute(
                "SELECT id FROM workout_sets WHERE workout_id=? ORDER BY id", (workout_id,)
            ).fetchall()
        ] == first_set_ids
        assert conn.execute(
            "SELECT COUNT(*) AS count FROM workout_update_operations WHERE idempotency_key=?",
            ("api-workout-update-242",),
        ).fetchone()["count"] == 1

    changed_intent = client.put(
        update_url,
        json=intent | {"title": "Different"},
        headers=headers,
    )
    assert changed_intent.status_code == 409
    assert client.get(f"/api/workouts/{workout_id}").json()["workout"]["title"] == "After"
    assert _workout_revision(workout_id) == 1


def test_workout_put_stale_and_missing_fail_closed_and_legacy_get_is_revision_zero():
    from app.db import connect

    headers = auth_headers()
    clear_health_logs()
    with connect() as conn:
        legacy_id = conn.execute(
            "INSERT INTO workouts(date,title,notes) VALUES ('2026-09-01','Legacy','')"
        ).lastrowid
    assert client.get(f"/api/workouts/{legacy_id}").json()["workout"]["revision"] == 0

    first = client.put(
        f"/api/workouts/{legacy_id}?expected_revision=0&idempotency_key=api-workout-legacy-242",
        json={
            "date": "2026-09-02", "title": "Current", "sets": [],
        },
        headers=headers,
    )
    assert first.status_code == 200 and first.json()["revision"] == 1

    stale = client.put(
        f"/api/workouts/{legacy_id}?expected_revision=0&idempotency_key=api-workout-stale-242",
        json={
            "date": "2026-09-03", "title": "Stale", "sets": [],
        },
        headers=headers,
    )
    assert stale.status_code == 409
    missing = client.put(
        "/api/workouts/99999999?expected_revision=0&idempotency_key=api-workout-missing-242",
        json={
            "date": "2026-09-03", "title": "Missing", "sets": [],
        },
        headers=headers,
    )
    assert missing.status_code == 404
    assert client.get(f"/api/workouts/{legacy_id}").json()["workout"]["title"] == "Current"
    with connect() as conn:
        keys = conn.execute(
            "SELECT idempotency_key FROM workout_update_operations "
            "WHERE idempotency_key IN (?, ?) ORDER BY idempotency_key",
            ("api-workout-stale-242", "api-workout-missing-242"),
        ).fetchall()
        assert keys == []


def test_workout_update_receipts_are_append_only():
    import sqlite3

    from app.db import connect

    headers = auth_headers()
    clear_health_logs()
    workout_id = client.post(
        "/api/workouts",
        json={"date": "2026-09-13", "title": "Receipt", "sets": []},
        headers=headers,
    ).json()["id"]
    response = client.put(
        f"/api/workouts/{workout_id}?expected_revision=0&idempotency_key=api-workout-receipt-242",
        json={
            "date": "2026-09-14", "title": "Receipt updated", "sets": [],
        },
        headers=headers,
    )
    assert response.status_code == 200
    with connect() as conn:
        row = conn.execute(
            "SELECT request_fingerprint,result_revision,result_json "
            "FROM workout_update_operations WHERE idempotency_key=?",
            ("api-workout-receipt-242",),
        ).fetchone()
        assert len(row["request_fingerprint"]) == 64
        assert row["result_revision"] == 1
        assert row["result_json"]
        for sql in (
            "UPDATE workout_update_operations SET result_revision=result_revision",
            "DELETE FROM workout_update_operations",
        ):
            try:
                conn.execute(sql)
            except sqlite3.IntegrityError as exc:
                assert "append-only" in str(exc)
                conn.rollback()
            else:
                raise AssertionError("workout update receipt mutation unexpectedly succeeded")


def _workout_revision(workout_id):
    from app.db import connect

    with connect() as conn:
        row = conn.execute(
            "SELECT revision FROM workout_revisions WHERE workout_id=?", (workout_id,)
        ).fetchone()
    return None if row is None else row["revision"]


def test_workout_reviewed_delete_restore_is_exact_and_legacy_delete_fails_closed():
    headers = auth_headers()
    clear_health_logs()
    created = client.post("/api/workouts", json={
        "date": "2026-09-14", "title": "Pull <day>", "notes": "api synthetic",
        "sets": [
            {"exercise": "Row", "set_index": 1, "reps": 0, "weight_kg": 0, "rpe": None, "notes": ""},
            {"exercise": "Row", "set_index": 2, "reps": 8, "weight_kg": None, "rpe": 0, "notes": "bodyweight"},
        ],
    }, headers=headers)
    assert created.status_code == 200
    workout_id = created.json()["id"]
    assert _workout_revision(workout_id) == 0
    assert client.delete(f"/api/workouts/{workout_id}", headers=headers).status_code == 428
    assert client.get(f"/api/workouts/{workout_id}").status_code == 200

    review = client.get(f"/api/workouts/{workout_id}/delete-review")
    assert review.status_code == 200
    assert review.headers["cache-control"] == "no-store, private"
    data = review.json()
    assert data["revision"] == 0 and data["workout"]["title"] == "Pull <day>"
    assert [(item["reps"], item["weight_kg"], item["rpe"]) for item in data["sets"]] == [(0, 0.0, None), (8, None, 0.0)]
    body = {
        "action": "delete", "expected_revision": 0,
        "review_fingerprint": data["review_fingerprint"], "idempotency_key": "api-workout-delete-237",
    }
    deleted = client.post(f"/api/workouts/{workout_id}/correction", json=body, headers=headers)
    assert deleted.status_code == 200 and deleted.json()["state"] == "deleted"
    assert deleted.headers["cache-control"] == "no-store, private"
    assert deleted.json()["undo_expires_at"] == deleted.json()["deleted_at"] + 600
    assert client.get(f"/api/workouts/{workout_id}").status_code == 404
    assert all(row["id"] != workout_id for row in client.get("/api/history").json()["workouts"])
    replay = client.post(f"/api/workouts/{workout_id}/correction", json=body, headers=headers)
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    missing = client.put(
        f"/api/workouts/{workout_id}", json={"date": "2026-09-14", "title": "no write", "sets": []}, headers=headers
    )
    assert missing.status_code == 404 and _workout_revision(workout_id) == 1

    restore_review = client.get(f"/api/workouts/{workout_id}/restore-review")
    assert restore_review.headers["cache-control"] == "no-store, private"
    restore_review = restore_review.json()
    assert restore_review["review_fingerprint"] == deleted.json()["restore_review_fingerprint"]
    restored = client.post(f"/api/workouts/{workout_id}/correction", json={
        "action": "restore", "expected_revision": restore_review["revision"],
        "review_fingerprint": restore_review["review_fingerprint"], "idempotency_key": "api-workout-restore-237",
    }, headers=headers)
    assert restored.status_code == 200 and restored.json()["revision"] == 2
    fetched_restored = client.get(f"/api/workouts/{workout_id}").json()["workout"]
    assert fetched_restored.pop("revision") == 2
    # S25: a read also derives the session's personal records. This session is
    # bodyweight work with nothing logged before it, so there is no record to
    # claim — and what the restore brought back is still exactly what was
    # created, field for field.
    assert fetched_restored.pop("records") == []
    assert fetched_restored == created.json()["workout"]
    assert any(row["id"] == workout_id for row in client.get("/api/history").json()["workouts"])


def test_workout_correction_endpoints_enforce_auth_csrf_validation_and_private_cache():
    headers = auth_headers()
    workout_id = client.post(
        "/api/workouts", json={"date": "2026-09-15", "title": "Auth", "sets": []}, headers=headers
    ).json()["id"]
    client.post("/api/auth/logout", headers=headers)
    assert client.get(f"/api/workouts/{workout_id}/delete-review").status_code == 401
    assert client.get(f"/api/workouts/{workout_id}/restore-review").status_code == 401

    headers = auth_headers()
    review = client.get(f"/api/workouts/{workout_id}/delete-review").json()
    payload = {
        "action": "delete", "expected_revision": review["revision"],
        "review_fingerprint": review["review_fingerprint"], "idempotency_key": "api-workout-security-237",
    }
    missing_csrf = client.post(f"/api/workouts/{workout_id}/correction", json=payload)
    assert missing_csrf.status_code == 403
    assert missing_csrf.headers["cache-control"] == "no-store, private"
    for invalid in (
        payload | {"extra": True},
        payload | {"expected_revision": "0"},
        payload | {"review_fingerprint": "A" * 64},
        payload | {"idempotency_key": "short"},
    ):
        assert client.post(f"/api/workouts/{workout_id}/correction", json=invalid, headers=headers).status_code == 422
    assert client.get(f"/api/workouts/{workout_id}").status_code == 200


def test_every_workout_writer_advances_the_durable_revision():
    from app.db import connect

    headers = auth_headers()
    clear_health_logs()
    first = client.post("/api/workouts", json={
        "date": "2026-09-10", "title": "A",
        "sets": [{"exercise": "Rename Me", "set_index": 1, "reps": 5, "weight_kg": 50}],
    }, headers=headers).json()["id"]
    other = client.post("/api/workouts", json={
        "date": "2026-09-11", "title": "B",
        "sets": [{"exercise": "Untouched", "set_index": 1, "reps": 5, "weight_kg": 50}],
    }, headers=headers).json()["id"]
    duplicate = client.post("/api/workouts/duplicate-latest", json={"date": "2026-09-12"}, headers=headers).json()["id"]
    assert [_workout_revision(item) for item in (first, other, duplicate)] == [0, 0, 0]

    updated = client.put(f"/api/workouts/{first}", json={
        "date": "2026-09-10", "title": "A2",
        "sets": [{"exercise": "Rename Me", "set_index": 1, "reps": 6, "weight_kg": 50}],
    }, headers=headers)
    assert updated.status_code == 200 and _workout_revision(first) == 1

    stale = client.get(f"/api/workouts/{first}/delete-review").json()
    renamed = client.put("/api/exercises/rename", json={"old_name": "rename me", "new_name": "Renamed"}, headers=headers)
    assert renamed.status_code == 200 and renamed.json()["updated_sets"] == 1
    assert [_workout_revision(item) for item in (first, other, duplicate)] == [2, 0, 0]
    conflict = client.post(f"/api/workouts/{first}/correction", json={
        "action": "delete", "expected_revision": stale["revision"],
        "review_fingerprint": stale["review_fingerprint"], "idempotency_key": "api-stale-rename-237",
    }, headers=headers)
    assert conflict.status_code == 409
    assert client.get(f"/api/workouts/{first}").json()["workout"]["sets"][0]["exercise"] == "Renamed"

    with connect() as conn:
        legacy = conn.execute("INSERT INTO workouts(date,title,notes) VALUES ('2026-09-01','Legacy','')").lastrowid
    assert _workout_revision(legacy) is None
    assert client.get(f"/api/workouts/{legacy}/delete-review").json()["revision"] == 0
    client.put(f"/api/workouts/{legacy}", json={"date": "2026-09-01", "title": "Legacy edited", "sets": []}, headers=headers)
    assert _workout_revision(legacy) == 1


def test_goals_roundtrip_and_status():
    headers = auth_headers()
    goals = {
        "calorie_target": 2500,
        "protein_target_g": 180,
        "body_weight_target_kg": 80.0,
        "workouts_per_week": 4,
        "notes": "lean bulk",
    }
    response = client.put("/api/goals", json=goals, headers=headers)
    assert response.status_code == 200
    assert response.json()["goals"]["protein_target_g"] == 180

    response = client.get("/api/goals")
    assert response.status_code == 200
    assert response.json()["goals"]["workouts_per_week"] == 4

    response = client.get("/api/status")
    assert response.status_code == 200
    assert response.json()["goals"]["calorie_target"] == 2500



def test_workout_templates_require_authentication():
    client.cookies.clear()
    response = client.get("/api/workout-templates")
    assert response.status_code == 401


def test_workout_templates_put_requires_csrf():
    auth_headers()  # leaves an authenticated session cookie in the test client
    response = client.put("/api/workout-templates", json={"templates": [{"key": "chest", "title": "Chest", "exercises": []}]})
    assert response.status_code == 403


def test_workout_templates_default_and_roundtrip():
    headers = auth_headers()

    response = client.get("/api/workout-templates")
    assert response.status_code == 200
    defaults = response.json()["templates"]
    assert any(template["title"] == "Chest" for template in defaults)

    payload = {
        "templates": [
            {
                "key": "chest",
                "title": "Chest",
                "exercises": [
                    {"name": "Incline Bench Press (Dumbbell)", "sets": 3},
                    {"name": "Bench Press (Barbell)", "sets": 4},
                ],
            },
            {"key": "back", "title": "Back", "exercises": [{"name": "Lat Pulldown", "sets": 3}]},
        ]
    }
    response = client.put("/api/workout-templates", json=payload, headers=headers)
    assert response.status_code == 200
    assert response.json()["templates"][0]["exercises"][1]["sets"] == 4

    response = client.get("/api/workout-templates")
    assert response.status_code == 200
    templates = response.json()["templates"]
    assert templates[0]["title"] == "Chest"
    assert templates[0]["exercises"][1]["name"] == "Bench Press (Barbell)"


def test_exercise_library_merges_templates_and_latest_sets():
    headers = auth_headers()
    client.put("/api/workout-templates", json={
        "templates": [{
            "key": "chest",
            "title": "Chest",
            "exercises": [
                {"name": "Bench Press", "sets": 3},
                {"name": "Cable Fly", "sets": 2},
            ],
        }]
    }, headers=headers)
    client.post("/api/workouts", json={
        "date":"2026-06-22",
        "title":"Chest",
        "sets":[{"exercise":"Bench Press", "set_index":1, "reps":8, "weight_kg":80}],
    }, headers=headers)
    client.post("/api/workouts", json={
        "date":"2026-06-24",
        "title":"Chest",
        "sets":[{"exercise":"Bench Press", "set_index":1, "reps":10, "weight_kg":82.5}],
    }, headers=headers)

    response = client.get("/api/exercises")
    assert response.status_code == 200
    exercises = response.json()["exercises"]
    bench = next(item for item in exercises if item["name"] == "Bench Press")
    assert bench["default_sets"] == 3
    assert bench["latest_weight_kg"] == 82.5
    assert bench["latest_reps"] == 10
    assert any(item["name"] == "Cable Fly" for item in exercises)


def test_exercise_library_requires_authentication():
    client.cookies.clear()
    response = client.get("/api/exercises")
    assert response.status_code == 401


def test_exercise_library_includes_latest_sets_per_set_index():
    headers = auth_headers()
    clear_health_logs()

    response = client.post(
        "/api/workouts",
        json={
            "date": "2026-06-20",
            "title": "Old Chest",
            "sets": [
                {"exercise": "Incline Press", "set_index": 1, "reps": 8, "weight_kg": 20},
                {"exercise": "Incline Press", "set_index": 2, "reps": 7, "weight_kg": 22},
            ],
        },
        headers=headers,
    )
    assert response.status_code == 200
    response = client.post(
        "/api/workouts",
        json={
            "date": "2026-06-24",
            "title": "Latest Chest",
            "sets": [
                {"exercise": "Incline Press", "set_index": 1, "reps": 9, "weight_kg": 24},
                {"exercise": "Incline Press", "set_index": 2, "reps": 8, "weight_kg": 25},
                {"exercise": "Incline Press", "set_index": 3, "reps": 7, "weight_kg": 26},
            ],
        },
        headers=headers,
    )
    assert response.status_code == 200
    response = client.post(
        "/api/workouts",
        json={
            "date": "2026-06-25",
            "title": "Partial Chest",
            "sets": [
                {"exercise": "Incline Press", "set_index": 1, "reps": 10, "weight_kg": 27},
            ],
        },
        headers=headers,
    )
    assert response.status_code == 200

    response = client.get("/api/exercises")
    assert response.status_code == 200
    exercise = next(item for item in response.json()["exercises"] if item["name"] == "Incline Press")
    assert exercise["latest_weight_kg"] == 27
    assert exercise["latest_reps"] == 10
    assert exercise["latest_sets"] == [
        {"set_index": 1, "reps": 10, "weight_kg": 27.0},
        {"set_index": 2, "reps": 8, "weight_kg": 25.0},
        {"set_index": 3, "reps": 7, "weight_kg": 26.0},
    ]


def test_mobile_shell_surfaces_exercise_progression():
    response = client.get("/")

    assert response.status_code == 200
    shell_source = response.text + "\n" + client.get("/static/app.js").text
    assert "Exercise progress" in shell_source
    assert "Best 90d" in shell_source


def test_status_includes_exercise_progression():
    from datetime import date, timedelta

    headers = auth_headers()
    clear_health_logs()

    today = server_today()
    thirty_days_ago = today - timedelta(days=30)
    old_date = today - timedelta(days=120)

    for entry_date, title, sets in [
        (
            thirty_days_ago,
            "Older Bench",
            [
                {"exercise": "Bench Press", "set_index": 1, "reps": 12, "weight_kg": 80},
                {"exercise": "Squat", "set_index": 1, "reps": 5, "weight_kg": 100},
            ],
        ),
        (
            today,
            "Latest Bench",
            [
                {"exercise": "Bench Press", "set_index": 1, "reps": 6, "weight_kg": 90},
                {"exercise": "Squat", "set_index": 1, "reps": 5, "weight_kg": 110},
            ],
        ),
        (
            old_date,
            "Outside Lookback",
            [{"exercise": "Deadlift", "set_index": 1, "reps": 3, "weight_kg": 160}],
        ),
    ]:
        response = client.post(
            "/api/workouts",
            json={"date": entry_date.isoformat(), "title": title, "sets": sets},
            headers=headers,
        )
        assert response.status_code == 200

    response = client.get("/api/status")
    assert response.status_code == 200
    progression = response.json()["trends"]["exercise_progression"]

    bench = next(item for item in progression if item["exercise"] == "Bench Press")
    assert bench["latest"] == {
        "date": today.isoformat(),
        "reps": 6,
        "weight_kg": 90.0,
        "estimated_1rm_kg": 108.0,
    }
    assert bench["best"] == {
        "date": thirty_days_ago.isoformat(),
        "reps": 12,
        "weight_kg": 80.0,
        "estimated_1rm_kg": 112.0,
    }
    assert all(item["exercise"] != "Deadlift" for item in progression)


def test_rename_exercise_updates_templates_and_workout_sets():
    headers = auth_headers()
    clear_health_logs()
    response = client.put("/api/workout-templates", json={
        "templates": [{
            "key": "chest",
            "title": "Chest",
            "exercises": [{"name": "Incline Pres", "sets": 3}],
        }]
    }, headers=headers)
    assert response.status_code == 200
    response = client.post("/api/workouts", json={
        "date": "2026-06-26",
        "title": "Chest",
        "sets": [{"exercise": "Incline Pres", "set_index": 1, "reps": 10, "weight_kg": 20}],
    }, headers=headers)
    assert response.status_code == 200

    response = client.put("/api/exercises/rename", json={"old_name": "Incline Pres", "new_name": "Incline Press"}, headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["updated_sets"] == 1
    assert data["templates"][0]["exercises"][0]["name"] == "Incline Press"

    exercises = client.get("/api/exercises").json()["exercises"]
    assert any(item["name"] == "Incline Press" for item in exercises)
    assert not any(item["name"] == "Incline Pres" for item in exercises)


def test_rename_exercise_requires_existing_exercise():
    headers = auth_headers()
    response = client.put("/api/exercises/rename", json={"old_name": "Missing Exercise", "new_name": "New Name"}, headers=headers)
    assert response.status_code == 404


def test_nutrition_entries_cronometer_diary_totals_and_delete():
    headers = auth_headers()
    clear_health_logs()
    payload = {
        "date": "2026-06-27",
        "meal": "Breakfast",
        "food_name": "Greek yogurt",
        "serving": "250g",
        "calories": 180,
        "protein_g": 25,
        "carbs_g": 12,
        "fat_g": 2,
        "fiber_g": 0,
        "notes": "plain",
    }
    response = client.post("/api/nutrition/2026-06-27/entries", json=payload, headers=headers)
    assert response.status_code == 200
    entry_id = response.json()["id"]
    assert response.json()["diary"]["totals"]["calories"] == 180

    payload2 = {**payload, "meal": "Lunch", "food_name": "Rice bowl", "calories": 620, "protein_g": 35, "carbs_g": 80, "fat_g": 18, "fiber_g": 9}
    response = client.post("/api/nutrition/2026-06-27/entries", json=payload2, headers=headers)
    assert response.status_code == 200

    response = client.get("/api/nutrition/2026-06-27/entries")
    assert response.status_code == 200
    diary = response.json()
    assert diary["totals"] == {
        "calories": 800,
        "protein_g": 60.0,
        "carbs_g": 92.0,
        "fat_g": 20.0,
        "fiber_g": 9.0,
        "sugar_g": 0.0,
        "saturated_fat_g": 0.0,
        "sodium_mg": 0.0,
    }
    assert diary["meals"]["Breakfast"]["entries"][0]["food_name"] == "Greek yogurt"
    assert diary["meals"]["Lunch"]["totals"]["calories"] == 620

    assert client.delete(f"/api/nutrition/entries/{entry_id}", headers=headers).status_code == 428
    entry = client.get(f"/api/nutrition/entries/{entry_id}/edit").json()
    body = dict(action='delete', expected_revision=entry['revision'], date=entry['date'], meal=entry['meal'], notes=entry['notes'])
    preview = client.post(f"/api/nutrition/entries/{entry_id}/correction-review", json=body, headers=headers).json()
    response = client.post(f"/api/nutrition/entries/{entry_id}/correction", json=dict(**body, review_fingerprint=preview['review_fingerprint'], idempotency_key='api-delete-diary-test'), headers=headers)
    assert response.status_code == 200
    diary = client.get("/api/nutrition/2026-06-27/entries").json()
    assert diary["totals"]["calories"] == 620


def test_nutrition_entry_auth_csrf_and_meal_validation():
    client.cookies.clear()
    response = client.get("/api/nutrition/2026-06-27/entries")
    assert response.status_code == 401
    auth_headers()
    payload = {"date": "2026-06-27", "meal": "Brunch", "food_name": "Test", "calories": 1}
    response = client.post("/api/nutrition/2026-06-27/entries", json=payload)
    assert response.status_code == 403
    headers = auth_headers()
    response = client.post("/api/nutrition/2026-06-27/entries", json=payload, headers=headers)
    assert response.status_code == 422
