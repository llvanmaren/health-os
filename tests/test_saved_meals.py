import sqlite3
from itertools import count

from app.db import connect, init_db
from app.main import MEAL_TEMPLATE_MAX_ITEMS, template_provenance_note
from test_api import auth_headers, client
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


def clear_all():
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM meal_template_items")
        conn.execute("DELETE FROM meal_templates")
        conn.execute("DELETE FROM nutrition_entries")


def seed_entry(entry_date="2026-07-01", meal="Breakfast", name="Oats", notes="original note", calories=300):
    init_db()
    with connect() as conn:
        conn.execute(
            """INSERT INTO nutrition_entries
               (date, meal, food_name, serving, calories, protein_g, carbs_g, fat_g,
                fiber_g, sugar_g, saturated_fat_g, sodium_mg, food_id, source, notes)
               VALUES (?, ?, ?, '80 g', ?, 12, 50, 6, 8, 2, 1, 120, 7, 'off', ?)""",
            (entry_date, meal, name, calories, notes),
        )


def save_meal(headers, name="Morning oats", source_date="2026-07-01", source_meal="Breakfast"):
    return client.post(
        "/api/meal-templates",
        json={"name": name, "source_date": source_date, "source_meal": source_meal},
        headers=headers,
    )


_apply_keys = count(1)


def apply_saved(headers, template_id, *, target_meal, target_date):
    reviewed = client.get(
        f"/api/meal-templates/{template_id}/preview",
        params={"target_meal": target_meal, "target_date": target_date}, headers=headers,
    ).json()
    return client.post(
        f"/api/meal-templates/{template_id}/apply",
        json={"target_meal": target_meal, "target_date": target_date,
              "review_fingerprint": reviewed["review_fingerprint"],
              "idempotency_key": f"saved-legacy-{next(_apply_keys):08d}"},
        headers=headers,
    )


def test_migration_adds_tables_to_existing_db(tmp_path, monkeypatch):
    db_file = tmp_path / "legacy.db"
    # Simulate an older DB that predates the saved-meal tables.
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE nutrition_entries (id INTEGER PRIMARY KEY, date TEXT)")
    import app.db as db_module

    monkeypatch.setattr(db_module, "DB_PATH", db_file)
    db_module.init_db()
    with sqlite3.connect(db_file) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"meal_templates", "meal_template_items"} <= tables


def test_save_snapshots_meal_and_totals():
    clear_all()
    seed_entry(name="Oats", calories=300)
    seed_entry(name="Banana", calories=100)
    headers = auth_headers()
    response = save_meal(headers)
    assert response.status_code == 200
    template = response.json()["template"]
    assert template["item_count"] == 2
    assert template["totals"]["calories"] == 400
    assert template["source_meal"] == "Breakfast" and template["source_date"] == "2026-07-01"
    assert template["use_count"] == 0

    # Items are an independent snapshot: deleting the source diary entries does
    # not change the template's stored items or totals.
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries")
    listed = client.get("/api/meal-templates", headers=headers).json()["templates"]
    assert listed[0]["item_count"] == 2 and listed[0]["totals"]["calories"] == 400


def test_preview_is_read_only_and_apply_appends_preserved_snapshot():
    assert template_provenance_note("x" * 500, "Any").endswith(" · from saved meal")
    assert template_provenance_note("", "Any") == "from saved meal"
    clear_all()
    seed_entry()
    headers = auth_headers()
    template_id = save_meal(headers).json()["id"]

    preview = client.get(
        f"/api/meal-templates/{template_id}/preview?target_meal=lunch&target_date=2026-07-05",
        headers=headers,
    )
    assert preview.status_code == 200
    plan = preview.json()
    assert plan["entry_count"] == 1
    assert plan["target"] == {"date": "2026-07-05", "meal": "Lunch"}
    assert plan["totals"]["calories"] == 300
    # Preview writes nothing to the diary.
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 1

    result = apply_saved(headers, template_id, target_meal="lunch", target_date="2026-07-05")
    assert result.status_code == 200 and result.json()["added"] == 1
    with connect() as conn:
        source, applied = map(dict, conn.execute("SELECT * FROM nutrition_entries ORDER BY id").fetchall())
    for column in ("food_name", "serving", "calories", "protein_g", "carbs_g", "fat_g",
                   "fiber_g", "sugar_g", "saturated_fat_g", "sodium_mg", "food_id", "source"):
        assert applied[column] == source[column]
    assert applied["meal"] == "Lunch" and applied["date"] == "2026-07-05"
    assert applied["notes"] == "original note · from saved meal"

    # Applying is append-only and bumps the use counter without touching the source.
    again = apply_saved(headers, template_id, target_meal="Lunch", target_date="2026-07-05")
    assert again.status_code == 200
    with connect() as conn:
        count = conn.execute("SELECT count(*) FROM nutrition_entries WHERE date='2026-07-05'").fetchone()[0]
        use_count = conn.execute("SELECT use_count FROM meal_templates WHERE id=?", (template_id,)).fetchone()[0]
    assert count == 2 and use_count == 2


def test_rename_and_archive_preserve_history_and_uses():
    clear_all()
    seed_entry()
    headers = auth_headers()
    template_id = save_meal(headers).json()["id"]
    apply_saved(headers, template_id, target_meal="Dinner", target_date="2026-07-09")

    renamed = client.patch(f"/api/meal-templates/{template_id}", json={"name": "Renamed meal"}, headers=headers)
    assert renamed.status_code == 200 and renamed.json()["template"]["name"] == "Renamed meal"
    # Rename keeps snapshot items, use count, and the already-logged diary entry.
    assert renamed.json()["template"]["item_count"] == 1
    assert renamed.json()["template"]["use_count"] == 1
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE date='2026-07-09'").fetchone()[0] == 1

    archived = client.patch(f"/api/meal-templates/{template_id}", json={"is_archived": True}, headers=headers)
    assert archived.status_code == 200 and archived.json()["template"]["is_archived"] is True
    active = client.get("/api/meal-templates", headers=headers).json()["templates"]
    assert all(t["id"] != template_id for t in active)
    with_archived = client.get("/api/meal-templates?include_archived=true", headers=headers).json()["templates"]
    assert any(t["id"] == template_id for t in with_archived)
    # Historical diary entry from the earlier apply is untouched by archiving.
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE date='2026-07-09'").fetchone()[0] == 1


def test_validation_and_guardrails():
    clear_all()
    headers = auth_headers()
    # Empty source meal cannot be saved.
    assert save_meal(headers, source_date="2025-01-01").status_code == 400
    # Invalid meal name -> 422 validation error.
    assert save_meal(headers, source_meal="Brunch").status_code == 422
    # Blank name -> 422.
    assert client.post("/api/meal-templates", json={"name": "  ", "source_date": "2026-07-01", "source_meal": "Breakfast"}, headers=headers).status_code == 422
    # Empty patch (no change) -> 422.
    seed_entry()
    template_id = save_meal(headers).json()["id"]
    assert client.patch(f"/api/meal-templates/{template_id}", json={}, headers=headers).status_code == 422
    # Unknown template -> 404 for preview/apply/patch.
    assert client.get("/api/meal-templates/999999/preview?target_meal=Lunch", headers=headers).status_code == 404
    assert client.post("/api/meal-templates/999999/apply", json={
        "target_meal": "Lunch", "target_date": "2026-07-01",
        "review_fingerprint": "0" * 64, "idempotency_key": "unknown-saved-0001",
    }, headers=headers).status_code == 404
    assert client.patch("/api/meal-templates/999999", json={"name": "x"}, headers=headers).status_code == 404
    # Oversized source is rejected.
    clear_all()
    for index in range(MEAL_TEMPLATE_MAX_ITEMS + 1):
        seed_entry(name=f"Food {index}")
    over = save_meal(headers)
    assert over.status_code == 400 and "Too many" in over.json()["detail"]


def test_xss_name_is_escaped_and_stored_verbatim():
    clear_all()
    seed_entry()
    headers = auth_headers()
    payload = '<img src=x onerror=alert(1)>'
    template_id = save_meal(headers, name=payload).json()["id"]
    with connect() as conn:
        stored = conn.execute("SELECT name FROM meal_templates WHERE id=?", (template_id,)).fetchone()[0]
    # Name is stored verbatim (not mangled) and never interpolated into a note.
    assert stored == payload
    applied = apply_saved(headers, template_id, target_meal="Lunch", target_date="2026-07-12")
    assert "<img" not in applied.json()["diary"]["entries"][0]["notes"]


def test_auth_and_csrf():
    client.cookies.clear()
    assert client.get("/api/meal-templates").status_code == 401
    assert client.post("/api/meal-templates", json={"name": "x", "source_date": "2026-07-01", "source_meal": "Breakfast"}).status_code == 401
    auth_headers()  # sets session cookie but we omit the CSRF header below
    assert client.post("/api/meal-templates", json={"name": "x", "source_date": "2026-07-01", "source_meal": "Breakfast"}).status_code == 403
    assert client.post("/api/meal-templates/1/apply", json={"target_meal": "Lunch"}).status_code == 403
    assert client.patch("/api/meal-templates/1", json={"name": "x"}).status_code == 403


def test_phone_ui_and_cache_bump():
    html = client.get("/").text + "\n" + client.get("/static/app.js").text
    assert "Saved meals" in html
    assert "/api/meal-templates" in html and "Confirm add" in html
    assert "previewMealTemplate()" in html and "openApplyMealPanel" in html
    assert f"/static/styles.css?v={SHELL_VERSION}" in html
    assert f"personal-health-os-v{SHELL_VERSION}" in client.get("/service-worker.js").text
