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
PROTOCOL = "body-metric-correction-v1"
BODY_COLUMNS = "id, date, weight_kg, body_fat_pct, waist_cm, notes, created_at"


class CommitCorrection(BaseModel):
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


def _revision(conn: sqlite3.Connection, metric_id: int) -> int | None:
    row = conn.execute(
        "SELECT revision FROM body_metric_revisions WHERE metric_id=?", (metric_id,)
    ).fetchone()
    return int(row["revision"]) if row is not None else None


def _delete_review(conn: sqlite3.Connection, metric_id: int) -> dict:
    row = conn.execute(
        f"SELECT {BODY_COLUMNS} FROM body_metrics WHERE id=?", (metric_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Body metric not found")
    revision = _revision(conn, metric_id)
    if revision is None:
        # A pre-v100 row has no revision sidecar. It is still reviewable at the
        # same initial revision used by the create operation contract.
        revision = 0
    body_metric = dict(row) | {"revision": revision}
    reviewed = {
        "protocol": PROTOCOL,
        "action": "delete",
        "metric_id": metric_id,
        "revision": revision,
        "body_metric": body_metric,
    }
    return {
        "action": "delete",
        "metric_id": metric_id,
        "revision": revision,
        "body_metric": body_metric,
        "review_fingerprint": _hash(reviewed),
    }


def _restore_review(conn: sqlite3.Connection, metric_id: int) -> dict:
    tombstone = conn.execute(
        "SELECT snapshot_json, revision, deleted_at, undo_expires_at "
        "FROM body_metric_tombstones WHERE metric_id=? ORDER BY id DESC LIMIT 1",
        (metric_id,),
    ).fetchone()
    if tombstone is None or conn.execute(
        "SELECT 1 FROM body_metrics WHERE id=?", (metric_id,)
    ).fetchone() is not None:
        raise HTTPException(404, "Deleted body metric is not available to restore")
    durable_revision = _revision(conn, metric_id)
    if durable_revision != int(tombstone["revision"]):
        raise HTTPException(
            409,
            "Body metric deletion history changed; restore is no longer available",
        )
    snapshot = json.loads(tombstone["snapshot_json"])
    revision = int(tombstone["revision"])
    body_metric = snapshot | {"revision": revision}
    reviewed = {
        "protocol": PROTOCOL,
        "action": "restore",
        "metric_id": metric_id,
        "revision": revision,
        "body_metric": body_metric,
        "deleted_at": float(tombstone["deleted_at"]),
        "undo_expires_at": float(tombstone["undo_expires_at"]),
    }
    return {
        key: value for key, value in reviewed.items() if key != "protocol"
    } | {"review_fingerprint": _hash(reviewed)}


def preview_correction(
    conn: sqlite3.Connection,
    metric_id: int,
    action: Literal["delete", "restore"],
    *,
    now: Callable[[], float] = time.time,
) -> dict:
    """Return a deterministic review. ``now`` is accepted only for API symmetry.

    The server clock is intentionally absent from the preview fingerprint; only
    the deletion transaction fixes an Undo deadline. This function performs SQL
    reads only and is safe on a query-only connection.
    """
    del now
    return _delete_review(conn, metric_id) if action == "delete" else _restore_review(conn, metric_id)


def _request_fingerprint(metric_id: int, payload: CommitCorrection) -> str:
    return _hash(
        {
            "protocol": PROTOCOL,
            "metric_id": metric_id,
            **payload.model_dump(mode="json"),
        }
    )


def _raise(status: int, detail: str) -> None:
    raise HTTPException(status, detail)


def commit_correction(
    conn: sqlite3.Connection,
    metric_id: int,
    payload: CommitCorrection,
    *,
    now: Callable[[], float] = time.time,
    before_receipt: Callable[[], None] | None = None,
) -> dict:
    """Commit exactly one reviewed delete or restore and its durable receipt."""
    request_fingerprint = _request_fingerprint(metric_id, payload)
    try:
        conn.execute("BEGIN IMMEDIATE")
        instant = float(now())
        receipt = conn.execute(
            "SELECT request_fingerprint, result_json FROM body_metric_correction_operations "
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

        if payload.action == "delete":
            try:
                review = _delete_review(conn, metric_id)
            except HTTPException as exc:
                # A reviewed target disappearing after the lock is a stale-head
                # conflict, not an unreviewed 404. This also gives racing confirms
                # one successful transition and one stable no-write conflict.
                if exc.status_code == 404 and _revision(conn, metric_id) is not None:
                    _raise(409, "Body metric changed; review the current state")
                raise
            if payload.expected_revision != review["revision"]:
                _raise(409, "Body metric changed; review the current version before deleting")
            if payload.review_fingerprint != review["review_fingerprint"]:
                _raise(409, "Delete review no longer matches this body metric")
            snapshot = {key: value for key, value in review["body_metric"].items() if key != "revision"}
            revision = payload.expected_revision + 1
            snapshot_json = _canonical(snapshot)
            expires = instant + UNDO_SECONDS
            conn.execute("DELETE FROM body_metrics WHERE id=?", (metric_id,))
            conn.execute(
                "INSERT INTO body_metric_revisions(metric_id,revision,created_at,updated_at) "
                "VALUES (?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP) "
                "ON CONFLICT(metric_id) DO UPDATE SET revision=excluded.revision, updated_at=CURRENT_TIMESTAMP",
                (metric_id, revision),
            )
            conn.execute(
                "INSERT INTO body_metric_tombstones(metric_id,snapshot_json,revision,deleted_at,undo_expires_at) "
                "VALUES (?,?,?,?,?)",
                (metric_id, snapshot_json, revision, instant, expires),
            )
            conn.execute(
                "INSERT INTO body_metric_corrections(metric_id,revision,action,before_json,after_json,created_at_epoch) "
                "VALUES (?,?, 'delete', ?, NULL, ?)",
                (metric_id, revision, snapshot_json, instant),
            )
            restore_reviewed = {
                "protocol": PROTOCOL,
                "action": "restore",
                "metric_id": metric_id,
                "revision": revision,
                "body_metric": snapshot | {"revision": revision},
                "deleted_at": instant,
                "undo_expires_at": expires,
            }
            result = {
                "ok": True,
                "operation_id": payload.idempotency_key,
                "action": "delete",
                "metric_id": metric_id,
                "state": "deleted",
                "revision": revision,
                "deleted_at": instant,
                "undo_expires_at": expires,
                "restore_review_fingerprint": _hash(restore_reviewed),
                "server_time": instant,
                "duplicate": False,
            }
        else:
            review = _restore_review(conn, metric_id)
            if payload.expected_revision != review["revision"]:
                _raise(409, "Deleted body metric changed; review it again before restoring")
            if payload.review_fingerprint != review["review_fingerprint"]:
                _raise(409, "Restore review no longer matches this body metric")
            if instant >= float(review["undo_expires_at"]):
                _raise(410, "The 10-minute Undo window has expired")
            if conn.execute("SELECT 1 FROM body_metrics WHERE id=?", (metric_id,)).fetchone():
                _raise(409, "Body metric is already present")
            snapshot = {key: value for key, value in review["body_metric"].items() if key != "revision"}
            revision = payload.expected_revision + 1
            conn.execute(
                "INSERT INTO body_metrics(id,date,weight_kg,body_fat_pct,waist_cm,notes,created_at) "
                "VALUES (:id,:date,:weight_kg,:body_fat_pct,:waist_cm,:notes,:created_at)",
                snapshot,
            )
            conn.execute(
                "UPDATE body_metric_revisions SET revision=?, updated_at=CURRENT_TIMESTAMP WHERE metric_id=?",
                (revision, metric_id),
            )
            snapshot_json = _canonical(snapshot)
            conn.execute(
                "INSERT INTO body_metric_corrections(metric_id,revision,action,before_json,after_json,created_at_epoch) "
                "VALUES (?,?, 'restore', NULL, ?, ?)",
                (metric_id, revision, snapshot_json, instant),
            )
            result = {
                "ok": True,
                "operation_id": payload.idempotency_key,
                "action": "restore",
                "metric_id": metric_id,
                "state": "present",
                "revision": revision,
                "body_metric": snapshot | {"revision": revision},
                "server_time": instant,
                "duplicate": False,
            }

        if before_receipt is not None:
            before_receipt()
        conn.execute(
            "INSERT INTO body_metric_correction_operations"
            "(idempotency_key,request_fingerprint,metric_id,action,expected_revision,result_revision,result_json,created_at_epoch) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                payload.idempotency_key,
                request_fingerprint,
                metric_id,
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
