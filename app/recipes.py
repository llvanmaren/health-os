"""Free-form recipes: build, edit, archive, preview-scale, and log portions.

A recipe is a reusable composition of catalog foods with explicit ingredient
quantities and a positive total yield (servings, or a total cooked weight in
grams). This module is the seam between the ``recipes``/``recipe_ingredients``
tables and the serving math (:mod:`app.nutrition_math`); it keeps ``app.main``
thin and is unit-testable without the HTTP layer.

Design guarantees:

* Each ingredient stores an **immutable per-100 g snapshot** taken when it was
  added, so later edits to the underlying catalog food never change a recipe's
  totals.
* Logging a portion computes a single fraction of the whole-recipe totals and
  writes **one independent diary snapshot**. Editing or archiving the recipe
  afterwards can never rewrite that historical entry.
"""
from __future__ import annotations

import sqlite3
import json
from datetime import datetime, timezone
from typing import Optional

from .nutrition_math import (
    NUTRIENT_KEYS,
    ServingError,
    portion_fraction,
    recipe_nutrient_totals,
    scale_totals_for_entry,
)
from . import nutrition_knowledge as nutrient_truth

# A recipe with more than this many ingredients is almost certainly a mistake;
# the active-recipe list is capped so it stays phone-scrollable.
MAX_INGREDIENTS = 50
MAX_ACTIVE_RECIPES = 200

# A recipe cannot yield more than this many servings or grams. Bounds the yield
# so a non-finite/overflow value (e.g. JSON ``1e309`` -> inf) can never be
# persisted, and keeps the portion divisor in a sane range for the scaling math.
MAX_YIELD_QUANTITY = 100_000

# Columns persisted per ingredient. ``grams`` is the resolved weight in the whole
# recipe; the nutrient keys are the per-100 g snapshot.
_INGREDIENT_COLUMNS = (
    "food_name",
    *NUTRIENT_KEYS,
    "grams",
    "quantity",
    "unit",
    "serving_quantity_g",
    "serving_label",
    "food_id",
    "source",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fmt_amount(value: object) -> str:
    """Render a quantity without noisy trailing zeros (2.0 -> "2", 2.50 -> "2.5")."""
    number = float(value)
    if number == int(number):
        return str(int(number))
    return str(round(number, 2)).rstrip("0").rstrip(".")


def provenance_note(original_notes: str) -> str:
    """Annotate a logged recipe portion so its origin is visible in the diary.

    A plain-text ``from recipe`` marker is appended. The recipe name is never
    interpolated into the marker, so the note can never carry HTML from a
    user-chosen name; escaping still happens at render time.
    """
    marker = "from recipe"
    base = (original_notes or "").strip()
    return f"{base} · {marker}" if base else marker


def portion_serving_text(portions: float, yield_unit: str, portion_grams: float) -> str:
    """Human-readable serving string stored on the logged diary entry."""
    if yield_unit == "serving":
        count = _fmt_amount(portions)
        plural = "" if float(portions) == 1 else "s"
        return f"{count} serving{plural} (est. {_fmt_amount(round(portion_grams))} g)"
    return f"{_fmt_amount(portions)} g"


def row_to_recipe(row: sqlite3.Row) -> dict:
    recipe = dict(row)
    recipe["is_archived"] = bool(recipe.get("is_archived"))
    return recipe


def get_recipe(conn: sqlite3.Connection, recipe_id: int) -> Optional[dict]:
    row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    return row_to_recipe(row) if row else None


def load_ingredients(conn: sqlite3.Connection, recipe_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY item_index, id",
        (recipe_id,),
    ).fetchall()
    ingredients = [dict(row) for row in rows]
    for ingredient in ingredients:
        provenance = conn.execute("SELECT snapshot_json FROM recipe_ingredient_provenance WHERE ingredient_id=?", (ingredient["id"],)).fetchone()
        if provenance:
            ingredient["personal_version"] = json.loads(provenance[0])
    return ingredients


def _insert_ingredients(conn: sqlite3.Connection, recipe_id: int, ingredients: list[dict]) -> None:
    columns = ", ".join(("recipe_id", "item_index", *_INGREDIENT_COLUMNS))
    placeholders = ", ".join(["?"] * (len(_INGREDIENT_COLUMNS) + 2))
    for index, ingredient in enumerate(ingredients):
        values = [ingredient.get(column) for column in _INGREDIENT_COLUMNS]
        cur = conn.execute(
            f"INSERT INTO recipe_ingredients({columns}) VALUES ({placeholders})",
            (recipe_id, index, *values),
        )
        if ingredient.get("personal_version"):
            conn.execute("INSERT INTO recipe_ingredient_provenance(ingredient_id,snapshot_json) VALUES (?,?)", (cur.lastrowid, json.dumps(ingredient["personal_version"], sort_keys=True, separators=(",", ":"), allow_nan=False)))


def create_recipe(
    conn: sqlite3.Connection,
    *,
    name: str,
    yield_quantity: float,
    yield_unit: str,
    notes: str,
    ingredients: list[dict],
) -> int:
    """Insert a recipe and its immutable ingredient snapshots; returns the id."""
    cur = conn.execute(
        "INSERT INTO recipes(name, yield_quantity, yield_unit, notes) VALUES (?, ?, ?, ?)",
        (name, yield_quantity, yield_unit, notes),
    )
    recipe_id = int(cur.lastrowid)
    _insert_ingredients(conn, recipe_id, ingredients)
    return recipe_id


def replace_recipe(
    conn: sqlite3.Connection,
    recipe_id: int,
    *,
    name: str,
    yield_quantity: float,
    yield_unit: str,
    notes: str,
    ingredients: list[dict],
) -> bool:
    """Replace a recipe's definition and ingredients in place.

    Editing changes only the recipe going forward: ``use_count``/``last_used_at``
    and every previously logged diary entry are left untouched (diary entries are
    independent snapshots). Returns ``False`` when no recipe has that id.
    """
    if get_recipe(conn, recipe_id) is None:
        return False
    conn.execute(
        "UPDATE recipes SET name = ?, yield_quantity = ?, yield_unit = ?, notes = ?, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (name, yield_quantity, yield_unit, notes, recipe_id),
    )
    conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
    _insert_ingredients(conn, recipe_id, ingredients)
    return True


def set_recipe_fields(
    conn: sqlite3.Connection,
    recipe_id: int,
    *,
    name: Optional[str] = None,
    is_archived: Optional[bool] = None,
) -> Optional[dict]:
    """Rename and/or archive a recipe without touching ingredients or history."""
    if get_recipe(conn, recipe_id) is None:
        return None
    updates: list[str] = []
    params: list = []
    if name is not None:
        updates.append("name = ?")
        params.append(name)
    if is_archived is not None:
        updates.append("is_archived = ?")
        params.append(1 if is_archived else 0)
    updates.append("updated_at = CURRENT_TIMESTAMP")
    params.append(recipe_id)
    conn.execute(f"UPDATE recipes SET {', '.join(updates)} WHERE id = ?", params)
    return get_recipe(conn, recipe_id)


def whole_recipe_totals(ingredients: list[dict]) -> dict[str, float]:
    """Diary-column totals for the entire recipe (all ingredients, unscaled)."""
    raw = recipe_nutrient_totals(ingredients)
    return scale_totals_for_entry(raw, 1.0)


def _raw_recipe_knowledge(ingredients: list[dict]) -> dict[str, dict]:
    """Aggregate unrounded ingredient observations."""
    observations = [
        nutrient_truth.scale(
            nutrient_truth.from_explicit_values(ingredient),
            float(ingredient["grams"]) / 100.0,
        )
        for ingredient in ingredients
    ]
    return nutrient_truth.aggregate(observations)


def whole_recipe_knowledge(ingredients: list[dict]) -> dict[str, dict]:
    """Aggregate ingredient observations and apply diary precision once."""
    return nutrient_truth.round_like_diary(_raw_recipe_knowledge(ingredients))


def recipe_summary(conn: sqlite3.Connection, row: dict) -> dict:
    """Serialize a recipe row plus its ingredient count and whole-recipe totals."""
    ingredients = load_ingredients(conn, row["id"])
    return {
        "id": row["id"],
        "name": row["name"],
        "yield_quantity": row["yield_quantity"],
        "yield_unit": row["yield_unit"],
        "notes": row["notes"],
        "is_archived": bool(row["is_archived"]),
        "use_count": row["use_count"],
        "last_used_at": row["last_used_at"],
        "created_at": row["created_at"],
        "ingredient_count": len(ingredients),
        "total_grams": round(sum(float(i["grams"] or 0) for i in ingredients), 1),
        "totals": whole_recipe_totals(ingredients),
        "nutrient_knowledge": whole_recipe_knowledge(ingredients),
    }


def recipe_detail(conn: sqlite3.Connection, row: dict) -> dict:
    """Full recipe payload including ingredients, used to pre-fill the editor."""
    summary = recipe_summary(conn, row)
    summary["ingredients"] = load_ingredients(conn, row["id"])
    return summary


def list_recipes(conn: sqlite3.Connection, include_archived: bool = False) -> list[dict]:
    query = "SELECT * FROM recipes"
    if not include_archived:
        query += " WHERE is_archived = 0"
    query += " ORDER BY (last_used_at IS NULL), last_used_at DESC, id DESC"
    return [recipe_summary(conn, dict(row)) for row in conn.execute(query).fetchall()]


def plan_recipe_log(recipe: dict, ingredients: list[dict], portions: object) -> dict:
    """Compute a read-only scaled plan for logging ``portions`` of a recipe.

    Returns the fraction of the whole recipe, the scaled diary-column totals, the
    estimated portion grams, and a per-ingredient scaled preview. Raises
    :class:`app.nutrition_math.ServingError` for non-positive/implausible
    portions. Performs no writes, so it backs both preview and confirm.
    """
    if not ingredients:
        raise ServingError("This recipe has no ingredients to log")
    fraction = portion_fraction(portions, recipe["yield_quantity"])
    raw = recipe_nutrient_totals(ingredients)
    totals = scale_totals_for_entry(raw, fraction)
    knowledge = nutrient_truth.round_like_diary(
        nutrient_truth.scale(_raw_recipe_knowledge(ingredients), fraction)
    )
    total_grams = sum(float(i["grams"] or 0) for i in ingredients)
    if recipe["yield_unit"] == "g":
        portion_grams = float(portions)
    else:
        portion_grams = total_grams * fraction
    scaled_ingredients = [
        {
            "food_name": i["food_name"],
            "grams": round(float(i["grams"] or 0) * fraction, 1),
            "calories": int(round((i.get("calories_kcal") or 0) / 100.0 * float(i["grams"] or 0) * fraction)),
        }
        for i in ingredients
    ]
    return {
        "portions": float(portions),
        "fraction": fraction,
        "yield_quantity": recipe["yield_quantity"],
        "yield_unit": recipe["yield_unit"],
        "total_grams": round(total_grams, 1),
        "portion_grams": round(portion_grams, 1),
        "totals": totals,
        "nutrient_knowledge": knowledge,
        "whole_totals": scale_totals_for_entry(raw, 1.0),
        "ingredients": scaled_ingredients,
    }


def log_recipe_portion(
    conn: sqlite3.Connection,
    recipe: dict,
    plan: dict,
    *,
    meal: str,
    entry_date: str,
    notes: str = "",
) -> int:
    """Append one immutable diary entry for a recipe portion; returns entry id.

    The entry stores fully-scaled nutrient columns (a snapshot), the recipe name
    as the food name, and ``source='recipe'`` with no ``food_id`` so a later
    recipe edit/archive cannot rewrite it. The recipe's usage counter and recency
    advance, but nothing about the historical entry depends on the recipe again.
    """
    totals = plan["totals"]
    serving = portion_serving_text(plan["portions"], plan["yield_unit"], plan["portion_grams"])
    cur = conn.execute(
        """
        INSERT INTO nutrition_entries(
            date, meal, food_name, serving, calories, protein_g, carbs_g, fat_g, fiber_g,
            sugar_g, saturated_fat_g, sodium_mg, food_id, source, notes
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entry_date,
            meal,
            recipe["name"],
            serving,
            totals["calories"],
            totals["protein_g"],
            totals["carbs_g"],
            totals["fat_g"],
            totals["fiber_g"],
            totals["sugar_g"],
            totals["saturated_fat_g"],
            totals["sodium_mg"],
            None,
            "recipe",
            provenance_note(notes),
        ),
    )
    nutrient_truth.store(conn, "entry", cur.lastrowid, plan["nutrient_knowledge"])
    ingredients = load_ingredients(conn, recipe['id'])
    if any(i.get('personal_version') for i in ingredients):
        # Separate historical evidence from the editable single-food portion basis.
        snapshot = {'schema_version': 1, 'recipe': {'id': recipe['id'], 'name': recipe['name'],
                    'yield_quantity': recipe['yield_quantity'], 'yield_unit': recipe['yield_unit'],
                    'ingredients': ingredients}, 'portions': plan['portions'], 'fraction': plan['fraction']}
        conn.execute('INSERT INTO nutrition_entry_recipe_provenance(entry_id,snapshot_json) VALUES (?,?)',
                     (cur.lastrowid, json.dumps(snapshot, sort_keys=True, separators=(',', ':'), allow_nan=False)))
    conn.execute(
        "UPDATE recipes SET use_count = use_count + 1, last_used_at = ?, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (_now(), recipe["id"]),
    )
    return int(cur.lastrowid)
