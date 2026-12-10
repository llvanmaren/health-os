"""Canonical food catalog: storage, search, cache-aware barcode lookup, logging.

This module is the seam between the catalog table (``foods``), the Open Food
Facts adapter (:mod:`app.off`) and the serving math (:mod:`app.nutrition_math`).
It keeps ``app.main`` thin and is unit-testable without the HTTP layer.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Optional

from . import off
from . import nutrition_knowledge as nutrient_truth
from .nutrition_math import NUTRIENT_KEYS, nutrients_for_entry

# Per-100 g nutrient columns plus provenance/serving metadata returned to callers.
_FOOD_FIELDS = (
    "id, source, source_id, barcode, name, brand, "
    "calories_kcal, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg, "
    "serving_quantity_g, serving_label, verified, is_favorite, use_count, last_used_at, "
    "last_quantity, last_unit, fetched_at, source_version, source_updated_at, "
    "created_at, updated_at"
)

# Columns accepted when writing a food. ``id``/timestamps/usage are managed here.
_WRITABLE_FIELDS = (
    "source", "source_id", "barcode", "name", "brand",
    *NUTRIENT_KEYS,
    "serving_quantity_g", "serving_label", "verified", "fetched_at",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def row_to_food(row: sqlite3.Row) -> dict:
    food = dict(row)
    food["verified"] = bool(food.get("verified"))
    food["is_favorite"] = bool(food.get("is_favorite"))
    food['review_fingerprint'] = hashlib.sha256(json.dumps(
        food_snapshot(food), sort_keys=True, separators=(',', ':'), allow_nan=False,
    ).encode()).hexdigest()
    return food


def food_snapshot(food: dict) -> dict:
    # Usage/favorite timestamps are not nutrient or provenance revisions.
    fields = ('id', 'name', 'brand', 'source', 'source_id', 'barcode', 'verified',
              'source_version', 'source_updated_at', 'fetched_at',
              'serving_quantity_g', 'serving_label', *NUTRIENT_KEYS)
    snapshot = {key: food.get(key) for key in fields}
    if food.get('personal_version'):
        snapshot['personal_version'] = dict(food['personal_version'])
    return snapshot


def portion_snapshot(food: dict, quantity: float, unit: str, grams: float) -> dict:
    return {"schema_version": 1, "quantity": quantity, "unit": unit, "grams": grams, "food": food_snapshot(food)}


def _escape_like(term: str) -> str:
    """Escape LIKE wildcards so user input matches literally (ESCAPE '\\')."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _visible(conn, food_id, owner):
    row = conn.execute('SELECT owner FROM personal_food_versions WHERE food_id=?', (food_id,)).fetchone()
    return row is None or (owner is not None and row['owner'] == owner)


def _decorate(conn, food, owner):
    if food is None:
        return None
    version = conn.execute('SELECT * FROM personal_food_versions WHERE food_id=? AND owner=?', (food['id'], owner)).fetchone()
    if version:
        source = conn.execute('SELECT fingerprint FROM usda_source_snapshots WHERE id=?', (version['source_snapshot_id'],)).fetchone()
        revision = conn.execute('SELECT fingerprint FROM personal_food_revisions WHERE version_id=? AND revision=?', (version['id'], version['revision'])).fetchone()
        food['personal_version'] = {'version_id': version['id'], 'revision': version['revision'], 'food_id': food['id'], 'provider': 'usda',
                                    'fdc_id': version['fdc_id'], 'source_snapshot_id': version['source_snapshot_id'],
                                    'source_fingerprint': source['fingerprint'], 'version_fingerprint': revision['fingerprint']}
        food['saved'] = True
        food['local_food_id'] = food['id']
        food['review_fingerprint'] = hashlib.sha256(json.dumps(food_snapshot(food), sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    return food


def preferred_usda_food(conn, fdc_id, owner=None):
    """Selection only: never rewrite direct ids or historical references."""
    version = conn.execute('SELECT food_id FROM personal_food_versions WHERE owner=? AND fdc_id=?', (owner, fdc_id)).fetchone()
    if version:
        from . import personal_foods
        return _decorate(conn, personal_foods.state(conn, owner, fdc_id)['food'], owner)
    row = conn.execute("SELECT id FROM foods WHERE source='usda' AND source_id=? ORDER BY id LIMIT 1", (str(fdc_id),)).fetchone()
    return get_food(conn, row['id'], owner=owner) if row else None


def decorate_usda_results(conn, results, owner=None):
    decorated = []
    seen = set()
    for result in results:
        fdc_id = int(result['source_id'])
        if fdc_id in seen:
            continue
        seen.add(fdc_id)
        local = preferred_usda_food(conn, fdc_id, owner)
        decorated.append(result | {'saved': local is not None, 'local_food_id': local['id'] if local else None,
                                   'personal_version': local.get('personal_version') if local else None})
    return decorated


def search_foods(
    conn: sqlite3.Connection,
    query: str,
    limit: int = 20,
    meal: str | None = None,
    owner: str | None = None,
) -> list[dict]:
    """Search locally, preferring favorites and selected-meal recency."""
    query = (query or "").strip()
    meal = (meal or "").strip()
    select = f"""
        SELECT {_FOOD_FIELDS},
               (SELECT MAX(ne.created_at) FROM nutrition_entries AS ne
                WHERE ne.food_id = foods.id AND ne.meal = ?) AS meal_last_used_at
        FROM foods
        WHERE NOT EXISTS (SELECT 1 FROM personal_food_versions pv
                          WHERE pv.food_id=foods.id AND ( ? IS NULL OR pv.owner != ?))
          AND NOT (source='off' AND barcode != '' AND EXISTS (
              SELECT 1 FROM foods corrected WHERE corrected.barcode=foods.barcode
              AND corrected.source='user' AND corrected.verified=1))
          AND (source != 'usda' OR (
              NOT EXISTS (SELECT 1 FROM personal_food_versions pv WHERE pv.owner=? AND CAST(pv.fdc_id AS TEXT)=foods.source_id)
              AND id=(SELECT MIN(f.id) FROM foods f WHERE f.source='usda' AND f.source_id=foods.source_id)))
    """
    if not query:
        rows = conn.execute(
            f"""
            {select}
            ORDER BY is_favorite DESC,
                     (meal_last_used_at IS NULL), meal_last_used_at DESC,
                     (last_used_at IS NULL), last_used_at DESC, use_count DESC,
                     name COLLATE NOCASE, id
            LIMIT ?
            """,
            (meal, owner, owner, owner, limit),
        ).fetchall()
        return [_decorate(conn, row_to_food(row), owner) for row in rows]

    like = f"%{_escape_like(query)}%"
    rows = conn.execute(
        f"""
        {select}
        AND (name LIKE ? ESCAPE '\\'
           OR brand LIKE ? ESCAPE '\\'
           OR barcode LIKE ? ESCAPE '\\'
           OR EXISTS (SELECT 1 FROM personal_food_versions pv JOIN usda_source_snapshots ss ON ss.id=pv.source_snapshot_id
                      WHERE pv.food_id=foods.id AND pv.owner=? AND json_extract(ss.envelope_json, '$.normalized.name') LIKE ? ESCAPE '\\'))
        ORDER BY is_favorite DESC,
                 (meal_last_used_at IS NULL), meal_last_used_at DESC,
                 verified DESC, use_count DESC,
                 (last_used_at IS NULL), last_used_at DESC, name COLLATE NOCASE, id
        LIMIT ?
        """,
        (meal, owner, owner, owner, like, like, like, owner, like, limit),
    ).fetchall()
    return [_decorate(conn, row_to_food(row), owner) for row in rows]


def personal_food_library(conn, query='', limit=20, cursor=None, owner=None):
    """Read user-sourced rows; keyset ordering matches SQLite NOCASE exactly."""
    import base64
    query = query.strip()
    after_name, after_id = None, None
    if cursor is not None:
        try:
            decoded = json.loads(base64.b64decode(cursor, altchars=b'-_', validate=True))
            if (not isinstance(decoded, list) or len(decoded) != 3 or decoded[0] != query
                    or not isinstance(decoded[1], str) or len(decoded[1]) > 1000
                    or type(decoded[2]) is not int or not 0 < decoded[2] <= 2**63 - 1):
                raise ValueError('Invalid cursor')
            after_name, after_id = decoded[1:]
        except (ValueError, TypeError, UnicodeError) as exc:
            raise ValueError('Invalid cursor') from exc
    sql = f"""SELECT {_FOOD_FIELDS} FROM foods
        WHERE source='user'
        AND NOT EXISTS (SELECT 1 FROM personal_food_versions pv
            WHERE pv.food_id=foods.id AND (? IS NULL OR pv.owner != ?))"""
    args = [owner, owner]
    if query:
        like = f'%{_escape_like(query)}%'
        sql += " AND (name LIKE ? ESCAPE '\\' OR brand LIKE ? ESCAPE '\\')"
        args.extend([like, like])
    if after_name is not None:
        sql += ' AND (name COLLATE NOCASE > ? OR (name COLLATE NOCASE = ? AND id > ?))'
        args.extend([after_name, after_name, after_id])
    sql += ' ORDER BY name COLLATE NOCASE, id LIMIT ?'
    args.append(limit + 1)
    rows = conn.execute(sql, args).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more:
        last = rows[-1]
        next_cursor = base64.urlsafe_b64encode(json.dumps([query, last['name'], last['id']],
            separators=(',', ':'), ensure_ascii=True).encode()).decode()
    return {'query': query, 'foods': [_decorate(conn, row_to_food(row), owner) for row in rows],
            'has_more': has_more, 'next_cursor': next_cursor}


def get_food(conn: sqlite3.Connection, food_id: int, owner: str | None = None) -> Optional[dict]:
    if not _visible(conn, food_id, owner):
        return None
    row = conn.execute(f"SELECT {_FOOD_FIELDS} FROM foods WHERE id = ?", (food_id,)).fetchone()
    return _decorate(conn, row_to_food(row), owner) if row else None


def set_favorite(conn: sqlite3.Connection, food_id: int, is_favorite: bool, owner: str | None = None) -> Optional[dict]:
    """Set catalog preference only; diary snapshots/provenance remain untouched."""
    if not _visible(conn, food_id, owner):
        return None
    cur = conn.execute(
        "UPDATE foods SET is_favorite = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (1 if is_favorite else 0, food_id),
    )
    return get_food(conn, food_id, owner=owner) if cur.rowcount else None


def find_food_by_barcode(conn: sqlite3.Connection, barcode: str, owner: str | None = None) -> Optional[dict]:
    """Return the best cached food for a barcode, preferring user-verified data."""
    barcode = (barcode or "").strip()
    if not barcode:
        return None
    row = conn.execute(
        f"""
        SELECT {_FOOD_FIELDS} FROM foods
        WHERE barcode = ? AND NOT EXISTS (SELECT 1 FROM personal_food_versions pv WHERE pv.food_id=foods.id AND (? IS NULL OR pv.owner != ?))
        ORDER BY verified DESC, updated_at DESC, id DESC
        LIMIT 1
        """,
        (barcode, owner, owner),
    ).fetchone()
    return _decorate(conn, row_to_food(row), owner) if row else None


def insert_food(conn: sqlite3.Connection, food: dict) -> dict:
    """Insert a food from a normalized dict and return the stored record."""
    values = {field: food.get(field) for field in _WRITABLE_FIELDS}
    values["source"] = (values.get("source") or "user").strip()
    values["name"] = (values.get("name") or "").strip()
    if not values["name"]:
        raise ValueError("Food name is required")
    for text_field in ("source_id", "barcode", "brand", "serving_label"):
        values[text_field] = (values.get(text_field) or "")
    values["verified"] = 1 if values.get("verified") else 0
    columns = ", ".join(_WRITABLE_FIELDS)
    placeholders = ", ".join(f":{field}" for field in _WRITABLE_FIELDS)
    cur = conn.execute(f"INSERT INTO foods({columns}) VALUES ({placeholders})", values)
    stored = get_food(conn, cur.lastrowid)
    assert stored is not None
    return stored


def update_food(conn: sqlite3.Connection, food_id: int, food: dict, owner: str | None = None) -> Optional[dict]:
    """Apply a user correction to an existing catalog food, marking it verified.

    Returns the stored record, or ``None`` when no food has that id. The row is
    updated in place so its ``id`` and barcode are preserved and future barcode
    lookups resolve to the corrected version. The correction is stored as
    trusted, user-owned data (``source='user'``, ``verified=1``); the ``verified``
    flag is what protects it from being silently overwritten by a later Open Food
    Facts refresh (see :func:`upsert_off_food`). Original provenance
    (``source_id``/``fetched_at``) is preserved so we still know where the record
    came from.

    Diary entries are intentionally not touched: they are historical snapshots
    taken at log time and must not be retroactively rewritten.
    """
    existing = get_food(conn, food_id, owner=owner)
    if existing is None:
        return None
    if existing['source'] == 'usda' or conn.execute(
        'SELECT 1 FROM personal_food_versions WHERE food_id=?', (food_id,)
    ).fetchone():
        from fastapi import HTTPException
        raise HTTPException(428, 'USDA foods require reviewed Save my version')
    values = {field: food.get(field) for field in _WRITABLE_FIELDS}
    values["source"] = "user"
    values["verified"] = 1
    values["source_id"] = existing.get("source_id") or ""
    values["fetched_at"] = existing.get("fetched_at")
    values["name"] = (values.get("name") or "").strip()
    if not values["name"]:
        raise ValueError("Food name is required")
    for text_field in ("barcode", "brand", "serving_label"):
        values[text_field] = (values.get(text_field) or "")
    assignments = ", ".join(f"{field} = :{field}" for field in _WRITABLE_FIELDS)
    values["id"] = food_id
    conn.execute(
        f"UPDATE foods SET {assignments}, updated_at = CURRENT_TIMESTAMP WHERE id = :id",
        values,
    )
    stored = get_food(conn, food_id)
    assert stored is not None
    return stored


def upsert_off_food(conn: sqlite3.Connection, normalized: dict) -> dict:
    """Cache a normalized OFF food, refreshing an existing row for that barcode.

    Ensures repeated lookups for the same barcode do not create duplicate rows.
    User-verified rows are never overwritten by remote refreshes.
    """
    normalized = {**normalized, "fetched_at": normalized.get("fetched_at") or _now()}
    barcode = (normalized.get("barcode") or "").strip()
    if barcode:
        existing = conn.execute(
            "SELECT id, verified FROM foods WHERE barcode = ? AND source = 'off' ORDER BY id LIMIT 1",
            (barcode,),
        ).fetchone()
        if existing and not existing["verified"]:
            assignments = ", ".join(f"{field} = :{field}" for field in _WRITABLE_FIELDS)
            values = {field: normalized.get(field) for field in _WRITABLE_FIELDS}
            values["source"] = "off"
            values["barcode"] = barcode
            values["verified"] = 0
            values["id"] = existing["id"]
            conn.execute(
                f"UPDATE foods SET {assignments}, updated_at = CURRENT_TIMESTAMP WHERE id = :id",
                values,
            )
            stored = get_food(conn, existing["id"])
            assert stored is not None
            return stored
    return insert_food(conn, normalized)


def upsert_usda_food(conn: sqlite3.Connection, normalized: dict) -> dict:
    """Cache a normalized USDA food, refreshing an existing row for that FDC id.

    Keyed on ``(source='usda', source_id)`` so re-selecting the same generic food
    does not create duplicate catalog rows. User-verified rows are never
    overwritten by a remote refresh, mirroring :func:`upsert_off_food`.
    """
    normalized = {**normalized, "fetched_at": normalized.get("fetched_at") or _now()}
    source_id = (normalized.get("source_id") or "").strip()
    if source_id:
        existing = conn.execute(
            "SELECT id, verified FROM foods WHERE source = 'usda' AND source_id = ? ORDER BY id LIMIT 1",
            (source_id,),
        ).fetchone()
        if existing and not existing["verified"]:
            values = {field: normalized.get(field) for field in _WRITABLE_FIELDS}
            values["source"] = "usda"
            values["source_id"] = source_id
            values["verified"] = 0
            values["id"] = existing["id"]
            assignments = ", ".join(f"{field} = :{field}" for field in _WRITABLE_FIELDS)
            conn.execute(
                f"UPDATE foods SET {assignments}, updated_at = CURRENT_TIMESTAMP WHERE id = :id",
                values,
            )
            stored = get_food(conn, existing["id"])
            assert stored is not None
            return stored
        if existing:
            stored = get_food(conn, existing["id"])
            assert stored is not None
            return stored
    return insert_food(conn, normalized)


def lookup_barcode_cached(
    conn: sqlite3.Connection,
    barcode: str,
    *,
    fetcher: Optional[off.Fetcher] = None,
    owner: str | None = None,
) -> tuple[dict, bool]:
    """Resolve a barcode, using the local cache before querying Open Food Facts.

    Returns ``(food, cache_hit)``. Propagates :class:`app.off.OffNotFound` and
    :class:`app.off.OffUnavailable` when the remote lookup is needed and fails.
    """
    cached = find_food_by_barcode(conn, barcode, owner=owner)
    if cached is not None:
        return cached, True
    normalized = off.lookup_off_food(barcode, fetcher=fetcher)
    stored = upsert_off_food(conn, normalized)
    return stored, False


def lookup_barcode_read_only(
    conn: sqlite3.Connection,
    barcode: str,
    *,
    fetcher: Optional[off.Fetcher] = None,
    owner: str | None = None,
) -> tuple[dict, bool]:
    """Resolve a barcode without mutating the local catalog.

    Existing catalog rows retain their local id. Remote misses return a reviewed
    candidate with no id; the explicit CSRF-protected cache mutation persists it
    only when the user proceeds from review.
    """
    cached = find_food_by_barcode(conn, barcode, owner=owner)
    if cached is not None:
        return cached, True
    return off.lookup_off_food(barcode, fetcher=fetcher), False


def canonical_unit(unit: Optional[str]) -> str:
    """Collapse serving/gram unit spellings to the two units the review sheet offers."""
    normalized = (unit or "").strip().lower()
    if normalized.startswith("serving") or normalized.startswith("portion"):
        return "serving"
    return "g"


def _positive_amount(value: object) -> Optional[float]:
    """Return a finite, positive float, or ``None`` for missing/invalid input."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if number <= 0 or number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def bump_food_usage(
    conn: sqlite3.Connection,
    food_id: int,
    *,
    last_quantity: object = None,
    last_unit: Optional[str] = None,
    owner: str | None = None,
) -> None:
    """Record that a food was logged, remembering the portion for one-tap reuse.

    ``last_quantity``/``last_unit`` capture the amount + unit the user actually
    chose so the review sheet can pre-fill the same portion next time. They are
    only written when a positive quantity is supplied; the usage counter and
    recency still advance regardless.
    """
    if not _visible(conn, food_id, owner):
        return
    amount = _positive_amount(last_quantity)
    if amount is not None:
        conn.execute(
            "UPDATE foods SET use_count = use_count + 1, last_used_at = ?, "
            "last_quantity = ?, last_unit = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (_now(), amount, canonical_unit(last_unit), food_id),
        )
    else:
        conn.execute(
            "UPDATE foods SET use_count = use_count + 1, last_used_at = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (_now(), food_id),
        )


def log_food_entry(
    conn: sqlite3.Connection,
    *,
    entry_date: str,
    meal: str,
    food: dict,
    grams: float,
    serving_desc: str,
    notes: str = "",
    quantity: object = None,
    unit: Optional[str] = None,
    owner: str | None = None,
) -> int:
    """Write a diary entry derived from a catalog food + resolved grams.

    ``quantity``/``unit`` are the raw amount + unit the user picked; they are
    remembered on the catalog food (when it has an id) so the review sheet can
    pre-fill the same portion the next time this food is logged.
    """
    from fastapi import HTTPException
    if not conn.in_transaction:
        conn.execute('BEGIN IMMEDIATE')
    if food.get("id") and not _visible(conn, food["id"], owner):
        raise HTTPException(404, "Food not found in catalog")
    version = conn.execute('SELECT fdc_id FROM personal_food_versions WHERE food_id=?', (food.get('id'),)).fetchone()
    if version:
        from . import personal_foods
        current = _decorate(conn, personal_foods.state(conn, owner, version['fdc_id'])['food'], owner)
        if food_snapshot(food) != food_snapshot(current):
            raise HTTPException(409, 'The personal food changed or is incoherent. Review again.')
        food = current
    elif food.get('personal_version'):
        raise HTTPException(409, 'Personal provenance does not match a managed food.')
    nutrients = nutrients_for_entry(food, grams)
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
            food.get("name", ""),
            serving_desc,
            nutrients["calories"],
            nutrients["protein_g"],
            nutrients["carbs_g"],
            nutrients["fat_g"],
            nutrients["fiber_g"],
            nutrients["sugar_g"],
            nutrients["saturated_fat_g"],
            nutrients["sodium_mg"],
            food.get("id"),
            food.get("source", "user"),
            notes,
        ),
    )
    nutrient_truth.store(
        conn,
        "entry",
        cur.lastrowid,
        nutrient_truth.from_per_100g_snapshot(food, grams),
    )
    if _positive_amount(quantity) is not None and unit in ('g', 'serving'):
        conn.execute('INSERT INTO nutrition_entry_portions(entry_id,snapshot_json) VALUES (?,?)',
                     (cur.lastrowid, json.dumps(portion_snapshot(food, float(quantity), unit, grams),
                                              sort_keys=True, separators=(',', ':'), allow_nan=False)))
    if food.get("id"):
        bump_food_usage(conn, int(food["id"]), last_quantity=quantity, last_unit=unit, owner=owner)
    from . import pantry
    pantry.deduct_entry(conn, int(cur.lastrowid), grams=grams, quantity=quantity, unit=unit)
    return int(cur.lastrowid)
