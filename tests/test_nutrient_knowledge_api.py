from __future__ import annotations

import json

from app import nutrition_knowledge as nk
from app.db import connect, init_db
from test_api import auth_headers, client


def reset() -> None:
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_knowledge")
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM nutrition_days")


def insert_entry(*, sidecar: bool, entry_date: str = "2026-09-03") -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO nutrition_entries(date,meal,food_name,serving,calories,protein_g,carbs_g,fat_g,
            fiber_g,sugar_g,saturated_fat_g,sodium_mg,source,notes)
            VALUES (?, 'Breakfast','Synthetic','1 serving',120,4,0,0,0,0,0,0,'user','')""",
            (entry_date,),
        )
        if sidecar:
            nk.store(conn, "entry", cur.lastrowid,
                     nk.from_explicit_values({"calories": 120, "protein_g": 4, "sugar_g": 0}))
        return int(cur.lastrowid)


def test_diary_exposes_entry_meal_and_day_knowledge_without_changing_subtotals() -> None:
    reset()
    insert_entry(sidecar=True)
    body = client.get("/api/nutrition/2026-09-03/entries", headers=auth_headers()).json()
    entry = body["entries"][0]
    assert entry["calories"] == 120
    assert entry["nutrient_knowledge"]["calories"]["value"] == 120
    assert entry["nutrient_knowledge"]["sugar_g"]["value"] == 0
    assert entry["nutrient_knowledge"]["fiber_g"]["value"] is None
    assert body["nutrient_knowledge"]["calories"]["value"] == 120
    assert body["nutrient_knowledge"]["fiber_g"]["value"] is None
    assert body["meals"]["Breakfast"]["nutrient_knowledge"] == body["nutrient_knowledge"]


def test_legacy_api_row_is_unverified_and_read_does_not_backfill() -> None:
    reset()
    insert_entry(sidecar=False)
    with connect() as conn:
        before = conn.execute("SELECT count(*) FROM nutrition_knowledge").fetchone()[0]
    entry = client.get(
        "/api/nutrition/2026-09-03/entries", headers=auth_headers()
    ).json()["entries"][0]
    assert entry["nutrient_knowledge"]["calories"]["value"] is None
    assert entry["nutrient_knowledge"]["calories"]["unverified_count"] == 1
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_knowledge").fetchone()[0] == before


def test_copy_clones_sidecar_and_preview_is_read_only() -> None:
    from app.main import CopyNutritionRequest, insert_copied_entries, plan_nutrition_copy

    reset()
    source_id = insert_entry(sidecar=True)
    payload = CopyNutritionRequest(mode="day", source_date="2026-09-03", target_date="2026-09-04")
    with connect() as conn:
        before = conn.total_changes
        plan = plan_nutrition_copy(conn, payload)
        assert conn.total_changes == before
        assert plan["nutrient_knowledge"]["fiber_g"]["value"] is None
        insert_copied_entries(conn, plan["target_date"], plan["entries"])
        copied_id = conn.execute("SELECT max(id) FROM nutrition_entries").fetchone()[0]
        assert copied_id != source_id
        assert nk.load(conn, "entry", copied_id, recorded_values={}) == nk.load(
            conn, "entry", source_id, recorded_values={}
        )


def test_history_uses_entry_precedence_and_exposes_authoritative_knowledge() -> None:
    reset()
    entry_id = insert_entry(sidecar=True, entry_date="2026-09-09")
    headers = auth_headers()
    response = client.put(
        "/api/nutrition/2026-09-09",
        json={
            "date": "2026-09-09", "calories": 999, "protein_g": 99,
            "carbs_g": 99, "fat_g": 99, "fiber_g": 99,
        },
        headers=headers,
    )
    assert response.status_code == 200

    history = client.get("/api/history?limit=10", headers=headers).json()["nutrition_days"]
    day = next(item for item in history if item["date"] == "2026-09-09")
    assert day["source"] == "entries"
    assert day["calories"] == 120
    assert day["nutrient_knowledge"]["calories"]["value"] == 120
    assert day["nutrient_knowledge"]["fiber_g"]["value"] is None
    with connect() as conn:
        assert day["nutrient_knowledge"] == nk.load(conn, "entry", entry_id)


def test_manual_blank_is_unknown_but_explicit_zero_is_known() -> None:
    reset()
    response = client.post(
        "/api/nutrition/2026-09-10/entries",
        json={
            "date": "2026-09-10", "meal": "Lunch", "food_name": "Manual",
            "calories": 50, "sugar_g": 0,
        },
        headers=auth_headers(),
    )
    assert response.status_code == 200
    fact = response.json()["diary"]["entries"][0]["nutrient_knowledge"]
    assert fact["sugar_g"]["value"] == 0
    assert fact["fiber_g"]["value"] is None
    assert fact["fiber_g"]["unknown_count"] == 1


def test_mixed_recipe_preview_and_log_preserve_ingredient_coverage() -> None:
    reset()
    headers = auth_headers()
    created = client.post(
        "/api/recipes",
        json={
            "name": "Mixed truth", "yield_quantity": 2, "yield_unit": "serving",
            "ingredients": [
                {"food": {"name": "Known", "calories_kcal": 100, "sugar_g": 0}, "quantity": 100, "unit": "g"},
                {"food": {"name": "Partial", "protein_g": 10}, "quantity": 50, "unit": "g"},
            ],
        },
        headers=headers,
    )
    assert created.status_code == 200
    recipe_id = created.json()["id"]
    reviewed = client.get(
        f"/api/recipes/{recipe_id}/preview?portions=1&target_meal=Dinner&target_date=2026-09-10",
        headers=headers,
    ).json()
    preview = reviewed["plan"]
    assert preview["nutrient_knowledge"]["calories"] == {
        "known_total": 50.0, "known_count": 1, "unknown_count": 1,
        "unverified_count": 0, "value": None,
    }
    assert preview["nutrient_knowledge"]["sugar_g"]["known_total"] == 0
    logged = client.post(
        f"/api/recipes/{recipe_id}/log",
        json={"meal": "Dinner", "portions": 1, "target_date": "2026-09-10",
              "review_fingerprint": reviewed["review_fingerprint"],
              "idempotency_key": "truth-recipe-0001"},
        headers=headers,
    ).json()
    assert logged["diary"]["entries"][0]["nutrient_knowledge"] == preview["nutrient_knowledge"]


def test_saved_meal_apply_and_repeat_clone_exact_knowledge() -> None:
    reset()
    headers = auth_headers()
    source_id = insert_entry(sidecar=True, entry_date="2026-09-11")
    template = client.post(
        "/api/meal-templates",
        json={"name": "Proof", "source_date": "2026-09-11", "source_meal": "Breakfast"},
        headers=headers,
    ).json()["template"]
    assert template["nutrient_knowledge"]["fiber_g"]["value"] is None
    template_id = template["id"]
    template_review = client.get(
        f"/api/meal-templates/{template_id}/preview?target_date=2026-09-12&target_meal=Lunch",
        headers=headers,
    ).json()
    applied = client.post(
        f"/api/meal-templates/{template_id}/apply",
        json={"target_date": "2026-09-12", "target_meal": "Lunch",
              "review_fingerprint": template_review["review_fingerprint"],
              "idempotency_key": "truth-saved-0001"}, headers=headers,
    ).json()["diary"]["entries"][0]
    preview = client.get(
        f"/api/nutrition/entries/{source_id}/repeat/preview", headers=headers
    ).json()["preview"]
    repeated = client.post(
        f"/api/nutrition/entries/{source_id}/repeat",
        json={"target_date": "2026-09-13", "target_meal": "Dinner",
              "expected_revision": preview["revision"], "idempotency_key": "truth-repeat-0001"},
        headers=headers,
    ).json()["diary"]["entries"][0]
    with connect() as conn:
        original = nk.load(conn, "entry", source_id)
        assert nk.load(conn, "entry", applied["id"]) == original
        assert nk.load(conn, "entry", repeated["id"]) == original
    assert preview["nutrient_knowledge"] == original


def test_status_today_exposes_mixed_knowledge_without_erasing_known_subtotal() -> None:
    reset()
    insert_entry(sidecar=True, entry_date="2026-09-03")
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO nutrition_entries(date,meal,food_name,serving,calories,protein_g,carbs_g,fat_g,
            fiber_g,sugar_g,saturated_fat_g,sodium_mg,source,notes)
            VALUES ('2026-09-03','Lunch','Partial','1 serving',0,2,0,0,0,0,0,0,'user','')"""
        )
        nk.store(conn, "entry", cur.lastrowid, nk.from_explicit_values({"protein_g": 2}))

    status = client.get("/api/status?date=2026-09-03", headers=auth_headers()).json()
    assert status["nutrition"]["source"] == "entries"
    assert status["nutrition"]["calories"] == 120
    assert status["nutrition"]["nutrient_knowledge"]["calories"] == {
        "known_total": 120.0, "known_count": 1, "unknown_count": 1,
        "unverified_count": 0, "value": None,
    }
    assert status["nutrition"]["nutrient_knowledge"]["protein_g"]["value"] == 6.0


def test_coaching_and_today_use_complete_nutrients_without_turning_unknown_calories_into_zero() -> None:
    reset()
    day = "2026-09-03"
    headers = auth_headers()
    with connect() as conn:
        prior = conn.execute("SELECT * FROM app_settings WHERE key='goals'").fetchone()
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key,value,updated_at) VALUES ('goals',?,?)",
            (json.dumps({"calorie_target": 2000, "protein_target_g": 120}), day),
        )
        cur = conn.execute(
            """INSERT INTO nutrition_entries(date,meal,food_name,serving,calories,protein_g,carbs_g,fat_g,
            fiber_g,sugar_g,saturated_fat_g,sodium_mg,source,notes)
            VALUES (?,'Lunch','Partial','1 serving',0,10,0,0,0,0,0,0,'user','')""",
            (day,),
        )
        nk.store(conn, "entry", cur.lastrowid, nk.from_explicit_values({"protein_g": 10}))
    try:
        response = client.get(f"/api/coaching/context?date={day}", headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store, private"
        nutrition = response.json()["context"]["nutrition"]
        assert nutrition["calories"] is None
        assert nutrition["calories_remaining"] is None
        assert nutrition["protein_g"] == 10
        assert nutrition["protein_remaining_g"] == 110

        response = client.get(f"/api/today/plan?date={day}", headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store, private"
        nutrition_actions = [a for a in response.json()["actions"] if a["id"].startswith("nutrition")]
        assert len(nutrition_actions) == 1
        assert "110 g protein" in nutrition_actions[0]["action"]
        assert "2000 kcal" not in json.dumps(nutrition_actions)
    finally:
        with connect() as conn:
            if prior:
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings(key,value,updated_at) VALUES (?,?,?)",
                    (prior["key"], prior["value"], prior["updated_at"]),
                )
            else:
                conn.execute("DELETE FROM app_settings WHERE key='goals'")


def test_coaching_legacy_is_unverified_while_explicit_zero_remains_known() -> None:
    reset()
    day = "2026-09-03"
    legacy_id = insert_entry(sidecar=False, entry_date=day)
    legacy = client.get(f"/api/coaching/context?date={day}", headers=auth_headers()).json()["context"]["nutrition"]
    assert legacy["calories"] is None
    assert legacy["protein_g"] is None
    with connect() as conn:
        nk.store(conn, "entry", legacy_id, nk.from_explicit_values({"calories": 0, "protein_g": 0}))
    known_zero = client.get(f"/api/coaching/context?date={day}", headers=auth_headers()).json()["context"]["nutrition"]
    assert known_zero["calories"] == 0
    assert known_zero["protein_g"] == 0


def test_weekly_review_excludes_incomplete_nutrients_from_evidence_averages() -> None:
    reset()
    insert_entry(sidecar=True, entry_date="2026-08-18")
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO nutrition_entries(date,meal,food_name,serving,calories,protein_g,carbs_g,fat_g,
            fiber_g,sugar_g,saturated_fat_g,sodium_mg,source,notes)
            VALUES ('2026-08-18','Lunch','Unknown energy','1 serving',0,2,0,0,0,0,0,0,'user','')"""
        )
        nk.store(conn, "entry", cur.lastrowid, nk.from_explicit_values({"protein_g": 2}))

    review = client.get(
        "/api/coaching/weekly-review?date=2026-08-24", headers=auth_headers()
    ).json()
    nutrition = review["weeks"]["current_week"]["nutrition"]
    assert nutrition["known_days"] == 1
    assert nutrition["calorie_days"] == 1
    assert nutrition["average_calories"] == 120.0  # compatibility subtotal, never used for evidence arithmetic
    assert nutrition["verified_average_calories"] is None
    assert nutrition["protein_days"] == 1
    assert nutrition["verified_average_protein_g"] == 6.0
    assert nutrition["incomplete_calorie_days"] == 1
