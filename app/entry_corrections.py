"""Revision-checked corrections of immutable logged food snapshots."""

import json
import math
import time
from datetime import date
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .meal_batch import fingerprint
from .nutrition_math import nutrients_for_entry, resolve_grams
from . import nutrition_knowledge as nutrient_truth

NUTRIENTS = (
    "calories",
    "protein_g",
    "carbs_g",
    "fat_g",
    "fiber_g",
    "sugar_g",
    "saturated_fat_g",
    "sodium_mg",
)
UNDO_SECONDS = 600


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Replacement(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    food_name: Annotated[str, Field(min_length=1, max_length=200)]
    serving: Annotated[str, Field(min_length=1, max_length=500)]
    calories: Annotated[int, Field(strict=True, ge=0, le=100000)]
    protein_g: Annotated[float, Field(ge=0, le=100000)]
    carbs_g: Annotated[float, Field(ge=0, le=100000)]
    fat_g: Annotated[float, Field(ge=0, le=100000)]
    fiber_g: Annotated[float, Field(ge=0, le=100000)]
    sugar_g: Annotated[float, Field(ge=0, le=100000)]
    saturated_fat_g: Annotated[float, Field(ge=0, le=100000)]
    sodium_mg: Annotated[float, Field(ge=0, le=100000)]


class ChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    action: Literal["edit", "replace", "delete", "restore"]
    expected_revision: Annotated[int, Field(strict=True, ge=0)]
    date: date
    meal: Literal["Breakfast", "Lunch", "Dinner", "Snacks"]
    notes: Annotated[str, Field(max_length=16000)]
    quantity: Annotated[float | None, Field(gt=0, le=100000)] = None
    unit: Literal["g", "serving"] | None = None
    multiplier: Annotated[float | None, Field(gt=0, le=1000)] = None
    replacement: Replacement | None = None


class CommitChange(ChangeRequest):
    idempotency_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{8,200}$")]
    review_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


def load_state(conn, entry_id):
    stored = conn.execute(
        "SELECT * FROM nutrition_entry_correction_state WHERE entry_id=?", (entry_id,)
    ).fetchone()
    live = conn.execute(
        "SELECT * FROM nutrition_entries WHERE id=?", (entry_id,)
    ).fetchone()
    if stored:
        state = dict(stored)
        for name in ("basis", "current", "amount"):
            state[name] = json.loads(state.pop(name + "_json"))
        # Direct/old-client deletion cannot be interpreted as an undoable delete.
        if not live and state["deleted_at"] is None:
            raise HTTPException(
                409, "Entry was removed outside this review. Reload the diary."
            )
        if live and dict(live) != state["current"]:
            raise HTTPException(
                409, "Entry changed outside this review. Reload the diary."
            )
        state["nutrient_knowledge"] = state["basis"].get(
            "current_nutrient_knowledge",
            nutrient_truth.load(conn, "entry", entry_id, recorded_values=state["current"]),
        )
        return state
    if not live:
        raise HTTPException(404, "Nutrition entry not found")
    current = dict(live)
    portion = conn.execute(
        "SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?",
        (entry_id,),
    ).fetchone()
    structured = json.loads(portion[0]) if portion else None
    knowledge = nutrient_truth.load(conn, "entry", entry_id, recorded_values=current)
    amount = (
        {"quantity": structured["quantity"], "unit": structured["unit"]}
        if structured
        else {"multiplier": 1.0}
    )
    return {
        "entry_id": entry_id,
        "revision": 0,
        "basis": {
            "entry": current.copy(),
            "portion": structured,
            "portion_json": portion[0] if portion else None,
            "nutrient_knowledge": knowledge,
            "current_nutrient_knowledge": knowledge,
        },
        "current": current,
        "amount": amount,
        "deleted_at": None,
        "user_corrected": 0,
        "nutrient_knowledge": knowledge,
    }


def entry_view(state):
    return dict(
        state["current"],
        revision=state["revision"],
        user_corrected=bool(state["user_corrected"]),
        amount=state["amount"],
        original_serving=(
            state["amount"].get("replacement") or state["basis"]["entry"]
        )["serving"],
        portion=None
        if state["amount"].get("replacement")
        else state["basis"]["portion"],
        deleted=state["deleted_at"] is not None,
        nutrient_knowledge=state["nutrient_knowledge"],
    )


def clone_metadata(conn, source_id, result_id):
    """Copy the reviewed calculation basis, without sharing correction identity."""
    state = load_state(conn, source_id)
    conn.execute('INSERT INTO nutrition_entry_recipe_provenance(entry_id,snapshot_json) SELECT ?,snapshot_json FROM nutrition_entry_recipe_provenance WHERE entry_id=?', (result_id, source_id))
    from . import nutrition_knowledge as nutrient_truth
    nutrient_truth.clone(
        conn, "entry", source_id, "entry", result_id,
        recorded_values=state["current"],
    )
    if state["basis"]["portion_json"] is not None:
        conn.execute(
            "INSERT INTO nutrition_entry_portions(entry_id,snapshot_json) VALUES (?,?)",
            (result_id, state["basis"]["portion_json"]),
        )
    # A corrected portion needs its original unrounded basis AND current amount.
    if state["revision"] or state["user_corrected"]:
        current = dict(
            conn.execute(
                "SELECT * FROM nutrition_entries WHERE id=?", (result_id,)
            ).fetchone()
        )
        conn.execute(
            """INSERT INTO nutrition_entry_correction_state
            (entry_id,revision,basis_json,current_json,amount_json,user_corrected)
            VALUES (?,0,?,?,?,?)""",
            (
                result_id,
                encode(state["basis"]),
                encode(current),
                encode(state["amount"]),
                state["user_corrected"],
            ),
        )


def reuse_receipt(conn, key, request_hash):
    prior = conn.execute(
        "SELECT * FROM nutrition_reuse_receipts WHERE idempotency_key=?", (key,)
    ).fetchone()
    if prior:
        if prior["request_fingerprint"] != request_hash:
            raise HTTPException(
                409, "Operation key already used for different reviewed content."
            )
        return dict(json.loads(prior["result_json"]), duplicate=True)
    return None


def save_reuse_receipt(conn, key, request_hash, result):
    conn.execute(
        "INSERT INTO nutrition_reuse_receipts VALUES (?,?,?,CURRENT_TIMESTAMP)",
        (key, request_hash, encode(result)),
    )


def preview_change(conn, entry_id, payload):
    state = load_state(conn, entry_id)
    if payload.expected_revision != state["revision"]:
        raise HTTPException(
            409, "This logged entry changed. Reload and review it again."
        )
    deleting = state["deleted_at"] is not None
    if payload.action == "restore":
        if not deleting or time.time() > state["deleted_at"] + UNDO_SECONDS:
            raise HTTPException(409, "Undo is no longer available for this deletion.")
    elif deleting:
        raise HTTPException(409, "This entry was deleted. Reload the diary.")
    after = state["current"].copy()
    after_knowledge = state["nutrient_knowledge"]
    amount = state["amount"].copy()
    if payload.action != "replace" and payload.replacement is not None:
        raise HTTPException(422, "Replacement requires an explicit replacement review.")
    if payload.action == "replace":
        if payload.replacement is None:
            raise HTTPException(422, "Review all eight replacement nutrients first.")
        after.update(
            payload.replacement.model_dump(),
            date=str(payload.date),
            meal=payload.meal,
            notes=payload.notes,
        )
        after_knowledge = nutrient_truth.from_explicit_values(
            payload.replacement.model_dump()
        )
        amount = {
            "multiplier": 1.0,
            "replacement": after.copy(),
            "replacement_nutrient_knowledge": after_knowledge,
        }
    if payload.action == "edit":
        after.update(date=str(payload.date), meal=payload.meal, notes=payload.notes)
        replacement = state["amount"].get("replacement")
        portion = None if replacement else state["basis"]["portion"]
        original = replacement or state["basis"]["entry"]
        if portion:
            if (
                payload.quantity is None
                or payload.unit is None
                or payload.multiplier is not None
            ):
                raise HTTPException(422, "Use the immutable logged quantity and unit.")
            amount = {"quantity": payload.quantity, "unit": payload.unit}
        else:
            if (
                payload.multiplier is None
                or payload.quantity is not None
                or payload.unit is not None
            ):
                raise HTTPException(
                    422,
                    "Legacy portions require an explicit stored-portion multiplier.",
                )
            amount = {"multiplier": payload.multiplier}
            if replacement:
                amount["replacement"] = replacement
                amount["replacement_nutrient_knowledge"] = state["amount"].get(
                    "replacement_nutrient_knowledge", state["nutrient_knowledge"]
                )
        if amount != state["amount"]:
            try:
                if portion:
                    grams = resolve_grams(
                        payload.quantity,
                        payload.unit,
                        portion["food"]["serving_quantity_g"],
                    )
                    # Returning to the originally logged mass restores exact stored values.
                    if grams == portion["grams"]:
                        values = {k: original[k] for k in NUTRIENTS}
                        serving = original["serving"]
                    else:
                        values = nutrients_for_entry(portion["food"], grams)
                        serving = f"{payload.quantity:g} {payload.unit} ({grams:g} g)"
                else:
                    if any(
                        not isinstance(original[k], (int, float))
                        or not math.isfinite(original[k])
                        or original[k] < 0
                        for k in NUTRIENTS
                    ):
                        raise ValueError("Stored nutrients cannot be scaled reliably")
                    values = {
                        k: (
                            original[k]
                            if payload.multiplier == 1
                            else round(
                                original[k] * payload.multiplier,
                                0 if k == "calories" else 1,
                            )
                        )
                        for k in NUTRIENTS
                    }
                    serving = (
                        original["serving"]
                        if payload.multiplier == 1
                        else f"{payload.multiplier:g} × original stored portion ({original['serving']})"
                    )
                after.update(values, serving=serving)
                factor = (
                    float(grams) / float(portion["grams"])
                    if portion else float(payload.multiplier)
                )
                knowledge_basis = (
                    state["amount"].get("replacement_nutrient_knowledge")
                    if replacement else state["basis"].get("nutrient_knowledge")
                ) or state["nutrient_knowledge"]
                after_knowledge = nutrient_truth.round_like_diary(
                    nutrient_truth.scale(knowledge_basis, factor)
                )
                if portion:
                    # Use the same frozen, unrounded per-100 g basis as the diary
                    # values without upgrading unknown/unverified sidecar facts.
                    raw_knowledge = nutrient_truth.from_per_100g_snapshot(
                        portion["food"], grams
                    )
                    for key, fact in after_knowledge.items():
                        if (
                            fact["known_total"] is not None
                            and raw_knowledge[key]["known_total"] is not None
                        ):
                            fact["known_total"] = raw_knowledge[key]["known_total"]
                            fact["value"] = (
                                fact["known_total"]
                                if fact["unknown_count"] == 0
                                and fact["unverified_count"] == 0
                                else None
                            )
                    after_knowledge = nutrient_truth.validate(
                        after_knowledge, allow_empty=True
                    )
            except (ValueError, KeyError, TypeError) as error:
                raise HTTPException(
                    409,
                    "Exact portion correction is unavailable; a reviewed replacement is required.",
                ) from error
    reviewed = {
        "entry_id": entry_id,
        "revision": state["revision"],
        "action": payload.action,
        "before": state["current"],
        "after": after,
        "amount": amount,
        "basis": state["basis"],
        "before_nutrient_knowledge": state["nutrient_knowledge"],
        "after_nutrient_knowledge": after_knowledge,
    }
    return dict(reviewed, review_fingerprint=fingerprint(reviewed))


def date_context(conn, day):
    from .routers.nutrition_history import nutrition_entries_payload

    diary = nutrition_entries_payload(conn, day)
    summary_row = conn.execute(
        "SELECT * FROM nutrition_days WHERE date=?", (day,)
    ).fetchone()
    if diary["entries"]:
        summary = dict(
            diary["totals"],
            source="entries",
            nutrient_knowledge=nutrient_truth.round_like_diary(
                diary["nutrient_knowledge"]
            ),
        )
    elif summary_row:
        summary = dict(summary_row)
        summary.update(
            source="summary",
            nutrient_knowledge=nutrient_truth.load(
                conn, "day_summary", day, recorded_values=summary
            ),
        )
    else:
        summary = dict(
            diary["totals"],
            source="empty",
            nutrient_knowledge=nutrient_truth.empty(),
        )
    goals = conn.execute("SELECT value FROM app_settings WHERE key='goals'").fetchone()
    return {
        "diary": diary,
        "summary": summary,
        "goals": json.loads(goals[0]) if goals else {},
    }


def result_view(conn, receipt, duplicate):
    state = load_state(conn, receipt["entry_id"])
    dates = set(json.loads(receipt["dates_json"])) | {state["current"]["date"]}
    return {
        "ok": True,
        "operation_id": receipt["id"],
        "duplicate": duplicate,
        "revision": state["revision"],
        "entry": None if state["deleted_at"] else entry_view(state),
        "contexts": {day: date_context(conn, day) for day in sorted(dates)},
    }


def commit_change(conn, entry_id, payload):
    """Caller owns commit/rollback; all validation and changes share a write lock."""
    conn.execute("BEGIN IMMEDIATE")
    request_hash = fingerprint(
        dict(entry_id=entry_id, **payload.model_dump(mode="json"))
    )
    prior = conn.execute(
        "SELECT * FROM nutrition_entry_corrections WHERE idempotency_key=?",
        (payload.idempotency_key,),
    ).fetchone()
    if prior:
        if prior["request_fingerprint"] != request_hash:
            raise HTTPException(
                409, "Operation key already used for different content."
            )
        return result_view(conn, prior, True)
    review = preview_change(conn, entry_id, payload)
    if payload.review_fingerprint != review["review_fingerprint"]:
        raise HTTPException(409, "Correction review changed. Review it again.")
    state = load_state(conn, entry_id)
    after = review["after"]
    after_knowledge = review["after_nutrient_knowledge"]
    changed = after != state["current"] or review["amount"] != state["amount"]
    revision = state["revision"] + int(
        changed or payload.action in ("delete", "restore")
    )
    from . import pantry
    pantry.correct_entry_stock(conn, entry_id, payload.action, revision)
    deleted_at = time.time() if payload.action == "delete" else None
    if payload.action == "delete":
        conn.execute("DELETE FROM nutrition_entries WHERE id=?", (entry_id,))
        conn.execute(
            "DELETE FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key=?",
            (str(entry_id),),
        )
    elif payload.action == "restore":
        columns = list(after)
        conn.execute(
            f"INSERT INTO nutrition_entries({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
            tuple(after.values()),
        )
        if state["basis"]["portion_json"] is not None:
            conn.execute(
                "INSERT INTO nutrition_entry_portions(entry_id,snapshot_json) VALUES (?,?)",
                (entry_id, state["basis"]["portion_json"]),
            )
        nutrient_truth.store(conn, "entry", entry_id, after_knowledge)
    elif changed:
        columns = ["date", "meal", "notes", "food_name", "serving", *NUTRIENTS]
        conn.execute(
            f"UPDATE nutrition_entries SET {','.join(k + '=?' for k in columns)} WHERE id=?",
            (*[after[k] for k in columns], entry_id),
        )
        nutrient_truth.store(conn, "entry", entry_id, after_knowledge)
    corrected = state["user_corrected"] or (
        payload.action in ("edit", "replace") and changed
    )
    basis = dict(state["basis"], current_nutrient_knowledge=after_knowledge)
    conn.execute(
        """INSERT INTO nutrition_entry_correction_state
        (entry_id,revision,basis_json,current_json,amount_json,deleted_at,user_corrected)
        VALUES (?,?,?,?,?,?,?) ON CONFLICT(entry_id) DO UPDATE SET
        revision=excluded.revision,basis_json=excluded.basis_json,current_json=excluded.current_json,
        amount_json=excluded.amount_json,deleted_at=excluded.deleted_at,user_corrected=excluded.user_corrected""",
        (
            entry_id,
            revision,
            encode(basis),
            encode(after),
            encode(review["amount"]),
            deleted_at,
            int(corrected),
        ),
    )
    dates = sorted({state["current"]["date"], after["date"]})
    cur = conn.execute(
        """INSERT INTO nutrition_entry_corrections
        (idempotency_key,request_fingerprint,entry_id,revision,action,before_json,after_json,dates_json)
        VALUES (?,?,?,?,?,?,?,?)""",
        (
            payload.idempotency_key,
            request_hash,
            entry_id,
            revision,
            payload.action,
            encode(entry_view(state)),
            encode(dict(after, amount=review["amount"], nutrient_knowledge=after_knowledge)),
            encode(dates),
        ),
    )
    receipt = conn.execute(
        "SELECT * FROM nutrition_entry_corrections WHERE id=?", (cur.lastrowid,)
    ).fetchone()
    return result_view(conn, receipt, False)


def commit_copy(conn, payload):
    from .main import insert_copied_entries, plan_nutrition_copy

    if not payload.review_fingerprint or not payload.idempotency_key:
        raise HTTPException(
            428, "Review this copy with the updated app before confirming."
        )
    conn.execute("BEGIN IMMEDIATE")
    request_hash = fingerprint(
        dict(operation="copy", **payload.model_dump(mode="json"))
    )
    prior = reuse_receipt(conn, payload.idempotency_key, request_hash)
    if prior:
        return dict(
            prior,
            contexts={
                prior["target"]["date"]: date_context(conn, prior["target"]["date"])
            },
        )
    try:
        plan = plan_nutrition_copy(conn, payload)
    except HTTPException as error:
        if error.status_code == 400 and str(error.detail).startswith(
            ("No ", "Too many")
        ):
            raise HTTPException(
                409, "Source entries changed. Preview the copy again."
            ) from error
        raise
    if plan["review_fingerprint"] != payload.review_fingerprint:
        raise HTTPException(409, "Source entries changed. Preview the copy again.")
    first = conn.execute(
        "SELECT COALESCE(MAX(id),0) FROM nutrition_entries"
    ).fetchone()[0]
    count = insert_copied_entries(conn, plan["target_date"], plan["entries"])
    ids = [
        r[0]
        for r in conn.execute(
            "SELECT id FROM nutrition_entries WHERE id>? ORDER BY id", (first,)
        )
    ]
    result = {
        "ok": True,
        "copied": count,
        "ids": ids,
        "mode": plan["mode"],
        "source": plan["source"],
        "target": plan["target"],
        "totals": plan["totals"],
        "duplicate": False,
    }
    save_reuse_receipt(conn, payload.idempotency_key, request_hash, result)
    return dict(
        result,
        contexts={plan["target"]["date"]: date_context(conn, plan["target"]["date"])},
    )
