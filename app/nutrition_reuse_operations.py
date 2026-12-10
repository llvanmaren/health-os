"""Reviewed and replay-safe saved-meal and recipe diary mutations.

Receipts are checked before sources.  A single immediate SQLite transaction owns
validation, effects, knowledge sidecars, usage metadata, and the durable receipt.
"""
from __future__ import annotations

from collections.abc import Callable

from fastapi import HTTPException

from .entry_corrections import date_context, reuse_receipt, save_reuse_receipt
from .meal_batch import fingerprint

PROTOCOL_VERSION = 1
STALE_REVIEW = "Saved source changed since review. Review it again."


def request_fingerprint(action: str, source_id: int, payload) -> str:
    """Bind a receipt key to one action and the complete explicit request."""
    return fingerprint({
        "protocol_version": PROTOCOL_VERSION,
        "action": action,
        "source_id": int(source_id),
        "request": payload.model_dump(mode="json"),
    })


def template_review(conn, template: dict, payload, plan_builder: Callable) -> dict:
    plan = plan_builder(conn, template, payload)
    reviewed = {
        "protocol_version": PROTOCOL_VERSION,
        "operation": "apply_saved_meal",
        "source": {
            "id": int(template["id"]),
            "name": template["name"],
            "is_archived": bool(template["is_archived"]),
        },
        "target": plan["target"],
        "entries": plan["entries"],
        "totals": plan["totals"],
        "nutrient_knowledge": plan["nutrient_knowledge"],
    }
    return dict(plan, review_fingerprint=fingerprint(reviewed))


def recipe_review(conn, recipe: dict, payload, ingredients: list[dict], plan_builder: Callable) -> dict:
    plan = plan_builder(conn, recipe, payload.portions)
    reviewed = {
        "protocol_version": PROTOCOL_VERSION,
        "operation": "log_recipe",
        "source": {
            "id": int(recipe["id"]),
            "name": recipe["name"],
            "is_archived": bool(recipe["is_archived"]),
            "yield_quantity": recipe["yield_quantity"],
            "yield_unit": recipe["yield_unit"],
            "notes": recipe["notes"],
            "ingredients": ingredients,
        },
        "target": {"date": str(payload.target_date), "meal": payload.meal},
        "portions": payload.portions,
        "notes": payload.notes,
        "plan": plan,
    }
    return {
        "plan": plan,
        "target": reviewed["target"],
        "notes": payload.notes,
        "review_fingerprint": fingerprint(reviewed),
    }


def _current_dates(conn, ids: list[int]) -> list[str]:
    rows = [
        conn.execute("SELECT date FROM nutrition_entries WHERE id=?", (entry_id,)).fetchone()
        for entry_id in ids
    ]
    return sorted({str(row[0]) for row in rows if row is not None})


def _contexts_for_results(conn, original_date: str, current_dates: list[str]) -> dict:
    dates = {str(original_date), *current_dates}
    return {day: date_context(conn, day) for day in sorted(dates)}


def _replayed(conn, result: dict) -> dict:
    ids = result.get("ids") or ([result["id"]] if result.get("id") is not None else [])
    original_date = result["target"]["date"]
    current_dates = _current_dates(conn, ids)
    return dict(
        result,
        duplicate=True,
        current_dates=current_dates,
        contexts=_contexts_for_results(conn, original_date, current_dates),
    )


def _require_contract(payload, message: str) -> None:
    if payload.target_date is None or not payload.review_fingerprint or not payload.idempotency_key:
        raise HTTPException(428, message)


def apply_template(
    conn,
    template_id: int,
    payload,
    *,
    get_template: Callable,
    plan_builder: Callable,
    insert_entries: Callable,
) -> dict:
    _require_contract(payload, "Review this saved meal with the updated app before confirming.")
    conn.execute("BEGIN IMMEDIATE")
    request_hash = request_fingerprint("apply_saved_meal", template_id, payload)
    prior = reuse_receipt(conn, payload.idempotency_key, request_hash)
    if prior:
        return _replayed(conn, prior)

    template = get_template(conn, template_id)
    if template["is_archived"]:
        raise HTTPException(409, STALE_REVIEW)
    plan = template_review(conn, template, payload, plan_builder)
    if plan["review_fingerprint"] != payload.review_fingerprint:
        raise HTTPException(409, STALE_REVIEW)

    first = conn.execute("SELECT COALESCE(MAX(id), 0) FROM nutrition_entries").fetchone()[0]
    added = insert_entries(conn, plan["target_date"], plan["entries"])
    ids = [int(row[0]) for row in conn.execute(
        "SELECT id FROM nutrition_entries WHERE id > ? ORDER BY id", (first,)
    ).fetchall()]
    if len(ids) != added:
        raise RuntimeError("Saved-meal insert count did not match created rows")
    conn.execute(
        "UPDATE meal_templates SET use_count=use_count+1, last_used_at=CURRENT_TIMESTAMP WHERE id=?",
        (template_id,),
    )
    result = {
        "ok": True, "added": added, "ids": ids,
        "original_ids": ids,
        "template": plan["template"], "target": plan["target"],
        "totals": plan["totals"], "nutrient_knowledge": plan["nutrient_knowledge"],
        "reviewed_totals": plan["totals"],
        "reviewed_nutrient_knowledge": plan["nutrient_knowledge"],
        "duplicate": False, "current_dates": [plan["target"]["date"]],
    }
    save_reuse_receipt(conn, payload.idempotency_key, request_hash, result)
    return dict(
        result,
        contexts=_contexts_for_results(conn, plan["target"]["date"], result["current_dates"]),
    )


def log_recipe(
    conn,
    recipe_id: int,
    payload,
    *,
    get_recipe: Callable,
    load_ingredients: Callable,
    plan_builder: Callable,
    insert_entry: Callable,
) -> dict:
    _require_contract(payload, "Review this recipe with the updated app before confirming.")
    conn.execute("BEGIN IMMEDIATE")
    request_hash = request_fingerprint("log_recipe", recipe_id, payload)
    prior = reuse_receipt(conn, payload.idempotency_key, request_hash)
    if prior:
        return _replayed(conn, prior)

    recipe = get_recipe(conn, recipe_id)
    if recipe["is_archived"]:
        raise HTTPException(409, STALE_REVIEW)
    ingredients = load_ingredients(conn, recipe_id)
    reviewed = recipe_review(conn, recipe, payload, ingredients, plan_builder)
    if reviewed["review_fingerprint"] != payload.review_fingerprint:
        raise HTTPException(409, STALE_REVIEW)
    entry_id = insert_entry(
        conn, recipe, reviewed["plan"], meal=payload.meal,
        entry_date=str(payload.target_date), notes=payload.notes,
    )
    result = {
        "ok": True, "id": entry_id, "ids": [entry_id],
        "original_ids": [entry_id],
        "recipe": {"id": recipe["id"], "name": recipe["name"]},
        "target": reviewed["target"], "plan": reviewed["plan"],
        "reviewed_totals": reviewed["plan"]["totals"],
        "reviewed_nutrient_knowledge": reviewed["plan"]["nutrient_knowledge"],
        "notes": payload.notes, "duplicate": False,
        "current_dates": [reviewed["target"]["date"]],
    }
    save_reuse_receipt(conn, payload.idempotency_key, request_hash, result)
    return dict(
        result,
        contexts=_contexts_for_results(
            conn, reviewed["target"]["date"], result["current_dates"]
        ),
    )
