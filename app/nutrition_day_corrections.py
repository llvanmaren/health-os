"""Reviewed corrections of one manual daily summary and its exact raw sidecar.

Diary entries and derived aggregates are deliberately outside this module.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import nutrition_knowledge as nutrient_truth

PROTOCOL = "nutrition-day-summary-correction-v1"
UNDO_SECONDS = 600.0
MAX_SNAPSHOT_CHARS = 100_000
SUMMARY_FIELDS = {
    "date": ("text",),
    "calories": ("integer", "real", "null"),
    "protein_g": ("real", "null"),
    "carbs_g": ("real", "null"),
    "fat_g": ("real", "null"),
    "fiber_g": ("real", "null"),
    "notes": ("text", "null"),
    "updated_at": ("text", "null"),
}


class CommitNutritionDayCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["delete", "restore"]
    expected_revision: int = Field(strict=True, ge=0)
    review_fingerprint: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    idempotency_key: Annotated[
        str,
        StringConstraints(min_length=8, max_length=200, pattern=r"^[A-Za-z0-9._~-]+$"),
    ]


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _hash(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _revision(conn: sqlite3.Connection, entry_date: str) -> int | None:
    row = conn.execute(
        "SELECT revision FROM nutrition_day_revisions WHERE entry_date=?", (entry_date,)
    ).fetchone()
    return int(row["revision"]) if row is not None else None


def _no_entries(conn: sqlite3.Connection, entry_date: str) -> None:
    if conn.execute(
        "SELECT 1 FROM nutrition_entries WHERE date=? LIMIT 1", (entry_date,)
    ).fetchone():
        raise HTTPException(
            409,
            "Diary entries exist for this date. Open the diary; summary correction is unavailable.",
        )


def _snapshot(conn: sqlite3.Connection, entry_date: str) -> dict | None:
    columns = ",".join(
        f"{name},typeof({name}) AS {name}_type" for name in SUMMARY_FIELDS
    )
    row = conn.execute(
        f"SELECT {columns} FROM nutrition_days WHERE date=?", (entry_date,)
    ).fetchone()
    if row is None:
        return None
    if any(
        row[f"{name}_type"] not in allowed for name, allowed in SUMMARY_FIELDS.items()
    ) or any(
        isinstance(row[name], float) and not math.isfinite(row[name])
        for name in SUMMARY_FIELDS
    ):
        raise HTTPException(
            422,
            "Stored summary values cannot be restored exactly; deletion is unavailable.",
        )
    sidecar = conn.execute(
        "SELECT substr(CAST(knowledge_json AS BLOB),1,?) AS raw_bytes,"
        "typeof(knowledge_json) AS storage FROM nutrition_knowledge "
        "WHERE entity_kind='day_summary' AND entity_key=?",
        (MAX_SNAPSHOT_CHARS * 4 + 1, entry_date),
    ).fetchone()
    if sidecar is not None and sidecar["storage"] != "text":
        raise HTTPException(
            422,
            "Stored summary knowledge cannot be restored exactly; deletion is unavailable.",
        )
    # Fetch bytes before Python can decode SQLite TEXT. Bound the read even when
    # SQLite length(TEXT) stops at NUL. Four bytes per Unicode scalar preserves
    # the existing valid-text character allowance; canonical snapshot bounds below
    # also include the deterministic hex representation of malformed UTF-8.
    raw = None
    if sidecar is not None:
        blob = sidecar["raw_bytes"]
        if len(blob) > MAX_SNAPSHOT_CHARS * 4:
            raise HTTPException(422, "This summary is too large to delete with Undo")
        try:
            raw = blob.decode("utf-8")
        except UnicodeDecodeError:
            raw = {"encoding": "hex", "storage": "text", "hex": blob.hex()}
    # None means absent. Valid text keeps its existing API presentation, including
    # Unicode, JSON formatting and NULs; malformed bytes use a lossless tagged value.
    return {
        "summary": {name: row[name] for name in SUMMARY_FIELDS},
        "storage": {name: row[f"{name}_type"] for name in SUMMARY_FIELDS},
        "knowledge_raw": raw,
    }


def _reviewed(
    entry_date: str, action: str, revision: int, snapshot: dict, **times
) -> dict:
    try:
        knowledge = nutrient_truth.decode(snapshot["knowledge_raw"])
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        knowledge = nutrient_truth.unverified()
    return {
        "protocol": PROTOCOL,
        "action": action,
        "entry_date": entry_date,
        "revision": revision,
        **snapshot,
        "nutrient_knowledge": knowledge,
        **times,
    }


def _public(reviewed: dict) -> dict:
    return {key: value for key, value in reviewed.items() if key != "protocol"} | {
        "review_fingerprint": _hash(reviewed)
    }


def _delete_review(conn: sqlite3.Connection, entry_date: str) -> dict:
    _no_entries(conn, entry_date)
    snapshot = _snapshot(conn, entry_date)
    if snapshot is None:
        raise HTTPException(404, "Manual nutrition summary not found")
    if len(_canonical(snapshot)) > MAX_SNAPSHOT_CHARS:
        raise HTTPException(422, "This summary is too large to delete with Undo")
    return _public(
        _reviewed(entry_date, "delete", _revision(conn, entry_date) or 0, snapshot)
    )


def _restore_review(conn: sqlite3.Connection, entry_date: str) -> dict:
    _no_entries(conn, entry_date)
    if conn.execute(
        "SELECT 1 FROM nutrition_days WHERE date=?", (entry_date,)
    ).fetchone():
        raise HTTPException(
            409, "A replacement summary exists. Undo cannot replace it."
        )
    if conn.execute(
        "SELECT 1 FROM nutrition_knowledge WHERE entity_kind='day_summary' AND entity_key=?",
        (entry_date,),
    ).fetchone():
        raise HTTPException(409, "Summary knowledge changed. Undo cannot replace it.")
    tombstone = conn.execute(
        "SELECT * FROM nutrition_day_tombstones WHERE entry_date=? ORDER BY id DESC LIMIT 1",
        (entry_date,),
    ).fetchone()
    if tombstone is None:
        raise HTTPException(404, "Deleted summary is not available to restore")
    if _revision(conn, entry_date) != tombstone["revision"]:
        raise HTTPException(409, "Summary history changed; Undo is no longer available")
    return _public(
        _reviewed(
            entry_date,
            "restore",
            tombstone["revision"],
            json.loads(tombstone["snapshot_json"]),
            deleted_at=tombstone["deleted_at"],
            undo_expires_at=tombstone["undo_expires_at"],
        )
    )


def preview_correction(
    conn: sqlite3.Connection, entry_date: str, action: Literal["delete", "restore"]
) -> dict:
    """Deterministic SQL reads only; routes supply a consistent read transaction."""
    return (
        _delete_review(conn, entry_date)
        if action == "delete"
        else _restore_review(conn, entry_date)
    )


def commit_correction(
    conn: sqlite3.Connection,
    entry_date: str,
    payload: CommitNutritionDayCorrection,
    *,
    now: Callable[[], float] = time.time,
    before_receipt: Callable[[], None] | None = None,
) -> dict:
    request_fingerprint = _hash(
        {
            "protocol": PROTOCOL,
            "entry_date": entry_date,
            **payload.model_dump(mode="json"),
        }
    )
    try:
        conn.execute("BEGIN IMMEDIATE")
        receipt = conn.execute(
            "SELECT request_fingerprint,result_json FROM nutrition_day_correction_operations WHERE idempotency_key=?",
            (payload.idempotency_key,),
        ).fetchone()
        if receipt is not None:
            if receipt["request_fingerprint"] != request_fingerprint:
                raise HTTPException(
                    409, "This idempotency key was already used for different content"
                )
            # Return the original bytes through the same deterministic route
            # serializer. No mutable-state or clock validation precedes replay.
            result = json.loads(receipt["result_json"])
            conn.commit()
            return result
        instant = float(now())
        if not math.isfinite(instant):
            raise HTTPException(422, "Correction clock unavailable")
        try:
            review = preview_correction(conn, entry_date, payload.action)
        except HTTPException as exc:
            if exc.status_code == 404 and _revision(conn, entry_date) is not None:
                raise HTTPException(
                    409, "Summary changed; review the current state"
                ) from exc
            raise
        if (
            review["revision"] != payload.expected_revision
            or review["review_fingerprint"] != payload.review_fingerprint
        ):
            raise HTTPException(
                409, "Summary changed; review the current version before continuing"
            )
        snapshot = {key: review[key] for key in ("summary", "storage", "knowledge_raw")}
        snapshot_json = _canonical(snapshot)
        if payload.action == "delete":
            expires = instant + UNDO_SECONDS
            conn.execute("DELETE FROM nutrition_days WHERE date=?", (entry_date,))
            revision = _revision(conn, entry_date)
            conn.execute(
                "DELETE FROM nutrition_knowledge WHERE entity_kind='day_summary' AND entity_key=?",
                (entry_date,),
            )
            conn.execute(
                "INSERT INTO nutrition_day_tombstones(entry_date,snapshot_json,revision,deleted_at,undo_expires_at) VALUES (?,?,?,?,?)",
                (entry_date, snapshot_json, revision, instant, expires),
            )
            result = {
                "ok": True,
                "operation_id": payload.idempotency_key,
                "action": "delete",
                "entry_date": entry_date,
                "state": "deleted",
                "revision": revision,
                "deleted_at": instant,
                "undo_expires_at": expires,
                "server_time": instant,
                "restore_review_fingerprint": _hash(
                    _reviewed(
                        entry_date,
                        "restore",
                        revision,
                        snapshot,
                        deleted_at=instant,
                        undo_expires_at=expires,
                    )
                ),
            }
        else:
            if not review["deleted_at"] <= instant < review["undo_expires_at"]:
                raise HTTPException(410, "The 10-minute Undo window has expired")
            conn.execute(
                "INSERT INTO nutrition_days(date,calories,protein_g,carbs_g,fat_g,fiber_g,notes,updated_at) "
                "VALUES (:date,:calories,:protein_g,:carbs_g,:fat_g,:fiber_g,:notes,:updated_at)",
                snapshot["summary"],
            )
            revision = _revision(conn, entry_date)
            raw = snapshot["knowledge_raw"]
            if raw is not None:
                blob = (
                    raw.encode("utf-8")
                    if isinstance(raw, str)
                    else bytes.fromhex(raw["hex"])
                )
                conn.execute(
                    "INSERT INTO nutrition_knowledge(entity_kind,entity_key,knowledge_json) VALUES ('day_summary',?,CAST(? AS TEXT))",
                    (entry_date, blob),
                )
            if _snapshot(conn, entry_date) != snapshot:
                raise HTTPException(
                    409, "Summary could not be restored exactly; nothing was restored"
                )
            result = {
                "ok": True,
                "operation_id": payload.idempotency_key,
                "action": "restore",
                "entry_date": entry_date,
                "state": "present",
                "revision": revision,
                "summary": snapshot["summary"],
                "server_time": instant,
            }
        conn.execute(
            "INSERT INTO nutrition_day_corrections(entry_date,revision,action,before_json,after_json,created_at_epoch) VALUES (?,?,?,?,?,?)",
            (
                entry_date,
                revision,
                payload.action,
                snapshot_json if payload.action == "delete" else None,
                snapshot_json if payload.action == "restore" else None,
                instant,
            ),
        )
        if before_receipt is not None:
            before_receipt()
        # Canonical ordering makes first response and durable receipt replay
        # byte-identical as well as value-identical under FastAPI serialization.
        result = json.loads(_canonical(result))
        conn.execute(
            "INSERT INTO nutrition_day_correction_operations "
            "(idempotency_key,request_fingerprint,entry_date,action,expected_revision,result_revision,result_json,created_at_epoch) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                payload.idempotency_key,
                request_fingerprint,
                entry_date,
                payload.action,
                payload.expected_revision,
                revision,
                _canonical(result),
                instant,
            ),
        )
        conn.commit()
        return result
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
