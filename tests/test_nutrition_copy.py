from app.db import connect, init_db
from app.main import COPY_MAX_ENTRIES, copy_provenance_note
from test_api import auth_headers, client
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


def clear_health_logs():
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM workout_sets")
        conn.execute("DELETE FROM workouts")
        conn.execute("DELETE FROM body_metrics")
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM nutrition_days")


def seed_entry(entry_date="2026-07-01", meal="Breakfast", name="Oats", notes="original note"):
    init_db()
    with connect() as conn:
        conn.execute(
            """INSERT INTO nutrition_entries
               (date, meal, food_name, serving, calories, protein_g, carbs_g, fat_g,
                fiber_g, sugar_g, saturated_fat_g, sodium_mg, food_id, source, notes)
               VALUES (?, ?, ?, '80 g', 300, 12, 50, 6, 8, 2, 1, 120, NULL, 'off', ?)""",
            (entry_date, meal, name, notes),
        )


def test_preview_is_read_only_and_execute_appends_preserved_snapshot():
    assert copy_provenance_note("x" * 500, "2026-07-01").endswith(" · copied from 2026-07-01")
    clear_health_logs()
    seed_entry()
    headers = auth_headers()
    body = {"mode": "meal", "source_date": "2026-07-01", "source_meal": "breakfast", "target_date": "2026-07-03", "target_meal": "lunch"}
    preview = client.post("/api/nutrition/copy/preview", json=body, headers=headers)
    assert preview.status_code == 200
    plan = preview.json()
    assert plan["entry_count"] == 1
    assert plan["totals"]["calories"] == 300
    assert plan["totals"]["protein_g"] == 12
    assert plan["source"] == {"date": "2026-07-01", "meal": "Breakfast"}
    assert plan["target"] == {"date": "2026-07-03", "meal": "Lunch"}
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 1

    body.update(review_fingerprint=plan["review_fingerprint"], idempotency_key="copy-preview-contract")
    result = client.post("/api/nutrition/copy", json=body, headers=headers)
    assert result.status_code == 200 and result.json()["copied"] == 1
    with connect() as conn:
        source, copied = map(dict, conn.execute("SELECT * FROM nutrition_entries ORDER BY id").fetchall())
    for column in ("food_name", "serving", "calories", "protein_g", "carbs_g", "fat_g", "fiber_g", "sugar_g", "saturated_fat_g", "sodium_mg", "food_id", "source"):
        assert copied[column] == source[column]
    assert copied["meal"] == "Lunch"
    assert copied["notes"] == "original note · copied from 2026-07-01"


def test_whole_day_append_and_guardrails():
    clear_health_logs()
    seed_entry(meal="Breakfast")
    seed_entry(meal="Dinner", name="Rice")
    seed_entry(entry_date="2026-07-02", meal="Snacks", name="Existing")
    headers = auth_headers()
    body = {"mode": "day", "source_date": "2026-07-01", "target_date": "2026-07-02"}
    plan = client.post("/api/nutrition/copy/preview", json=body, headers=headers).json()
    body.update(review_fingerprint=plan["review_fingerprint"], idempotency_key="copy-day-contract")
    assert client.post("/api/nutrition/copy", json=body, headers=headers).status_code == 200
    diary = client.get("/api/nutrition/2026-07-02/entries").json()
    meals = [row["meal"] for row in diary["entries"]]
    assert sorted(meals) == ["Breakfast", "Dinner", "Snacks"]
    assert sum(row["food_name"] == "Existing" for row in diary["entries"]) == 1
    assert client.post("/api/nutrition/copy", json={**body, "target_date": "2026-07-01", "idempotency_key": "invalid-whole-day"}, headers=headers).status_code == 400
    assert client.post("/api/nutrition/copy", json={**body, "source_date": "bad"}, headers=headers).status_code == 422
    assert client.post("/api/nutrition/copy", json={"mode": "meal", "source_date": "2026-07-01", "source_meal": "Brunch"}, headers=headers).status_code == 422
    assert client.post("/api/nutrition/copy/preview", json={**body, "source_date": "2025-01-01"}, headers=headers).status_code == 400

    clear_health_logs()
    for index in range(COPY_MAX_ENTRIES + 1):
        seed_entry(name=f"Food {index}")
    response = client.post("/api/nutrition/copy/preview", json=body, headers=headers)
    assert response.status_code == 400 and "Too many" in response.json()["detail"]


def test_copy_requires_auth_and_csrf():
    client.cookies.clear()
    body = {"mode": "day", "source_date": "2026-07-01", "target_date": "2026-07-02"}
    assert client.post("/api/nutrition/copy/preview", json=body).status_code == 401
    auth_headers()
    assert client.post("/api/nutrition/copy", json=body).status_code == 403


def test_phone_ui_confirmation_and_cache_bump():
    html = client.get("/").text + "\n" + client.get("/static/app.js").text
    assert "Copy a past day or meal" in html
    assert "/api/nutrition/copy/preview" in html and "Confirm copy" in html
    assert "nutrientSummaryText(plan)" in html
    assert "syncCopyMealFields(); resetCopyPreview();" in html
    assert f"/static/styles.css?v={SHELL_VERSION}" in html
    assert f"personal-health-os-v{SHELL_VERSION}" in client.get("/service-worker.js").text
