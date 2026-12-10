"""CNF reference-food search and Add (issue #22 phase 2).

This module is the seam between the read-only ``cnf_reference_*`` tables
populated by :mod:`app.cnf_reference_import` and two thin HTTP handlers in
``app.main``: an authenticated read-only search and one explicit, atomic,
idempotent Add. It is deliberately self-contained (no import from
``app.main``) so the request model defined here can be referenced from
``app.main`` by module attribute (``cnf.CnfAddRequest``) without ever binding
the class name into ``main``'s own namespace.

Search never writes anything and never calls ``init_db``/import. Add promotes
or reuses exactly one ``foods`` row with ``source='cnf'`` and writes one
immutable diary snapshot, both inside the caller's single write transaction.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import foods as food_catalog
from .nutrition_math import NUTRIENT_KEYS

# --- Attribution -------------------------------------------------------------

ATTRIBUTION = "Contains information licensed under the Open Government Licence – Canada."
SOURCE_URL = "https://food-nutrition.canada.ca/cnf-fce/index-eng.jsp"
LICENCE_URL = "https://open.canada.ca/en/open-government-licence-canada"

# A query must be substantive before a full alias scan is worth running.
MIN_QUERY_LENGTH = 2

_IDEMPOTENCY_KEY_RE = re.compile(r"[A-Za-z0-9._-]{8,200}")
_FINGERPRINT_RE = re.compile(r"[0-9a-f]{64}")

# Mirrors app.main.MEAL_OPTIONS/normalize_meal exactly. Duplicated (not
# imported) because app.main imports this module, not the other way around;
# keeping this module import-free of app.main avoids a circular import.
_MEAL_OPTIONS = {"Breakfast", "Lunch", "Dinner", "Snacks"}


def _normalize_meal(value: str) -> str:
    value = value.strip().title()
    if value not in _MEAL_OPTIONS:
        raise ValueError("Meal must be Breakfast, Lunch, Dinner, or Snacks")
    return value


class CnfAddRequest(BaseModel):
    """Explicit reviewed CNF Add. Strict: no other key is accepted.

    Only ids/keys/quantity/meal/notes cross the wire. Names, nutrients, gram
    weights, provenance, and source dates are always server-owned and are
    reloaded from ``cnf_reference_foods``/``cnf_reference_portions`` inside
    the endpoint, never trusted from the client.
    """

    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")

    schema_version: int = Field(default=1, ge=1, le=1)
    idempotency_key: str = Field(min_length=8, max_length=200)
    reference_food_id: int = Field(ge=1)
    review_fingerprint: str = Field(min_length=64, max_length=64)
    portion_id: int = Field(ge=1)
    meal: str = Field(min_length=1, max_length=24)
    quantity: float = Field(gt=0, le=10000)
    unit: Literal["serving"]
    notes: str = Field(default="", max_length=500)

    @field_validator("idempotency_key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        value = value.strip()
        if not _IDEMPOTENCY_KEY_RE.fullmatch(value):
            raise ValueError("idempotency_key must be URL-safe (letters, digits, '.', '_', '-')")
        return value

    @field_validator("review_fingerprint")
    @classmethod
    def validate_fingerprint(cls, value: str) -> str:
        value = value.strip()
        if not _FINGERPRINT_RE.fullmatch(value):
            raise ValueError("review_fingerprint must be 64 lowercase hex characters")
        return value

    @field_validator("meal")
    @classmethod
    def validate_meal(cls, value: str) -> str:
        return _normalize_meal(value)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str) -> str:
        return value.strip()


# --- Read-only search ---------------------------------------------------------


def normalize_search_query(query: str) -> str:
    """Unicode NFKC + casefold, matching how alias search_text was stored."""
    return unicodedata.normalize("NFKC", query).casefold()


def is_substantive_query(query: str) -> bool:
    return len(normalize_search_query(query).strip()) >= MIN_QUERY_LENGTH


def escape_like(term: str) -> str:
    """Escape LIKE wildcards so user input matches literally (ESCAPE '\\')."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _match_rank(alias_text: str, normalized_query: str) -> int:
    """0=exact, 1=prefix, 2=token-prefix (starts a later word), 3=substring."""
    if alias_text == normalized_query:
        return 0
    if alias_text.startswith(normalized_query):
        return 1
    boundary_prefix = re.compile(r"(?:^|[^0-9a-z])" + re.escape(normalized_query))
    if boundary_prefix.search(alias_text):
        return 2
    return 3


def _latest_manifest(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """The current CNF generation's manifest row, or ``None`` if never imported.

    Tolerates a database that predates the CNF reference tables entirely
    (pre-phase-1) so callers can report ``not_imported`` instead of a 500.
    """
    try:
        return conn.execute(
            "SELECT * FROM cnf_reference_imports ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError:
        return None


def build_reference_snapshot(conn: sqlite3.Connection, reference_food_id: int) -> dict | None:
    """The complete server-owned snapshot for one reference food, or ``None``.

    Used identically by search (to compute each candidate's fingerprint) and
    by Add (to recompute the fingerprint against what the client reviewed),
    so the two can never silently diverge in shape.
    """
    manifest = _latest_manifest(conn)
    if manifest is None:
        return None
    food_row = conn.execute(
        "SELECT * FROM cnf_reference_foods WHERE id = ?", (reference_food_id,)
    ).fetchone()
    if food_row is None:
        return None
    portion_rows = conn.execute(
        "SELECT id, measure_code, label_en, label_fr, gram_weight FROM cnf_reference_portions "
        "WHERE food_id = ? ORDER BY measure_code",
        (reference_food_id,),
    ).fetchall()
    portions = [
        {
            "portion_id": int(row["id"]),
            "measure_code": int(row["measure_code"]),
            "label_en": row["label_en"],
            "label_fr": row["label_fr"],
            "gram_weight": float(row["gram_weight"]),
        }
        for row in portion_rows
    ]
    nutrients = {key: food_row[key] for key in NUTRIENT_KEYS}
    return {
        "reference_food_id": int(food_row["id"]),
        "food_code": int(food_row["food_code"]),
        "name_en": food_row["name_en"],
        "name_fr": food_row["name_fr"],
        "alternate_name_en": food_row["alternate_name_en"],
        "alternate_name_fr": food_row["alternate_name_fr"],
        "food_source_code": int(food_row["food_source_code"]),
        "food_group_code": int(food_row["food_group_code"]),
        "usda_ndb_code": food_row["usda_ndb_code"],
        "source_updated_date": food_row["source_updated_date"],
        "nutrients": nutrients,
        "portions": portions,
        "portions_by_id": {portion["portion_id"]: portion for portion in portions},
        "source_version": manifest["source_version"],
        "archive_sha256": manifest["archive_sha256"],
    }


def compute_review_fingerprint(snapshot: dict) -> str:
    """Bind the pinned release + complete server-owned snapshot.

    Deliberately excludes ``imported_at``/``created_at``: those change on
    every re-import (including an exact no-op replay) and carry no meaning
    about whether the reviewed content actually changed.
    """
    payload = {
        "source_version": snapshot["source_version"],
        "archive_sha256": snapshot["archive_sha256"],
        "reference_food_id": snapshot["reference_food_id"],
        "food_code": snapshot["food_code"],
        "name_en": snapshot["name_en"],
        "name_fr": snapshot["name_fr"],
        "alternate_name_en": snapshot["alternate_name_en"],
        "alternate_name_fr": snapshot["alternate_name_fr"],
        "food_source_code": snapshot["food_source_code"],
        "food_group_code": snapshot["food_group_code"],
        "usda_ndb_code": snapshot["usda_ndb_code"],
        "source_updated_date": snapshot["source_updated_date"],
        "nutrients": snapshot["nutrients"],
        "portions": [
            {
                "portion_id": portion["portion_id"],
                "measure_code": portion["measure_code"],
                "label_en": portion["label_en"],
                "label_fr": portion["label_fr"],
                "gram_weight": portion["gram_weight"],
            }
            for portion in snapshot["portions"]
        ],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def missing_requirements(snapshot: dict) -> list[str]:
    """Stable machine reason codes for why this candidate cannot be added."""
    missing = [f"missing_{key}" for key in NUTRIENT_KEYS if snapshot["nutrients"][key] is None]
    if not snapshot["portions"]:
        missing.append("no_portions")
    return missing


def is_addable(snapshot: dict) -> bool:
    return not missing_requirements(snapshot)


def _candidate_from_snapshot(snapshot: dict) -> dict:
    missing = missing_requirements(snapshot)
    return {
        "reference_food_id": snapshot["reference_food_id"],
        "food_code": snapshot["food_code"],
        "name_en": snapshot["name_en"],
        "name_fr": snapshot["name_fr"],
        "alternate_name_en": snapshot["alternate_name_en"] or None,
        "alternate_name_fr": snapshot["alternate_name_fr"] or None,
        "source_version": snapshot["source_version"],
        "source_updated_date": snapshot["source_updated_date"],
        "attribution": ATTRIBUTION,
        "source_url": SOURCE_URL,
        "licence_url": LICENCE_URL,
        "nutrients": dict(snapshot["nutrients"]),
        "portions": [
            {
                "portion_id": portion["portion_id"],
                "label_en": portion["label_en"],
                "label_fr": portion["label_fr"],
                "gram_weight": portion["gram_weight"],
            }
            for portion in snapshot["portions"]
        ],
        "addable": not missing,
        "missing_requirements": missing,
        "review_fingerprint": compute_review_fingerprint(snapshot),
    }


def search_reference_foods(conn: sqlite3.Connection, query: str, limit: int) -> dict:
    """Authenticated read-only CNF search. Never writes; never bumps recency.

    Must be called inside the caller's own coherent read transaction (see
    ``app.main``'s route) so a concurrent transactional re-import can never
    produce a mixed old/new-generation result.
    """
    manifest = _latest_manifest(conn)
    if manifest is None:
        return {"available": False, "reason": "not_imported", "query": query, "foods": []}

    normalized_query = normalize_search_query(query).strip()
    if len(normalized_query) < MIN_QUERY_LENGTH:
        return {"available": False, "reason": "query_too_short", "query": query, "foods": []}

    like_pattern = f"%{escape_like(normalized_query)}%"
    rows = conn.execute(
        "SELECT food_id, search_text FROM cnf_reference_aliases WHERE search_text LIKE ? ESCAPE '\\'",
        (like_pattern,),
    ).fetchall()

    best_rank: dict[int, int] = {}
    for row in rows:
        food_id = int(row["food_id"])
        rank = _match_rank(row["search_text"], normalized_query)
        if food_id not in best_rank or rank < best_rank[food_id]:
            best_rank[food_id] = rank

    snapshots = [
        snapshot
        for snapshot in (build_reference_snapshot(conn, food_id) for food_id in best_rank)
        if snapshot is not None
    ]
    snapshots.sort(
        key=lambda snapshot: (
            best_rank[snapshot["reference_food_id"]],
            snapshot["name_en"].casefold(),
            snapshot["food_code"],
        )
    )
    candidates = [_candidate_from_snapshot(snapshot) for snapshot in snapshots[:limit]]
    return {
        "available": True,
        "query": query,
        "source_version": manifest["source_version"],
        "archive_sha256": manifest["archive_sha256"],
        "foods": candidates,
    }


# --- Atomic Add ----------------------------------------------------------------


def promote_or_reuse_catalog_row(conn: sqlite3.Connection, snapshot: dict) -> dict:
    """Promote one CNF reference food into the shared catalog, or refresh the
    existing promoted row for this exact (food_code, source_version).

    Always ``source='cnf'``/``verified=1``: this is authoritative reference
    data, not a user-reviewed candidate. Editing the resulting row through the
    generic food-correction route flips it to ``source='user'`` and
    permanently detaches it from future CNF promotion/refresh for this
    identity, exactly like an OFF/USDA row corrected by hand.
    """
    source_id = str(snapshot["food_code"])
    source_version = snapshot["source_version"]
    values = {
        "source": "cnf",
        "source_id": source_id,
        "barcode": "",
        "name": snapshot["name_en"],
        "brand": "",
        "serving_quantity_g": None,
        "serving_label": "",
        "verified": 1,
        "source_version": source_version,
        "source_updated_at": snapshot["source_updated_date"],
        **snapshot["nutrients"],
    }
    existing = conn.execute(
        "SELECT id FROM foods WHERE source = 'cnf' AND source_id = ? AND source_version = ?",
        (source_id, source_version),
    ).fetchone()
    if existing is not None:
        food_id = int(existing["id"])
        conn.execute(
            "UPDATE foods SET "
            "source = :source, source_id = :source_id, barcode = :barcode, name = :name, brand = :brand, "
            "calories_kcal = :calories_kcal, protein_g = :protein_g, carbs_g = :carbs_g, fat_g = :fat_g, "
            "fiber_g = :fiber_g, sugar_g = :sugar_g, saturated_fat_g = :saturated_fat_g, sodium_mg = :sodium_mg, "
            "serving_quantity_g = :serving_quantity_g, serving_label = :serving_label, verified = :verified, "
            "source_version = :source_version, source_updated_at = :source_updated_at, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = :id",
            {**values, "id": food_id},
        )
    else:
        cursor = conn.execute(
            "INSERT INTO foods("
            "source, source_id, barcode, name, brand, calories_kcal, protein_g, carbs_g, fat_g, "
            "fiber_g, sugar_g, saturated_fat_g, sodium_mg, serving_quantity_g, serving_label, verified, "
            "source_version, source_updated_at"
            ") VALUES ("
            ":source, :source_id, :barcode, :name, :brand, :calories_kcal, :protein_g, :carbs_g, :fat_g, "
            ":fiber_g, :sugar_g, :saturated_fat_g, :sodium_mg, :serving_quantity_g, :serving_label, :verified, "
            ":source_version, :source_updated_at)",
            values,
        )
        food_id = int(cursor.lastrowid)
    stored = food_catalog.get_food(conn, food_id)
    if stored is None:
        raise RuntimeError("CNF catalog promotion did not produce a readable food row")
    return stored


def operation_fingerprint(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
