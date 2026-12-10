"""Frozen recommendation snapshots and inert decisions (issue #29, #50 Release 1).

This is the storage contract for the coaching loop's memory:

    observation → recommendation → decision

A stored recommendation is **inert memory, not a command**. Nothing here (and
nothing that calls it) applies a proposal, changes a goal/template/plan, or
evaluates an outcome; `action → outcome → evaluation` is deliberately deferred.

Design invariants (mirroring ``coaching_profile.py`` and ``readiness.py``):

- Pure and side-effect free. Every value is passed in; nothing connects, writes,
  or requires a schema.
- Application validation is authoritative for JSON shape. The table CHECK
  constraints bound size/enums, but SQLite is never asked to parse JSON.
- Snapshots are frozen: a revision is validated once on the way in, serialized
  canonically, and re-validated on the way out. Anything malformed — a truncated
  write, a hand-edited row, a wrong schema version — fails closed to *no
  recommendation* rather than to a plausible-looking one.
- Missing is explicitly unknown, never zero and never failure. Zero stays a real
  measurement wherever the signal permits zero.
- Machine codes only. Free text is confined to bounded, purpose-named summary /
  rationale / reason fields, so a readiness pain note or a coaching-profile
  caution note cannot be copied into evidence.
"""

from __future__ import annotations

import json
import math
import re
from datetime import date

# --------------------------------------------------------------------------- #
# Controlled vocabularies and bounds (mirrored by the table CHECK constraints)
# --------------------------------------------------------------------------- #

DOMAINS = ("training", "nutrition", "recovery", "body_composition", "general")
DECISIONS = ("accept", "modify", "reject", "keep", "discuss")
EVIDENCE_STATUSES = ("known", "unknown", "conflict")
EVIDENCE_SOURCE_TYPES = (
    "coaching_profile_revision",
    "readiness_revision",
    "nutrition_entries",
    "nutrition_day_manual",
    "workouts",
    "body_metrics",
    "derived",
)
FRESHNESS_STATES = ("current", "stale", "unknown")
CONFIDENCE_LEVELS = ("low", "medium", "high")

# The server fixes these; a client can never name its own producer/source.
PRODUCER_TYPE = "health_os_rule"
DECISION_SOURCE = "user"
CONTENT_SCHEMA_VERSION = 1
SCHEMA_VERSION = 1

REQUEST_ID_PATTERN = r"^[A-Za-z0-9._-]{8,200}$"
MIN_REQUEST_ID_LENGTH = 8
MAX_REQUEST_ID_LENGTH = 200

# Stable machine codes: no whitespace, so free text cannot pose as a signal.
_MACHINE_CODE = re.compile(r"^[a-z0-9_]{1,80}$")
_UNIT_CODE = re.compile(r"^[A-Za-z0-9_%/.-]{1,40}$")
# A scalar evidence value may be a short code/date-like token — never prose.
_SCALAR_TEXT = re.compile(r"^[A-Za-z0-9_%/.:+-]{1,80}$")

MAX_SUMMARY_LENGTH = 500
MAX_RATIONALE_LENGTH = 1000
MAX_REASON_LENGTH = 500
MAX_CONFIDENCE_REASON_LENGTH = 300
MAX_TRADEOFFS = 10
MAX_TRADEOFF_LENGTH = 300
MAX_CODE_LIST_ITEMS = 50
MAX_EVIDENCE_ITEMS = 50
MAX_OBSERVATION_JSON_LENGTH = 20_000
MAX_RECOMMENDATION_JSON_LENGTH = 10_000
MAX_EVIDENCE_JSON_LENGTH = 50_000
MAX_POLICY_ID_LENGTH = 100
MAX_POLICY_VERSION_LENGTH = 50

OBSERVATION_FIELDS = ("schema_version", "window", "summary", "known", "unknown", "conflicts")
OBSERVATION_CODE_LISTS = ("known", "unknown", "conflicts")
RECOMMENDATION_FIELDS = (
    "schema_version", "code", "summary", "rationale", "tradeoffs", "confidence", "requires_review",
)
# Required = semantically load-bearing. The rest are optional only because
# ``null`` is their sole alternative meaning, and the canonical form always
# writes all eleven keys back out.
EVIDENCE_REQUIRED_FIELDS = ("signal", "status", "source_type", "freshness")
EVIDENCE_OPTIONAL_FIELDS = (
    "value", "unit", "observed_on", "window_start", "window_end", "source_revision_id", "derivation",
)
EVIDENCE_FIELDS = EVIDENCE_REQUIRED_FIELDS + EVIDENCE_OPTIONAL_FIELDS

PROVENANCE = (
    "Frozen Health OS recommendation snapshots; decisions are recorded feedback and apply nothing."
)


# --------------------------------------------------------------------------- #
# Canonical serialization
# --------------------------------------------------------------------------- #

def canonical_json(value) -> str:
    """Stable key ordering, compact separators, and no non-finite numbers.

    Two structurally equal snapshots must produce byte-identical text so an
    exact replay can be recognized by comparing stored strings.
    """
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _reject_json_constant(name: str):
    raise ValueError(f"stored JSON contains the non-finite constant {name}")


def _load_stored_json(raw, label: str):
    """Decode a stored JSON column strictly; ``NaN``/``Infinity`` fail closed."""
    if not isinstance(raw, str):
        raise ValueError(f"stored {label} is not text")
    return json.loads(raw, parse_constant=_reject_json_constant)


# --------------------------------------------------------------------------- #
# Bounded primitive validators (every failure is a ValueError → HTTP 422)
# --------------------------------------------------------------------------- #

def _fields(value, label: str, *, required=(), optional=()) -> dict:
    """Reject non-objects, unsupported extra fields, and missing required ones."""
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    extra = sorted(set(value) - set(required) - set(optional))
    if extra:
        raise ValueError(f"{label} has unsupported fields: {', '.join(extra)}")
    missing = sorted(set(required) - set(value))
    if missing:
        raise ValueError(f"{label} is missing required fields: {', '.join(missing)}")
    return value


def _schema_version(raw, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw != SCHEMA_VERSION:
        raise ValueError(f"{label}.schema_version must be {SCHEMA_VERSION}")
    return SCHEMA_VERSION


def _text(raw, label: str, *, max_length: int, allow_blank: bool = False) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{label} must be a string")
    text = raw.strip()
    if not text and not allow_blank:
        raise ValueError(f"{label} must not be blank")
    if len(text) > max_length:
        raise ValueError(f"{label} must be at most {max_length} characters")
    return text


def _machine_code(raw, label: str) -> str:
    if not isinstance(raw, str) or not _MACHINE_CODE.fullmatch(raw):
        raise ValueError(f"{label} must be a lowercase machine code matching [a-z0-9_]{{1,80}}")
    return raw


def _enum(raw, allowed, label: str) -> str:
    if not isinstance(raw, str) or raw not in allowed:
        raise ValueError(f"{label} must be one of: {', '.join(allowed)}")
    return raw


def _as_of_date(as_of) -> date:
    if isinstance(as_of, date):
        return as_of
    return date.fromisoformat(str(as_of))


def _iso_date(raw, label: str, *, not_after: date | None = None) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{label} must be an ISO date string")
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD)") from None
    if parsed.isoformat() != raw:
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD)")
    if not_after is not None and parsed > not_after:
        raise ValueError(f"{label} must not be later than the recommendation's as-of date")
    return parsed.isoformat()


def _positive_id(raw, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError(f"{label} must be a positive integer")
    return raw


def _code_list(raw, label: str) -> list[str]:
    """A stable, deduplicated, bounded list of machine codes (first mention wins)."""
    if not isinstance(raw, list):
        raise ValueError(f"{label} must be a list of machine codes")
    if len(raw) > MAX_CODE_LIST_ITEMS:
        raise ValueError(f"{label} must have at most {MAX_CODE_LIST_ITEMS} items")
    codes: list[str] = []
    for item in raw:
        code = _machine_code(item, f"{label} item")
        if code not in codes:
            codes.append(code)
    return codes


# --------------------------------------------------------------------------- #
# Frozen snapshot validators
# --------------------------------------------------------------------------- #

def normalize_observation(value, *, as_of) -> dict:
    """What was observed, bounded by the recommendation's own as-of date."""
    limit = _as_of_date(as_of)
    data = _fields(value, "observation", required=OBSERVATION_FIELDS)
    window = _fields(data["window"], "observation.window", required=("start", "end"))
    start = _iso_date(window["start"], "observation.window.start", not_after=limit)
    end = _iso_date(window["end"], "observation.window.end", not_after=limit)
    if start > end:
        raise ValueError("observation.window.start must not be later than observation.window.end")
    lists = {name: _code_list(data[name], f"observation.{name}") for name in OBSERVATION_CODE_LISTS}
    # A signal cannot be simultaneously known and unknown; overlap would let a
    # snapshot claim more certainty than it has.
    origin: dict[str, str] = {}
    for name in OBSERVATION_CODE_LISTS:
        for code in lists[name]:
            if code in origin:
                raise ValueError(
                    f"observation code '{code}' appears in both {origin[code]} and {name}"
                )
            origin[code] = name
    return {
        "schema_version": _schema_version(data["schema_version"], "observation"),
        "window": {"start": start, "end": end},
        "summary": _text(data["summary"], "observation.summary", max_length=MAX_SUMMARY_LENGTH),
        **lists,
    }


def normalize_recommendation(value) -> dict:
    """The proposal itself: bounded prose plus a stable code. Never executable."""
    data = _fields(value, "recommendation", required=RECOMMENDATION_FIELDS)
    tradeoffs_raw = data["tradeoffs"]
    if not isinstance(tradeoffs_raw, list):
        raise ValueError("recommendation.tradeoffs must be a list")
    if len(tradeoffs_raw) > MAX_TRADEOFFS:
        raise ValueError(f"recommendation.tradeoffs must have at most {MAX_TRADEOFFS} items")
    confidence = _fields(
        data["confidence"], "recommendation.confidence", required=("level", "reason")
    )
    if data["requires_review"] is not True:
        raise ValueError("recommendation.requires_review must be true; nothing is pre-approved")
    return {
        "schema_version": _schema_version(data["schema_version"], "recommendation"),
        "code": _machine_code(data["code"], "recommendation.code"),
        "summary": _text(data["summary"], "recommendation.summary", max_length=MAX_SUMMARY_LENGTH),
        "rationale": _text(
            data["rationale"], "recommendation.rationale",
            max_length=MAX_RATIONALE_LENGTH, allow_blank=True,
        ),
        "tradeoffs": [
            _text(item, "recommendation.tradeoffs item", max_length=MAX_TRADEOFF_LENGTH)
            for item in tradeoffs_raw
        ],
        "confidence": {
            "level": _enum(confidence["level"], CONFIDENCE_LEVELS, "recommendation.confidence.level"),
            "reason": _text(
                confidence["reason"], "recommendation.confidence.reason",
                max_length=MAX_CONFIDENCE_REASON_LENGTH,
            ),
        },
        "requires_review": True,
    }


def _evidence_value(raw, label: str):
    """A JSON scalar only: no nested payloads, no non-finite numbers, no prose."""
    if raw is None or isinstance(raw, bool) or isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise ValueError(f"{label} must be a finite number")
        return raw
    if isinstance(raw, str):
        if not _SCALAR_TEXT.fullmatch(raw):
            raise ValueError(f"{label} must be a short code-like scalar, not free text")
        return raw
    raise ValueError(f"{label} must be a JSON scalar, not a nested source payload")


def normalize_evidence(value, *, as_of) -> list[dict]:
    """Per-signal provenance. Source ids are references, never foreign keys."""
    limit = _as_of_date(as_of)
    if not isinstance(value, list):
        raise ValueError("evidence must be a list")
    if len(value) > MAX_EVIDENCE_ITEMS:
        raise ValueError(f"evidence must have at most {MAX_EVIDENCE_ITEMS} items")
    items: list[dict] = []
    for index, raw in enumerate(value):
        label = f"evidence[{index}]"
        data = _fields(
            raw, label, required=EVIDENCE_REQUIRED_FIELDS, optional=EVIDENCE_OPTIONAL_FIELDS
        )
        status = _enum(data["status"], EVIDENCE_STATUSES, f"{label}.status")
        item_value = _evidence_value(data.get("value"), f"{label}.value")
        if status == "unknown" and item_value is not None:
            raise ValueError(f"{label}.value must be null when the signal is unknown")
        unit = data.get("unit")
        if unit is not None and (not isinstance(unit, str) or not _UNIT_CODE.fullmatch(unit)):
            raise ValueError(f"{label}.unit must be a short unit code or null")
        dates = {}
        for name in ("observed_on", "window_start", "window_end"):
            given = data.get(name)
            dates[name] = (
                None if given is None else _iso_date(given, f"{label}.{name}", not_after=limit)
            )
        if dates["window_start"] and dates["window_end"] and dates["window_start"] > dates["window_end"]:
            raise ValueError(f"{label}.window_start must not be later than {label}.window_end")
        source_revision_id = data.get("source_revision_id")
        if source_revision_id is not None:
            source_revision_id = _positive_id(source_revision_id, f"{label}.source_revision_id")
        derivation = data.get("derivation")
        if derivation is not None:
            derivation = _machine_code(derivation, f"{label}.derivation")
        items.append({
            "signal": _machine_code(data["signal"], f"{label}.signal"),
            "status": status,
            "value": item_value,
            "unit": unit,
            **dates,
            "source_type": _enum(data["source_type"], EVIDENCE_SOURCE_TYPES, f"{label}.source_type"),
            "source_revision_id": source_revision_id,
            "freshness": _enum(data["freshness"], FRESHNESS_STATES, f"{label}.freshness"),
            "derivation": derivation,
        })
    return items


def normalize_modification(value) -> dict:
    """A user's bounded alternative: inert text, never a plan patch.

    Deliberately just a summary. No ids, targets, or mutation fields — recording
    "I'd rather do X" must not become a way to smuggle in an executable change.
    """
    data = _fields(value, "modification", required=("schema_version", "summary"))
    return {
        "schema_version": _schema_version(data["schema_version"], "modification"),
        "summary": _text(data["summary"], "modification.summary", max_length=MAX_SUMMARY_LENGTH),
    }


# --------------------------------------------------------------------------- #
# Fail-closed read normalization
# --------------------------------------------------------------------------- #

def row_to_recommendation(row) -> dict | None:
    """Map one stored revision to a normalized view, or ``None`` if unreadable.

    A revision that cannot be fully re-validated must not produce a plausible
    recommendation view: the caller reports "no recommendation" instead of
    showing partially trusted health advice.
    """
    if row is None:
        return None
    data = dict(row)
    try:
        as_of_date = _iso_date(data.get("as_of_date"), "as_of_date")
        supersedes = data.get("supersedes_recommendation_revision_id")
        if supersedes is not None:
            supersedes = _positive_id(supersedes, "supersedes_recommendation_revision_id")
        view = {
            "revision_id": _positive_id(data.get("id"), "id"),
            "request_id": data.get("request_id"),
            "supersedes_recommendation_revision_id": supersedes,
            "as_of_date": as_of_date,
            "domain": _enum(data.get("domain"), DOMAINS, "domain"),
            "observation": normalize_observation(
                _load_stored_json(data.get("observation_json"), "observation"), as_of=as_of_date
            ),
            "recommendation": normalize_recommendation(
                _load_stored_json(data.get("recommendation_json"), "recommendation")
            ),
            "evidence": normalize_evidence(
                _load_stored_json(data.get("evidence_json"), "evidence"), as_of=as_of_date
            ),
            "producer_type": _enum(data.get("producer_type"), (PRODUCER_TYPE,), "producer_type"),
            "policy_id": _text(data.get("policy_id"), "policy_id", max_length=MAX_POLICY_ID_LENGTH),
            "policy_version": _text(
                data.get("policy_version"), "policy_version", max_length=MAX_POLICY_VERSION_LENGTH
            ),
            "content_schema_version": _schema_version(
                data.get("content_schema_version"), "content"
            ),
            "created_at": data.get("created_at"),
        }
    except (TypeError, ValueError):
        return None
    return view


def build_recommendation_view(
    recommendation_row,
    *,
    superseded_by_recommendation_revision_id=None,
    decision_row=None,
    concurrency_head_decision_revision_id=None,
) -> dict:
    """The read model shared by the create, detail, and decision responses.

    A superseded revision still returns its own historical record — the
    successor is reported alongside it, never substituted for it. The decision
    head is reported from the stored row id even when the decision itself fails
    closed, so optimistic concurrency keeps working on an unreadable row.
    """
    return {
        "recommendation": row_to_recommendation(recommendation_row),
        "superseded_by_recommendation_revision_id": superseded_by_recommendation_revision_id,
        "decision": row_to_decision(decision_row),
        "concurrency_head_decision_revision_id": concurrency_head_decision_revision_id,
        "provenance": {"summary": PROVENANCE},
    }


def row_to_decision(row) -> dict | None:
    """Map one stored decision to a normalized view, or ``None`` if unreadable.

    A decision is recorded feedback. No state here means "executed", so an
    unreadable row degrades to "no decision recorded" — never to an implied
    approval.
    """
    if row is None:
        return None
    data = dict(row)
    try:
        decision = _enum(data.get("decision"), DECISIONS, "decision")
        raw_modification = data.get("modification_json")
        if decision == "modify":
            if raw_modification is None:
                raise ValueError("a 'modify' decision requires its bounded alternative")
            modification = normalize_modification(
                _load_stored_json(raw_modification, "modification")
            )
        else:
            if raw_modification is not None:
                raise ValueError(f"a '{decision}' decision must not carry a modification")
            modification = None
        supersedes = data.get("supersedes_decision_revision_id")
        if supersedes is not None:
            supersedes = _positive_id(supersedes, "supersedes_decision_revision_id")
        view = {
            "decision_revision_id": _positive_id(data.get("id"), "id"),
            "request_id": data.get("request_id"),
            "recommendation_revision_id": _positive_id(
                data.get("recommendation_revision_id"), "recommendation_revision_id"
            ),
            "supersedes_decision_revision_id": supersedes,
            "decision": decision,
            "modification": modification,
            "reason": _text(
                data.get("reason"), "reason", max_length=MAX_REASON_LENGTH, allow_blank=True
            ),
            "source": _enum(data.get("source"), (DECISION_SOURCE,), "source"),
            "created_at": data.get("created_at"),
        }
    except (TypeError, ValueError):
        return None
    return view
