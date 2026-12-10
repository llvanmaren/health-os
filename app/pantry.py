"""Pantry inventory + shopping list v1.

Food creation deducts stock only for one active food_id link and an explicit,
unambiguous quantity. All changes use the idempotent adjustment ledger in the
food transaction. Delete/restore reverse/reapply the actual (clamped) deduction;
quantity edits currently leave inventory unchanged. Read paths never write.

Read paths (:func:`list_active_items`, :func:`list_low_stock`,
:func:`list_open_shopping_items`, :func:`load_preferences`,
:func:`build_pantry_view`) are missing-table-safe: a database that predates
this slice reports empty state instead of raising, and none of them ever
create schema or write.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import unicodedata
from datetime import datetime, timezone
from typing import Optional

# --- Unit contract v1 (issue #169) -------------------------------------------
#
# One authoritative vocabulary for every Pantry/shopping unit. Three rules make
# it safe to widen storage without ever re-denominating a stored number:
#
# 1. The seven canonical storage keys below are frozen. Only *spelling and case*
#    aliases fold into them ("grams" -> "g"); there is deliberately no
#    conversion matrix, so g/kg, ml/l and package/item never touch each other.
# 2. Anything else must be written explicitly as ``custom:<visible text>``. The
#    text is preserved verbatim (case included), so ``custom:Scoop`` and
#    ``custom:scoop`` are different units and never cross-match.
# 3. Ambiguous real-world words (oz, cup, scoop, pack, …) are rejected rather
#    than guessed. The user picks "Other unit…" and says what they mean.
#
# Identity everywhere — restock candidacy, purchase matching, receipts — stays
# exact stored-key equality. Labels are presentation only and never enter a
# fingerprint or snapshot.

# (storage key, entry label, singular display, plural display)
_CANONICAL_UNIT_SPECS = (
    ("g", "Grams (g)", "g", "g"),
    ("kg", "Kilograms (kg)", "kg", "kg"),
    ("ml", "Millilitres (mL)", "mL", "mL"),
    ("l", "Litres (L)", "L", "L"),
    ("item", "Items", "item", "items"),
    ("serving", "Servings", "serving", "servings"),
    ("package", "Packages", "package", "packages"),
)

CANONICAL_PANTRY_UNITS = tuple(spec[0] for spec in _CANONICAL_UNIT_SPECS)

# Legacy names kept as aliases so pre-v76 callers and tests keep working.
PANTRY_UNITS = CANONICAL_PANTRY_UNITS
SHOPPING_UNITS = ("", *CANONICAL_PANTRY_UNITS)

CUSTOM_UNIT_PREFIX = "custom:"
MAX_CUSTOM_UNIT_TEXT = 40
# ``custom:`` + the longest permitted visible text.
MAX_UNIT_KEY_LENGTH = len(CUSTOM_UNIT_PREFIX) + MAX_CUSTOM_UNIT_TEXT

BLANK_UNIT_DISPLAY = "Unit not set — Pantry stocking unavailable."

# Spelling/case aliases only. Every value is one of CANONICAL_PANTRY_UNITS and
# no entry ever crosses a magnitude or a countable/measured boundary.
_UNIT_ALIASES = {
    "g": "g", "gram": "g", "grams": "g",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg",
    "ml": "ml", "milliliter": "ml", "milliliters": "ml",
    "millilitre": "ml", "millilitres": "ml",
    "l": "l", "liter": "l", "liters": "l", "litre": "l", "litres": "l",
    "item": "item", "items": "item",
    "serving": "serving", "servings": "serving",
    "package": "package", "packages": "package",
}

# Unicode separators and other non-control whitespace are folded to one ASCII
# space. Unicode "Other" characters (category C) are rejected outright so a
# stored custom unit is composed only of visible code points and separators.

ADJUSTMENT_OPERATIONS = ("restock", "use", "set")
REQUEST_ID_PATTERN = r"^[A-Za-z0-9._-]{8,200}$"

MAX_ACTIVE_PANTRY_ITEMS = 300
MAX_OPEN_SHOPPING_ITEMS = 300
MAX_QUANTITY = 1_000_000_000

ANIMAL_PRODUCT_PREFERENCES = ("standard", "prefer_pasture_raised", "require_pasture_raised")
BEEF_PREFERENCES = ("standard", "prefer_grass_fed", "require_grass_fed")
ORGANIC_PREFERENCES = ("standard", "when_value_makes_sense", "prefer", "require")

DEFAULT_PREFERENCES = {
    "animal_product_preference": "standard",
    "beef_preference": "standard",
    "organic_preference": "standard",
    "notes": "",
}


class PantryError(Exception):
    """Base class for pantry-domain errors; app.main maps these to HTTP status codes."""


class PantryNotFound(PantryError):
    pass


class PantryConflict(PantryError):
    pass


class PantryValidation(PantryError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- Unit vocabulary helpers --------------------------------------------------

def unit_options() -> list[dict]:
    """The canonical entry vocabulary, in display order.

    Returned fresh each call so a caller that mutates the payload (a route
    serializer, a test) can never corrupt the authoritative table.
    """
    return [
        {
            "key": key,
            "entry_label": entry_label,
            "display_singular": singular,
            "display_plural": plural,
        }
        for key, entry_label, singular, plural in _CANONICAL_UNIT_SPECS
    ]


def _collapse_whitespace(text: str) -> str:
    """Trim outer and collapse every Unicode whitespace run to ASCII space."""
    return " ".join(text.split())


def _reject_control_characters(text: str) -> None:
    for character in text:
        # Preserve the contract's accepted ASCII paste whitespace; every other
        # Unicode category-C code point is forbidden, even if it reports itself
        # as whitespace (for example NEL).
        if character not in " \t\n\r" and unicodedata.category(character).startswith("C"):
            raise PantryValidation(
                "A custom unit cannot contain control or invisible characters"
            )


def _has_visible_unit_character(text: str) -> bool:
    """Require at least one base character with a reliably visible glyph."""
    invisible_name_markers = (
        "FILLER",
        "BLANK",
        "ZERO WIDTH",
        "INVISIBLE",
        "VARIATION SELECTOR",
        "JOINER",
    )
    for character in text:
        category = unicodedata.category(character)
        if character.isspace() or category.startswith("M"):
            continue
        name = unicodedata.name(character, "")
        if any(marker in name for marker in invisible_name_markers):
            continue
        return True
    return False


def normalize_unit_key(value: object, allow_blank: bool = False) -> str:
    """Resolve any accepted input to exactly one stored unit key.

    Spelling/case aliases fold onto a canonical key; ``custom:<text>`` keeps its
    visible text (and case) verbatim after outer trimming and internal
    whitespace collapsing; everything else is rejected. Quantities are never
    read, scaled, or converted here.
    """
    if value is None and allow_blank:
        return ""
    if not isinstance(value, str):
        raise PantryValidation("A unit must be text")

    if value.startswith(CUSTOM_UNIT_PREFIX):
        raw_text = value[len(CUSTOM_UNIT_PREFIX):]
        _reject_control_characters(raw_text)
        text = _collapse_whitespace(raw_text)
        if not text or not _has_visible_unit_character(text):
            raise PantryValidation("A custom unit needs visible text")
        if len(text) > MAX_CUSTOM_UNIT_TEXT:
            raise PantryValidation(
                f"A custom unit can be at most {MAX_CUSTOM_UNIT_TEXT} characters"
            )
        return f"{CUSTOM_UNIT_PREFIX}{text}"

    cleaned = _collapse_whitespace(value)
    if not cleaned:
        if allow_blank:
            return ""
        raise PantryValidation("Choose a unit")
    canonical = _UNIT_ALIASES.get(cleaned.lower())
    if canonical is None:
        raise PantryValidation(
            f"{cleaned!r} is not a supported unit. Use one of "
            f"{', '.join(CANONICAL_PANTRY_UNITS)}, or write it explicitly as "
            f"{CUSTOM_UNIT_PREFIX}<your unit>."
        )
    return canonical


def format_unit_label(unit_key: str, quantity: Optional[float] = None) -> str:
    """Presentation only — never stored, fingerprinted, or matched on.

    Measured units keep their compact form at every quantity; countable units
    agree with ``quantity`` (singular when it is exactly one, and when no
    quantity is supplied). Custom text is returned verbatim and is never
    pluralized, because only the user knows how their word inflects. A key this
    build cannot interpret (blank, or one authored by a newer release) is
    rendered raw rather than collapsed onto a canonical unit.
    """
    if not isinstance(unit_key, str) or not unit_key:
        return ""
    if unit_key.startswith(CUSTOM_UNIT_PREFIX):
        return unit_key[len(CUSTOM_UNIT_PREFIX):]
    for key, _entry_label, singular, plural in _CANONICAL_UNIT_SPECS:
        if key == unit_key:
            if quantity is None:
                return singular
            if isinstance(quantity, (int, float)) and not isinstance(quantity, bool):
                if math.isfinite(quantity) and abs(quantity) == 1:
                    return singular
            return plural
    return unit_key


def _missing_table(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


def operation_fingerprint(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _purchase_adjustment_request_id(request_id: str) -> str:
    """Derive a bounded secondary-ledger key from the full purchase key."""
    digest = operation_fingerprint({"shopping_purchase_request_id": request_id})
    return f"shopping-purchase:{digest}"


def row_to_item(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["active"] = bool(item.get("active"))
    # Presentation only. ``pantry_snapshot`` selects its fields explicitly, so
    # this can never leak into a fingerprint or a stored receipt.
    item["unit_label"] = format_unit_label(item.get("unit", ""), item.get("current_quantity"))
    return item


def row_to_shopping_item(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["checked"] = bool(item.get("checked"))
    item["unit_label"] = format_unit_label(item.get("unit", ""), item.get("quantity"))
    return item


def row_to_adjustment(row: sqlite3.Row) -> dict:
    adjustment = dict(row)
    adjustment.pop("fingerprint", None)
    return adjustment


# --- Pantry items -----------------------------------------------------------

def get_item(conn: sqlite3.Connection, item_id: int) -> Optional[dict]:
    try:
        row = conn.execute("SELECT * FROM pantry_items WHERE id = ?", (item_id,)).fetchone()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return None
        raise
    return row_to_item(row) if row else None


def list_active_items(conn: sqlite3.Connection) -> list[dict]:
    try:
        rows = conn.execute(
            "SELECT * FROM pantry_items WHERE active = 1 ORDER BY name COLLATE NOCASE, id"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [row_to_item(row) for row in rows]


def list_low_stock(conn: sqlite3.Connection) -> list[dict]:
    """Derived, read-only: active items at/under their reorder threshold.

    Computed directly from ``pantry_items`` on every call, so it can never
    drift from live inventory and a read can never create a shopping row as a
    side effect.
    """
    try:
        rows = conn.execute(
            "SELECT * FROM pantry_items WHERE active = 1 AND current_quantity <= reorder_threshold "
            "ORDER BY (current_quantity - reorder_threshold), name COLLATE NOCASE, id"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [row_to_item(row) for row in rows]


def create_item(
    conn: sqlite3.Connection,
    *,
    name: str,
    category: str,
    unit: str,
    current_quantity: float,
    reorder_threshold: float,
    target_quantity: float,
    quality_notes: str,
    food_id: Optional[int] = None,
) -> dict:
    # Normalized in the domain, not only in Pydantic, so Hermes scripts and the
    # purchase flow get the same one stored key the API does.
    unit = normalize_unit_key(unit)
    active_count = conn.execute("SELECT COUNT(*) FROM pantry_items WHERE active = 1").fetchone()[0]
    if active_count >= MAX_ACTIVE_PANTRY_ITEMS:
        raise PantryValidation(f"Too many pantry items (max {MAX_ACTIVE_PANTRY_ITEMS}); archive some first")
    cur = conn.execute(
        "INSERT INTO pantry_items("
        "food_id, name, category, unit, current_quantity, reorder_threshold, target_quantity, quality_notes"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (food_id, name, category, unit, current_quantity, reorder_threshold, target_quantity, quality_notes),
    )
    return get_item(conn, int(cur.lastrowid))


def update_item(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    name: str,
    category: str,
    unit: str,
    reorder_threshold: float,
    target_quantity: float,
    quality_notes: str,
    food_id: Optional[int] = None,
) -> Optional[dict]:
    """Edit everything except ``current_quantity`` and ``unit``.

    Stock only ever moves through :func:`apply_adjustment`, so an edit here can
    never silently change how much is on hand — and unit identity is frozen at
    creation for the same reason. Re-denominating an item would silently
    reinterpret its stock, thresholds, adjustment ledger, and every receipt that
    already quotes it, so a differing normalized unit is a conflict that writes
    nothing. An equivalent alias for the stored unit ("Grams" for ``g``) is not
    a change and is accepted. There is deliberately no unit-change workflow in
    this release.
    """
    unit = normalize_unit_key(unit)
    existing = get_item(conn, item_id)
    if existing is None:
        return None
    if existing["unit"] != unit:
        raise PantryConflict(
            "A pantry item's unit is fixed at creation. Archive this item and "
            "add a new one to track it in a different unit."
        )
    conn.execute(
        "UPDATE pantry_items SET food_id = ?, name = ?, category = ?, unit = ?, "
        "reorder_threshold = ?, target_quantity = ?, quality_notes = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ?",
        (food_id, name, category, unit, reorder_threshold, target_quantity, quality_notes, item_id),
    )
    return get_item(conn, item_id)


def archive_item(conn: sqlite3.Connection, item_id: int) -> Optional[dict]:
    if get_item(conn, item_id) is None:
        return None
    conn.execute(
        "UPDATE pantry_items SET active = 0, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (item_id,),
    )
    return get_item(conn, item_id)


# --- Idempotent quantity adjustments -----------------------------------------

def apply_adjustment(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    request_id: str,
    operation: str,
    amount: float,
    notes: str,
    _allow_archived: bool = False,
) -> dict:
    """Atomically apply a restock/use/set adjustment.

    Must be called inside a transaction the caller already opened with
    ``BEGIN IMMEDIATE`` so the read-check-write is serialized against
    concurrent adjustments on the same item.

    * Exact replay (same ``request_id`` *and* the same fingerprinted operation)
      returns the original ledger result without reapplying it.
    * A reused ``request_id`` with a different operation/amount/notes raises
      :class:`PantryConflict`.
    * A missing or archived item raises :class:`PantryNotFound`.
    * A resulting negative/non-finite/over-bound stock raises
      :class:`PantryValidation`.
    * An existing item row whose stored quantity is already non-finite (a
      malformed legacy row bypassing normal validation) raises
      :class:`PantryConflict` rather than silently computing nonsense.
    """
    if operation not in ADJUSTMENT_OPERATIONS:
        raise PantryValidation(f"Unknown adjustment operation: {operation}")

    canonical = {
        "pantry_item_id": item_id,
        "operation": operation,
        "amount": round(float(amount), 6),
        "notes": notes,
    }
    fingerprint = operation_fingerprint(canonical)

    prior = conn.execute(
        "SELECT * FROM pantry_adjustments WHERE request_id = ?", (request_id,)
    ).fetchone()
    if prior is not None:
        if prior["fingerprint"] != fingerprint:
            raise PantryConflict("This request_id was already used for a different pantry adjustment")
        return {
            "duplicate": True,
            "adjustment": row_to_adjustment(prior),
            "item": get_item(conn, int(prior["pantry_item_id"])),
        }

    item = get_item(conn, item_id)
    if item is None or (not item["active"] and not _allow_archived):
        raise PantryNotFound("Pantry item not found")

    current = item["current_quantity"]
    threshold = item["reorder_threshold"]
    target = item["target_quantity"]
    if not (
        isinstance(current, (int, float)) and math.isfinite(current)
        and isinstance(threshold, (int, float)) and math.isfinite(threshold)
        and isinstance(target, (int, float)) and math.isfinite(target)
    ):
        raise PantryConflict("Pantry item record is inconsistent and cannot be adjusted")

    if operation == "restock":
        new_quantity = current + amount
    elif operation == "use":
        new_quantity = current - amount
    else:  # "set"
        new_quantity = amount

    if not math.isfinite(new_quantity) or new_quantity < 0:
        raise PantryValidation("This adjustment would result in negative or invalid stock")
    if new_quantity > MAX_QUANTITY:
        raise PantryValidation("This adjustment exceeds the maximum trackable quantity")

    conn.execute(
        "UPDATE pantry_items SET current_quantity = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (new_quantity, item_id),
    )
    cur = conn.execute(
        "INSERT INTO pantry_adjustments("
        "request_id, fingerprint, pantry_item_id, operation, amount, previous_quantity, new_quantity, notes"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (request_id, fingerprint, item_id, operation, amount, current, new_quantity, notes),
    )
    adjustment_row = conn.execute(
        "SELECT * FROM pantry_adjustments WHERE id = ?", (int(cur.lastrowid),)
    ).fetchone()
    return {
        "duplicate": False,
        "adjustment": row_to_adjustment(adjustment_row),
        "item": get_item(conn, item_id),
    }


# --- Manual shopping list -----------------------------------------------------

def get_shopping_item(conn: sqlite3.Connection, item_id: int) -> Optional[dict]:
    try:
        row = conn.execute("SELECT * FROM shopping_list_items WHERE id = ?", (item_id,)).fetchone()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return None
        raise
    return row_to_shopping_item(row) if row else None


def list_open_shopping_items(conn: sqlite3.Connection) -> list[dict]:
    try:
        rows = conn.execute(
            "SELECT * FROM shopping_list_items WHERE checked = 0 ORDER BY created_at, id"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [row_to_shopping_item(row) for row in rows]


def create_shopping_item(
    conn: sqlite3.Connection, *, name: str, quantity: float, unit: str, quality_notes: str
) -> dict:
    # Blank stays legal here: legacy rows and legacy API clients predate the
    # unit contract and remain mark-only rather than being guessed at.
    unit = normalize_unit_key(unit, allow_blank=True)
    open_count = conn.execute("SELECT COUNT(*) FROM shopping_list_items WHERE checked = 0").fetchone()[0]
    if open_count >= MAX_OPEN_SHOPPING_ITEMS:
        raise PantryValidation(f"Too many open shopping items (max {MAX_OPEN_SHOPPING_ITEMS}); clear some first")
    cur = conn.execute(
        "INSERT INTO shopping_list_items(name, quantity, unit, quality_notes) VALUES (?, ?, ?, ?)",
        (name, quantity, unit, quality_notes),
    )
    return get_shopping_item(conn, int(cur.lastrowid))


def update_shopping_item(
    conn: sqlite3.Connection, item_id: int, *, name: str, quantity: float, unit: str, quality_notes: str
) -> Optional[dict]:
    # A shopping row is a pre-purchase intention, not inventory, so its unit may
    # still be corrected; the Pantry freeze applies only to stocked items.
    unit = normalize_unit_key(unit, allow_blank=True)
    if get_shopping_item(conn, item_id) is None:
        return None
    conn.execute(
        "UPDATE shopping_list_items SET name = ?, quantity = ?, unit = ?, quality_notes = ?, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (name, quantity, unit, quality_notes, item_id),
    )
    return get_shopping_item(conn, item_id)


def set_shopping_item_checked(conn: sqlite3.Connection, item_id: int, checked: bool) -> Optional[dict]:
    if get_shopping_item(conn, item_id) is None:
        return None
    conn.execute(
        "UPDATE shopping_list_items SET checked = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (1 if checked else 0, item_id),
    )
    return get_shopping_item(conn, item_id)


def remove_shopping_item(conn: sqlite3.Connection, item_id: int) -> bool:
    if get_shopping_item(conn, item_id) is None:
        return False
    conn.execute("DELETE FROM shopping_list_items WHERE id = ?", (item_id,))
    return True


# --- Reviewed shopping purchase ---------------------------------------------

PURCHASE_ACTIONS = ("restock_existing", "add_new", "mark_only")
PURCHASE_SCHEMA_VERSION = 1


def _canonical_number(value: object) -> int | float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise PantryConflict("Stored quantity is invalid")
    rounded = round(float(value), 6)
    return int(rounded) if rounded.is_integer() else rounded


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def shopping_snapshot(item: dict) -> dict:
    return {
        "id": int(item["id"]),
        "name": item["name"],
        "quantity": _canonical_number(item["quantity"]),
        "unit": item["unit"],
        "quality_notes": item["quality_notes"],
    }


def pantry_snapshot(item: dict) -> dict:
    return {
        "id": int(item["id"]),
        "food_id": int(item["food_id"]) if item.get("food_id") is not None else None,
        "name": item["name"],
        "category": item["category"],
        "unit": item["unit"],
        "current_quantity": _canonical_number(item["current_quantity"]),
        "reorder_threshold": _canonical_number(item["reorder_threshold"]),
        "target_quantity": _canonical_number(item["target_quantity"]),
        "quality_notes": item["quality_notes"],
        "active": bool(item["active"]),
    }


def add_new_preview(source: dict) -> Optional[dict]:
    if not source["unit"]:
        return None
    return {
        "name": source["name"],
        "category": "",
        "unit": source["unit"],
        "current_quantity": source["quantity"],
        "reorder_threshold": 0,
        "target_quantity": source["quantity"],
        "quality_notes": source["quality_notes"],
        "food_id": None,
    }


def snapshot_fingerprint(snapshot: dict) -> str:
    return operation_fingerprint({"schema_version": PURCHASE_SCHEMA_VERSION, "snapshot": snapshot})


def _purchase_fingerprint(
    *, shopping_item_id: int, action: str, shopping_review_fingerprint: str,
    pantry_item_id: Optional[int], pantry_review_fingerprint: Optional[str], source: dict,
) -> str:
    return operation_fingerprint({
        "operation": "shopping_purchase",
        "schema_version": PURCHASE_SCHEMA_VERSION,
        "shopping_item_id": shopping_item_id,
        "action": action,
        "shopping_review_fingerprint": shopping_review_fingerprint,
        "pantry_item_id": pantry_item_id if action == "restock_existing" else None,
        "pantry_review_fingerprint": pantry_review_fingerprint if action == "restock_existing" else None,
        "add_new_semantics": add_new_preview(source) if action == "add_new" else None,
    })


def purchase_review(conn: sqlite3.Connection, item_id: int) -> dict:
    item = get_shopping_item(conn, item_id)
    if item is None:
        raise PantryNotFound("Shopping list item not found")
    if item["checked"]:
        raise PantryConflict("This shopping item is already purchased")
    source = shopping_snapshot(item)
    unit = source["unit"]
    candidates = []
    if unit:
        for item_row in list_active_items(conn):
            # Exact stored-key equality only. ``custom:Scoop`` never matches
            # ``custom:scoop``, ``custom:g`` never matches ``g``, and no
            # magnitude is ever converted.
            if item_row["unit"] != unit:
                continue
            snap = pantry_snapshot(item_row)
            resulting = _canonical_number(snap["current_quantity"] + source["quantity"])
            candidates.append({
                "pantry_item": snap,
                "current_quantity": snap["current_quantity"],
                "resulting_quantity": resulting,
                "pantry_review_fingerprint": snapshot_fingerprint(snap),
                # Sibling of the snapshot, never inside it, so the fingerprint
                # this client echoes back stays byte-identical to v75.
                "unit_label": format_unit_label(snap["unit"], snap["current_quantity"]),
            })
    no_unit = "Set a unit on the shopping item before stocking it."
    no_candidate = (
        f"No active pantry items use the exact unit {format_unit_label(unit)}." if unit else no_unit
    )
    preview = add_new_preview(source)
    return {
        "shopping": source,
        "shopping_review_fingerprint": snapshot_fingerprint(source),
        "actions": {
            "restock_existing": {"available": bool(unit and candidates), "reason": None if candidates else no_candidate},
            "add_new": {"available": bool(unit), "reason": None if unit else no_unit},
            "mark_only": {"available": True, "reason": None},
        },
        "restock_candidates": candidates,
        "add_new_preview": preview,
        "shopping_unit_label": format_unit_label(unit, source["quantity"]),
        "add_new_unit_label": format_unit_label(preview["unit"], preview["current_quantity"]) if preview else "",
        "blank_unit_display": BLANK_UNIT_DISPLAY,
        "unit_options": unit_options(),
    }


def row_to_purchase_receipt(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "request_id": row["request_id"],
        "shopping_item_id": int(row["shopping_item_id"]),
        "action": row["action"],
        "pantry_item_id": int(row["pantry_item_id"]) if row["pantry_item_id"] is not None else None,
        "pantry_adjustment_id": int(row["pantry_adjustment_id"]) if row["pantry_adjustment_id"] is not None else None,
        "source_snapshot": json.loads(row["source_snapshot_json"]),
        "result_snapshot": json.loads(row["result_snapshot_json"]),
        "created_at": row["created_at"],
    }


def _purchase_checkpoint(stage: str) -> None:
    """Test-only fault injection seam; production intentionally does nothing."""


def confirm_purchase(
    conn: sqlite3.Connection, item_id: int, *, request_id: str,
    shopping_review_fingerprint: str, action: str,
    pantry_item_id: Optional[int] = None, pantry_review_fingerprint: Optional[str] = None,
) -> dict:
    conn.execute("BEGIN IMMEDIATE")
    prior = conn.execute("SELECT * FROM shopping_purchase_receipts WHERE request_id = ?", (request_id,)).fetchone()
    if prior is not None:
        stored_source = json.loads(prior["source_snapshot_json"])
        fingerprint = _purchase_fingerprint(
            shopping_item_id=item_id, action=action,
            shopping_review_fingerprint=shopping_review_fingerprint,
            pantry_item_id=pantry_item_id, pantry_review_fingerprint=pantry_review_fingerprint,
            source=stored_source,
        )
        if prior["fingerprint"] != fingerprint:
            raise PantryConflict("This request_id was already used for a different purchase")
        return {"duplicate": True, "receipt": row_to_purchase_receipt(prior)}

    item = get_shopping_item(conn, item_id)
    if item is None:
        raise PantryConflict("The reviewed shopping item was removed")
    if item["checked"]:
        raise PantryConflict("The reviewed shopping item is already purchased")
    source = shopping_snapshot(item)
    if snapshot_fingerprint(source) != shopping_review_fingerprint:
        raise PantryConflict("The shopping item changed since review; review it again")
    if action not in PURCHASE_ACTIONS:
        raise PantryValidation("Unsupported purchase action")
    if action != "mark_only" and not source["unit"]:
        raise PantryValidation("A non-empty supported unit is required before stocking")

    pantry_result = None
    adjustment_result = None
    resolved_pantry_id = None
    resolved_adjustment_id = None
    if action == "restock_existing":
        if pantry_item_id is None or pantry_review_fingerprint is None:
            raise PantryValidation("Choose an explicitly reviewed pantry target")
        target = get_item(conn, pantry_item_id)
        if target is None or not target["active"]:
            raise PantryConflict("The reviewed pantry target is no longer active")
        target_snapshot = pantry_snapshot(target)
        if target_snapshot["unit"] != source["unit"]:
            raise PantryValidation("Shopping and pantry units must match exactly")
        if snapshot_fingerprint(target_snapshot) != pantry_review_fingerprint:
            raise PantryConflict("The pantry target changed since review; review it again")
        if target_snapshot["current_quantity"] + source["quantity"] > MAX_QUANTITY:
            raise PantryValidation("This restock exceeds the maximum trackable quantity")
        adjusted = apply_adjustment(
            conn, pantry_item_id,
            request_id=_purchase_adjustment_request_id(request_id), operation="restock",
            amount=source["quantity"], notes="Purchased from reviewed shopping item",
        )
        pantry_result = pantry_snapshot(adjusted["item"])
        adjustment_result = adjusted["adjustment"]
        resolved_pantry_id = pantry_item_id
        resolved_adjustment_id = int(adjusted["adjustment"]["id"])
        _purchase_checkpoint("pantry_adjustment")
    elif action == "add_new":
        preview = add_new_preview(source)
        created = create_item(conn, **preview)
        pantry_result = pantry_snapshot(created)
        resolved_pantry_id = int(created["id"])
        _purchase_checkpoint("pantry_creation")

    completed = set_shopping_item_checked(conn, item_id, True)
    _purchase_checkpoint("shopping_completion")
    result_snapshot = {
        "shopping": shopping_snapshot(completed) | {"checked": True},
        "pantry_item": pantry_result,
        "pantry_adjustment": adjustment_result,
    }
    fingerprint = _purchase_fingerprint(
        shopping_item_id=item_id, action=action,
        shopping_review_fingerprint=shopping_review_fingerprint,
        pantry_item_id=pantry_item_id, pantry_review_fingerprint=pantry_review_fingerprint,
        source=source,
    )
    cursor = conn.execute(
        "INSERT INTO shopping_purchase_receipts("
        "request_id,fingerprint,shopping_item_id,action,pantry_item_id,pantry_adjustment_id,source_snapshot_json,result_snapshot_json"
        ") VALUES (?,?,?,?,?,?,?,?)",
        (request_id, fingerprint, item_id, action, resolved_pantry_id, resolved_adjustment_id,
         canonical_json(source), canonical_json(result_snapshot)),
    )
    _purchase_checkpoint("receipt_insertion")
    row = conn.execute("SELECT * FROM shopping_purchase_receipts WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return {"duplicate": False, "receipt": row_to_purchase_receipt(row)}


# --- Shopping preferences (purchasing quality preferences only) --------------

def load_preferences(conn: sqlite3.Connection) -> dict:
    """Read pantry shopping preferences; missing/malformed data fails closed to defaults."""
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'pantry_shopping_preferences'"
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return dict(DEFAULT_PREFERENCES)
        raise
    if row is None:
        return dict(DEFAULT_PREFERENCES)
    try:
        stored = json.loads(row["value"])
    except (TypeError, ValueError):
        return dict(DEFAULT_PREFERENCES)
    if not isinstance(stored, dict):
        return dict(DEFAULT_PREFERENCES)
    preferences = dict(DEFAULT_PREFERENCES)
    if stored.get("animal_product_preference") in ANIMAL_PRODUCT_PREFERENCES:
        preferences["animal_product_preference"] = stored["animal_product_preference"]
    if stored.get("beef_preference") in BEEF_PREFERENCES:
        preferences["beef_preference"] = stored["beef_preference"]
    if stored.get("organic_preference") in ORGANIC_PREFERENCES:
        preferences["organic_preference"] = stored["organic_preference"]
    notes = stored.get("notes")
    if isinstance(notes, str):
        preferences["notes"] = notes[:500]
    return preferences


def save_preferences(conn: sqlite3.Connection, preferences: dict) -> dict:
    value = {
        "animal_product_preference": preferences["animal_product_preference"],
        "beef_preference": preferences["beef_preference"],
        "organic_preference": preferences["organic_preference"],
        "notes": preferences["notes"],
    }
    conn.execute(
        """
        INSERT INTO app_settings(key, value, updated_at)
        VALUES ('pantry_shopping_preferences', ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
        """,
        (json.dumps(value),),
    )
    return value


# --- Aggregate read model ----------------------------------------------------

def build_pantry_view(conn: sqlite3.Connection) -> dict:
    """The one strictly read-only GET payload: preferences + active pantry +
    derived low-stock + open manual shopping list + counts. Never writes."""
    preferences = load_preferences(conn)
    items = list_active_items(conn)
    low_stock = list_low_stock(conn)
    shopping = list_open_shopping_items(conn)
    return {
        "preferences": preferences,
        "pantry_items": items,
        "low_stock": low_stock,
        "shopping_list": shopping,
        "counts": {
            "open_shopping": len(shopping),
            "low_stock": len(low_stock),
        },
        # Canonical entry vocabulary, so the client never hard-codes its own.
        "unit_options": unit_options(),
        "custom_unit": {
            "prefix": CUSTOM_UNIT_PREFIX,
            "max_length": MAX_CUSTOM_UNIT_TEXT,
        },
        "blank_unit_display": BLANK_UNIT_DISPLAY,
    }


# Food-log adjustments retain their original item and actual amount even if the
# item is subsequently unlinked or archived. No parsing of serving display text.
def deduct_entry(conn, entry_id, *, grams=None, quantity=None, unit=None):
    """Deduct once, inside the entry writer's transaction; never infer units."""
    key = f"nutrition-entry:{entry_id}:create"
    if conn.execute("SELECT 1 FROM pantry_adjustments WHERE request_id=?", (key,)).fetchone():
        return
    entry = conn.execute("SELECT food_id FROM nutrition_entries WHERE id=?", (entry_id,)).fetchone()
    if not entry or entry["food_id"] is None:
        return
    items = conn.execute("SELECT * FROM pantry_items WHERE food_id=? AND active=1",
                         (entry["food_id"],)).fetchall()
    if len(items) != 1:
        return
    item = items[0]
    amount = None
    if item["unit"] == "g":
        amount = grams
    elif item["unit"] == "ml" and unit == "ml":
        amount = quantity
    elif item["unit"] in ("item", "package", "serving") and unit == "serving":
        amount = quantity
    if not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount <= 0:
        return
    stock = item["current_quantity"]
    if not isinstance(stock, (int, float)) or not math.isfinite(stock) or stock <= 0:
        return
    try:
        apply_adjustment(conn, item["id"], request_id=key, operation="use",
                         amount=min(amount, stock), notes="Food log deduction")
    except PantryError:
        # Inventory is advisory: a malformed pantry row must never block logging food.
        return


def deduct_copied_entry(conn, entry_id):
    """Use the frozen structured basis, including any reviewed amount changes."""
    from .entry_corrections import load_state
    from .nutrition_math import resolve_grams
    state = load_state(conn, entry_id)
    portion = state["basis"]["portion"]
    amount = state["amount"]
    if not portion or amount.get("replacement"):
        return
    grams = resolve_grams(amount["quantity"], amount["unit"], portion["food"]["serving_quantity_g"])
    deduct_entry(conn, entry_id, grams=grams, quantity=amount["quantity"], unit=amount["unit"])


def correct_entry_stock(conn, entry_id, action, revision):
    """Delete restores actual usage; undo consumes only that restored quantity."""
    if action not in ("delete", "restore"):
        return
    prefix = f"nutrition-entry:{entry_id}:"
    rows = conn.execute(
        "SELECT * FROM pantry_adjustments WHERE substr(request_id,1,?)=? ORDER BY id",
        (len(prefix), prefix),
    ).fetchall()
    if not rows:
        return
    key = f"{prefix}{revision}:{action}"
    if any(row["request_id"] == key for row in rows):
        return
    latest = rows[-1]
    operation = "restock" if action == "delete" else "use"
    amount = latest["amount"]
    if operation == "use":
        item = get_item(conn, latest["pantry_item_id"])
        amount = min(amount, item["current_quantity"]) if item else 0
    if not amount or amount <= 0:
        return
    try:
        apply_adjustment(conn, latest["pantry_item_id"], request_id=key,
                         operation=operation, amount=amount,
                         notes=f"Food log {action}", _allow_archived=True)
    except PantryError:
        return


def protein_options(conn, limit=3):
    """Read in-stock protein choices, ranked by catalog protein per 100 g.

    A labelled serving with >=10 g also qualifies; ranking always uses the
    comparable per-100 g density. Missing tables return no suggestions.
    """
    if limit <= 0:
        return []
    try:
        rows = conn.execute(
            "SELECT p.*, f.protein_g AS protein_density FROM pantry_items p "
            "JOIN foods f ON f.id=p.food_id "
            "WHERE p.active=1 AND p.current_quantity>0 AND f.protein_g>=0 "
            "AND (f.protein_g>=10 OR f.protein_g*f.serving_quantity_g/100>=10) "
            "ORDER BY f.protein_g DESC, p.id LIMIT ?", (limit,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [dict(row) for row in rows]
