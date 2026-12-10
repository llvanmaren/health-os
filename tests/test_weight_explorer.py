"""Synthetic bounded weight read; independent of recent body-row cap."""
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app import db


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'weights.db')
    db.init_db()
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'owner', 'password': 'correct horse battery staple'}).status_code == 200
    return c


def test_weights_include_all_measured_rows_not_recent_nulls(client):
    with db.connect() as conn:
        for day in range(1, 21):
            conn.execute('INSERT INTO body_metrics(date,weight_kg,notes) VALUES(?,?,?)',
                         (f'2026-08-{day:02}', 80 + day if day <= 12 else None, 'private synthetic note'))
    r = client.get('/api/weights?start=2026-08-01&end=2026-08-31')
    assert r.status_code == 200
    rows = r.json()['measurements']
    assert len(rows) == 12
    assert rows[0]['date'] == '2026-08-01'
    assert rows[-1]['date'] == '2026-08-12'
    assert set(rows[0]) == {'id', 'date', 'weight_kg', 'revision'}
    assert r.json()['complete'] is True
    assert r.headers['cache-control'] == 'no-store, private'


@pytest.mark.parametrize('start,end', [
    ('2026-02-30', '2026-03-01'), ('20260801', '2026-08-31'),
    ('2026-8-01', '2026-08-31'), ('2026-08-31', '2026-08-01'),
    ('2025-08-01', '2026-08-01'), ('0000-01-01', '2026-08-01'),
])
def test_invalid_windows_fail_closed(client, start, end):
    r = client.get('/api/weights', params={'start': start, 'end': end})
    assert r.status_code == 422
    assert r.headers['cache-control'] == 'no-store, private'




def test_boundaries_duplicates_zero_and_revision(client):
    with db.connect() as conn:
        for d, w in [('2025-12-31', 10), ('2026-01-01', 0), ('2026-01-01', 90), ('2026-12-31', 90), ('2027-01-01', 100)]:
            row = conn.execute('INSERT INTO body_metrics(date,weight_kg) VALUES(?,?)', (d,w))
            conn.execute('INSERT INTO body_metric_revisions(metric_id,revision) VALUES(?,3)', (row.lastrowid,))
    rows = client.get('/api/weights?start=2026-01-01&end=2026-12-31').json()['measurements']
    assert [r['weight_kg'] for r in rows] == [0, 90, 90]
    assert rows[0]['id'] < rows[1]['id']
    assert all(r['revision'] == 3 for r in rows)


def test_overflow_is_explicit_not_partial(client):
    with db.connect() as conn:
        conn.executemany('INSERT INTO body_metrics(date,weight_kg) VALUES(?,?)', [('2026-08-01', 80)] * 2001)
    r = client.get('/api/weights?start=2026-08-01&end=2026-08-01')
    assert r.status_code == 409
    assert 'narrower' in r.json()['detail']


def test_empty_and_auth(client):
    assert client.get('/api/weights?start=2026-08-01&end=2026-08-01').json()['measurements'] == []
    client.cookies.clear()
    r = client.get('/api/weights?start=2026-08-01&end=2026-08-01')
    assert r.status_code == 401
    assert r.headers['cache-control'] == 'no-store, private'
