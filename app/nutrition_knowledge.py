"""Truth-preserving nutrient knowledge for diary records.

Numeric diary columns remain compatibility subtotals because SQLite cannot store
``None`` in the legacy NOT NULL columns.  This module owns the bounded sidecar
whose ``value`` is usable only when every recorded observation is known.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from typing import Iterable, Mapping

NUTRIENT_KEYS = (
    "calories", "protein_g", "carbs_g", "fat_g", "fiber_g", "sugar_g",
    "saturated_fat_g", "sodium_mg",
)
MAX_JSON_LENGTH = 16_384
MAX_OBSERVATIONS = 1_000_000
KINDS = frozenset(("entry", "meal_template_item", "day_summary"))
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")

SCHEMA = """
CREATE TABLE IF NOT EXISTS nutrition_knowledge (
  entity_kind TEXT NOT NULL CHECK(entity_kind IN ('entry','meal_template_item','day_summary')),
  entity_key TEXT NOT NULL CHECK(length(entity_key) BETWEEN 1 AND 64),
  knowledge_json TEXT NOT NULL CHECK(length(knowledge_json) BETWEEN 2 AND 16384),
  PRIMARY KEY(entity_kind, entity_key)
);
"""


def _blank(*, unknown: int = 0, unverified: int = 0) -> dict:
    return {"known_total": None, "known_count": 0, "unknown_count": unknown,
            "unverified_count": unverified, "value": None}


def empty() -> dict[str, dict]:
    return {key: _blank() for key in NUTRIENT_KEYS}


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("nutrient values must be finite nonnegative numbers or null")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("nutrient values must be finite nonnegative numbers or null")
    return result


def from_explicit_values(values: Mapping[str, object]) -> dict[str, dict]:
    """Create one observation per nutrient; omitted/None means unknown, zero is known."""
    result = {}
    for key in NUTRIENT_KEYS:
        value = values.get(key if key != "calories" else "calories", None)
        # Catalog snapshots use calories_kcal while diary snapshots use calories.
        if key == "calories" and "calories" not in values:
            value = values.get("calories_kcal")
        if value is None:
            result[key] = _blank(unknown=1)
        else:
            number = _number(value)
            result[key] = {"known_total": number, "known_count": 1,
                           "unknown_count": 0, "unverified_count": 0, "value": number}
    return result


def from_per_100g_snapshot(values: Mapping[str, object], grams: object) -> dict[str, dict]:
    """Scale one authoritative nullable per-100 g observation to a diary portion."""
    return round_like_diary(scale(from_explicit_values(values), _number(grams) / 100.0))


def unverified(recorded_values: Mapping[str, object] | None = None) -> dict[str, dict]:
    """Fail-closed representation for a legacy or malformed stored record."""
    return {key: _blank(unverified=1) for key in NUTRIENT_KEYS}


def aggregate(items: Iterable[Mapping[str, Mapping[str, object]]]) -> dict[str, dict]:
    result = empty()
    for item in items:
        checked = validate(item)
        for key in NUTRIENT_KEYS:
            source, target = checked[key], result[key]
            for count in ("known_count", "unknown_count", "unverified_count"):
                target[count] += source[count]
                if target[count] > MAX_OBSERVATIONS:
                    raise ValueError("too many nutrient observations")
            if source["known_total"] is not None:
                target["known_total"] = (target["known_total"] or 0.0) + source["known_total"]
    return _with_values(result)


def scale(knowledge: Mapping[str, Mapping[str, object]], factor: object) -> dict[str, dict]:
    multiplier = _number(factor)
    checked = validate(knowledge, allow_empty=True)
    result = {}
    for key, fact in checked.items():
        result[key] = dict(fact)
        if fact["known_total"] is not None:
            result[key]["known_total"] = fact["known_total"] * multiplier
    return _with_values(result)


def compatibility_subtotals(knowledge: Mapping[str, Mapping[str, object]]) -> dict[str, float]:
    checked = validate(knowledge, allow_empty=True)
    return {key: (fact["known_total"] if fact["known_total"] is not None else 0)
            for key, fact in checked.items()}


def round_like_diary(knowledge: Mapping[str, Mapping[str, object]]) -> dict[str, dict]:
    """Apply existing diary precision once, after raw contributions are summed."""
    result = validate(knowledge, allow_empty=True)
    for key, fact in result.items():
        if fact["known_total"] is not None:
            fact["known_total"] = round(fact["known_total"], 0 if key == "calories" else 1)
    return _with_values(result)


def _with_values(knowledge: dict[str, dict]) -> dict[str, dict]:
    for fact in knowledge.values():
        complete = fact["known_count"] > 0 and fact["unknown_count"] == 0 and fact["unverified_count"] == 0
        fact["value"] = fact["known_total"] if complete else None
    return knowledge


def validate(value: Mapping[str, Mapping[str, object]], *, allow_empty: bool = False) -> dict[str, dict]:
    if not isinstance(value, Mapping) or set(value) != set(NUTRIENT_KEYS):
        raise ValueError("nutrient knowledge must contain exactly the eight nutrient keys")
    result: dict[str, dict] = {}
    for key in NUTRIENT_KEYS:
        fact = value[key]
        if not isinstance(fact, Mapping) or set(fact) != {"known_total", "known_count", "unknown_count", "unverified_count", "value"}:
            raise ValueError("invalid nutrient knowledge fact")
        counts = []
        for name in ("known_count", "unknown_count", "unverified_count"):
            count = fact[name]
            if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_OBSERVATIONS:
                raise ValueError("invalid nutrient observation count")
            counts.append(count)
        if not allow_empty and sum(counts) == 0:
            raise ValueError("stored nutrient knowledge must contain observations")
        total = fact["known_total"]
        if total is not None:
            total = _number(total)
        if (counts[0] == 0) != (total is None):
            raise ValueError("known total and known count disagree")
        expected = total if counts[0] > 0 and counts[1] == counts[2] == 0 else None
        supplied = fact["value"]
        if supplied is not None:
            supplied = _number(supplied)
        if supplied != expected:
            raise ValueError("complete nutrient value disagrees with coverage")
        result[key] = {"known_total": total, "known_count": counts[0],
                       "unknown_count": counts[1], "unverified_count": counts[2],
                       "value": expected}
    return result


def _validate_identity(kind: str, key: object) -> str:
    text = str(key)
    if kind not in KINDS:
        raise ValueError("invalid nutrition knowledge entity kind")
    if kind in ("entry", "meal_template_item") and (not text.isdigit() or int(text) <= 0):
        raise ValueError("entry and template keys must be positive integer strings")
    if kind == "day_summary" and not _ISO_DATE.fullmatch(text):
        raise ValueError("day summary key must be an ISO date")
    return text


def encode(knowledge: Mapping[str, Mapping[str, object]]) -> str:
    payload = json.dumps({"version": 1, "nutrients": validate(knowledge)},
                         sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(payload) > MAX_JSON_LENGTH:
        raise ValueError("nutrient knowledge exceeds storage bound")
    return payload


def decode(raw: object) -> dict[str, dict]:
    if not isinstance(raw, str) or not 2 <= len(raw) <= MAX_JSON_LENGTH:
        raise ValueError("invalid nutrient knowledge payload")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"version", "nutrients"} or data["version"] != 1:
        raise ValueError("unsupported nutrient knowledge payload")
    return validate(data["nutrients"])


def store(conn: sqlite3.Connection, kind: str, key: object,
          knowledge: Mapping[str, Mapping[str, object]]) -> None:
    """Write knowledge in the caller's transaction, beside its owning record."""
    entity_key = _validate_identity(kind, key)
    conn.execute("INSERT INTO nutrition_knowledge(entity_kind,entity_key,knowledge_json) VALUES (?,?,?) "
                 "ON CONFLICT(entity_kind,entity_key) DO UPDATE SET knowledge_json=excluded.knowledge_json",
                 (kind, entity_key, encode(knowledge)))


def load(conn: sqlite3.Connection, kind: str, key: object, *,
         recorded_values: Mapping[str, object] | None = None) -> dict[str, dict]:
    """Read without side effects; absent or malformed metadata fails closed."""
    entity_key = _validate_identity(kind, key)
    try:
        row = conn.execute("SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind=? AND entity_key=?",
                           (kind, entity_key)).fetchone()
        if row is None:
            return unverified(recorded_values)
        return decode(row[0])
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error).lower():
            raise
        return unverified(recorded_values)
    except (json.JSONDecodeError, TypeError, ValueError, KeyError):
        return unverified(recorded_values)


def snapshot(conn: sqlite3.Connection, kind: str, key: object, *,
             recorded_values: Mapping[str, object] | None = None) -> str:
    return encode(load(conn, kind, key, recorded_values=recorded_values))


def restore_snapshot(conn: sqlite3.Connection, kind: str, key: object, raw: str) -> None:
    store(conn, kind, key, decode(raw))


def clone(conn: sqlite3.Connection, source_kind: str, source_key: object,
          target_kind: str, target_key: object, *,
          recorded_values: Mapping[str, object] | None = None) -> None:
    store(conn, target_kind, target_key,
          load(conn, source_kind, source_key, recorded_values=recorded_values))
