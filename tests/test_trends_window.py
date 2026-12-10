"""Synthetic real HTTP/SQLite contracts for complete local-date Trends windows."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from app import db, main, nutrition_knowledge as nk


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'trends.db')
    db.init_db()
    with TestClient(main.app) as client:
        assert client.post('/api/auth/login', json={
            'username': 'owner', 'password': 'correct horse battery staple'
        }).status_code == 200
        yield client


def test_complete_window_retains_sparse_observations_and_all_sources(client):
    start = date(2025, 1, 1)
    end = start + timedelta(days=89)
    with db.connect() as conn:
        for offset in range(-1, 91):
            day = str(start + timedelta(days=offset))
            conn.execute('INSERT INTO body_metrics(date,weight_kg,waist_cm,body_fat_pct) VALUES(?,?,?,?)',
                         (day, 80, 90 if offset == 0 else None, 20 if offset == 0 else None))
            conn.execute('INSERT INTO nutrition_days(date,calories,protein_g,carbs_g,fat_g,fiber_g) VALUES(?,?,?,?,?,?)',
                         (day, 100, 10, 10, 10, 10))
            conn.execute('INSERT INTO workouts(date,title) VALUES(?,?)', (day, 'Session'))
    response = client.get(f'/api/trends?end_date={end}&days=90')
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {'start_date','end_date','days','body_metrics','nutrition_days','workouts','readiness_checkins'}
    assert (data['start_date'], data['end_date'], data['days']) == (str(start),str(end),90)
    for key in ('body_metrics','nutrition_days','workouts'):
        assert len(data[key]) == 90
        assert data[key][0]['date'] == str(start)
        assert data[key][-1]['date'] == str(end)
    assert data['body_metrics'][0]['waist_cm'] == 90
    assert data['body_metrics'][0]['body_fat_pct'] == 20
    assert response.headers['cache-control'] == 'no-store, private'


@pytest.mark.parametrize('query', ['', '?days=30', '?end_date=2025-02-30&days=30',
    '?end_date=20250101&days=30', '?end_date=2025-1-01&days=30',
    '?end_date=2025-01-01&days=0', '?end_date=2025-01-01&days=366',
    '?end_date=0001-01-01&days=365'])
def test_window_requires_explicit_valid_iso_date_and_bounded_days(client, query):
    response = client.get('/api/trends' + query)
    assert response.status_code == 422
    assert response.headers['cache-control'] == 'no-store, private'


@pytest.mark.parametrize('end,days,start', [
    ('2024-03-01', 2, '2024-02-29'),
    ('2025-01-01', 1, '2025-01-01'),
    ('2025-12-31', 365, '2025-01-01'),
])
def test_empty_calendar_windows_are_exact_not_server_today(client, end, days, start):
    response = client.get(f'/api/trends?end_date={end}&days={days}')
    assert response.status_code == 200
    payload = response.json()
    assert payload['start_date'] == start
    assert payload['end_date'] == end
    assert payload['days'] == days
    assert all(payload[key] == [] for key in ('body_metrics','nutrition_days','workouts','readiness_checkins'))


def test_canonical_nutrients_readiness_revisions_and_multiple_sets(client, monkeypatch):
    from contextlib import closing
    from app.routers import trends
    with db.connect() as conn:
        conn.execute("INSERT INTO nutrition_days(date,calories,protein_g,carbs_g,fat_g,fiber_g) VALUES('2025-02-01',999,99,99,99,99)")
        for day in ('2025-02-01', '2025-02-02', '2025-02-03'):
            entry = conn.execute("INSERT INTO nutrition_entries(date,meal,food_name,serving,calories,protein_g,carbs_g,fat_g,fiber_g) VALUES(?, 'Snacks','Food','portion',100,0,0,0,0)", (day,)).lastrowid
            if day != '2025-02-03':
                nk.store(conn, 'entry', entry, nk.from_explicit_values({
                    'calories': 100, 'protein_g': 0, 'carbs_g': 0, 'fat_g': 0,
                    'fiber_g': 0, 'sugar_g': 0, 'saturated_fat_g': 0, 'sodium_mg': 0
                } if day == '2025-02-01' else {'calories': 100, 'protein_g': 0}))
        conn.execute("INSERT INTO nutrition_days(date,calories,protein_g,carbs_g,fat_g,fiber_g) VALUES('2025-02-04',200,0,0,0,0)")
        nk.store(conn, 'day_summary', '2025-02-04', nk.from_explicit_values({'calories': 200,'protein_g':0}))
        for day, energy in [('2025-01-31',1),('2025-02-01',1),('2025-02-01',4),('2025-02-04',5),('2025-02-05',2)]:
            conn.execute('INSERT INTO readiness_checkin_revisions(request_id,date,energy,available_time_minutes,source) VALUES(?,?,?,?,?)',
                         (f'readiness-{day}-{energy}',day,energy,0,'user_manual'))
        workout_id = conn.execute("INSERT INTO workouts(date,title) VALUES('2025-02-01','Stored session')").lastrowid
        for index, reps, weight, rpe in [(1,5,80,8),(2,4,None,None)]:
            conn.execute('INSERT INTO workout_sets(workout_id,exercise,set_index,reps,weight_kg,rpe) VALUES(?,?,?,?,?,?)',
                         (workout_id,'Squat',index,reps,weight,rpe))
    # Observe actual query-only connection; fail if endpoint bypasses this factory.
    opened = []
    original = trends.connect_read_only
    def observed_read_only():
        conn = original()
        assert conn.execute('PRAGMA query_only').fetchone()[0] == 1
        opened.append(True)
        return conn
    monkeypatch.setattr(trends, 'connect_read_only', observed_read_only)
    with closing(db.connect_read_only()) as conn:
        before = list(conn.iterdump())
    response = client.get('/api/trends?end_date=2025-02-04&days=4')
    assert response.status_code == 200
    assert opened == [True]
    with closing(db.connect_read_only()) as conn:
        assert list(conn.iterdump()) == before
    data = response.json()
    days = data['nutrition_days']
    assert len(days) == 4
    assert days[0]['source'] == 'entries' and days[0]['calories'] == 100
    assert days[0]['protein_g'] == 0
    assert days[0]['nutrient_knowledge']['sugar_g']['value'] == 0
    assert days[1]['nutrient_knowledge']['fiber_g']['value'] is None
    assert days[1]['nutrient_knowledge']['fiber_g']['unknown_count'] == 1
    assert days[2]['nutrient_knowledge']['protein_g']['value'] is None
    assert days[2]['nutrient_knowledge']['protein_g']['unverified_count'] == 1
    assert days[3]['source'] == 'summary'
    assert days[3]['nutrient_knowledge']['protein_g']['value'] == 0
    assert [row['energy'] for row in data['readiness_checkins']] == [4,5]
    assert data['readiness_checkins'][0]['sleep_quality'] is None
    assert data['readiness_checkins'][0]['available_time_minutes'] == 0
    workout = data['workouts'][0]
    assert workout['set_count'] == 2
    assert [row['reps'] for row in workout['sets']] == [5,4]
    assert workout['sets'][0]['exercise'] == 'Squat'
    assert workout['sets'][0]['weight_kg'] == 80
    assert workout['sets'][0]['rpe'] == 8
    assert workout['sets'][1]['weight_kg'] is None
    assert workout['sets'][1]['rpe'] is None


def test_anonymous_is_blocked(client):
    client.cookies.clear()
    response = client.get('/api/trends?end_date=2025-01-01&days=30')
    assert response.status_code == 401
    assert response.headers['cache-control'] == 'no-store, private'
