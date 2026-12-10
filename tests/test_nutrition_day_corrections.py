"""Synthetic v103 protocol, exact storage, races, writers and rollback gates."""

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
from fastapi.testclient import TestClient

from app.db_schema import SCHEMA

ROOT = Path(__file__).resolve().parents[1]
BASE = "ab3719ac5f49240e226cdaea60475b998753a797"
DAY = "2026-09-12"
FIELDS = (
    "date",
    "calories",
    "protein_g",
    "carbs_g",
    "fat_g",
    "fiber_g",
    "notes",
    "updated_at",
)


def connection(path=":memory:", schema=SCHEMA):
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(schema)
    return conn


def seed(conn, raw=' { "legacy" : null, "zero": 0 } '):
    conn.execute(
        "INSERT INTO nutrition_days VALUES (?,?,?,?,?,?,?,?)",
        (
            DAY,
            0,
            72.30000000000001,
            0.0,
            23.5,
            0.0,
            "synthetic <notes> ü\nline",
            "2026-09-12 01:02:03",
        ),
    )
    conn.execute("INSERT INTO nutrition_days(date,calories) VALUES ('2026-09-11',9)")
    if raw is not None:
        conn.execute(
            "INSERT INTO nutrition_knowledge VALUES ('day_summary',?,?)", (DAY, raw)
        )
    conn.execute("INSERT INTO nutrition_knowledge VALUES ('entry','991','{}')")
    conn.commit()


def exact(conn):
    cols = ",".join(f"typeof({c}),{c}" for c in FIELDS)
    return (
        [
            tuple(r)
            for r in conn.execute(
                f"SELECT {cols} FROM nutrition_days WHERE date=?", (DAY,)
            )
        ],
        [
            tuple(r)
            for r in conn.execute(
                "SELECT typeof(knowledge_json),CAST(knowledge_json AS BLOB) FROM nutrition_knowledge WHERE entity_kind='day_summary' AND entity_key=?",
                (DAY,),
            )
        ],
    )


def dump(conn):
    return list(conn.iterdump())


def commit(
    conn,
    review,
    action="delete",
    key="delete-summary-01",
    now=1000.0,
    before_receipt=None,
):
    from app import nutrition_day_corrections as nc

    return nc.commit_correction(
        conn,
        DAY,
        nc.CommitNutritionDayCorrection(
            action=action,
            expected_revision=review["revision"],
            review_fingerprint=review["review_fingerprint"],
            idempotency_key=key,
        ),
        now=lambda: now,
        before_receipt=before_receipt,
    )


def status(code, fn, *args, **kwargs):
    with pytest.raises(HTTPException) as err:
        fn(*args, **kwargs)
    assert err.value.status_code == code, err.value.detail


def test_legacy_delete_fails_closed():
    from app.main import delete_nutrition
    from datetime import date

    status(428, delete_nutrition, date.fromisoformat(DAY), {})


@pytest.mark.parametrize(
    "raw", [None, ' { "legacy" : null, "zero": 0 } ', '{"version":1}', "null"]
)
def test_exact_snapshot_read_only_reviews_restore_and_immutable_replay(raw):
    from app import nutrition_day_corrections as nc

    conn = connection()
    seed(conn, raw)
    original = exact(conn)
    before = dump(conn), conn.total_changes
    conn.execute("PRAGMA query_only=ON")
    review = nc.preview_correction(conn, DAY, "delete")
    assert review == nc.preview_correction(conn, DAY, "delete")
    assert review["revision"] == 0
    assert review["summary"]["notes"] == "synthetic <notes> ü\nline"
    assert review["knowledge_raw"] == raw
    canonical = json.dumps(
        {
            "protocol": nc.PROTOCOL,
            **{k: v for k, v in review.items() if k != "review_fingerprint"},
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert (
        review["review_fingerprint"] == hashlib.sha256(canonical.encode()).hexdigest()
    )
    assert (dump(conn), conn.total_changes) == before
    conn.execute("PRAGMA query_only=OFF")
    deleted = commit(conn, review)
    assert exact(conn) == ([], [])
    assert (
        deleted["revision"] == 1
        and deleted["undo_expires_at"] == deleted["deleted_at"] + 600.0
    )
    assert (
        conn.execute(
            "SELECT calories FROM nutrition_days WHERE date='2026-09-11'"
        ).fetchone()[0]
        == 9
    )
    assert (
        conn.execute(
            "SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind='entry'"
        ).fetchone()[0]
        == "{}"
    )
    restore = nc.preview_correction(conn, DAY, "restore")
    assert restore["review_fingerprint"] == deleted["restore_review_fingerprint"]
    restored = commit(conn, restore, "restore", "restore-summary-01", now=1599.999)
    assert restored["revision"] == 2 and exact(conn) == original
    # Receipt bodies never change, even after expiry and a later opposite transition.
    before = dump(conn), conn.total_changes
    assert commit(conn, review, now=9999) == deleted
    assert commit(conn, restore, "restore", "restore-summary-01", now=9999) == restored
    assert (dump(conn), conn.total_changes) == before
    new_review = nc.preview_correction(conn, DAY, "delete")
    assert new_review["review_fingerprint"] != review["review_fingerprint"]
    status(409, commit, conn, review, key="stale-aba-delete")
    commit(conn, new_review, key="later-delete-01", now=2000)
    before = dump(conn), conn.total_changes
    assert commit(conn, restore, "restore", "restore-summary-01", now=99999) == restored
    status(409, commit, conn, new_review, key="delete-summary-01")
    assert (dump(conn), conn.total_changes) == before


@pytest.mark.parametrize(
    "instant,code",
    [(999.999, 410), (1000, None), (1599.999, None), (1600, 410), (9999, 410)],
)
def test_exact_half_open_window(instant, code):
    from app import nutrition_day_corrections as nc

    conn = connection()
    seed(conn)
    commit(conn, nc.preview_correction(conn, DAY, "delete"))
    restore = nc.preview_correction(conn, DAY, "restore")
    before = dump(conn), conn.total_changes
    if code:
        status(code, commit, conn, restore, "restore", "window-restore", now=instant)
        assert (dump(conn), conn.total_changes) == before
    else:
        assert (
            commit(conn, restore, "restore", "window-restore", now=instant)["state"]
            == "present"
        )


@pytest.mark.parametrize("action", ["delete", "restore"])
@pytest.mark.parametrize("conflict", ["entry", "summary", "raw"])
def test_races_and_drift_fail_closed_without_writes(action, conflict):
    from app import nutrition_day_corrections as nc

    conn = connection()
    seed(conn)
    review = nc.preview_correction(conn, DAY, "delete")
    if action == "restore":
        commit(conn, review)
        review = nc.preview_correction(conn, DAY, "restore")
    if conflict == "entry":
        conn.execute(
            "INSERT INTO nutrition_entries(date,meal,food_name) VALUES (?,'Lunch','Synthetic')",
            (DAY,),
        )
    elif conflict == "summary":
        if action == "restore":
            conn.execute("INSERT INTO nutrition_days(date) VALUES (?)", (DAY,))
        else:
            conn.execute("UPDATE nutrition_days SET calories=90 WHERE date=?", (DAY,))
    else:
        conn.execute(
            "INSERT INTO nutrition_knowledge VALUES ('day_summary',?,'{}') ON CONFLICT(entity_kind,entity_key) DO UPDATE SET knowledge_json='{}'",
            (DAY,),
        )
    conn.commit()
    before = dump(conn), conn.total_changes
    status(409, commit, conn, review, action, "conflicting-key", now=1001)
    if conflict == "entry" or action == "restore":
        status(409, nc.preview_correction, conn, DAY, action)
    assert (dump(conn), conn.total_changes) == before


@pytest.mark.parametrize("action", ["delete", "restore"])
def test_atomic_failure_and_append_only_sql_constraints(action):
    from app import nutrition_day_corrections as nc

    conn = connection()
    seed(conn)
    if action == "restore":
        commit(conn, nc.preview_correction(conn, DAY, "delete"))
    review = nc.preview_correction(conn, DAY, action)
    before = dump(conn)
    with pytest.raises(RuntimeError, match="injected"):
        commit(
            conn,
            review,
            action,
            "failure-key-01",
            now=1001,
            before_receipt=lambda: (_ for _ in ()).throw(RuntimeError("injected")),
        )
    assert dump(conn) == before
    commit(conn, review, action, "success-key-01", now=1001)
    for table in (
        "nutrition_day_tombstones",
        "nutrition_day_corrections",
        "nutrition_day_correction_operations",
    ):
        for sql in (f"UPDATE {table} SET id=id", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(sql)
            conn.rollback()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO nutrition_day_tombstones(entry_date,snapshot_json,revision,deleted_at,undo_expires_at) VALUES (?,'{}',99,1000,1600.1)",
            (DAY,),
        )
    conn.rollback()


def test_api_revision_put_auth_csrf_private_cache_and_byte_receipt(
    monkeypatch, tmp_path
):
    from app import main, db

    path = tmp_path / "api.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    with TestClient(main.app) as client:
        url = f"/api/nutrition/{DAY}"
        assert client.get(url + "/delete-review").status_code == 401
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        for count in (0, 1):
            assert (
                client.put(
                    url,
                    json={
                        "date": DAY,
                        "calories": 0,
                        "protein_g": 0,
                        "carbs_g": 0,
                        "fat_g": 0,
                    },
                    headers=headers,
                ).status_code
                == 200
            )
            review = client.get(url + "/delete-review")
            assert review.status_code == 200 and review.json()["revision"] == count
            assert (
                "no-store" in review.headers["cache-control"]
                and "private" in review.headers["cache-control"]
            )
        facts = review.json()["nutrient_knowledge"]
        assert facts["protein_g"]["value"] == 0 and facts["fiber_g"]["value"] is None
        assert client.delete(url, headers=headers).status_code == 428
        body = {
            "action": "delete",
            "expected_revision": 1,
            "review_fingerprint": review.json()["review_fingerprint"],
            "idempotency_key": "api-summary-delete",
        }
        assert client.post(url + "/correction", json=body).status_code == 403
        for bad in (
            {"expected_revision": True},
            {"review_fingerprint": "z" * 64},
            {"idempotency_key": "bad key"},
            {"extra": True},
        ):
            assert (
                client.post(
                    url + "/correction", json=body | bad, headers=headers
                ).status_code
                == 422
            )
        deleted = client.post(url + "/correction", json=body, headers=headers)
        assert deleted.status_code == 200
        r = client.get(url + "/restore-review").json()
        restored = client.post(
            url + "/correction",
            json=body
            | {
                "action": "restore",
                "expected_revision": r["revision"],
                "review_fingerprint": r["review_fingerprint"],
                "idempotency_key": "api-summary-restore",
            },
            headers=headers,
        )
        assert restored.status_code == 200
        replay = client.post(url + "/correction", json=body, headers=headers)
        assert replay.content == deleted.content
        assert client.get("/api/nutrition/not-a-date/delete-review").status_code == 422


def test_api_put_revision_rollback_and_identical_put_invalidates_review(monkeypatch, tmp_path):
    from app import main, nutrition_day_corrections as nc
    from datetime import date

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
    review = nc.preview_correction(conn, DAY, "delete")
    p = main.NutritionDay(date=DAY, calories=0, protein_g=0, carbs_g=0, fat_g=0)
    main.upsert_nutrition(date.fromisoformat(DAY), p, {})
    status(409, commit, conn, review)
    review = nc.preview_correction(conn, DAY, "delete")
    main.upsert_nutrition(date.fromisoformat(DAY), p, {})
    status(409, commit, conn, review)
    assert nc.preview_correction(conn, DAY, "delete")["revision"] == 2
    conn.execute(
        "CREATE TRIGGER fail_knowledge BEFORE INSERT ON nutrition_knowledge BEGIN SELECT RAISE(ABORT,'injected'); END"
    )
    conn.commit()
    before = dump(conn)
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        main.upsert_nutrition(date.fromisoformat(DAY), p, {})
    assert dump(conn) == before
    assert len(opened) == 3
    assert all(owned.close_calls == 1 for owned in opened)
    conn.close()


def race(path, calls):
    barrier = Barrier(len(calls))

    def run(call):
        conn = connection(path)
        barrier.wait(timeout=5)
        try:
            return call(conn)
        except HTTPException as error:
            return error.status_code
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


@pytest.mark.parametrize("action", ["delete", "restore"])
@pytest.mark.parametrize("same_key", [False, True])
def test_concurrent_corrections_one_transition(tmp_path, action, same_key):
    from app import nutrition_day_corrections as nc

    path = tmp_path / "race.db"
    conn = connection(path)
    seed(conn)
    if action == "restore":
        commit(conn, nc.preview_correction(conn, DAY, "delete"))
    review = nc.preview_correction(conn, DAY, action)
    conn.close()
    results = race(
        path,
        [
            lambda c, i=i: commit(
                c, review, action, f"race-key-{0 if same_key else i}", now=1001
            )
            for i in range(2)
        ],
    )
    if same_key:
        assert results[0] == results[1] and isinstance(results[0], dict)
    else:
        assert sum(isinstance(r, dict) for r in results) == 1 and 409 in results
    conn = connection(path)
    assert conn.execute("SELECT COUNT(*) FROM nutrition_day_corrections").fetchone()[
        0
    ] == (2 if action == "restore" else 1)


@pytest.mark.parametrize("action", ["delete", "restore"])
@pytest.mark.parametrize("writer", ["put", "entry"])
def test_real_writer_races_have_serial_order(tmp_path, monkeypatch, action, writer):
    from app import main, nutrition_day_corrections as nc
    from datetime import date

    path = tmp_path / "writer.db"
    conn = connection(path)
    seed(conn)
    if action == "restore":
        commit(conn, nc.preview_correction(conn, DAY, "delete"))
    review = nc.preview_correction(conn, DAY, action)
    conn.close()
    monkeypatch.setattr(main, "connect", lambda: connection(path))

    def write(c):
        if writer == "put":
            return main.upsert_nutrition(
                date.fromisoformat(DAY),
                main.NutritionDay(
                    date=DAY, calories=42, protein_g=0, carbs_g=0, fat_g=0
                ),
                {},
            )
        with c:
            c.execute(
                "INSERT INTO nutrition_entries(date,meal,food_name) VALUES (?,'Lunch','Race entry')",
                (DAY,),
            )
        return {"ok": True}

    corrected, written = race(
        path,
        [lambda c: commit(c, review, action, "writer-correction", now=1001), write],
    )
    assert written["ok"] and (isinstance(corrected, dict) or corrected == 409)
    conn = connection(path)
    if writer == "put":
        assert (
            conn.execute(
                "SELECT calories FROM nutrition_days WHERE date=?", (DAY,)
            ).fetchone()[0]
            == 42
        )
        status(409, nc.preview_correction, conn, DAY, "restore")
    else:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM nutrition_entries WHERE date=?", (DAY,)
            ).fetchone()[0]
            == 1
        )
        status(409, nc.preview_correction, conn, DAY, "delete")
        status(409, nc.preview_correction, conn, DAY, "restore")
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_cli_writer_revision_and_rollback(tmp_path):
    from scripts import health_os_cli as cli

    path = tmp_path / "cli.db"
    conn = connection(path)
    command = [
        sys.executable,
        str(ROOT / "scripts/health_os_cli.py"),
        "--db",
        str(path),
        "log-nutrition",
        "--date",
        DAY,
        "--calories",
        "12",
        "--protein-g",
        "0",
        "--carbs-g",
        "0",
        "--fat-g",
        "0",
        "--fiber-g",
        "0",
    ]
    for revision in (0, 1):
        result = subprocess.run(command, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert (
            conn.execute(
                "SELECT revision FROM nutrition_day_revisions WHERE entry_date=?",
                (DAY,),
            ).fetchone()[0]
            == revision
        )
    conn.execute(
        "CREATE TRIGGER fail_day BEFORE UPDATE ON nutrition_days BEGIN SELECT RAISE(ABORT,'injected'); END"
    )
    conn.commit()
    before = dump(conn)
    assert subprocess.run(command, capture_output=True).returncode != 0
    assert dump(conn) == before
    standalone = sqlite3.connect(":memory:")
    standalone.executescript(cli.SCHEMA)
    assert [
        tuple(r)[1:] for r in conn.execute("PRAGMA table_info(nutrition_day_revisions)")
    ] == [
        r[1:] for r in standalone.execute("PRAGMA table_info(nutrition_day_revisions)")
    ]


def test_migration_restart_exact_prior_app_rollback(tmp_path):
    from app import nutrition_day_corrections as nc

    old_source = subprocess.check_output(
        ["git", "show", f"{BASE}:app/db_schema.py"], text=True, cwd=ROOT
    )
    old_schema = next(
        ast.literal_eval(n.value)
        for n in ast.parse(old_source).body
        if isinstance(n, ast.Assign)
    )
    assert "nutrition_day_revisions" not in old_schema
    path = tmp_path / "migration.db"
    conn = connection(path, old_schema)
    seed(conn)
    original = exact(conn)
    for _ in range(2):
        conn.executescript(SCHEMA)
    assert exact(conn) == original
    review = nc.preview_correction(conn, DAY, "delete")
    deleted = commit(conn, review)
    conn.close()
    script = f"""
import sqlite3,json
from app import nutrition_day_corrections as nc
c=sqlite3.connect({str(path)!r});c.row_factory=sqlite3.Row
c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
r=nc.preview_correction(c,{DAY!r},'restore');c.rollback();c.execute('PRAGMA query_only=OFF')
p=nc.CommitNutritionDayCorrection(action='restore',expected_revision=r['revision'],review_fingerprint=r['review_fingerprint'],idempotency_key='restart-restore')
assert nc.commit_correction(c,{DAY!r},p,now=lambda:1001)['state']=='present'
print('restart passed')
"""
    assert "restart passed" in subprocess.check_output(
        [sys.executable, "-c", script], text=True, cwd=ROOT
    )
    conn = connection(path)
    assert exact(conn) == original
    assert commit(conn, review, now=9999) == deleted
    conn.close()
    prior = tmp_path / "prior"
    prior.mkdir()
    archive = subprocess.check_output(["git", "archive", BASE, "app"], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(prior, filter="data")
    script = f"""
from fastapi.testclient import TestClient
from app.main import app
for _ in range(2):
 with TestClient(app) as c:
  login=c.post('/api/auth/login',json={{'username':'owner','password':'correct horse battery staple'}})
  assert login.status_code==200
  assert c.get('/api/history').status_code==200
  r=c.put('/api/nutrition/2026-09-10',json={{'date':'2026-09-10','calories':9,'protein_g':0,'carbs_g':0,'fat_g':0}},headers={{'X-CSRF-Token':login.json()['csrf_token']}})
  assert r.status_code==200
print('prior passed')
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=prior,
        env=os.environ | {"HEALTH_OS_DB": str(path)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    conn = connection(path)
    assert exact(conn) == original
    assert (
        conn.execute("SELECT COUNT(*) FROM nutrition_day_corrections").fetchone()[0]
        == 2
    )
    assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize(
    "field,value",
    [("calories", "bad"), ("protein_g", float("inf")), ("notes", b"bytes")],
)
def test_non_roundtrippable_storage_is_rejected_without_writes(field, value):
    from app import nutrition_day_corrections as nc

    conn = connection()
    seed(conn)
    conn.execute(f"UPDATE nutrition_days SET {field}=? WHERE date=?", (value, DAY))
    conn.commit()
    before = dump(conn), conn.total_changes
    status(422, nc.preview_correction, conn, DAY, "delete")
    status(
        422,
        nc.commit_correction,
        conn,
        DAY,
        nc.CommitNutritionDayCorrection(
            action="delete",
            expected_revision=0,
            review_fingerprint="a" * 64,
            idempotency_key="bad-storage-key",
        ),
        now=lambda: 1000,
    )
    assert (dump(conn), conn.total_changes) == before


def test_nullable_legacy_schema_roundtrips_null_distinct_from_zero():
    from app import nutrition_day_corrections as nc

    # The normal schema uses NOT NULL compatibility subtotals. A nullable legacy
    # schema must nevertheless restore its exact stored values and storage classes.
    schema = SCHEMA.replace(
        "calories INTEGER NOT NULL DEFAULT 0", "calories INTEGER DEFAULT 0", 1
    ).replace("notes TEXT NOT NULL DEFAULT ''", "notes TEXT DEFAULT ''", 1)
    conn = connection(schema=schema)
    seed(conn, None)
    conn.execute(
        "UPDATE nutrition_days SET calories=NULL,notes=NULL WHERE date=?", (DAY,)
    )
    conn.commit()
    original = exact(conn)
    commit(conn, nc.preview_correction(conn, DAY, "delete"))
    commit(
        conn,
        nc.preview_correction(conn, DAY, "restore"),
        "restore",
        "nullable-restore",
        now=1001,
    )
    assert exact(conn) == original


def test_receipt_lookup_precedes_even_clock_and_changed_content_validation():
    from app import nutrition_day_corrections as nc

    conn = connection()
    seed(conn)
    review = nc.preview_correction(conn, DAY, "delete")
    result = commit(conn, review)
    p = nc.CommitNutritionDayCorrection(
        action="delete",
        expected_revision=0,
        review_fingerprint=review["review_fingerprint"],
        idempotency_key="delete-summary-01",
    )

    def unavailable_clock():
        raise RuntimeError("clock must not run during receipt lookup")

    assert nc.commit_correction(conn, DAY, p, now=unavailable_clock) == result
    status(
        409,
        nc.commit_correction,
        conn,
        DAY,
        p.model_copy(update={"expected_revision": 99}),
        now=unavailable_clock,
    )


def test_entry_api_creation_during_undo_preserves_diary_precedence(
    monkeypatch, tmp_path
):
    from app import main, db

    path = tmp_path / "entry-precedence.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    with TestClient(main.app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        url = f"/api/nutrition/{DAY}"
        assert (
            client.put(
                url,
                json={
                    "date": DAY,
                    "calories": 9999,
                    "protein_g": 99,
                    "carbs_g": 99,
                    "fat_g": 99,
                },
                headers=headers,
            ).status_code
            == 200
        )
        review = client.get(url + "/delete-review").json()
        body = {
            "action": "delete",
            "expected_revision": review["revision"],
            "review_fingerprint": review["review_fingerprint"],
            "idempotency_key": "entry-window-delete",
        }
        deleted = client.post(url + "/correction", json=body, headers=headers)
        assert deleted.status_code == 200
        restore = client.get(url + "/restore-review").json()
        entry = client.post(
            url + "/entries",
            json={
                "date": DAY,
                "meal": "Lunch",
                "food_name": "Synthetic entry during Undo",
                "calories": 90,
                "protein_g": 1,
                "carbs_g": 2,
                "fat_g": 3,
            },
            headers=headers,
        )
        assert entry.status_code == 200, entry.text
        assert client.get(url + "/restore-review").status_code == 409
        assert (
            client.post(
                url + "/correction",
                json=body
                | {
                    "action": "restore",
                    "expected_revision": restore["revision"],
                    "review_fingerprint": restore["review_fingerprint"],
                    "idempotency_key": "entry-window-restore",
                },
                headers=headers,
            ).status_code
            == 409
        )
        # A future manual PUT remains legal but cannot make an entry-derived day deletable.
        assert (
            client.put(
                url,
                json={
                    "date": DAY,
                    "calories": 9999,
                    "protein_g": 99,
                    "carbs_g": 99,
                    "fat_g": 99,
                },
                headers=headers,
            ).status_code
            == 200
        )
        assert client.get(url + "/delete-review").status_code == 409
        history = client.get("/api/history").json()["nutrition_days"]
        row = next(r for r in history if r["date"] == DAY)
        assert row["source"] == "entries" and row["calories"] == 90
        today = client.get("/api/status", params={"date": DAY}).json()
        assert (
            today["nutrition"]["source"] == "entries"
            and today["nutrition"]["calories"] == 90
        )
        assert (
            client.post(url + "/correction", json=body, headers=headers).content
            == deleted.content
        )


def test_cli_summary_write_cannot_retain_old_complete_knowledge(tmp_path):
    from app import nutrition_knowledge as nk

    path = tmp_path / "cli-knowledge.db"
    conn = connection(path)
    seed(
        conn,
        nk.encode(
            nk.from_explicit_values({"calories": 0, "protein_g": 72.30000000000001})
        ),
    )
    command = [
        sys.executable,
        str(ROOT / "scripts/health_os_cli.py"),
        "--db",
        str(path),
        "log-nutrition",
        "--date",
        DAY,
        "--calories",
        "12",
        "--protein-g",
        "3",
        "--carbs-g",
        "0",
        "--fat-g",
        "0",
    ]
    assert subprocess.run(command, capture_output=True).returncode == 0
    knowledge = nk.load(conn, "day_summary", DAY)
    assert knowledge["calories"]["value"] is None, (
        "CLI writes have no completeness metadata; the previous complete value must not survive"
    )
    assert (
        conn.execute(
            "SELECT 1 FROM nutrition_knowledge WHERE entity_kind='day_summary' AND entity_key=?",
            (DAY,),
        ).fetchone()
        is None
    )
    assert (
        conn.execute(
            "SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind='entry'"
        ).fetchone()[0]
        == "{}"
    )


@pytest.mark.parametrize("malformed", ["deep", "overflow"])
def test_decoder_limits_still_review_as_unverified_and_restore_raw(malformed):
    from app import nutrition_day_corrections as nc, nutrition_knowledge as nk

    if malformed == "deep":
        raw = "[" * 1500 + "0" + "]" * 1500
    else:
        facts = nk.from_explicit_values({"calories": 0})
        facts["calories"]["known_total"] = 10**400
        facts["calories"]["value"] = 10**400
        raw = json.dumps({"version": 1, "nutrients": facts})
    conn = connection()
    seed(conn, raw)
    original = exact(conn)
    review = nc.preview_correction(conn, DAY, "delete")
    assert review["knowledge_raw"] == raw
    assert review["nutrient_knowledge"]["calories"]["unverified_count"] == 1
    commit(conn, review)
    restore = nc.preview_correction(conn, DAY, "restore")
    assert restore["knowledge_raw"] == raw
    commit(conn, restore, "restore", "decoder-limit-restore", now=1001)
    assert exact(conn) == original


@pytest.mark.parametrize(
    "raw", [b"\x80\xff{}", b"{}\x00\x80\xff", ' {"é":"é"}\x00tail '.encode()]
)
def test_byte_safe_text_review_delete_restore_replay(tmp_path, monkeypatch, raw):
    from app import main, db

    path = tmp_path / "bytes.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    with TestClient(main.app) as client:
        conn = connection(path)
        seed(conn, None)
        conn.execute(
            "INSERT INTO nutrition_knowledge VALUES ('day_summary',?,CAST(? AS TEXT))",
            (DAY, raw),
        )
        conn.commit()
        original = exact(conn)
        assert original[1] == [("text", raw)]
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        url = f"/api/nutrition/{DAY}"
        review = client.get(url + "/delete-review")
        assert review.status_code == 200
        assert client.get(url + "/delete-review").content == review.content
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            assert review.json()["knowledge_raw"] == {
                "encoding": "hex",
                "storage": "text",
                "hex": raw.hex(),
            }
        else:
            assert review.json()["knowledge_raw"] == text
        body = {
            "action": "delete",
            "expected_revision": 0,
            "review_fingerprint": review.json()["review_fingerprint"],
            "idempotency_key": "byte-delete",
        }
        deleted = client.post(url + "/correction", json=body, headers=headers)
        assert deleted.status_code == 200 and deleted.json()["revision"] == 1
        assert exact(conn) == ([], [])
        restore = client.get(url + "/restore-review")
        assert restore.status_code == 200
        assert restore.json()["knowledge_raw"] == review.json()["knowledge_raw"]
        restore_body = body | {
            "action": "restore",
            "expected_revision": 1,
            "review_fingerprint": restore.json()["review_fingerprint"],
            "idempotency_key": "byte-restore",
        }
        restored = client.post(url + "/correction", json=restore_body, headers=headers)
        assert restored.status_code == 200 and restored.json()["revision"] == 2
        assert exact(conn) == original
        changes = conn.total_changes
        assert (
            client.post(url + "/correction", json=body, headers=headers).content
            == deleted.content
        )
        assert (
            client.post(url + "/correction", json=restore_body, headers=headers).content
            == restored.content
        )
        assert exact(conn) == original and conn.total_changes == changes
        assert (
            conn.execute("SELECT count(*) FROM nutrition_day_corrections").fetchone()[0]
            == 2
        )
        conn.close()


@pytest.mark.parametrize("byte_count", [100_000, 400_001])
def test_byte_safe_sidecar_bound_and_storage_class(byte_count):
    from app import nutrition_day_corrections as nc

    conn = connection()
    seed(conn, None)
    # SQLite TEXT length stops at NUL; neither that nor invalid UTF-8 bypasses Undo bounds.
    raw = b"{}\x00" + b"\x80" * byte_count
    conn.execute(
        "INSERT INTO nutrition_knowledge VALUES ('day_summary',?,CAST(? AS TEXT))",
        (DAY, raw),
    )
    conn.commit()
    before = exact(conn)
    status(422, nc.preview_correction, conn, DAY, "delete")
    assert exact(conn) == before
    conn.execute(
        "UPDATE nutrition_knowledge SET knowledge_json=? WHERE entity_key=?",
        (b"{}", DAY),
    )
    conn.commit()
    status(422, nc.preview_correction, conn, DAY, "delete")
    assert exact(conn)[1] == [("blob", b"{}")]


@pytest.mark.parametrize("schema_source", ["api", "cli"])
def test_database_revision_triggers_repeated_init_and_rollback(schema_source):
    from scripts import health_os_cli as cli
    from app import nutrition_day_corrections as nc

    schema = SCHEMA if schema_source == "api" else cli.SCHEMA
    conn = connection(schema=schema)
    for _ in range(3):
        conn.executescript(schema)
    conn.execute("INSERT INTO nutrition_days(date) VALUES (?)", (DAY,))
    assert nc._revision(conn, DAY) == 0
    conn.execute("UPDATE nutrition_days SET calories=calories WHERE date=?", (DAY,))
    assert nc._revision(conn, DAY) == 1
    conn.execute("DELETE FROM nutrition_days WHERE date=?", (DAY,))
    assert nc._revision(conn, DAY) == 2
    conn.execute("INSERT INTO nutrition_days(date) VALUES (?)", (DAY,))
    assert nc._revision(conn, DAY) == 3
    conn.commit()
    before = dump(conn)
    conn.execute("UPDATE nutrition_days SET calories=17 WHERE date=?", (DAY,))
    conn.execute("DELETE FROM nutrition_days WHERE date=?", (DAY,))
    assert nc._revision(conn, DAY) == 5
    conn.rollback()
    assert dump(conn) == before
    # Both schema owners must install byte-identical trigger definitions.
    other = connection(schema=cli.SCHEMA if schema_source == "api" else SCHEMA)
    query = "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name='nutrition_days' ORDER BY name"
    assert [tuple(r) for r in conn.execute(query)] == [
        tuple(r) for r in other.execute(query)
    ]


@pytest.mark.parametrize("operation", ["replacement_delete", "update", "delete"])
def test_exact_prior_app_same_target_invalidates_old_correction(tmp_path, operation):
    from app import nutrition_day_corrections as nc

    path = tmp_path / "prior-target.db"
    conn = connection(path)
    seed(conn, None)
    review = nc.preview_correction(conn, DAY, "delete")
    if operation == "replacement_delete":
        commit(conn, review)
        old_restore = nc.preview_correction(conn, DAY, "restore")
    before_events = [
        tuple(r) for r in conn.execute("SELECT * FROM nutrition_day_corrections")
    ]
    conn.close()
    prior = tmp_path / "prior"
    prior.mkdir()
    archive = subprocess.check_output(["git", "archive", BASE, "app"], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(prior, filter="data")
    script = f"""
import sqlite3,json
from fastapi.testclient import TestClient
from app.main import app
revisions=[]
with TestClient(app) as c:
 login=c.post('/api/auth/login',json={{'username':'owner','password':'correct horse battery staple'}})
 assert login.status_code==200
 headers={{'X-CSRF-Token':login.json()['csrf_token']}}
 if {operation!r} != 'delete':
  r=c.put('/api/nutrition/{DAY}',json={{'date':{DAY!r},'calories':42,'protein_g':0,'carbs_g':0,'fat_g':0}},headers=headers)
  assert r.status_code==200, r.text
  with sqlite3.connect({str(path)!r}) as db:
   row=db.execute('SELECT revision FROM nutrition_day_revisions WHERE entry_date=?',({DAY!r},)).fetchone()
   revisions.append(row[0] if row else None)
 if {operation!r} != 'update':
  r=c.delete('/api/nutrition/{DAY}',headers=headers)
  assert r.status_code==200, r.text
with TestClient(app) as c:
 assert c.get('/api/health').status_code==200
print(json.dumps(revisions))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=prior,
        env=os.environ | {"HEALTH_OS_DB": str(path)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    conn = connection(path)
    before = dump(conn)
    if operation == "replacement_delete":
        status(409, nc.preview_correction, conn, DAY, "restore")
        status(
            409, commit, conn, old_restore, "restore", "stale-prior-restore", now=1001
        )
    else:
        status(409, commit, conn, review)
    assert dump(conn) == before
    assert nc._revision(conn, DAY) == (3 if operation == "replacement_delete" else 1)
    assert json.loads(result.stdout) == (
        [] if operation == "delete" else [2 if operation == "replacement_delete" else 1]
    )
    assert [
        tuple(r) for r in conn.execute("SELECT * FROM nutrition_day_corrections")
    ] == before_events
    assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_legacy_row_first_mutation_after_migration(operation):
    from app import nutrition_day_corrections as nc

    old_source = subprocess.check_output(
        ["git", "show", f"{BASE}:app/db_schema.py"], text=True, cwd=ROOT
    )
    old_schema = next(
        ast.literal_eval(n.value)
        for n in ast.parse(old_source).body
        if isinstance(n, ast.Assign)
    )
    conn = connection(schema=old_schema)
    seed(conn)
    for _ in range(3):
        conn.executescript(SCHEMA)
    review = nc.preview_correction(conn, DAY, "delete")
    assert review["revision"] == 0 and nc._revision(conn, DAY) is None
    sql = (
        "UPDATE nutrition_days SET calories=calories WHERE date=?"
        if operation == "update"
        else "DELETE FROM nutrition_days WHERE date=?"
    )
    conn.execute(sql, (DAY,))
    conn.commit()
    assert nc._revision(conn, DAY) == 1
    status(409, commit, conn, review)


@pytest.mark.parametrize("action", ["delete", "restore"])
def test_direct_sql_race_invalidates_correction(tmp_path, action):
    from app import nutrition_day_corrections as nc

    path = tmp_path / "direct-race.db"
    conn = connection(path)
    seed(conn, None)
    if action == "restore":
        commit(conn, nc.preview_correction(conn, DAY, "delete"))
    review = nc.preview_correction(conn, DAY, action)
    conn.close()

    def old_write(c):
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            "INSERT INTO nutrition_days(date) VALUES (?) ON CONFLICT(date) DO UPDATE SET calories=calories",
            (DAY,),
        )
        c.execute("DELETE FROM nutrition_days WHERE date=?", (DAY,))
        c.commit()
        return True

    corrected, written = race(
        path, [lambda c: commit(c, review, action, "direct-race", now=1001), old_write]
    )
    assert written is True and (isinstance(corrected, dict) or corrected == 409)
    conn = connection(path)
    assert not conn.execute(
        "SELECT 1 FROM nutrition_days WHERE date=?", (DAY,)
    ).fetchone()
    assert nc._revision(conn, DAY) == review["revision"] + 2 + int(
        isinstance(corrected, dict)
    )
    status(
        409 if action == "restore" or isinstance(corrected, dict) else 404,
        nc.preview_correction,
        conn,
        DAY,
        "restore",
    )
    for row in conn.execute("SELECT revision,action FROM nutrition_day_corrections"):
        receipt = conn.execute(
            "SELECT result_revision,result_json FROM nutrition_day_correction_operations WHERE result_revision=?",
            (row["revision"],),
        ).fetchone()
        assert (
            receipt["result_revision"] == json.loads(receipt["result_json"])["revision"]
        )


def test_date_update_invalidates_both_old_and_new_target():
    from app import nutrition_day_corrections as nc

    conn = connection()
    seed(conn, None)
    deleted = commit(conn, nc.preview_correction(conn, DAY, "delete"))
    conn.execute("UPDATE nutrition_days SET date=? WHERE date='2026-09-11'", (DAY,))
    conn.execute("DELETE FROM nutrition_days WHERE date=?", (DAY,))
    conn.commit()
    assert nc._revision(conn, "2026-09-11") == 1
    assert nc._revision(conn, DAY) == deleted["revision"] + 2
    status(409, nc.preview_correction, conn, DAY, "restore")


def test_exact_prior_cli_writes_advance_database_revision(tmp_path):
    from app import nutrition_day_corrections as nc

    path = tmp_path / "prior-cli.db"
    conn = connection(path)
    seed(conn, None)
    commit(conn, nc.preview_correction(conn, DAY, "delete"))
    restore = nc.preview_correction(conn, DAY, "restore")
    script = tmp_path / "prior-cli.py"
    script.write_bytes(
        subprocess.check_output(
            ["git", "show", f"{BASE}:scripts/health_os_cli.py"], cwd=ROOT
        )
    )
    command = [
        sys.executable,
        str(script),
        "--db",
        str(path),
        "log-nutrition",
        "--date",
        DAY,
        "--calories",
        "12",
        "--protein-g",
        "0",
        "--carbs-g",
        "0",
        "--fat-g",
        "0",
        "--fiber-g",
        "0",
    ]
    for revision in (2, 3):
        result = subprocess.run(command, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert nc._revision(conn, DAY) == revision
    conn.execute("DELETE FROM nutrition_days WHERE date=?", (DAY,))
    conn.commit()
    assert nc._revision(conn, DAY) == 4
    status(409, nc.preview_correction, conn, DAY, "restore")
    status(409, commit, conn, restore, "restore", "prior-cli-restore", now=1001)
