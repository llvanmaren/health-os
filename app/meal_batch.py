"""Catalog-only reviewed meal batches. No remote lookup or implicit submission."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import foods
from . import nutrition_knowledge as nutrient_truth
from .nutrition_math import nutrients_for_entry, resolve_grams
from .routers.nutrition_history import nutrition_entries_payload, nutrition_entry_knowledge, nutrition_entry_totals

Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class BatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    food_id: Annotated[int, Field(strict=True, gt=0)]
    quantity: Annotated[float, Field(strict=True, gt=0, le=100_000)]
    unit: Literal["g", "serving"]
    notes: Annotated[str, Field(max_length=1000)] = ""
    catalog_fingerprint: Fingerprint
    expected_personal_revision: Annotated[int, Field(strict=True, gt=0)] | None = None


class BatchReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    meal: Literal["Breakfast", "Lunch", "Dinner", "Snacks"]
    items: Annotated[list[BatchItem], Field(min_length=1, max_length=20)]


class BatchCommit(BatchReview):
    idempotency_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{8,200}$")]
    review_fingerprint: Fingerprint


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def review_batch(conn, entry_date: str, payload: BatchReview, owner=None) -> dict:
    entries = []
    for index, item in enumerate(payload.items, 1):
        food = foods.get_food(conn, item.food_id, owner=owner)
        if food is None or food["review_fingerprint"] != item.catalog_fingerprint:
            raise HTTPException(
                409, f"Food {index} changed. Return to the finder and review it again."
            )
        if food.get('personal_version') and item.expected_personal_revision != food['personal_version']['revision']:
            raise HTTPException(409, 'Review the current personal revision before logging.')
        try:
            grams = resolve_grams(
                item.quantity, item.unit, food.get("serving_quantity_g")
            )
        except ValueError as error:
            raise HTTPException(422, f"Food {index}: {error}") from error
        # Use the exact same serving formatter as the fast single-food route.
        from .main import serving_description

        entries.append(
            dict(
                food_id=item.food_id,
                food_name=food["name"],
                serving=serving_description(item.quantity, item.unit, grams, food),
                notes=item.notes,
                source=food["source"],
                portion=foods.portion_snapshot(food, item.quantity, item.unit, grams),
                nutrient_knowledge=nutrient_truth.from_per_100g_snapshot(food, grams),
                **nutrients_for_entry(food, grams),
            )
        )
    reviewed = {"date": entry_date, "meal": payload.meal, "entries": entries}
    return {
        **reviewed,
        "totals": nutrition_entry_totals(entries),
        "nutrient_knowledge": nutrition_entry_knowledge(entries),
        "review_fingerprint": fingerprint(reviewed),
    }


def commit_batch(conn, entry_date: str, payload: BatchCommit, owner=None) -> dict:
    """Caller owns commit/rollback. Lock before receipt lookup and catalog reads."""
    conn.execute("BEGIN IMMEDIATE")
    request_hash = fingerprint(dict(date=entry_date, **payload.model_dump(exclude_none=True)))
    # Existing ordinary receipts retain their hash; personal requests bind owner.
    if any(item.expected_personal_revision is not None for item in payload.items):
        request_hash = fingerprint(dict(owner=owner, request=request_hash))
    receipt = conn.execute(
        "SELECT * FROM nutrition_batch_operations WHERE idempotency_key=?",
        (payload.idempotency_key,),
    ).fetchone()
    if receipt:
        if receipt["request_fingerprint"] != request_hash:
            raise HTTPException(
                409,
                "This operation key was already used for different reviewed content.",
            )
        ids = json.loads(receipt["entry_ids_json"])
        duplicate = True
    else:
        reviewed = review_batch(conn, entry_date, payload, owner=owner)
        if reviewed["review_fingerprint"] != payload.review_fingerprint:
            raise HTTPException(
                409, "The meal review changed. Review the list again before logging."
            )
        ids = []
        for item, entry in zip(payload.items, reviewed["entries"]):
            portion = entry["portion"]
            ids.append(
                foods.log_food_entry(
                    conn,
                    entry_date=entry_date,
                    meal=payload.meal,
                    food=portion["food"],
                    grams=portion["grams"],
                    serving_desc=entry["serving"],
                    notes=item.notes,
                    quantity=item.quantity,
                    unit=item.unit,
                    owner=owner,
                )
            )
        conn.execute(
            "INSERT INTO nutrition_batch_operations(idempotency_key,request_fingerprint,entry_ids_json) VALUES (?,?,?)",
            (payload.idempotency_key, request_hash, json.dumps(ids)),
        )
        duplicate = False
    return {
        "ok": True,
        "ids": ids,
        "duplicate": duplicate,
        "diary": nutrition_entries_payload(conn, entry_date),
    }
