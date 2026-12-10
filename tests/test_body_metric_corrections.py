from __future__ import annotations

import ast
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException

from app.db_schema import SCHEMA


def connection(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def seed(conn: sqlite3.Connection, *, revision: int = 2) -> tuple[int, dict]:
    conn.execute(
        """INSERT INTO body_metrics(id,date,weight_kg,body_fat_pct,waist_cm,notes,created_at)
        VALUES (41,'2026-09-11',81.2,14.1,NULL,'synthetic <note>','2026-09-11 12:34:56')"""
    )
    conn.execute(
        "INSERT INTO body_metric_revisions(metric_id,revision,created_at,updated_at) VALUES (41,?,'2026-09-11 12:35:00','2026-09-11 12:36:00')",
        (revision,),
    )
    conn.execute(
        """INSERT INTO body_metric_operations
        (idempotency_key,request_fingerprint,operation_kind,target_metric_id,result_metric_id,result_revision,protocol,created_at)
        VALUES ('existing-create-key','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','create',NULL,41,0,'body-metric-operation-v1','2026-09-11 12:35:00')"""
    )
    conn.commit()
    return 41, dict(conn.execute("SELECT * FROM body_metrics WHERE id=41").fetchone())


def commit(edits, conn, metric_id, review, action, key, *, now):
    body = edits.CommitCorrection(
        action=action,
        expected_revision=review["revision"],
        review_fingerprint=review["review_fingerprint"],
        idempotency_key=key,
    )
    return edits.commit_correction(conn, metric_id, body, now=lambda: now)


def counts(conn):
    return tuple(
        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "body_metrics",
            "body_metric_revisions",
            "body_metric_tombstones",
            "body_metric_corrections",
            "body_metric_correction_operations",
            "body_metric_operations",
        )
    )


def test_preview_is_deterministic_complete_and_read_only():
    from app import body_metric_corrections as edits

    conn = connection()
    metric_id, original = seed(conn)
    before = counts(conn), conn.total_changes
    first = edits.preview_correction(conn, metric_id, "delete", now=lambda: 1000.0)
    second = edits.preview_correction(conn, metric_id, "delete", now=lambda: 9999.0)
    assert first == second
    assert first == {
        "action": "delete",
        "metric_id": metric_id,
        "revision": 2,
        "body_metric": original | {"revision": 2},
        "review_fingerprint": first["review_fingerprint"],
    }
    assert len(first["review_fingerprint"]) == 64
    assert (counts(conn), conn.total_changes) == before


def test_delete_restore_exact_boundary_replay_and_append_only():
    from app import body_metric_corrections as edits

    conn = connection()
    metric_id, original = seed(conn)
    legacy_receipts = conn.execute("SELECT * FROM body_metric_operations").fetchall()
    delete_review = edits.preview_correction(conn, metric_id, "delete")
    deleted = commit(edits, conn, metric_id, delete_review, "delete", "delete-key-0001", now=1000.0)
    assert deleted["state"] == "deleted"
    assert deleted["revision"] == 3
    assert deleted["deleted_at"] == 1000.0
    assert deleted["undo_expires_at"] == 1600.0
    assert deleted["duplicate"] is False
    assert conn.execute("SELECT * FROM body_metrics WHERE id=?", (metric_id,)).fetchone() is None
    assert counts(conn) == (0, 1, 1, 1, 1, 1)
    assert conn.execute("SELECT * FROM body_metric_operations").fetchall() == legacy_receipts

    replay = commit(edits, conn, metric_id, delete_review, "delete", "delete-key-0001", now=5000.0)
    assert replay["operation_id"] == deleted["operation_id"]
    assert replay["duplicate"] is True
    assert counts(conn) == (0, 1, 1, 1, 1, 1)

    restore_review = edits.preview_correction(conn, metric_id, "restore", now=lambda: 1599.999)
    restored = commit(edits, conn, metric_id, restore_review, "restore", "restore-key-001", now=1599.999)
    assert restored["state"] == "present" and restored["revision"] == 4
    assert dict(conn.execute("SELECT * FROM body_metrics WHERE id=?", (metric_id,)).fetchone()) == original
    assert counts(conn) == (1, 1, 1, 2, 2, 1)
    assert conn.execute("SELECT COUNT(*) FROM body_metric_tombstones WHERE metric_id=?", (metric_id,)).fetchone()[0] == 1

    for sql in (
        "UPDATE body_metric_tombstones SET revision=99",
        "DELETE FROM body_metric_tombstones",
        "UPDATE body_metric_corrections SET action='restore'",
        "DELETE FROM body_metric_corrections",
        "UPDATE body_metric_correction_operations SET action='restore'",
        "DELETE FROM body_metric_correction_operations",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
        conn.rollback()


def test_restore_at_deadline_is_410_and_zero_writes():
    from app import body_metric_corrections as edits

    conn = connection()
    metric_id, _ = seed(conn)
    review = edits.preview_correction(conn, metric_id, "delete")
    commit(edits, conn, metric_id, review, "delete", "deadline-delete", now=1000.0)
    restore = edits.preview_correction(conn, metric_id, "restore", now=lambda: 1599.999)
    before = counts(conn), conn.total_changes
    with pytest.raises(HTTPException) as exc:
        commit(edits, conn, metric_id, restore, "restore", "deadline-restore", now=1600.0)
    assert exc.value.status_code == 410
    assert (counts(conn), conn.total_changes) == before


def test_stale_review_changed_key_and_failure_rollback():
    from app import body_metric_corrections as edits

    conn = connection()
    metric_id, original = seed(conn)
    review = edits.preview_correction(conn, metric_id, "delete")
    conn.execute("UPDATE body_metrics SET notes='newer'")
    conn.execute("UPDATE body_metric_revisions SET revision=3")
    conn.commit()
    before = counts(conn), dict(conn.execute("SELECT * FROM body_metrics").fetchone())
    with pytest.raises(HTTPException) as exc:
        commit(edits, conn, metric_id, review, "delete", "stale-delete-key", now=1000)
    assert exc.value.status_code == 409
    assert (counts(conn), dict(conn.execute("SELECT * FROM body_metrics").fetchone())) == before

    fresh = edits.preview_correction(conn, metric_id, "delete")
    deleted = commit(edits, conn, metric_id, fresh, "delete", "reuse-key-0001", now=1000)
    changed = edits.CommitCorrection(
        action="restore", expected_revision=deleted["revision"],
        review_fingerprint="b" * 64, idempotency_key="reuse-key-0001",
    )
    snapshot = counts(conn)
    with pytest.raises(HTTPException) as exc:
        edits.commit_correction(conn, metric_id, changed, now=lambda: 1001)
    assert exc.value.status_code == 409 and counts(conn) == snapshot

    conn2 = connection()
    metric_id, original = seed(conn2)
    review = edits.preview_correction(conn2, metric_id, "delete")
    with pytest.raises(RuntimeError, match="injected"):
        edits.commit_correction(
            conn2,
            metric_id,
            edits.CommitCorrection(action="delete", expected_revision=2, review_fingerprint=review["review_fingerprint"], idempotency_key="rollback-key-01"),
            now=lambda: 1000,
            before_receipt=lambda: (_ for _ in ()).throw(RuntimeError("injected")),
        )
    assert dict(conn2.execute("SELECT * FROM body_metrics").fetchone()) == original
    assert counts(conn2) == (1, 1, 0, 0, 0, 1)

    delete_review = edits.preview_correction(conn2, metric_id, "delete")
    commit(edits, conn2, metric_id, delete_review, "delete", "restore-rollback-delete", now=1000)
    restore_review = edits.preview_correction(conn2, metric_id, "restore")
    before_restore = counts(conn2)
    with pytest.raises(RuntimeError, match="injected restore"):
        edits.commit_correction(
            conn2,
            metric_id,
            edits.CommitCorrection(
                action="restore",
                expected_revision=restore_review["revision"],
                review_fingerprint=restore_review["review_fingerprint"],
                idempotency_key="restore-rollback-key",
            ),
            now=lambda: 1001,
            before_receipt=lambda: (_ for _ in ()).throw(RuntimeError("injected restore")),
        )
    assert conn2.execute("SELECT 1 FROM body_metrics WHERE id=?", (metric_id,)).fetchone() is None
    assert counts(conn2) == before_restore


def test_concurrent_delete_delete_serializes(tmp_path):
    from app import body_metric_corrections as edits

    path = str(tmp_path / "body-delete-race.db")
    setup = connection(path)
    metric_id, _ = seed(setup)
    review = edits.preview_correction(setup, metric_id, "delete")
    setup.close()
    barrier = Barrier(2)

    def run(index):
        conn = connection(path)
        body = edits.CommitCorrection(action="delete", expected_revision=2, review_fingerprint=review["review_fingerprint"], idempotency_key=f"race-delete-{index}")
        barrier.wait(timeout=5)
        try:
            return edits.commit_correction(conn, metric_id, body, now=lambda: 1000)
        except HTTPException as exc:
            return exc.status_code
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, range(2)))
    assert sum(isinstance(item, dict) for item in results) == 1 and 409 in results
    conn = connection(path)
    assert counts(conn) == (0, 1, 1, 1, 1, 1)


def test_concurrent_stale_delete_and_restore_allow_one_transition(tmp_path):
    from app import body_metric_corrections as edits

    path = str(tmp_path / "body-delete-restore-race.db")
    setup = connection(path)
    metric_id, _ = seed(setup)
    stale_delete_review = edits.preview_correction(setup, metric_id, "delete")
    deleted = commit(
        edits, setup, metric_id, stale_delete_review, "delete", "race-setup-delete", now=1000
    )
    restore_review = edits.preview_correction(setup, metric_id, "restore")
    setup.close()
    barrier = Barrier(2)

    def run(action):
        conn = connection(path)
        review = restore_review if action == "restore" else stale_delete_review
        body = edits.CommitCorrection(
            action=action,
            expected_revision=review["revision"],
            review_fingerprint=review["review_fingerprint"],
            idempotency_key=f"race-{action}-key",
        )
        barrier.wait(timeout=5)
        try:
            return edits.commit_correction(conn, metric_id, body, now=lambda: 1001)
        except HTTPException as exc:
            return exc.status_code
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ("delete", "restore")))
    assert sum(isinstance(item, dict) for item in results) == 1
    assert 409 in results
    restored = next(item for item in results if isinstance(item, dict))
    assert restored["action"] == "restore" and restored["revision"] == deleted["revision"] + 1
    conn = connection(path)
    assert counts(conn) == (1, 1, 1, 2, 2, 1)


def test_additive_exact_v100_schema_twice_preserves_rows_and_receipts():
    source = subprocess.check_output(
        ["git", "show", "d60ede08d4c521943f348d75e5af874e32c53dce:app/db_schema.py"], text=True
    )
    old_schema = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "SCHEMA" for target in node.targets)
    )
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(old_schema)
    metric_id, _ = seed(conn)
    conn.execute(
        """INSERT INTO body_metrics(id,date,weight_kg,body_fat_pct,waist_cm,notes,created_at)
        VALUES (42,'2026-09-12',80.9,NULL,82.0,'legacy without revision','2026-09-12 07:00:00')"""
    )
    conn.commit()
    before = {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
        for table in ("body_metrics", "body_metric_revisions", "body_metric_operations")
    }
    conn.executescript(SCHEMA)
    conn.executescript(SCHEMA)
    assert {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
        for table in before
    } == before
    assert all(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0 for table in (
        "body_metric_tombstones", "body_metric_corrections", "body_metric_correction_operations"
    ))
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert metric_id == 41

    from app import body_metric_corrections as edits

    legacy_review = edits.preview_correction(conn, 42, "delete")
    assert legacy_review["revision"] == 0
    legacy_result = commit(
        edits, conn, 42, legacy_review, "delete", "legacy-first-delete", now=1000
    )
    assert legacy_result["revision"] == 1
    assert conn.execute(
        "SELECT revision FROM body_metric_revisions WHERE metric_id=42"
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT revision FROM body_metric_revisions WHERE metric_id=41"
    ).fetchone()[0] == 2


def test_restore_review_rejects_mixed_version_revision_drift_without_writes(tmp_path):
    path = tmp_path / "mixed-version.db"
    conn = connection(path)
    metric_id, _ = seed(conn)
    from app import body_metric_corrections as edits

    deleted = commit(
        edits, conn, metric_id, edits.preview_correction(conn, metric_id, "delete"),
        "delete", "mixed-delete", now=1000,
    )
    commit(
        edits, conn, metric_id, edits.preview_correction(conn, metric_id, "restore"),
        "restore", "mixed-restore", now=1001,
    )
    assert deleted["revision"] > 0
    # Simulate a rolled-back v100 server performing its legacy hard delete.
    conn.execute("DELETE FROM body_metrics WHERE id = ?", (metric_id,))
    conn.commit()
    before = counts(conn)

    with pytest.raises(HTTPException) as exc:
        edits.preview_correction(conn, metric_id, "restore", now=lambda: 1002)

    assert exc.value.status_code == 409
    assert counts(conn) == before
