import io
import json
from email.message import Message
import pytest
from app import db, foods, usda
from test_personal_foods import lane, prepare, request, save


def test_alias_collapse_before_limit_preserves_legacy(lane):
    client, headers = lane
    with db.connect() as conn:
        original = foods.insert_food(conn, {'source': 'usda', 'source_id': '123', 'name': 'Potatoes', 'verified': False})
        duplicate = foods.insert_food(conn, {'source': 'usda', 'source_id': '123', 'name': 'Potatoes duplicate', 'verified': True})
        legacy = foods.insert_food(conn, {'source': 'user', 'source_id': '123', 'name': 'Legacy potatoes', 'verified': True})
        conn.execute('UPDATE foods SET is_favorite=1 WHERE id=?', (duplicate['id'],))
    accepted, _ = save(client, headers, request(prepare(client, headers), 'Private tuber'), 'food-version-resolution')
    fid = accepted['accepted']['food_id']
    with db.connect() as conn:
        conn.execute('UPDATE foods SET is_favorite=1 WHERE id=?', (fid,))
    results = client.get('/api/foods/search?q=Potatoes&limit=1').json()['foods']
    assert results[0]['id'] == fid
    assert results[0]['personal_version']['revision'] == 1
    ids = [f['id'] for f in client.get('/api/foods/search?q=Potatoes').json()['foods']]
    assert set(ids) == {fid, legacy['id']}
    with db.connect() as conn:
        assert foods.get_food(conn, original['id']) is not None
        assert foods.get_food(conn, duplicate['id']) is not None


def test_canonical_cached_usda_reselection_offline(lane, monkeypatch):
    client, headers = lane
    with db.connect() as conn:
        first = foods.insert_food(conn, {'source': 'usda', 'source_id': '123', 'name': 'Potatoes'})
        foods.insert_food(conn, {'source': 'usda', 'source_id': '123', 'name': 'Duplicate'})
    monkeypatch.delenv('HEALTH_OS_USDA_API_KEY')
    monkeypatch.setattr(usda, 'urlopen', lambda *a, **k: pytest.fail('unexpected provider call'))
    response = client.post('/api/foods/usda/cache', json={'fdc_id': 123}, headers=headers)
    assert response.status_code == 200
    assert response.json()['food']['id'] == first['id']


def test_owner_catalog_consumers(lane):
    client, headers = lane
    accepted, _ = save(client, headers, request(prepare(client, headers)), 'food-version-guards')
    fid = accepted['accepted']['food_id']
    # Own favorite must remain functional, while another owner gets a neutral 404.
    assert client.put(f'/api/foods/{fid}/favorite', json={'is_favorite': True}, headers=headers).status_code == 200
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET username='other-owner'")
    assert not client.get('/api/foods/search?q=My').json()['foods']
    assert not client.get('/api/foods/search').json()['foods']
    assert client.put(f'/api/foods/{fid}/favorite', json={'is_favorite': False}, headers=headers).status_code == 404
    assert client.put(f'/api/foods/{fid}', json={'name': 'steal'}, headers=headers).status_code == 404
    with db.connect() as conn:
        assert foods.get_food(conn, fid, owner='other-owner') is None
        assert foods.get_food(conn, fid) is None
        assert foods.get_food(conn, fid, owner='owner')['is_favorite'] is True


def test_remote_search_saved_decoration(lane, monkeypatch):
    client, headers = lane
    accepted, _ = save(client, headers, request(prepare(client, headers)), 'food-version-remote')
    class Reply(io.BytesIO):
        headers = Message()
    raw = {'foods': [{'fdcId': 123, 'dataType': 'Foundation', 'description': 'Potatoes', 'foodNutrients': []}]}
    monkeypatch.setattr(usda, 'urlopen', lambda *a, **k: Reply(json.dumps(raw).encode()))
    result = client.get('/api/foods/usda/search?q=potatoes').json()['foods'][0]
    assert result['saved'] is True
    assert result['local_food_id'] == accepted['accepted']['food_id']
    assert result['personal_version']['revision'] == 1
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET username='other-owner'")
    other = client.get('/api/foods/usda/search?q=potatoes').json()['foods'][0]
    assert other['saved'] is False
    assert other['local_food_id'] is None
