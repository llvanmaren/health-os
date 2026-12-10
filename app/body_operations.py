from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from typing import Any

PROTOCOL = "body-metric-operation-v1"


class BodyOperationError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _body_values(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "date": str(payload["date"]),
        "weight_kg": payload.get("weight_kg"),
        "body_fat_pct": payload.get("body_fat_pct"),
        "waist_cm": payload.get("waist_cm"),
        "notes": payload.get("notes", ""),
    }


def operation_fingerprint(action: str, metric_id: int | None, payload: dict[str, Any], expected_revision: int | None) -> str:
    canonical = {
        "protocol": PROTOCOL,
        "action": action,
        "method": "POST" if action == "create" else "PUT",
        "path_target": "/api/body-metrics" if metric_id is None else f"/api/body-metrics/{metric_id}",
        "metric_id": metric_id,
        "body": _body_values(payload),
        "expected_revision": expected_revision,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _current_record(conn: sqlite3.Connection, metric_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT b.id, b.date, b.weight_kg, b.body_fat_pct, b.waist_cm, b.notes, b.created_at,
               COALESCE(r.revision, 0) AS revision
        FROM body_metrics AS b
        LEFT JOIN body_metric_revisions AS r ON r.metric_id = b.id
        WHERE b.id = ?
        """,
        (metric_id,),
    ).fetchone()
    if row is None:
        return {"state": "deleted", "body_metric": None}
    return {"state": "present", "body_metric": dict(row)}


def execute_body_operation(
    conn: sqlite3.Connection,
    *,
    action: str,
    metric_id: int | None,
    payload: dict[str, Any],
    idempotency_key: str,
    expected_revision: int | None,
    before_receipt: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Resolve, mutate, revise, and receipt one body operation atomically."""
    fingerprint = operation_fingerprint(action, metric_id, payload, expected_revision)
    try:
        conn.execute("BEGIN IMMEDIATE")
        receipt = conn.execute(
            "SELECT request_fingerprint, result_metric_id, result_revision FROM body_metric_operations WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if receipt is not None:
            if receipt["request_fingerprint"] != fingerprint:
                raise BodyOperationError(409, "Idempotency key was already used for a different body operation")
            result_id = int(receipt["result_metric_id"])
            result = {
                "ok": True,
                "id": result_id,
                "revision": int(receipt["result_revision"]),
                "duplicate": True,
                "current_record": _current_record(conn, result_id),
            }
            result["body_metric"] = result["current_record"]["body_metric"]
            conn.commit()
            return result

        values = _body_values(payload)
        if action == "create":
            cur = conn.execute(
                "INSERT INTO body_metrics(date, weight_kg, body_fat_pct, waist_cm, notes) VALUES (?, ?, ?, ?, ?)",
                (values["date"], values["weight_kg"], values["body_fat_pct"], values["waist_cm"], values["notes"]),
            )
            result_id = int(cur.lastrowid)
            result_revision = 0
            conn.execute(
                "INSERT INTO body_metric_revisions(metric_id, revision) VALUES (?, 0)",
                (result_id,),
            )
        elif action == "update" and metric_id is not None:
            exists = conn.execute("SELECT 1 FROM body_metrics WHERE id = ?", (metric_id,)).fetchone()
            if exists is None:
                raise BodyOperationError(404, "Body metric not found")
            row = conn.execute("SELECT revision FROM body_metric_revisions WHERE metric_id = ?", (metric_id,)).fetchone()
            current_revision = int(row["revision"]) if row is not None else 0
            if current_revision != expected_revision:
                raise BodyOperationError(409, "Body metric changed; reload and review before saving")
            result_id = metric_id
            result_revision = current_revision + 1
            conn.execute(
                "UPDATE body_metrics SET date = ?, weight_kg = ?, body_fat_pct = ?, waist_cm = ?, notes = ? WHERE id = ?",
                (values["date"], values["weight_kg"], values["body_fat_pct"], values["waist_cm"], values["notes"], metric_id),
            )
            conn.execute(
                """
                INSERT INTO body_metric_revisions(metric_id, revision) VALUES (?, ?)
                ON CONFLICT(metric_id) DO UPDATE SET revision = excluded.revision, updated_at = CURRENT_TIMESTAMP
                """,
                (metric_id, result_revision),
            )
        else:
            raise ValueError("unsupported body operation")

        if before_receipt is not None:
            before_receipt()
        conn.execute(
            """
            INSERT INTO body_metric_operations(
                idempotency_key, request_fingerprint, operation_kind, target_metric_id,
                result_metric_id, result_revision, protocol
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (idempotency_key, fingerprint, action, metric_id, result_id, result_revision, PROTOCOL),
        )
        current = _current_record(conn, result_id)
        conn.commit()
        return {
            "ok": True,
            "id": result_id,
            "revision": result_revision,
            "duplicate": False,
            "body_metric": current["body_metric"],
            "current_record": current,
        }
    except Exception:
        conn.rollback()
        raise
