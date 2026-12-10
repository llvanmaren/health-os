"""Synthetic canonical API library and Search/Recent preparation parity."""
import json

import pytest
from app import db, foods, usda
from test_personal_foods import lane, prepare, request, save


def snapshot():
    with db.connect_read_only() as conn:
        return '\n'.join(conn.iterdump())


def test_library_categories_visibility_readonly(lane, monkeypatch, tmp_path):
    client, headers = lane
    accepted, _ = save(client, headers, request(prepare(client, headers)), 'food-version-library-first')
    logged = client.post('/api/nutrition/2026-10-01/log-food', json={
        'meal': 'Lunch', 'food_id': accepted['accepted']['food_id'], 'quantity': 100,
        'unit': 'g', 'expected_personal_revision': 1}, headers=headers)
    assert logged.status_code == 200, logged.text
    with db.connect() as conn:
        for source, name in [('user', 'Manual'), ('user', 'Custom'), ('user', 'Edited legacy'),
                             ('usda', 'Plain USDA'), ('off', 'Plain OFF'), ('cnf', 'Plain CNF')]:
            foods.insert_food(conn, {'source': source, 'name': name, 'protein_g': 0})
    monkeypatch.setattr(usda, 'urlopen', lambda *a, **k: pytest.fail('list called provider'))
    before = snapshot()
    response = client.get('/api/foods/personal')
    assert response.status_code == 200, response.text
    page = response.json()
    print('SYNTHETIC_LIBRARY_EXAMPLE=' + json.dumps(page, sort_keys=True))
    assert set(page) == {'query', 'foods', 'has_more', 'next_cursor'}
    assert [f['name'] for f in page['foods']] == ['Custom', 'Edited legacy', 'Manual', 'My potatoes']
    personal = page['foods'][-1]
    assert personal == client.get(f"/api/foods/{accepted['accepted']['food_id']}").json()['food']
    assert personal['sugar_g'] == 0 and personal['calories_kcal'] is None
    assert page['has_more'] is False and page['next_cursor'] is None
    assert snapshot() == before
    # Existing visibility: legacy user rows are shared; managed versions are owner-bound.
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET username='foreign-synthetic-owner'")
    assert [f['name'] for f in client.get('/api/foods/personal').json()['foods']] == ['Custom', 'Edited legacy', 'Manual']
    client.cookies.clear()
    assert client.get('/api/foods/personal').status_code == 401


def test_library_filter_before_limit_cursor_and_literal_search(lane):
    client, _ = lane
    with db.connect() as conn:
        for i in range(55):
            foods.insert_food(conn, {'source': 'usda', 'name': f'A reference {i}'})
        for name in ['alpha', 'Alpha', 'Beta', '100%_\\ literal', '100XYZ literal']:
            foods.insert_food(conn, {'source': 'user', 'name': name})
    before = snapshot()
    rows, cursor = [], None
    while True:
        params = {'limit': 2}
        if cursor:
            params['cursor'] = cursor
        response = client.get('/api/foods/personal', params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        rows.extend(page['foods'])
        if not page['has_more']:
            assert page['next_cursor'] is None
            break
        assert page['next_cursor'] and page['next_cursor'] != cursor
        assert client.get('/api/foods/personal', params=params).json() == page
        cursor = page['next_cursor']
    assert len(rows) == 5 and len({f['id'] for f in rows}) == 5
    assert [f['name'] for f in client.get('/api/foods/personal', params={'q': '%_\\'}).json()['foods']] == ['100%_\\ literal']
    assert len(client.get('/api/foods/personal', params={'q': 'alpha'}).json()['foods']) == 2
    for params in [{'q': 'x'*81}, {'limit': 0}, {'limit': 51}, {'cursor': 'invalid'}]:
        assert client.get('/api/foods/personal', params=params).status_code == 422
    assert snapshot() == before


def test_recent_missing_query_causal_characterization(lane, monkeypatch):
    client, headers = lane
    raw = {'fdcId': 123, 'dataType': 'Foundation', 'description': 'Synthetic potatoes', 'foodNutrients': []}
    calls = []
    def missing(fdc_id):
        calls.append(('detail', fdc_id))
        raise usda.UsdaNotFound('synthetic detail unavailable')
    def search(query, **kwargs):
        calls.append(('search', query))
        return {'foods': [raw | {'fdcId': 999}, raw]}
    monkeypatch.setattr(usda, 'fetch_usda_food', missing)
    monkeypatch.setattr(usda, 'fetch_usda_search', search)
    with db.connect() as conn:
        foods.insert_food(conn, {'source': 'usda', 'source_id': '123', 'name': 'Synthetic potatoes'})
    recent = client.get('/api/foods/search').json()['foods'][0]
    before = snapshot()
    failure = client.post('/api/foods/usda/prepare', json={'fdc_id': int(recent['source_id'])}, headers=headers)
    assert failure.status_code == 404 and failure.json()['detail'] == 'USDA original unavailable'
    assert snapshot() == before
    # Desired frontend repair: carry the same bounded catalog-name query for Recent.
    success = client.post('/api/foods/usda/prepare', json={'fdc_id': 123, 'query': recent['name'][:80]}, headers=headers)
    assert success.status_code == 200, success.text
    assert success.json()['original']['source']['acquisition_mode'] == 'search_fallback'
    assert success.json()['fdc_id'] == 123
    assert calls == [('detail', 123), ('detail', 123), ('search', 'Synthetic potatoes')]
    assert client.post('/api/foods/usda/prepare', json={'fdc_id': 123, 'query': 'x'*81}, headers=headers).status_code == 422
    # Stored preparation needs no provider, even from query-less Recent.
    monkeypatch.setattr(usda, 'fetch_usda_food', lambda *a: pytest.fail('stored evidence fetched'))
    assert client.post('/api/foods/usda/prepare', json={'fdc_id': 123}, headers=headers).status_code == 200
