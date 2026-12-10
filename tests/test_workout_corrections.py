from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi import HTTPException

from app.db_schema import SCHEMA

ROOT = Path(__file__).resolve().parents[1]
V101_COMMIT = "8e8b97e981d14e0ddf2073e6a2b35cde3588aa4d"
PARENT_COLUMNS = ("id", "date", "title", "notes", "created_at")
SET_COLUMNS = ("id", "workout_id", "exercise", "set_index", "reps", "weight_kg", "rpe", "notes")
TABLES = (
    "workouts",
    "workout_sets",
    "workout_revisions",
    "workout_tombstones",
    "workout_corrections",
    "workout_correction_operations",
)


def connection(path: str | Path = ":memory:", schema: str = SCHEMA) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(schema)
    return conn


def seed(conn: sqlite3.Connection, *, revision: int | None = 2) -> int:
    conn.execute(
        "INSERT INTO workouts(id,date,title,notes,created_at) "
        "VALUES (51,'2026-09-12','Upper <A>','synthetic ünïcode notes','2026-09-12 06:07:08')"
    )
    conn.executemany(
        "INSERT INTO workout_sets(id,workout_id,exercise,set_index,reps,weight_kg,rpe,notes) VALUES (?,?,?,?,?,?,?,?)",
        [
            (907, 51, "Bench Press", 1, 5, 72.30000000000001, 8.5, ""),
            (903, 51, "Bench Press", 2, 0, 0.0, None, "failed rep"),
            (911, 51, "Pull-up", 1, 8, None, 0.0, "bodyweight"),
        ],
    )
    conn.execute(
        "INSERT INTO workouts(id,date,title,notes,created_at) "
        "VALUES (52,'2026-09-13','Unrelated','','2026-09-13 06:07:08')"
    )
    conn.execute(
        "INSERT INTO workout_sets(id,workout_id,exercise,set_index,reps,weight_kg,rpe,notes) "
        "VALUES (920,52,'Squat',1,3,100.0,NULL,'')"
    )
    if revision is not None:
        conn.execute(
            "INSERT INTO workout_revisions(workout_id,revision,created_at,updated_at) "
            "VALUES (51,?,'2026-09-12 06:08:00','2026-09-12 06:09:00')",
            (revision,),
        )
    conn.commit()
    return 51


def exact(conn: sqlite3.Connection, workout_id: int) -> tuple[list[tuple], list[tuple]]:
    """Storage class plus exact Python value for every parent/set column."""

    def typed(table: str, columns: tuple[str, ...], where: str) -> list[tuple]:
        select = ", ".join(f"typeof({column}), {column}" for column in columns)
        return [
            tuple(row)
            for row in conn.execute(
                f"SELECT {select} FROM {table} WHERE {where} ORDER BY id", (workout_id,)
            )
        ]

    return typed("workouts", PARENT_COLUMNS, "id=?"), typed("workout_sets", SET_COLUMNS, "workout_id=?")


def counts(conn: sqlite3.Connection) -> tuple[int, ...]:
    return tuple(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in TABLES)


def commit(wc, conn, workout_id, review, action, key, *, now, before_receipt=None):
    body = wc.CommitWorkoutCorrection(
        action=action,
        expected_revision=review["revision"],
        review_fingerprint=review["review_fingerprint"],
        idempotency_key=key,
    )
    return wc.commit_correction(
        conn, workout_id, body, now=lambda: now, before_receipt=before_receipt
    )


def raises_status(status: int, fn, *args, **kwargs) -> None:
    with pytest.raises(HTTPException) as exc:
        fn(*args, **kwargs)
    assert exc.value.status_code == status, exc.value.detail


def test_delete_review_is_deterministic_exact_fingerprinted_and_read_only():
    from app import workout_corrections as wc

    conn = connection()
    workout_id = seed(conn)
    before = counts(conn), conn.total_changes
    first = wc.preview_correction(conn, workout_id, "delete")
    second = wc.preview_correction(conn, workout_id, "delete")
    assert first == second
    assert first["action"] == "delete" and first["workout_id"] == 51 and first["revision"] == 2
    assert first["workout"] == {
        "id": 51, "date": "2026-09-12", "title": "Upper <A>",
        "notes": "synthetic ünïcode notes", "created_at": "2026-09-12 06:07:08", "revision": 2,
    }
    assert first["sets"] == [
        {"id": 903, "workout_id": 51, "exercise": "Bench Press", "set_index": 2, "reps": 0, "weight_kg": 0.0, "rpe": None, "notes": "failed rep"},
        {"id": 907, "workout_id": 51, "exercise": "Bench Press", "set_index": 1, "reps": 5, "weight_kg": 72.30000000000001, "rpe": 8.5, "notes": ""},
        {"id": 911, "workout_id": 51, "exercise": "Pull-up", "set_index": 1, "reps": 8, "weight_kg": None, "rpe": 0.0, "notes": "bodyweight"},
    ]
    reviewed = {
        "protocol": "workout-correction-v1", "action": "delete", "workout_id": 51,
        "revision": 2, "workout": first["workout"], "sets": first["sets"],
    }
    canonical = json.dumps(reviewed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert first["review_fingerprint"] == hashlib.sha256(canonical.encode()).hexdigest()
    assert (counts(conn), conn.total_changes) == before

    conn.execute("UPDATE workout_sets SET notes='changed' WHERE id=911")
    conn.commit()
    assert wc.preview_correction(conn, workout_id, "delete")["review_fingerprint"] != first["review_fingerprint"]
    raises_status(404, wc.preview_correction, conn, 999, "delete")
    raises_status(404, wc.preview_correction, conn, workout_id, "restore")


def test_delete_restore_preserves_exact_rows_replays_receipts_and_is_append_only():
    from app import workout_corrections as wc

    conn = connection()
    workout_id = seed(conn)
    original = exact(conn, workout_id)
    unrelated = exact(conn, 52)
    review = wc.preview_correction(conn, workout_id, "delete")
    deleted = commit(wc, conn, workout_id, review, "delete", "workout-delete-0001", now=1000.0)
    assert deleted == {
        "ok": True, "operation_id": "workout-delete-0001", "action": "delete",
        "workout_id": 51, "state": "deleted", "revision": 3, "deleted_at": 1000.0,
        "undo_expires_at": 1600.0, "restore_review_fingerprint": deleted["restore_review_fingerprint"],
        "server_time": 1000.0, "duplicate": False,
    }
    assert exact(conn, workout_id) == ([], [])
    assert exact(conn, 52) == unrelated
    assert counts(conn) == (1, 1, 1, 1, 1, 1)

    replay = commit(wc, conn, workout_id, review, "delete", "workout-delete-0001", now=5000.0)
    assert replay == deleted | {"duplicate": True, "server_time": 5000.0}
    assert counts(conn) == (1, 1, 1, 1, 1, 1)

    restore_review = wc.preview_correction(conn, workout_id, "restore")
    assert restore_review["review_fingerprint"] == deleted["restore_review_fingerprint"]
    assert restore_review["revision"] == 3
    assert (restore_review["deleted_at"], restore_review["undo_expires_at"]) == (1000.0, 1600.0)
    assert restore_review["workout"] == review["workout"] | {"revision": 3}
    assert restore_review["sets"] == review["sets"]

    restored = commit(wc, conn, workout_id, restore_review, "restore", "workout-restore-001", now=1599.999)
    assert restored["state"] == "present" and restored["revision"] == 4
    assert restored["workout"] == review["workout"] | {"revision": 4}
    assert restored["set_count"] == 3
    assert exact(conn, workout_id) == original
    assert counts(conn) == (2, 4, 1, 1, 2, 2)
    replay_restore = commit(wc, conn, workout_id, restore_review, "restore", "workout-restore-001", now=9999.0)
    assert replay_restore == restored | {"duplicate": True, "server_time": 9999.0}
    assert counts(conn) == (2, 4, 1, 1, 2, 2)
    assert [tuple(row) for row in conn.execute(
        "SELECT action, before_json IS NOT NULL, after_json IS NOT NULL FROM workout_corrections ORDER BY id"
    )] == [("delete", 1, 0), ("restore", 0, 1)]

    for sql in (
        "UPDATE workout_tombstones SET revision=99",
        "DELETE FROM workout_tombstones",
        "UPDATE workout_corrections SET action='restore'",
        "DELETE FROM workout_corrections",
        "UPDATE workout_correction_operations SET action='restore'",
        "DELETE FROM workout_correction_operations",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
        conn.rollback()


@pytest.mark.parametrize(
    ("restore_at", "status"),
    [(1000.0, None), (1599.999, None), (1600.0, 410), (999.999, 410), (5000.0, 410)],
)
def test_restore_window_is_exactly_deleted_at_to_600_seconds(restore_at, status):
    from app import workout_corrections as wc

    conn = connection()
    workout_id = seed(conn)
    original = exact(conn, workout_id)
    commit(wc, conn, workout_id, wc.preview_correction(conn, workout_id, "delete"), "delete", "window-delete", now=1000.0)
    review = wc.preview_correction(conn, workout_id, "restore")
    before = counts(conn), conn.total_changes
    if status is None:
        assert commit(wc, conn, workout_id, review, "restore", "window-restore", now=restore_at)["state"] == "present"
        assert exact(conn, workout_id) == original
    else:
        raises_status(status, commit, wc, conn, workout_id, review, "restore", "window-restore", now=restore_at)
        assert (counts(conn), conn.total_changes) == before
        assert exact(conn, workout_id) == ([], [])


def test_stale_conflicts_key_reuse_collisions_and_injected_failures_write_nothing():
    from app import workout_corrections as wc

    conn = connection()
    workout_id = seed(conn)
    review = wc.preview_correction(conn, workout_id, "delete")

    # A v102 writer advanced the revision: stale review is a no-write conflict.
    conn.execute("UPDATE workouts SET title='newer' WHERE id=51")
    wc.advance_revision(conn, workout_id)
    conn.commit()
    before = counts(conn), exact(conn, workout_id)
    raises_status(409, commit, wc, conn, workout_id, review, "delete", "stale-delete-key", now=1000)
    assert (counts(conn), exact(conn, workout_id)) == before

    # A rolled-back v101 writer changes content without a revision bump.
    review = wc.preview_correction(conn, workout_id, "delete")
    conn.execute("UPDATE workout_sets SET reps=6 WHERE id=907")
    conn.commit()
    before = counts(conn), exact(conn, workout_id)
    raises_status(409, commit, wc, conn, workout_id, review, "delete", "drift-delete-key", now=1000)
    assert (counts(conn), exact(conn, workout_id)) == before

    # Injected failure before the receipt rolls back every table.
    review = wc.preview_correction(conn, workout_id, "delete")
    before = counts(conn), exact(conn, workout_id)
    with pytest.raises(RuntimeError, match="injected delete"):
        commit(
            wc, conn, workout_id, review, "delete", "rollback-delete", now=1000,
            before_receipt=lambda: (_ for _ in ()).throw(RuntimeError("injected delete")),
        )
    assert (counts(conn), exact(conn, workout_id)) == before

    deleted = commit(wc, conn, workout_id, review, "delete", "reuse-key-0001", now=1000)
    changed = wc.CommitWorkoutCorrection(
        action="restore", expected_revision=deleted["revision"],
        review_fingerprint="b" * 64, idempotency_key="reuse-key-0001",
    )
    before = counts(conn), conn.total_changes
    raises_status(409, wc.commit_correction, conn, workout_id, changed, now=lambda: 1001)
    assert (counts(conn), conn.total_changes) == before

    restore_review = wc.preview_correction(conn, workout_id, "restore")
    wrong = wc.CommitWorkoutCorrection(
        action="restore", expected_revision=restore_review["revision"],
        review_fingerprint="c" * 64, idempotency_key="wrong-restore-fp",
    )
    raises_status(409, wc.commit_correction, conn, workout_id, wrong, now=lambda: 1001)
    assert (counts(conn), conn.total_changes) == before

    with pytest.raises(RuntimeError, match="injected restore"):
        commit(
            wc, conn, workout_id, restore_review, "restore", "rollback-restore", now=1001,
            before_receipt=lambda: (_ for _ in ()).throw(RuntimeError("injected restore")),
        )
    assert counts(conn) == before[0]

    # An exact set-id collision must never merge the restored session into another row.
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("INSERT INTO workout_sets(id,workout_id,exercise,set_index,reps) VALUES (903,52,'Collision',2,1)")
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")
    before = counts(conn), exact(conn, 52)
    raises_status(409, commit, wc, conn, workout_id, restore_review, "restore", "collision-restore", now=1001)
    assert (counts(conn), exact(conn, 52)) == before


def test_legacy_storage_class_drift_fails_closed_before_any_write():
    from app import workout_corrections as wc

    conn = connection()
    workout_id = seed(conn)
    conn.execute("UPDATE workout_sets SET reps='five' WHERE id=907")
    conn.commit()
    before = counts(conn), conn.total_changes
    raises_status(422, wc.preview_correction, conn, workout_id, "delete")
    forged = wc.CommitWorkoutCorrection(
        action="delete", expected_revision=2, review_fingerprint="a" * 64,
        idempotency_key="drift-legacy-type",
    )
    raises_status(422, wc.commit_correction, conn, workout_id, forged, now=lambda: 1000)
    assert (counts(conn), conn.total_changes) == before


def test_revision_helpers_cover_legacy_create_update_and_global_rename():
    from app import workout_corrections as wc

    conn = connection()
    seed(conn, revision=None)
    assert wc.preview_correction(conn, 51, "delete")["revision"] == 0
    wc.record_created(conn, 53)
    wc.advance_revision(conn, 51)
    wc.advance_revision(conn, 51)
    conn.execute(
        "INSERT INTO workout_sets(id,workout_id,exercise,set_index,reps) VALUES (930,52,'bench press',2,1)"
    )
    wc.advance_exercise_revisions(conn, "BENCH PRESS")
    conn.commit()
    assert dict(conn.execute("SELECT workout_id, revision FROM workout_revisions").fetchall()) == {
        51: 3, 52: 1, 53: 0,
    }


def _race(path, calls):
    barrier = Barrier(len(calls))

    def run(call):
        conn = connection(path)
        barrier.wait(timeout=5)
        try:
            return call(conn)
        except HTTPException as exc:
            return exc.status_code
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


def test_concurrent_confirms_allow_exactly_one_transition(tmp_path):
    from app import workout_corrections as wc

    path = tmp_path / "workout-race.db"
    setup = connection(path)
    workout_id = seed(setup)
    review = wc.preview_correction(setup, workout_id, "delete")
    setup.close()
    results = _race(path, [
        lambda conn, index=index: commit(wc, conn, workout_id, review, "delete", f"race-delete-{index}", now=1000)
        for index in range(2)
    ])
    assert sum(isinstance(item, dict) for item in results) == 1 and 409 in results
    conn = connection(path)
    assert counts(conn) == (1, 1, 1, 1, 1, 1)
    restore_review = wc.preview_correction(conn, workout_id, "restore")
    conn.close()

    results = _race(path, [
        lambda conn: commit(wc, conn, workout_id, review, "delete", "race-stale-delete", now=1001),
        lambda conn: commit(wc, conn, workout_id, restore_review, "restore", "race-restore-a", now=1001),
        lambda conn: commit(wc, conn, workout_id, restore_review, "restore", "race-restore-b", now=1001),
    ])
    assert sum(isinstance(item, dict) for item in results) == 1
    assert results.count(409) == 2
    conn = connection(path)
    assert counts(conn) == (2, 4, 1, 1, 2, 2)


def _schema_at(commit: str) -> str:
    source = subprocess.check_output(["git", "show", f"{commit}:app/db_schema.py"], cwd=ROOT, text=True)
    return next(
        ast.literal_eval(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "SCHEMA" for target in node.targets)
    )


def test_additive_migration_from_exact_v101_schema_twice_and_rollback_compatibility():
    old_schema = _schema_at(V101_COMMIT)
    assert "workout_revisions" not in old_schema
    conn = connection(schema=old_schema)
    seed(conn, revision=None)
    legacy_tables = ("workouts", "workout_sets", "body_metrics", "body_metric_revisions", "app_settings")
    before = {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")] for table in legacy_tables}
    conn.executescript(SCHEMA)
    conn.executescript(SCHEMA)
    assert {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")] for table in legacy_tables} == before
    assert counts(conn)[2:] == (0, 0, 0, 0)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    from app import workout_corrections as wc

    legacy_review = wc.preview_correction(conn, 51, "delete")
    assert legacy_review["revision"] == 0
    deleted = commit(wc, conn, 51, legacy_review, "delete", "legacy-first-delete", now=1000)
    assert deleted["revision"] == 1

    # Rolling the application back to v101 re-runs its schema; it must accept the
    # additive v102 tables and keep serving the surviving workout rows.
    conn.executescript(old_schema)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert [tuple(row) for row in conn.execute("SELECT id FROM workouts ORDER BY id")] == [(52,)]
    assert counts(conn)[3:] == (1, 1, 1)


def test_mixed_version_legacy_hard_delete_after_restore_blocks_second_restore():
    from app import workout_corrections as wc

    conn = connection()
    workout_id = seed(conn)
    commit(wc, conn, workout_id, wc.preview_correction(conn, workout_id, "delete"), "delete", "mixed-delete", now=1000)
    commit(wc, conn, workout_id, wc.preview_correction(conn, workout_id, "restore"), "restore", "mixed-restore", now=1001)
    # A rolled-back v101 server performs its legacy hard delete with no tombstone.
    conn.execute("DELETE FROM workouts WHERE id=?", (workout_id,))
    conn.commit()
    before = counts(conn), conn.total_changes
    raises_status(409, wc.preview_correction, conn, workout_id, "restore")
    assert (counts(conn), conn.total_changes) == before


def test_durable_undo_survives_process_restart_and_read_only_review(tmp_path):
    from app import workout_corrections as wc

    path = tmp_path / "restart.db"
    conn = connection(path)
    workout_id = seed(conn)
    original = exact(conn, workout_id)
    review = wc.preview_correction(conn, workout_id, "delete")
    deleted = commit(wc, conn, workout_id, review, "delete", "restart-delete-01", now=1000.0)
    conn.close()
    delete_body = json.dumps({
        "action": "delete", "expected_revision": review["revision"],
        "review_fingerprint": review["review_fingerprint"], "idempotency_key": "restart-delete-01",
    })

    script = f"""
import json, sqlite3
from app import workout_corrections as wc
ro = sqlite3.connect({(path.resolve().as_uri() + '?mode=ro')!r}, uri=True)
ro.row_factory = sqlite3.Row
ro.execute('PRAGMA query_only = ON')
ro.execute('BEGIN')
review = wc.preview_correction(ro, {workout_id}, 'restore')
ro.close()
rw = sqlite3.connect({str(path)!r})
rw.row_factory = sqlite3.Row
rw.execute('PRAGMA foreign_keys = ON')
replay = wc.commit_correction(rw, {workout_id}, wc.CommitWorkoutCorrection.model_validate_json({delete_body!r}), now=lambda: 1300.0)
body = wc.CommitWorkoutCorrection(action='restore', expected_revision=review['revision'], review_fingerprint=review['review_fingerprint'], idempotency_key='restart-restore-1')
restored = wc.commit_correction(rw, {workout_id}, body, now=lambda: 1300.0)
print(json.dumps({{'fingerprint': review['review_fingerprint'], 'replay': replay, 'restored': restored}}))
"""
    output = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, text=True, capture_output=True, check=True
    ).stdout
    result = json.loads(output)
    assert result["fingerprint"] == deleted["restore_review_fingerprint"]
    assert result["replay"] == deleted | {"duplicate": True, "server_time": 1300.0}
    assert result["restored"]["state"] == "present"
    conn = connection(path)
    assert exact(conn, workout_id) == original


def test_cli_workout_create_initializes_revision_atomically(tmp_path):
    from scripts import health_os_cli as cli

    path = tmp_path / "cli.db"
    conn = connection(path)
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/health_os_cli.py"), "--db", str(path),
         "log-workout", "Synthetic CLI", "--set", "Row,5,0"],
        capture_output=True, text=True, check=True,
    )
    assert "Logged workout" in result.stdout
    assert [tuple(row) for row in conn.execute(
        "SELECT w.id, r.revision FROM workouts w LEFT JOIN workout_revisions r ON r.workout_id=w.id"
    )] == [(1, 0)]
    conn.execute("CREATE TRIGGER fail_set BEFORE INSERT ON workout_sets BEGIN SELECT RAISE(ABORT, 'injected'); END")
    conn.commit()
    failed = subprocess.run(
        [sys.executable, str(ROOT / "scripts/health_os_cli.py"), "--db", str(path),
         "log-workout", "Failure", "--set", "Row,5,0"],
        capture_output=True, text=True,
    )
    assert failed.returncode != 0
    assert counts(conn) == (1, 1, 1, 0, 0, 0)
    # The standalone CLI schema also creates the same revision sidecar.
    standalone = sqlite3.connect(":memory:")
    standalone.executescript(cli.SCHEMA)
    assert [row[1:] for row in standalone.execute("PRAGMA table_info(workout_revisions)")] == [
        tuple(row)[1:] for row in conn.execute("PRAGMA table_info(workout_revisions)")
    ]


def test_aba_and_old_receipts_cannot_repeat_a_later_transition():
    from app import workout_corrections as wc

    conn = connection()
    seed(conn)
    first = wc.preview_correction(conn, 51, "delete")
    deleted = commit(wc, conn, 51, first, "delete", "aba-delete-1", now=1000)
    restore = wc.preview_correction(conn, 51, "restore")
    restored = commit(wc, conn, 51, restore, "restore", "aba-restore-1", now=1001)
    current = wc.preview_correction(conn, 51, "delete")
    assert current["sets"] == first["sets"]
    assert current["review_fingerprint"] != first["review_fingerprint"]
    before = conn.total_changes
    raises_status(409, commit, wc, conn, 51, first, "delete", "aba-stale-key", now=1002)
    assert commit(wc, conn, 51, first, "delete", "aba-delete-1", now=1002) == deleted | {
        "duplicate": True, "server_time": 1002,
    }
    assert conn.total_changes == before and exact(conn, 51)[0]
    commit(wc, conn, 51, current, "delete", "aba-delete-2", now=1003)
    before = conn.total_changes
    assert commit(wc, conn, 51, restore, "restore", "aba-restore-1", now=9000) == restored | {
        "duplicate": True, "server_time": 9000,
    }
    assert conn.total_changes == before and exact(conn, 51) == ([], [])


@pytest.mark.parametrize("writer", ["create", "update", "rename"])
def test_writer_failure_rolls_back_revision_and_content(monkeypatch, writer, tmp_path):
    from app import main

    path = tmp_path / "writer.db"
    conn = connection(path)
    seed(conn)
    opened = []

    class OwnedConnection(sqlite3.Connection):
        close_calls = 0

        def close(self):
            self.close_calls += 1
            super().close()

    def fresh_connection():
        owned = sqlite3.connect(path, timeout=5, factory=OwnedConnection)
        owned.row_factory = sqlite3.Row
        owned.execute("PRAGMA foreign_keys=ON")
        opened.append(owned)
        return owned

    monkeypatch.setattr(main, "connect", fresh_connection)
    monkeypatch.setattr(main, "load_workout_templates", lambda: [])
    # Fail after the revision write: both the sidecar and earlier parent changes
    # must roll back with the set mutation.
    event = "UPDATE" if writer == "rename" else "INSERT"
    conn.execute(f"CREATE TRIGGER fail_writer BEFORE {event} ON workout_sets BEGIN SELECT RAISE(ABORT, 'injected writer'); END")
    conn.commit()
    before = list(conn.iterdump())
    payload = main.Workout(date="2026-09-15", title="Changed", sets=[
        {"exercise": "Bench Press", "set_index": 1, "reps": 5},
    ])
    with pytest.raises(sqlite3.IntegrityError, match="injected writer"):
        if writer == "create":
            with conn:
                main.insert_workout(conn, payload)
        elif writer == "update":
            main.update_workout(51, payload, {})
        else:
            main.rename_exercise(main.ExerciseRenameRequest(old_name="Bench Press", new_name="Row"), {})
    assert list(conn.iterdump()) == before
    assert len(opened) ==  (0 if writer == "create" else 1)
    assert all(owned.close_calls == 1 for owned in opened)
    conn.close()


def test_exact_prior_app_runs_against_additive_schema_after_delete(tmp_path):
    archive = subprocess.check_output(["git", "archive", "e41444927d409f7b1a49484d488764674c7e4367", "app"], cwd=ROOT)
    prior = tmp_path / "prior"
    prior.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(prior, filter="data")
    path = tmp_path / "rollback.db"
    conn = connection(path)
    seed(conn)
    from app import workout_corrections as wc

    commit(wc, conn, 51, wc.preview_correction(conn, 51, "delete"), "delete", "rollback-app-delete", now=1000)
    conn.close()
    script = """
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app) as client:
    login = client.post('/api/auth/login', json={'username':'owner','password':'correct horse battery staple'})
    assert login.status_code == 200
    headers = {'X-CSRF-Token': login.json()['csrf_token']}
    assert client.get('/api/workouts/51').status_code == 404
    assert client.get('/api/workouts/52').status_code == 200
    created = client.post('/api/workouts', json={'date':'2026-09-15','title':'Rollback synthetic','sets':[]}, headers=headers)
    assert created.status_code == 200
    assert created.json()['id'] > 52
    assert client.get('/api/history').status_code == 200
print('prior app rollback passed')
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=prior,
                            env=os.environ | {"HEALTH_OS_DB": str(path)},
                            text=True, capture_output=True, check=True)
    assert "prior app rollback passed" in result.stdout
    conn = connection(path)
    assert counts(conn)[3:] == (1, 1, 1)
    assert conn.execute("PRAGMA quick_check").fetchall()[0][0] == "ok"
    assert conn.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("action", ["delete", "restore"])
def test_concurrent_same_key_returns_one_receipt(tmp_path, action):
    from app import workout_corrections as wc

    path = tmp_path / "same-key.db"
    conn = connection(path)
    seed(conn)
    if action == "restore":
        commit(wc, conn, 51, wc.preview_correction(conn, 51, "delete"), "delete", "same-key-setup", now=1000)
    review = wc.preview_correction(conn, 51, action)
    conn.close()
    results = _race(path, [
        lambda conn: commit(wc, conn, 51, review, action, "same-key-race", now=1001)
        for _ in range(2)
    ])
    assert sorted(item["duplicate"] for item in results) == [False, True]
    assert results[0] | {"duplicate": True} == results[1] | {"duplicate": True}
    conn = connection(path)
    assert conn.execute("SELECT COUNT(*) FROM workout_correction_operations WHERE idempotency_key='same-key-race'").fetchone()[0] == 1
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("writer", ["update", "rename"])
def test_delete_racing_existing_writer_has_one_serial_order(tmp_path, monkeypatch, writer):
    from app import main, workout_corrections as wc

    path = tmp_path / "writer-race.db"
    conn = connection(path)
    seed(conn)
    review = wc.preview_correction(conn, 51, "delete")
    conn.close()
    monkeypatch.setattr(main, "connect", lambda: connection(path))
    monkeypatch.setattr(main, "load_workout_templates", lambda: [])

    def mutate(_):
        if writer == "update":
            return main.update_workout(51, main.Workout(date="2026-09-15", title="Changed", sets=[]), {})
        return main.rename_exercise(main.ExerciseRenameRequest(old_name="Bench Press", new_name="Row"), {})

    deleted, updated = _race(path, [
        lambda conn: commit(wc, conn, 51, review, "delete", "writer-race-delete", now=1000), mutate,
    ])
    conn = connection(path)
    if isinstance(deleted, dict):
        assert updated == 404
        assert exact(conn, 51) == ([], [])
        assert counts(conn)[3:] == (1, 1, 1)
    else:
        assert deleted == 409 and isinstance(updated, dict)
        assert exact(conn, 51)[0]
        assert counts(conn)[3:] == (0, 0, 0)
    assert wc.preview_correction(conn, 51, "restore" if isinstance(deleted, dict) else "delete")["revision"] == 3
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
