import pathlib
import shutil
import sqlite3
import subprocess
from itertools import count

import pytest

from app.db import connect, init_db
from app.nutrition_math import (
    MAX_PORTION_MULTIPLIER,
    ServingError,
    normalize_yield_unit,
    portion_fraction,
    recipe_nutrient_totals,
    scale_totals_for_entry,
)
from app.recipes import MAX_ACTIVE_RECIPES, MAX_INGREDIENTS, MAX_YIELD_QUANTITY, provenance_note
from test_api import auth_headers, client
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------
# Test data helpers
# --------------------------------------------------------------------------

def clear_all():
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM recipe_ingredients")
        conn.execute("DELETE FROM recipes")
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods")


def seed_food(name, *, calories, protein=0, carbs=0, fat=0, fiber=0, serving_g=None):
    init_db()
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO foods(source, name, calories_kcal, protein_g, carbs_g, fat_g, fiber_g,
                                 serving_quantity_g, verified)
               VALUES ('user', ?, ?, ?, ?, ?, ?, ?, 1)""",
            (name, calories, protein, carbs, fat, fiber, serving_g),
        )
        return cur.lastrowid


def make_recipe(headers, **overrides):
    oats = seed_food("Rolled oats", calories=380, protein=13, carbs=67, fat=7, fiber=10, serving_g=40)
    whey = seed_food("Whey isolate", calories=400, protein=80, carbs=8, fat=6)
    body = {
        "name": "Overnight oats batch",
        "yield_quantity": 4,
        "yield_unit": "servings",
        "notes": "weekly prep",
        "ingredients": [
            {"food_id": oats, "quantity": 2, "unit": "serving"},  # 2 * 40 g = 80 g
            {"food_id": whey, "quantity": 100, "unit": "g"},      # 100 g
        ],
    }
    body.update(overrides)
    return client.post("/api/recipes", json=body, headers=headers), body


_log_keys = count(1)


def log_reviewed(headers, recipe_id, *, meal, portions, target_date="2026-07-14", notes=""):
    reviewed = client.get(
        f"/api/recipes/{recipe_id}/preview",
        params={"target_meal": meal, "portions": portions,
                "target_date": target_date, "notes": notes}, headers=headers,
    ).json()
    return client.post(
        f"/api/recipes/{recipe_id}/log",
        json={"meal": meal, "portions": portions, "target_date": target_date,
              "notes": notes, "review_fingerprint": reviewed["review_fingerprint"],
              "idempotency_key": f"recipe-legacy-{next(_log_keys):08d}"},
        headers=headers,
    )


# --------------------------------------------------------------------------
# Additive, legacy-safe migration
# --------------------------------------------------------------------------

def test_migration_adds_recipe_tables_to_existing_db(tmp_path, monkeypatch):
    db_file = tmp_path / "legacy.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE nutrition_entries (id INTEGER PRIMARY KEY, date TEXT)")
    import app.db as db_module

    monkeypatch.setattr(db_module, "DB_PATH", db_file)
    db_module.init_db()
    with sqlite3.connect(db_file) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"recipes", "recipe_ingredients"} <= tables


# --------------------------------------------------------------------------
# Pure serving/scaling math
# --------------------------------------------------------------------------

def test_normalize_yield_unit():
    assert normalize_yield_unit("servings") == "serving"
    assert normalize_yield_unit("Portion") == "serving"
    assert normalize_yield_unit("g") == "g"
    assert normalize_yield_unit("grams") == "g"
    for bad in ("", "ml", "cups", None):
        with pytest.raises(ServingError):
            normalize_yield_unit(bad)


def test_portion_fraction_validates_and_bounds():
    assert portion_fraction(1, 4) == 0.25
    assert portion_fraction(2, 4) == 0.5
    assert portion_fraction(8, 4) == 2.0  # batch cooking: log more than one whole recipe
    for bad_portions in (0, -1, float("inf"), float("nan"), "x"):
        with pytest.raises(ServingError):
            portion_fraction(bad_portions, 4)
    with pytest.raises(ServingError):
        portion_fraction(1, 0)  # zero yield
    with pytest.raises(ServingError):
        portion_fraction(MAX_PORTION_MULTIPLIER + 1, 1)  # implausible multiple


def test_recipe_totals_sum_and_scale():
    ingredients = [
        # 80 g oats
        {"calories_kcal": 380, "protein_g": 13, "carbs_g": 67, "fat_g": 7, "fiber_g": 10, "grams": 80},
        # 100 g whey, sugar unknown -> treated as 0
        {"calories_kcal": 400, "protein_g": 80, "carbs_g": 8, "fat_g": 6, "sugar_g": None, "grams": 100},
    ]
    raw = recipe_nutrient_totals(ingredients)
    assert round(raw["calories_kcal"], 1) == 704.0
    assert round(raw["protein_g"], 1) == 90.4
    assert round(raw["carbs_g"], 1) == 61.6
    assert raw["sugar_g"] == 0.0

    whole = scale_totals_for_entry(raw, 1.0)
    assert whole == {
        "calories": 704, "protein_g": 90.4, "carbs_g": 61.6, "fat_g": 11.6,
        "fiber_g": 8.0, "sugar_g": 0.0, "saturated_fat_g": 0.0, "sodium_mg": 0.0,
    }
    quarter = scale_totals_for_entry(raw, 0.25)
    assert quarter["calories"] == 176 and quarter["protein_g"] == 22.6 and quarter["carbs_g"] == 15.4


# --------------------------------------------------------------------------
# Build + whole-recipe totals
# --------------------------------------------------------------------------

def test_create_snapshots_ingredients_and_totals():
    clear_all()
    headers = auth_headers()
    response, _ = make_recipe(headers)
    assert response.status_code == 200
    recipe = response.json()["recipe"]
    assert recipe["ingredient_count"] == 2
    assert recipe["yield_quantity"] == 4 and recipe["yield_unit"] == "serving"
    assert recipe["total_grams"] == 180.0
    assert recipe["totals"]["calories"] == 704 and recipe["totals"]["protein_g"] == 90.4
    assert recipe["use_count"] == 0
    # Ingredient rows carry an immutable per-100 g snapshot + resolved grams.
    ingredient = next(i for i in recipe["ingredients"] if i["food_name"] == "Rolled oats")
    assert ingredient["grams"] == 80 and ingredient["calories_kcal"] == 380

    # Editing the underlying catalog food later must NOT change the recipe totals.
    with connect() as conn:
        conn.execute("UPDATE foods SET calories_kcal = 999 WHERE name = 'Rolled oats'")
    listed = client.get("/api/recipes", headers=headers).json()["recipes"]
    assert listed[0]["totals"]["calories"] == 704


# --------------------------------------------------------------------------
# Preview is read-only and scales; logging appends one immutable snapshot
# --------------------------------------------------------------------------

def test_preview_is_read_only_and_scales():
    clear_all()
    headers = auth_headers()
    recipe_id = make_recipe(headers)[0].json()["id"]

    preview = client.get(
        f"/api/recipes/{recipe_id}/preview?portions=1&target_meal=breakfast&target_date=2026-07-14",
        headers=headers,
    )
    assert preview.status_code == 200
    plan = preview.json()["plan"]
    assert plan["fraction"] == 0.25
    assert plan["totals"]["calories"] == 176
    assert plan["portion_grams"] == 45.0
    assert preview.json()["target"] == {"date": "2026-07-14", "meal": "Breakfast"}
    # Scaled ingredient breakdown is exposed for the confirmation UI.
    assert {i["food_name"] for i in plan["ingredients"]} == {"Rolled oats", "Whey isolate"}
    # Preview writes nothing to the diary.
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 0


def test_log_appends_one_immutable_scaled_entry():
    clear_all()
    headers = auth_headers()
    recipe_id = make_recipe(headers)[0].json()["id"]

    result = log_reviewed(headers, recipe_id, meal="lunch", portions=2)
    assert result.status_code == 200
    assert result.json()["plan"]["totals"]["calories"] == 352  # half of 704

    with connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM nutrition_entries").fetchall()]
    assert len(rows) == 1  # a recipe portion logs a single summarizing diary line
    entry = rows[0]
    assert entry["food_name"] == "Overnight oats batch"
    assert entry["meal"] == "Lunch" and entry["date"] == "2026-07-14"
    assert entry["calories"] == 352 and entry["protein_g"] == 45.2
    assert entry["source"] == "recipe" and entry["food_id"] is None
    assert entry["serving"] == "2 servings (est. 90 g)"
    assert entry["notes"] == "from recipe"

    # Logging bumps the recipe's usage tally.
    with connect() as conn:
        assert conn.execute("SELECT use_count FROM recipes WHERE id = ?", (recipe_id,)).fetchone()[0] == 1


def test_edit_and_archive_never_rewrite_logged_history():
    clear_all()
    headers = auth_headers()
    response, body = make_recipe(headers)
    recipe_id = response.json()["id"]
    log_reviewed(headers, recipe_id, meal="Dinner", portions=1, target_date="2026-07-10")

    def logged_entry():
        with connect() as conn:
            return dict(conn.execute("SELECT * FROM nutrition_entries ORDER BY id LIMIT 1").fetchone())

    before = logged_entry()
    assert before["calories"] == 176

    # Full edit: change the ingredients and the yield.
    edited = client.put(
        f"/api/recipes/{recipe_id}",
        json={
            "name": "Reworked oats",
            "yield_quantity": 1,
            "yield_unit": "serving",
            "notes": "changed",
            "ingredients": [body["ingredients"][0]],  # drop the whey
        },
        headers=headers,
    )
    assert edited.status_code == 200
    assert edited.json()["recipe"]["ingredient_count"] == 1
    # Edit preserves the append-only usage tally (a log already happened).
    assert edited.json()["recipe"]["use_count"] == 1

    # Archive it too.
    archived = client.patch(f"/api/recipes/{recipe_id}", json={"is_archived": True}, headers=headers)
    assert archived.status_code == 200 and archived.json()["recipe"]["is_archived"] is True

    # The historical diary entry is byte-for-byte unchanged by edit + archive.
    assert logged_entry() == before


def test_gram_yield_recipe_scales_by_weight():
    clear_all()
    headers = auth_headers()
    # Total ingredient weight is 180 g; declare an 180 g cooked yield.
    recipe_id = make_recipe(headers, yield_quantity=180, yield_unit="grams")[0].json()["id"]
    preview = client.get(
        f"/api/recipes/{recipe_id}/preview?portions=90&target_meal=Snacks",
        headers=headers,
    ).json()["plan"]
    assert preview["fraction"] == 0.5
    assert preview["totals"]["calories"] == 352
    assert preview["portion_grams"] == 90.0  # grams-yield logs the eaten grams directly
    logged = log_reviewed(headers, recipe_id, meal="Snacks", portions=90)
    assert logged.status_code == 200
    with connect() as conn:
        entry = dict(conn.execute("SELECT * FROM nutrition_entries ORDER BY id LIMIT 1").fetchone())
    assert entry["serving"] == "90 g" and entry["calories"] == 352


def test_logged_recipe_flows_into_diary_aggregation():
    clear_all()
    headers = auth_headers()
    recipe_id = make_recipe(headers)[0].json()["id"]
    log_reviewed(headers, recipe_id, meal="Dinner", portions=1)
    # The portion is a normal diary entry, so it rolls into the meal + daily totals
    # returned by the existing diary endpoint (no separate recipe accounting).
    diary = client.get("/api/nutrition/2026-07-14/entries", headers=headers).json()
    assert diary["totals"]["calories"] == 176
    assert diary["meals"]["Dinner"]["totals"]["calories"] == 176
    assert diary["meals"]["Dinner"]["entries"][0]["food_name"] == "Overnight oats batch"
    assert diary["meals"]["Breakfast"]["totals"]["calories"] == 0


def test_edit_changes_future_logs_but_not_past_ones():
    clear_all()
    headers = auth_headers()
    recipe_id = make_recipe(headers)[0].json()["id"]  # 4 servings, 704 kcal whole
    # Log one serving at the original yield -> 1/4 of 704 = 176.
    log_reviewed(headers, recipe_id, meal="Lunch", portions=1)
    # Re-scale the recipe to 2 servings; a serving is now half the batch.
    seed = client.get(f"/api/recipes/{recipe_id}", headers=headers).json()["recipe"]
    client.put(
        f"/api/recipes/{recipe_id}",
        json={
            "name": seed["name"], "yield_quantity": 2, "yield_unit": "serving", "notes": "",
            "ingredients": [{"food_id": i["food_id"], "quantity": i["quantity"], "unit": i["unit"]} for i in seed["ingredients"]],
        },
        headers=headers,
    )
    # Log one serving again -> now 1/2 of 704 = 352.
    log_reviewed(headers, recipe_id, meal="Lunch", portions=1)
    with connect() as conn:
        calories = [r[0] for r in conn.execute("SELECT calories FROM nutrition_entries ORDER BY id").fetchall()]
    # The old entry keeps its 176; only the post-edit log reflects the new yield.
    assert calories == [176, 352]


# --------------------------------------------------------------------------
# Rename / archive lifecycle
# --------------------------------------------------------------------------

def test_rename_and_archive_exclude_from_active_but_keep_history():
    clear_all()
    headers = auth_headers()
    recipe_id = make_recipe(headers)[0].json()["id"]

    renamed = client.patch(f"/api/recipes/{recipe_id}", json={"name": "Renamed recipe"}, headers=headers)
    assert renamed.status_code == 200 and renamed.json()["recipe"]["name"] == "Renamed recipe"
    assert renamed.json()["recipe"]["ingredient_count"] == 2  # rename keeps ingredients

    client.patch(f"/api/recipes/{recipe_id}", json={"is_archived": True}, headers=headers)
    active = client.get("/api/recipes", headers=headers).json()["recipes"]
    assert all(r["id"] != recipe_id for r in active)
    with_archived = client.get("/api/recipes?include_archived=true", headers=headers).json()["recipes"]
    assert any(r["id"] == recipe_id for r in with_archived)


# --------------------------------------------------------------------------
# Validation, guardrails, limits
# --------------------------------------------------------------------------

def test_malformed_quantities_and_yields_are_rejected():
    clear_all()
    headers = auth_headers()
    oats = seed_food("Oats", calories=380, serving_g=40)
    base = {"name": "R", "yield_unit": "serving", "ingredients": [{"food_id": oats, "quantity": 50, "unit": "g"}]}

    # Non-positive / non-finite yields.
    assert client.post("/api/recipes", json={**base, "yield_quantity": 0}, headers=headers).status_code == 422
    assert client.post("/api/recipes", json={**base, "yield_quantity": -3}, headers=headers).status_code == 422

    # Bad yield unit.
    assert client.post("/api/recipes", json={**base, "yield_quantity": 2, "yield_unit": "cups"}, headers=headers).status_code == 422

    # Blank name.
    assert client.post("/api/recipes", json={**base, "yield_quantity": 2, "name": "  "}, headers=headers).status_code == 422

    # No ingredients.
    assert client.post("/api/recipes", json={**base, "yield_quantity": 2, "ingredients": []}, headers=headers).status_code == 422

    # Non-positive ingredient quantity.
    bad_qty = {**base, "yield_quantity": 2, "ingredients": [{"food_id": oats, "quantity": 0, "unit": "g"}]}
    assert client.post("/api/recipes", json=bad_qty, headers=headers).status_code == 422

    # 'serving' unit for a food with no serving size -> resolved server-side to 400.
    no_serving = seed_food("Loose spice", calories=10)
    bad_unit = {**base, "yield_quantity": 2, "ingredients": [{"food_id": no_serving, "quantity": 1, "unit": "serving"}]}
    assert client.post("/api/recipes", json=bad_unit, headers=headers).status_code == 400

    # Unknown ingredient food id -> 404.
    ghost = {**base, "yield_quantity": 2, "ingredients": [{"food_id": 999999, "quantity": 1, "unit": "g"}]}
    assert client.post("/api/recipes", json=ghost, headers=headers).status_code == 404

    # Zero / negative portions cannot be logged.
    recipe_id = client.post("/api/recipes", json={**base, "yield_quantity": 2}, headers=headers).json()["id"]
    assert client.post(f"/api/recipes/{recipe_id}/log", json={"meal": "Lunch", "portions": 0}, headers=headers).status_code == 422


def test_inline_custom_food_ingredient_is_supported():
    clear_all()
    headers = auth_headers()
    body = {
        "name": "Quick shake",
        "yield_quantity": 1,
        "yield_unit": "serving",
        "ingredients": [
            {"food": {"name": "Home blend", "calories_kcal": 200, "protein_g": 30}, "quantity": 50, "unit": "g"},
        ],
    }
    response = client.post("/api/recipes", json=body, headers=headers)
    assert response.status_code == 200
    recipe = response.json()["recipe"]
    assert recipe["totals"]["calories"] == 100 and recipe["ingredient_count"] == 1


def test_ingredient_and_recipe_limits():
    clear_all()
    headers = auth_headers()
    oats = seed_food("Oats", calories=380, serving_g=40)

    # Too many ingredients in one recipe -> 422 (list bound).
    too_many = {
        "name": "Huge", "yield_quantity": 1, "yield_unit": "serving",
        "ingredients": [{"food_id": oats, "quantity": 1, "unit": "g"}] * (MAX_INGREDIENTS + 1),
    }
    assert client.post("/api/recipes", json=too_many, headers=headers).status_code == 422

    # Too many active recipes -> 400 (seed the cap directly, then attempt one more).
    with connect() as conn:
        conn.executemany(
            "INSERT INTO recipes(name, yield_quantity, yield_unit) VALUES (?, 1, 'serving')",
            [(f"seed {i}",) for i in range(MAX_ACTIVE_RECIPES)],
        )
    one_more = {
        "name": "Overflow", "yield_quantity": 1, "yield_unit": "serving",
        "ingredients": [{"food_id": oats, "quantity": 1, "unit": "g"}],
    }
    over = client.post("/api/recipes", json=one_more, headers=headers)
    assert over.status_code == 400 and "Too many recipes" in over.json()["detail"]


def test_unknown_recipe_is_404():
    clear_all()
    headers = auth_headers()
    assert client.get("/api/recipes/999999", headers=headers).status_code == 404
    assert client.get("/api/recipes/999999/preview?portions=1&target_meal=Lunch", headers=headers).status_code == 404
    assert client.post("/api/recipes/999999/log", json={
        "meal": "Lunch", "portions": 1, "target_date": "2026-07-14",
        "review_fingerprint": "0" * 64, "idempotency_key": "unknown-recipe-01",
    }, headers=headers).status_code == 404
    assert client.patch("/api/recipes/999999", json={"name": "x"}, headers=headers).status_code == 404
    assert client.put(
        "/api/recipes/999999",
        json={"name": "x", "yield_quantity": 1, "yield_unit": "serving", "ingredients": [{"food": {"name": "y", "calories_kcal": 1}, "quantity": 1, "unit": "g"}]},
        headers=headers,
    ).status_code == 404
    # Empty PATCH (no change) -> 422.
    recipe_id = make_recipe(headers)[0].json()["id"]
    assert client.patch(f"/api/recipes/{recipe_id}", json={}, headers=headers).status_code == 422


# --------------------------------------------------------------------------
# Security: auth, CSRF, escaping
# --------------------------------------------------------------------------

def test_auth_and_csrf_required():
    client.cookies.clear()
    assert client.get("/api/recipes").status_code == 401
    assert client.post("/api/recipes", json={"name": "x"}).status_code == 401
    # Authenticated but missing CSRF header on every mutating endpoint -> 403.
    auth_headers()
    assert client.post("/api/recipes", json={"name": "x"}).status_code == 403
    assert client.put("/api/recipes/1", json={"name": "x"}).status_code == 403
    assert client.patch("/api/recipes/1", json={"name": "x"}).status_code == 403
    assert client.post("/api/recipes/1/log", json={"meal": "Lunch", "portions": 1}).status_code == 403


def test_xss_name_stored_verbatim_and_never_injected_into_notes():
    clear_all()
    assert provenance_note("x" * 500).endswith(" · from recipe")
    assert provenance_note("") == "from recipe"
    headers = auth_headers()
    payload = '<img src=x onerror=alert(1)>'
    recipe_id = make_recipe(headers, name=payload)[0].json()["id"]
    with connect() as conn:
        stored = conn.execute("SELECT name FROM recipes WHERE id = ?", (recipe_id,)).fetchone()[0]
    assert stored == payload  # stored verbatim, escaping happens at render time
    logged = log_reviewed(headers, recipe_id, meal="Lunch", portions=1)
    # The user-chosen name is never interpolated into the provenance note.
    assert logged.json()["diary"]["entries"][0]["notes"] == "from recipe"


# --------------------------------------------------------------------------
# Phone UI wiring + cache bump
# --------------------------------------------------------------------------

def test_phone_ui_and_cache_bump():
    html = client.get("/").text + "\n" + client.get("/static/app.js").text
    assert "Recipes" in html and 'class="recipes-card"' in html
    assert 'id="recipe-ingredient-search"' in html and 'id="recipe-log-panel"' in html
    assert "previewRecipeLog()" in html and "openRecipeLogPanel" in html and "saveRecipe()" in html
    assert "/api/recipes" in html
    assert f"/static/styles.css?v={SHELL_VERSION}" in html
    assert f"personal-health-os-v{SHELL_VERSION}" in client.get("/service-worker.js").text


# --------------------------------------------------------------------------
# Parent-review regression fixes
# --------------------------------------------------------------------------

def test_unchanged_edit_preserves_snapshots_despite_catalog_drift():
    """HIGH: a no-op edit must NOT silently re-read changed catalog nutrients.

    The recipe detail round-trips through the normal edit request the UI sends
    (each existing ingredient referenced by ``ingredient_id``); the stored
    per-100 g snapshot, resolved grams, and recipe totals must stay identical
    even after the underlying catalog food changed. Prior diary rows too.
    """
    clear_all()
    headers = auth_headers()
    response, _ = make_recipe(headers)  # 704 kcal whole, oats 80 g, whey 100 g
    recipe_id = response.json()["id"]
    # Log a portion first so we can assert the historical row is untouched too.
    log_reviewed(headers, recipe_id, meal="Lunch", portions=1)

    detail = client.get(f"/api/recipes/{recipe_id}", headers=headers).json()["recipe"]
    before_totals = detail["totals"]
    before_snapshots = [(i["food_name"], i["calories_kcal"], i["grams"]) for i in detail["ingredients"]]

    # The catalog foods change underneath the recipe.
    with connect() as conn:
        conn.execute("UPDATE foods SET calories_kcal = 9999, protein_g = 9999")

    # Round-trip the UNCHANGED recipe exactly as the editor does: ingredient_id refs.
    payload = {
        "name": detail["name"],
        "yield_quantity": detail["yield_quantity"],
        "yield_unit": detail["yield_unit"],
        "notes": detail["notes"],
        "ingredients": [
            {"ingredient_id": i["id"], "quantity": i["quantity"], "unit": i["unit"]}
            for i in detail["ingredients"]
        ],
    }
    edited = client.put(f"/api/recipes/{recipe_id}", json=payload, headers=headers)
    assert edited.status_code == 200
    after = edited.json()["recipe"]
    assert after["totals"] == before_totals  # snapshot preserved, not refreshed to 9999
    assert [(i["food_name"], i["calories_kcal"], i["grams"]) for i in after["ingredients"]] == before_snapshots

    # A brand-new ingredient (by food_id) DOES resolve from current catalog data,
    # confirming the distinction is intentional, not a blanket freeze. Re-fetch the
    # detail first because a replace assigns fresh ingredient row ids (the editor
    # always reloads before a subsequent edit).
    refreshed = client.get(f"/api/recipes/{recipe_id}", headers=headers).json()["recipe"]
    keep = [{"ingredient_id": i["id"], "quantity": i["quantity"], "unit": i["unit"]} for i in refreshed["ingredients"]]
    with connect() as conn:
        fresh = conn.execute("SELECT id FROM foods WHERE name = 'Rolled oats'").fetchone()[0]
    with_new = client.put(
        f"/api/recipes/{recipe_id}",
        json={**payload, "ingredients": keep + [{"food_id": fresh, "quantity": 100, "unit": "g"}]},
        headers=headers,
    ).json()["recipe"]
    new_ingredient = with_new["ingredients"][-1]
    assert new_ingredient["calories_kcal"] == 9999  # new ingredient reflects the changed catalog

    # The already-logged diary row is byte-for-byte unchanged through all edits.
    with connect() as conn:
        entry = dict(conn.execute("SELECT * FROM nutrition_entries ORDER BY id LIMIT 1").fetchone())
    assert entry["calories"] == 176 and entry["source"] == "recipe"


def test_reference_to_foreign_or_missing_ingredient_id_is_rejected():
    """An ingredient_id that is not part of THIS recipe cannot smuggle a snapshot."""
    clear_all()
    headers = auth_headers()
    first = make_recipe(headers)[0].json()
    other_ingredient_id = first["recipe"]["ingredients"][0]["id"]
    second_id = make_recipe(headers, name="Second")[0].json()["id"]
    # Reference the *first* recipe's ingredient id while editing the *second*.
    bad = client.put(
        f"/api/recipes/{second_id}",
        json={"name": "Second", "yield_quantity": 1, "yield_unit": "serving", "notes": "",
              "ingredients": [{"ingredient_id": other_ingredient_id, "quantity": 1, "unit": "g"}]},
        headers=headers,
    )
    assert bad.status_code == 400 and "Unknown ingredient reference" in bad.json()["detail"]
    # ingredient_id on create (no existing recipe) is likewise rejected.
    created = client.post(
        "/api/recipes",
        json={"name": "New", "yield_quantity": 1, "yield_unit": "serving",
              "ingredients": [{"ingredient_id": other_ingredient_id, "quantity": 1, "unit": "g"}]},
        headers=headers,
    )
    assert created.status_code == 400


def test_non_finite_and_overflow_yield_rejected_on_create_and_replace():
    """MEDIUM: JSON 1e309 (-> inf), NaN, and out-of-bound yields never persist."""
    clear_all()
    headers = auth_headers()
    oats = seed_food("Oats", calories=380, serving_g=40)
    good_ingredients = [{"food_id": oats, "quantity": 1, "unit": "g"}]

    def raw_recipe(yield_literal):
        # Craft the body text directly so the exact JSON number token is sent.
        return (
            '{"name":"Bad","yield_quantity":' + yield_literal + ','
            '"yield_unit":"serving","ingredients":[{"food_id":' + str(oats) + ',"quantity":1,"unit":"g"}]}'
        )

    hdr = {**headers, "Content-Type": "application/json"}
    for literal in ("1e309", "-1e309", "NaN", "Infinity"):
        assert client.post("/api/recipes", content=raw_recipe(literal), headers=hdr).status_code == 422, literal

    # Bounded: at the cap is allowed; just over the cap is rejected.
    at_cap = client.post(
        "/api/recipes",
        json={"name": "AtCap", "yield_quantity": MAX_YIELD_QUANTITY, "yield_unit": "g", "ingredients": good_ingredients},
        headers=headers,
    )
    assert at_cap.status_code == 200
    over = client.post(
        "/api/recipes",
        json={"name": "Over", "yield_quantity": MAX_YIELD_QUANTITY + 1, "yield_unit": "g", "ingredients": good_ingredients},
        headers=headers,
    )
    assert over.status_code == 422

    # Replace path is guarded identically.
    recipe_id = client.post(
        "/api/recipes",
        json={"name": "Ok", "yield_quantity": 2, "yield_unit": "serving", "ingredients": good_ingredients},
        headers=headers,
    ).json()["id"]
    assert client.put(f"/api/recipes/{recipe_id}", content=raw_recipe("1e309"), headers=hdr).status_code == 422
    assert client.put(
        f"/api/recipes/{recipe_id}",
        json={"name": "Ok", "yield_quantity": MAX_YIELD_QUANTITY + 1, "yield_unit": "g", "ingredients": good_ingredients},
        headers=headers,
    ).status_code == 422
    # The persisted recipe still holds only finite, in-bound yields.
    with connect() as conn:
        yields = [r[0] for r in conn.execute("SELECT yield_quantity FROM recipes").fetchall()]
    assert all(y == y and abs(y) <= MAX_YIELD_QUANTITY for y in yields)  # no NaN/inf, all bounded


def test_preview_race_gate_orders_and_gates_confirm():
    """MEDIUM: stale preview responses never render; Confirm is gated to inputs.

    Runs the deterministic, DOM-free gate extracted from index.html under node.
    """
    node = shutil.which("node")
    if not node:  # pragma: no cover - environment without node
        pytest.skip("node runtime not available for preview-race assertion")
    harness = pathlib.Path(__file__).parent / "assets" / "recipe_preview_race_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"preview-race harness failed: {proc.stderr}"
    assert "all race/gating assertions passed" in proc.stdout


def test_preview_race_guard_is_wired_into_the_page():
    """The log flow actually uses the gate + AbortController + Confirm gating."""
    html = client.get("/").text + "\n" + client.get("/static/app.js").text
    assert "RECIPE_PREVIEW_GATE" in html and "class RecipePreviewGate" in html
    assert "recipePreviewGate.begin()" in html and "recipePreviewGate.isStale(token)" in html
    assert "new AbortController()" in html and "controller.signal" in html
    # Confirm is disabled until a matching preview renders, and re-checked on submit.
    assert "setRecipeConfirmReady(false)" in html
    assert "recipePreviewGate.confirmReady(recipeLogSignature())" in html
