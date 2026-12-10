"""Deterministic app-owned SQLite lifetime; native handles, not GC timing."""
import gc
import os
from pathlib import Path
import sqlite3
import pytest
from app import db, main, auth
from contextlib import closing


@pytest.mark.parametrize('reader', [False, True])
def test_connection_setup_exception_closes_handle(monkeypatch, reader):
    opened = []
    native_connect = sqlite3.connect
    class FailedSetup(sqlite3.Connection):
        def execute(self, *args, **kwargs):
            raise RuntimeError('setup failed')
    def tracked(*args, **kwargs):
        conn = native_connect(*args, factory=FailedSetup, **kwargs)
        opened.append(conn)
        return conn
    monkeypatch.setattr(db.sqlite3, 'connect', tracked)
    with pytest.raises(RuntimeError, match='setup failed'):
        (db.connect_read_only if reader else db.connect)()
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        opened[0].cursor()


def test_direct_connection_and_cursor_keep_caller_owned_lifetime():
    conn = db.connect()
    try:
        with conn:
            cursor = conn.execute('SELECT 42 AS value')
        assert cursor.fetchone()['value'] == 42
        with conn:
            assert conn.execute('SELECT 43').fetchone()[0] == 43
    finally:
        conn.close()


def test_native_transaction_exit_before_close_preserves_commit_and_rollback():
    with closing(db.connect()) as conn, conn:
        conn.execute('CREATE TABLE lifecycle_probe (value INTEGER)')
        with conn:
            conn.execute('INSERT INTO lifecycle_probe VALUES (1)')
        assert conn.execute('SELECT value FROM lifecycle_probe').fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute('SELECT 1')
    with pytest.raises(RuntimeError, match='rollback'):
        with closing(db.connect()) as conn, conn:
            conn.execute('INSERT INTO lifecycle_probe VALUES (2)')
            raise RuntimeError('rollback')
    with closing(db.connect_read_only()) as conn, conn:
        assert [r[0] for r in conn.execute('SELECT value FROM lifecycle_probe')] == [1]


def test_write_endpoint_closes_after_materialized_return_and_rolls_back_error(monkeypatch):
    opened = []
    original = db.connect
    def tracked():
        conn = original()
        opened.append(conn)
        return conn
    monkeypatch.setattr(main, 'connect', tracked)
    goal = main.Goals()
    result = main.update_goals(goal, user={})
    assert result['ok'] is True and result['goals'] == goal.model_dump(mode='json')
    with pytest.raises(sqlite3.ProgrammingError):
        opened[-1].cursor()
    import fastapi
    with pytest.raises(fastapi.HTTPException):
        main.update_food(999999999, main.FoodPayload(name='Missing', calories=100, protein_g=5, carbs_g=5, fat_g=5), user={'username': 'synthetic-owner'})
    with pytest.raises(sqlite3.ProgrammingError):
        opened[-1].cursor()



def db_fds():
    target = str(db.DB_PATH)
    result = []
    for fd in Path('/proc/self/fd').iterdir():
        try:
            if os.readlink(fd).startswith(target):
                result.append(fd.name)
        except FileNotFoundError:
            pass
    return result


def test_history_reads_release_connections_without_gc():
    from app.routers.nutrition_history import history
    gc.collect()
    previous = gc.isenabled()
    gc.disable()
    before = len(db_fds())
    try:
        for _ in range(80):
            payload = history(user={'username': 'synthetic'}, limit=10)
            assert isinstance(payload['body_metrics'], list)
        assert len(db_fds()) <= before + 2
    finally:
        if previous:
            gc.enable()
        gc.collect()
