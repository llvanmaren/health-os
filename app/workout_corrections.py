from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

UNDO_SECONDS = 600.0
PROTOCOL = "workout-correction-v1"
UPDATE_PROTOCOL = "workout-update-v1"
MAX_SNAPSHOT_CHARS = 500_000
# Storage classes that round-trip exactly through canonical JSON. A stored value
# outside them fails closed instead of being restored with type drift.
WORKOUT_FIELDS = {
    "id": ("integer",), "date": ("text",), "title": ("text",), "notes": ("text",),
    "created_at": ("text",),
}
SET_FIELDS = {
    "id": ("integer",), "workout_id": ("integer",), "exercise": ("text",),
    "set_index": ("integer",), "reps": ("integer",), "weight_kg": ("real", "null"),
    "rpe": ("real", "null"), "notes": ("text",),
}


class CommitWorkoutCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["delete", "restore"]
    expected_revision: int = Field(strict=True, ge=0)
    review_fingerprint: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    idempotency_key: Annotated[
        str, StringConstraints(min_length=8, max_length=200, pattern=r"^[A-Za-z0-9._~-]+$")
    ]


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _revision(conn: sqlite3.Connection, workout_id: int) -> int | None:
    row = conn.execute(
        "SELECT revision FROM workout_revisions WHERE workout_id=?", (workout_id,)
    ).fetchone()
    return int(row["revision"]) if row is not None else None


def record_created(conn: sqlite3.Connection, workout_id: int) -> None:
    """Start a new session at the revision a pre-v102 session reviews at."""
    conn.execute("INSERT INTO workout_revisions(workout_id, revision) VALUES (?, 0)", (workout_id,))


def advance_revision(conn: sqlite3.Connection, workout_id: int) -> None:
    conn.execute(
        "INSERT INTO workout_revisions(workout_id, revision) VALUES (?, 1) "
        "ON CONFLICT(workout_id) DO UPDATE SET revision = revision + 1, updated_at = CURRENT_TIMESTAMP",
        (workout_id,),
    )


def advance_exercise_revisions(conn: sqlite3.Connection, exercise: str) -> None:
    """Advance every session a global rename of ``exercise`` will rewrite.

    Call before the rename's UPDATE in the same transaction: this write takes the
    database write lock, so no concurrently added set can escape the bump.
    """
    conn.execute(
        "INSERT INTO workout_revisions(workout_id, revision) "
        "SELECT DISTINCT workout_id, 1 FROM workout_sets WHERE lower(exercise) = lower(?) "
        "ON CONFLICT(workout_id) DO UPDATE SET revision = revision + 1, updated_at = CURRENT_TIMESTAMP",
        (exercise,),
    )


def _current_workout(conn: sqlite3.Connection, workout_id: int, revision: int) -> dict:
    row = conn.execute(
        "SELECT id,date,title,notes,created_at FROM workouts WHERE id=?", (workout_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Workout not found")
    sets = conn.execute(
        "SELECT exercise,set_index,reps,weight_kg,rpe,notes FROM workout_sets "
        "WHERE workout_id=? ORDER BY set_index,id",
        (workout_id,),
    ).fetchall()
    return dict(row) | {"sets": [dict(item) for item in sets], "revision": revision}


def update_workout(
    conn: sqlite3.Connection,
    workout_id: int,
    payload: dict,
    *,
    expected_revision: int,
    idempotency_key: str,
) -> dict:
    """Replace one workout once, bound to its durable optimistic revision."""
    intent = {
        "protocol": UPDATE_PROTOCOL,
        "workout_id": workout_id,
        "expected_revision": expected_revision,
        "date": payload["date"],
        "title": payload["title"],
        "notes": payload["notes"],
        "sets": payload["sets"],
    }
    request_fingerprint = _hash(intent)
    try:
        conn.execute("BEGIN IMMEDIATE")
        receipt = conn.execute(
            "SELECT request_fingerprint,result_json FROM workout_update_operations "
            "WHERE idempotency_key=?",
            (idempotency_key,),
        ).fetchone()
        if receipt is not None:
            if receipt["request_fingerprint"] != request_fingerprint:
                _raise(409, "This idempotency key was already used for a different workout update")
            result = json.loads(receipt["result_json"])
            conn.commit()
            return result

        if conn.execute("SELECT 1 FROM workouts WHERE id=?", (workout_id,)).fetchone() is None:
            _raise(404, "Workout not found")
        current_revision = _revision(conn, workout_id)
        if current_revision is None:
            current_revision = 0
        if current_revision != expected_revision:
            _raise(409, "Workout changed; reload the current version before saving")

        conn.execute(
            "UPDATE workouts SET date=?,title=?,notes=? WHERE id=?",
            (payload["date"], payload["title"], payload["notes"], workout_id),
        )
        conn.execute("DELETE FROM workout_sets WHERE workout_id=?", (workout_id,))
        conn.executemany(
            "INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,rpe,notes) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                (
                    workout_id,
                    item["exercise"],
                    item["set_index"],
                    item["reps"],
                    item["weight_kg"],
                    item["rpe"],
                    item["notes"],
                )
                for item in payload["sets"]
            ],
        )
        revision = expected_revision + 1
        conn.execute(
            "INSERT INTO workout_revisions(workout_id,revision) VALUES (?,?) "
            "ON CONFLICT(workout_id) DO UPDATE SET revision=excluded.revision,updated_at=CURRENT_TIMESTAMP",
            (workout_id, revision),
        )
        result = {
            "ok": True,
            "id": workout_id,
            "revision": revision,
            "workout": _current_workout(conn, workout_id, revision),
        }
        conn.execute(
            "INSERT INTO workout_update_operations"
            "(idempotency_key,request_fingerprint,workout_id,expected_revision,result_revision,result_json) "
            "VALUES (?,?,?,?,?,?)",
            (
                idempotency_key,
                request_fingerprint,
                workout_id,
                expected_revision,
                revision,
                _canonical(result),
            ),
        )
        conn.commit()
        return result
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def _exact_rows(conn: sqlite3.Connection, fields: dict, table: str, where: str, workout_id: int) -> list[dict]:
    columns = ", ".join(f"{name}, typeof({name}) AS {name}_type" for name in fields)
    rows = conn.execute(
        f"SELECT {columns} FROM {table} WHERE {where} ORDER BY id", (workout_id,)
    ).fetchall()
    if any(row[f"{name}_type"] not in allowed for row in rows for name, allowed in fields.items()):
        raise HTTPException(
            422, "This workout has stored values that cannot be restored exactly; deletion is unavailable"
        )
    return [{name: row[name] for name in fields} for row in rows]


def _snapshot(conn: sqlite3.Connection, workout_id: int) -> dict | None:
    parent = _exact_rows(conn, WORKOUT_FIELDS, "workouts", "id=?", workout_id)
    if not parent:
        return None
    sets = _exact_rows(conn, SET_FIELDS, "workout_sets", "workout_id=?", workout_id)
    return {"workout": parent[0], "sets": sets}


def _delete_review(conn: sqlite3.Connection, workout_id: int) -> dict:
    snapshot = _snapshot(conn, workout_id)
    if snapshot is None:
        raise HTTPException(404, "Workout not found")
    if len(_canonical(snapshot)) > MAX_SNAPSHOT_CHARS:
        raise HTTPException(422, "This workout is too large to delete with Undo")
    revision = _revision(conn, workout_id)
    if revision is None:
        # A pre-v102 session has no revision sidecar and reviews at revision 0.
        revision = 0
    reviewed = {
        "protocol": PROTOCOL,
        "action": "delete",
        "workout_id": workout_id,
        "revision": revision,
        "workout": snapshot["workout"] | {"revision": revision},
        "sets": snapshot["sets"],
    }
    return {key: value for key, value in reviewed.items() if key != "protocol"} | {
        "review_fingerprint": _hash(reviewed)
    }


def _restore_reviewed(workout_id: int, revision: int, snapshot: dict, deleted_at: float, undo_expires_at: float) -> dict:
    return {
        "protocol": PROTOCOL,
        "action": "restore",
        "workout_id": workout_id,
        "revision": revision,
        "workout": snapshot["workout"] | {"revision": revision},
        "sets": snapshot["sets"],
        "deleted_at": deleted_at,
        "undo_expires_at": undo_expires_at,
    }


def _restore_review(conn: sqlite3.Connection, workout_id: int) -> dict:
    tombstone = conn.execute(
        "SELECT snapshot_json, revision, deleted_at, undo_expires_at "
        "FROM workout_tombstones WHERE workout_id=? ORDER BY id DESC LIMIT 1",
        (workout_id,),
    ).fetchone()
    if tombstone is None or conn.execute(
        "SELECT 1 FROM workouts WHERE id=?", (workout_id,)
    ).fetchone() is not None:
        raise HTTPException(404, "Deleted workout is not available to restore")
    revision = int(tombstone["revision"])
    if _revision(conn, workout_id) != revision:
        raise HTTPException(409, "Workout deletion history changed; restore is no longer available")
    reviewed = _restore_reviewed(
        workout_id, revision, json.loads(tombstone["snapshot_json"]),
        float(tombstone["deleted_at"]), float(tombstone["undo_expires_at"]),
    )
    return {key: value for key, value in reviewed.items() if key != "protocol"} | {
        "review_fingerprint": _hash(reviewed)
    }


def preview_correction(
    conn: sqlite3.Connection, workout_id: int, action: Literal["delete", "restore"]
) -> dict:
    """Return a deterministic review using SQL reads only (query-only safe).

    The server clock is intentionally absent from a delete fingerprint; only the
    deletion transaction fixes the Undo interval.
    """
    return _delete_review(conn, workout_id) if action == "delete" else _restore_review(conn, workout_id)


def _raise(status: int, detail: str) -> None:
    raise HTTPException(status, detail)


def commit_correction(
    conn: sqlite3.Connection,
    workout_id: int,
    payload: CommitWorkoutCorrection,
    *,
    now: Callable[[], float] = time.time,
    before_receipt: Callable[[], None] | None = None,
) -> dict:
    """Commit exactly one reviewed workout delete or restore and its durable receipt."""
    request_fingerprint = _hash(
        {"protocol": PROTOCOL, "workout_id": workout_id, **payload.model_dump(mode="json")}
    )
    try:
        conn.execute("BEGIN IMMEDIATE")
        instant = float(now())
        receipt = conn.execute(
            "SELECT request_fingerprint, result_json FROM workout_correction_operations "
            "WHERE idempotency_key=?",
            (payload.idempotency_key,),
        ).fetchone()
        if receipt is not None:
            if receipt["request_fingerprint"] != request_fingerprint:
                _raise(409, "This idempotency key was already used for a different correction")
            result = json.loads(receipt["result_json"])
            result["duplicate"] = True
            result["server_time"] = instant
            conn.commit()
            return result

        try:
            review = (
                _delete_review(conn, workout_id)
                if payload.action == "delete"
                else _restore_review(conn, workout_id)
            )
        except HTTPException as exc:
            # A reviewed target that changed state after the lock is a stale-head
            # conflict, not an unreviewed 404, so racing confirms get one
            # transition and stable no-write conflicts.
            if exc.status_code == 404 and _revision(conn, workout_id) is not None:
                _raise(409, "Workout changed; review the current state")
            raise
        if payload.expected_revision != review["revision"]:
            _raise(409, "Workout changed; review the current version before continuing")
        if payload.review_fingerprint != review["review_fingerprint"]:
            _raise(409, "Review no longer matches this workout")
        snapshot = {
            "workout": {key: value for key, value in review["workout"].items() if key != "revision"},
            "sets": review["sets"],
        }
        snapshot_json = _canonical(snapshot)
        revision = payload.expected_revision + 1

        if payload.action == "delete":
            expires = instant + UNDO_SECONDS
            conn.execute("DELETE FROM workout_sets WHERE workout_id=?", (workout_id,))
            conn.execute("DELETE FROM workouts WHERE id=?", (workout_id,))
            conn.execute(
                "INSERT INTO workout_revisions(workout_id,revision) VALUES (?,?) "
                "ON CONFLICT(workout_id) DO UPDATE SET revision=excluded.revision, updated_at=CURRENT_TIMESTAMP",
                (workout_id, revision),
            )
            conn.execute(
                "INSERT INTO workout_tombstones(workout_id,snapshot_json,revision,deleted_at,undo_expires_at) "
                "VALUES (?,?,?,?,?)",
                (workout_id, snapshot_json, revision, instant, expires),
            )
            conn.execute(
                "INSERT INTO workout_corrections(workout_id,revision,action,before_json,after_json,created_at_epoch) "
                "VALUES (?,?, 'delete', ?, NULL, ?)",
                (workout_id, revision, snapshot_json, instant),
            )
            result = {
                "ok": True,
                "operation_id": payload.idempotency_key,
                "action": "delete",
                "workout_id": workout_id,
                "state": "deleted",
                "revision": revision,
                "deleted_at": instant,
                "undo_expires_at": expires,
                "restore_review_fingerprint": _hash(
                    _restore_reviewed(workout_id, revision, snapshot, instant, expires)
                ),
                "server_time": instant,
                "duplicate": False,
            }
        else:
            # Server-authoritative Undo interval: [deleted_at, deleted_at + 600).
            if not review["deleted_at"] <= instant < review["undo_expires_at"]:
                _raise(410, "The 10-minute Undo window has expired")
            if conn.execute(
                "SELECT 1 FROM workout_sets WHERE id IN (SELECT value FROM json_each(?)) LIMIT 1",
                (json.dumps([item["id"] for item in snapshot["sets"]]),),
            ).fetchone():
                _raise(409, "Saved set history changed; restore is no longer available")
            conn.execute(
                "INSERT INTO workouts(id,date,title,notes,created_at) "
                "VALUES (:id,:date,:title,:notes,:created_at)",
                snapshot["workout"],
            )
            conn.executemany(
                "INSERT INTO workout_sets(id,workout_id,exercise,set_index,reps,weight_kg,rpe,notes) "
                "VALUES (:id,:workout_id,:exercise,:set_index,:reps,:weight_kg,:rpe,:notes)",
                snapshot["sets"],
            )
            if _snapshot(conn, workout_id) != snapshot:
                _raise(409, "Workout could not be restored exactly; nothing was restored")
            conn.execute(
                "UPDATE workout_revisions SET revision=?, updated_at=CURRENT_TIMESTAMP WHERE workout_id=?",
                (revision, workout_id),
            )
            conn.execute(
                "INSERT INTO workout_corrections(workout_id,revision,action,before_json,after_json,created_at_epoch) "
                "VALUES (?,?, 'restore', NULL, ?, ?)",
                (workout_id, revision, snapshot_json, instant),
            )
            result = {
                "ok": True,
                "operation_id": payload.idempotency_key,
                "action": "restore",
                "workout_id": workout_id,
                "state": "present",
                "revision": revision,
                "workout": snapshot["workout"] | {"revision": revision},
                "set_count": len(snapshot["sets"]),
                "server_time": instant,
                "duplicate": False,
            }

        if before_receipt is not None:
            before_receipt()
        conn.execute(
            "INSERT INTO workout_correction_operations"
            "(idempotency_key,request_fingerprint,workout_id,action,expected_revision,result_revision,result_json,created_at_epoch) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                payload.idempotency_key,
                request_fingerprint,
                workout_id,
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
