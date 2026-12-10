"""Additive weights API privacy, exact boundedness and connection obligations."""
import ast
import inspect
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from app import auth, db, main


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'weights-contract.db')
    db.init_db()
    with TestClient(main.app) as client:
        assert client.post('/api/auth/login', json={
            'username': 'owner', 'password': 'correct horse battery staple',
        }).status_code == 200
        yield client


def test_exact_2000_limit_and_overflow_remain_private(client):
    with db.connect() as conn:
        conn.executemany('INSERT INTO body_metrics(date,weight_kg) VALUES(?,?)',
                         [('2026-08-01', 80)] * 2000)
    response = client.get('/api/weights?start=2026-08-01&end=2026-08-01')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store, private'
    assert set(response.json()) == {'start', 'end', 'complete', 'measurements'}
    assert response.json()['complete'] is True
    assert len(response.json()['measurements']) == 2000
    with db.connect() as conn:
        conn.execute('INSERT INTO body_metrics(date,weight_kg) VALUES(?,?)', ('2026-08-01', 80))
    response = client.get('/api/weights?start=2026-08-01&end=2026-08-01')
    assert response.status_code == 409
    assert response.headers['cache-control'] == 'no-store, private'
    assert set(response.json()) == {'detail'}


@pytest.mark.parametrize('query', ['', '?start=2026-08-01', '?end=2026-08-01'])
def test_missing_bounds_remain_private(client, query):
    response = client.get('/api/weights' + query)
    assert response.status_code == 422
    assert response.headers['cache-control'] == 'no-store, private'


def test_expired_session_is_rejected_without_refresh(client):
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
    before = db.DB_PATH.read_bytes()
    response = client.get('/api/weights?start=2026-08-01&end=2026-08-01')
    assert response.status_code == 401
    assert response.headers['cache-control'] == 'no-store, private'
    assert db.DB_PATH.read_bytes() == before


def test_connection_is_classified_exactly_and_runtime_is_read_only(client, monkeypatch):
    inventory = json.loads((Path(__file__).parent / 'tenancy_inventory.json').read_text())
    # Preserve the accepted chart baseline and admit only reviewed USDA reads.
    import subprocess
    from collections import Counter
    root = Path(__file__).resolve().parents[1]
    def read_calls(source):
        module = ast.parse(source)
        return Counter({
            function.name: sum(
                isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == 'connect_read_only'
                for node in ast.walk(function)
            )
            for function in module.body
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        })
    predecessor = read_calls(subprocess.check_output(
        ['git', 'show', '6b3545b6173e7f46a16193ab7142306fe8e73f01:app/main.py'],
        cwd=root, text=True,
    ))
    additions = Counter({name: 1 for name in (
        'read_catalog_food', 'search_usda', 'cache_usda_food',
        'prepare_personal_usda', 'read_personal_usda', 'review_personal_usda',
        'read_personal_food_library',
        # S14: the one read-only snapshot the owner's data export is taken from.
        'export_owner_data',
        # S17: the one read-only list of logged cardio sessions.
        'list_cardio_sessions',
        # S19: the one read-only read of the owner's daily checklist.
        'read_checklist',
        # S18: the one read-only list of logged nights of sleep.
        'list_sleep_nights',
        # S52: the one read-only history of a single lift.
        'read_exercise_history',
    )})
    current = read_calls((root / 'app/main.py').read_text())
    assert sum(predecessor.values()) == 43
    assert current == predecessor + additions
    library_tree = ast.parse(inspect.getsource(main.read_personal_food_library))
    library_calls = [n.func.id for n in ast.walk(library_tree)
                     if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert library_calls.count('connect_read_only') == 1
    assert not {'connect', 'init_db'} & set(library_calls)
    assert "owner=user['username']" in inspect.getsource(main.read_personal_food_library)
    assert inventory['connection_call_surface']['app/main.py::connect_read_only'] == sum(current.values())
    assert any('app/main.py::weight_measurements' in note and 'T1' in note and 'T2' in note
               for note in inventory['known_limits'])
    tree = ast.parse(inspect.getsource(main.weight_measurements))
    calls = [n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert calls.count('connect_read_only') == 1
    assert not {'connect', 'init_db'} & set(calls)
    route = next(route for route in main.app.routes if getattr(route, 'path', '') == '/api/weights')
    assert [dep.call for dep in route.dependant.dependencies] == [auth.require_user_read_only]
    factory = main.connect_read_only
    statements = []
    def checked_connection():
        conn = factory()
        assert conn.execute('PRAGMA query_only').fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            conn.execute("INSERT INTO body_metrics(date,weight_kg) VALUES('2026-08-01', 80)")
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(main, 'connect_read_only', checked_connection)
    before = db.DB_PATH.read_bytes()
    response = client.get('/api/weights?start=2026-08-01&end=2026-08-01')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store, private'
    assert db.DB_PATH.read_bytes() == before
    assert len(statements) == 2
    assert statements[0].lstrip().startswith('SELECT b.id, b.date, b.weight_kg')
    assert statements[1] == 'COMMIT'
