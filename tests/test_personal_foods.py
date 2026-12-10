import io
import json
from email.message import Message

import pytest
from fastapi.testclient import TestClient
from app import db, usda
from app.main import app

class ProviderReply(io.BytesIO):
    headers = Message()


@pytest.fixture
def lane(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'synthetic.db')
    monkeypatch.setenv('HEALTH_OS_USDA_API_KEY', 'synthetic-only')
    db.init_db()
    raw = {'fdcId': 123, 'dataType': 'Foundation', 'description': 'Potatoes',
           'secret': 'discard-me', 'foodNutrients': [
               {'nutrientNumber': '203', 'unitName': 'mg', 'value': 1200},
               {'nutrientNumber': '269', 'unitName': 'g', 'value': 0}]}
    class Reply(io.BytesIO):
        headers = Message()
    monkeypatch.setattr(usda, 'urlopen', lambda *a, **k: Reply(json.dumps(raw).encode()))
    with TestClient(app) as client:
        login = client.post('/api/auth/login', json={'username': 'owner', 'password': 'correct horse battery staple'})
        assert login.status_code == 200
        yield client, {'X-CSRF-Token': login.json()['csrf_token']}


def prepare(client, headers):
    response = client.post('/api/foods/usda/prepare', json={'fdc_id': 123}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def request(prepared, name='My potatoes'):
    return {key: prepared[key] for key in ('source_snapshot_id', 'source_fingerprint', 'expected_revision', 'expected_version_fingerprint')} | {
        'schema_version': 1, 'food': prepared['baseline'] | {'name': name}}


def save(client, headers, payload, key):
    reviewed = client.post('/api/foods/usda/123/personal-version/review', json=payload, headers=headers)
    assert reviewed.status_code == 200, reviewed.text
    commit = payload | {'review_fingerprint': reviewed.json()['review_fingerprint'], 'idempotency_key': key}
    response = client.post('/api/foods/usda/123/personal-version', json=commit, headers=headers)
    assert response.status_code == 200, response.text
    return response.json(), commit


def test_prepare_review_save_read_preserves_original_unknown_zero(lane):
    client, headers = lane
    prepared = prepare(client, headers)
    assert prepared['original']['source']['acquisition_mode'] == 'detail'
    assert 'discard-me' not in json.dumps(prepared)
    assert prepared['baseline']['calories_kcal'] is None
    assert prepared['baseline']['sugar_g'] == 0
    accepted, commit = save(client, headers, request(prepared), 'food-version-first')
    assert accepted['accepted']['revision'] == 1
    state = client.get('/api/foods/usda/123/personal-version').json()
    assert state['baseline']['name'] == 'My potatoes'
    assert state['original']['normalized']['name'] == 'Potatoes'
    assert state['baseline']['protein_g'] == 1.2
    assert state['baseline']['calories_kcal'] is None
    assert state['baseline']['sugar_g'] == 0
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM nutrition_entries').fetchone()[0] == 0
        assert conn.execute('SELECT use_count FROM foods WHERE id=?', (accepted['accepted']['food_id'],)).fetchone()[0] == 0


def test_replay_before_head_stale_conflict_noop_and_key_reuse(lane):
    client, headers = lane
    first, commit = save(client, headers, request(prepare(client, headers)), 'food-version-one')
    newer, _ = save(client, headers, request(prepare(client, headers), 'New potatoes'), 'food-version-two')
    replay = client.post('/api/foods/usda/123/personal-version', json=commit, headers=headers)
    assert replay.status_code == 200
    assert replay.json()['accepted'] == first['accepted']
    assert replay.json()['current']['expected_revision'] == 2
    stale = commit | {'idempotency_key': 'food-version-stale'}
    assert client.post('/api/foods/usda/123/personal-version', json=stale, headers=headers).status_code == 409
    changed = commit | {'food': commit['food'] | {'name': 'Different'}}
    assert client.post('/api/foods/usda/123/personal-version', json=changed, headers=headers).status_code == 409
    noop, _ = save(client, headers, request(prepare(client, headers), 'New potatoes'), 'food-version-noop')
    assert noop['accepted']['revision'] == newer['accepted']['revision']
    assert noop['accepted']['food_id'] == first['accepted']['food_id']


def test_legacy_put_and_offline_reselection_are_protected(lane, monkeypatch):
    client, headers = lane
    cached = client.post('/api/foods/usda/cache', json={'fdc_id': 123}, headers=headers).json()['food']
    payload = {'name': 'Hijack', 'calories_kcal': 1}
    assert client.put(f"/api/foods/{cached['id']}", json=payload, headers=headers).status_code == 428
    accepted, _ = save(client, headers, request(prepare(client, headers)), 'food-version-first')
    assert client.put(f"/api/foods/{accepted['accepted']['food_id']}", json=payload, headers=headers).status_code == 428
    monkeypatch.delenv('HEALTH_OS_USDA_API_KEY')
    monkeypatch.setattr(usda, 'urlopen', lambda *a, **k: pytest.fail('local resolution called provider'))
    selected = client.post('/api/foods/usda/cache', json={'fdc_id': 123}, headers=headers)
    assert selected.status_code == 200
    assert selected.json()['food']['id'] == accepted['accepted']['food_id']
    assert selected.json()['food']['name'] == 'My potatoes'


@pytest.mark.parametrize('field,value', [('protein_g', True), ('protein_g', '1'), ('protein_g', -1), ('serving_quantity_g', 0), ('name', ''), ('source', 'usda')])
def test_strict_payloads(lane, field, value):
    client, headers = lane
    payload = request(prepare(client, headers))
    payload['food'][field] = value
    assert client.post('/api/foods/usda/123/personal-version/review', json=payload, headers=headers).status_code == 422


def test_auth_csrf_owner_binding_immutable_evidence_and_rollback(lane):
    client, headers = lane
    prepared = prepare(client, headers)
    payload = request(prepared)
    assert client.post('/api/foods/usda/123/personal-version/review', json=payload).status_code == 403
    assert client.post('/api/foods/usda/prepare', json={'fdc_id': True}, headers=headers).status_code == 422
    reviewed = client.post('/api/foods/usda/123/personal-version/review', json=payload, headers=headers).json()
    commit = payload | {'review_fingerprint': reviewed['review_fingerprint'], 'idempotency_key': 'food-version-rollback'}
    with db.connect() as conn:
        conn.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON personal_food_save_operations BEGIN SELECT RAISE(ABORT, 'injected rollback'); END")
    with TestClient(app, raise_server_exceptions=False) as failing:
        failing.cookies.update(client.cookies)
        assert failing.post('/api/foods/usda/123/personal-version', json=commit, headers=headers).status_code == 500
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM personal_food_versions').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM foods').fetchone()[0] == 0
        conn.execute('DROP TRIGGER fail_receipt')
        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE usda_source_snapshots SET fingerprint='tampered'")
    saved = client.post('/api/foods/usda/123/personal-version', json=commit, headers=headers)
    assert saved.status_code == 200
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET username='another-synthetic-owner'")
    assert client.get('/api/foods/usda/123/personal-version').status_code == 404
    assert client.post('/api/foods/usda/123/personal-version', json=commit, headers=headers).status_code == 404
    client.cookies.clear()
    assert client.get('/api/foods/usda/123/personal-version').status_code == 401
    assert client.post('/api/foods/usda/prepare', json={'fdc_id': 123}, headers=headers).status_code == 401


@pytest.mark.parametrize('field', [*usda._NUTRIENT_NUMBERS.values(), 'calories_kcal', 'serving_quantity_g', 'expected_revision'])
def test_enormous_numeric_request_rejected_without_writes(lane, field):
    client, headers = lane
    payload = request(prepare(client, headers))
    if field == 'expected_revision':
        payload[field] = 10**400
    else:
        payload['food'][field] = 10**400
    with TestClient(app, raise_server_exceptions=False) as safe:
        safe.cookies.update(client.cookies)
        for route in ('/review', ''):
            body = payload if route else payload | {'review_fingerprint': 'a'*64, 'idempotency_key': 'food-version-invalid'}
            assert safe.post('/api/foods/usda/123/personal-version'+route, json=body, headers=headers).status_code == 422
    with db.connect() as conn:
        for table in ('foods', 'personal_food_versions', 'personal_food_revisions', 'personal_food_save_operations'):
            assert conn.execute('SELECT count(*) FROM '+table).fetchone()[0] == 0

@pytest.mark.parametrize('raw', [[], {'foodPortions': 1}, {'foodPortions': [{'portionDescription': {'secret': 'NO'}, 'gramWeight': 10}]}, {'foodNutrients': [{}]*513}, {'description': 'x'*201}])
def test_bounded_provider_rejects_unusable_structure(lane, monkeypatch, raw):
    client, headers = lane
    base = {'fdcId': 123, 'dataType': 'Foundation', 'description': 'Potatoes'}
    raw = base | raw if isinstance(raw, dict) else raw
    monkeypatch.setattr(usda, 'urlopen', lambda *a, **k: ProviderReply(json.dumps(raw).encode()))
    with TestClient(app, raise_server_exceptions=False) as safe:
        safe.cookies.update(client.cookies)
        assert safe.post('/api/foods/usda/prepare', json={'fdc_id': 123}, headers=headers).status_code in (422, 502)
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM usda_source_snapshots').fetchone()[0] == 0


def test_actual_404_fallback_and_truthful_derivation(lane, monkeypatch):
    from urllib.error import HTTPError
    client, headers = lane
    raw = {'fdcId': 123, 'dataType': 'Foundation', 'description': 'Potatoes', 'foodNutrients': [
        {'nutrientNumber': '203', 'unitName': '', 'value': '1.5'},
        {'nutrientNumber': '204', 'unitName': 'nonsense', 'value': 2},
        {'nutrientNumber': '268', 'unitName': 'kJ', 'value': 418.4}],
        'foodPortions': [{'portionDescription': 'quantity not specified', 'gramWeight': 1},
                         {'portionDescription': 'one potato', 'gramWeight': 140}]}
    calls = []
    def provider(req, **kwargs):
        calls.append(req.full_url)
        if '/food/123' in req.full_url:
            raise HTTPError(req.full_url, 404, 'synthetic', Message(), io.BytesIO())
        return ProviderReply(json.dumps({'foods': [raw]}).encode())
    monkeypatch.setattr(usda, 'urlopen', provider)
    response = client.post('/api/foods/usda/prepare', json={'fdc_id': 123, 'query': 'potatoes'}, headers=headers)
    assert response.status_code == 200, response.text
    original = response.json()['original']
    assert len(calls) == 2
    assert original['source']['acquisition_mode'] == 'search_fallback'
    assert original['derivation']['protein_g']['assumed_unit'] == 'G'
    assert original['derivation']['protein_g']['observation']['raw_amount'] == '1.5'
    assert original['derivation']['fat_g']['unknown_reason'] == 'unsupported_unit'
    assert original['derivation']['calories_kcal']['factor'] == 1 / 4.184
    assert original['portion_selection']['collection'] == 'foodPortions'
    assert original['portion_selection']['index'] == 1

@pytest.mark.parametrize('corruption', ['projection', 'missing_head', 'malformed_head', 'malformed_source', 'wrong_source_identity', 'head_gap'])
def test_corrupt_storage_fails_closed_on_every_state_lane(lane, corruption):
    from app import personal_foods
    client, headers = lane
    result, commit = save(client, headers, request(prepare(client, headers)), 'food-version-corrupt')
    with db.connect() as conn:
        if corruption == 'projection':
            conn.execute("UPDATE foods SET name='drift'")
        elif corruption == 'head_gap':
            conn.execute('UPDATE personal_food_versions SET revision=7')
        elif corruption in ('missing_head', 'malformed_head'):
            conn.execute('DROP TRIGGER personal_food_revisions_no_delete')
            conn.execute('DELETE FROM personal_food_revisions')
            if corruption == 'malformed_head':
                value = {'name': 'hash-valid but invalid'}
                conn.execute('INSERT INTO personal_food_revisions(version_id,revision,payload_json,fingerprint) VALUES (1,1,?,?)', (personal_foods.canonical(value), personal_foods.fingerprint(value)))
        else:
            conn.execute('DROP TRIGGER usda_source_snapshots_no_update')
            original = prepare(client, headers)['original']
            if corruption == 'malformed_source':
                original['normalized'] = {'name': 'invalid'}
            else:
                original['source']['fdc_id'] = 456
            conn.execute('UPDATE usda_source_snapshots SET envelope_json=?, fingerprint=?', (personal_foods.canonical(original), personal_foods.fingerprint(original)))
    for route, body in [('/api/foods/usda/123/personal-version', None), ('/api/foods/usda/prepare', {'fdc_id': 123}), ('/api/foods/usda/cache', {'fdc_id': 123})]:
        response = client.get(route) if body is None else client.post(route, json=body, headers=headers)
        assert response.status_code == 503, response.text
    assert client.post('/api/foods/usda/123/personal-version', json=commit, headers=headers).status_code == 503


def test_version_identity_immutable_and_reads_explicit_transaction(lane, monkeypatch):
    import sqlite3
    from app import personal_foods
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-identity')
    with db.connect() as conn:
        for column, value in [('owner', "'other'"), ('fdc_id', '456'), ('food_id', '999'), ('source_snapshot_id', '999')]:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute('UPDATE personal_food_versions SET '+column+'='+value)
    original_state = personal_foods.state
    def checked(conn, *args, **kwargs):
        assert conn.in_transaction, 'state read lacks explicit snapshot'
        return original_state(conn, *args, **kwargs)
    monkeypatch.setattr(personal_foods, 'state', checked)
    prepare(client, headers)
    assert client.post('/api/foods/usda/cache', json={'fdc_id': 123}, headers=headers).status_code == 200

@pytest.mark.parametrize('body', ['null', '[]', 'true', '"string"', '{}', '{"food":NaN}', '{"food":Infinity}'])
def test_malformed_body_safe_rejection(lane, body):
    client, headers = lane
    with TestClient(app, raise_server_exceptions=False) as safe:
        safe.cookies.update(client.cookies)
        for route in ('/api/foods/usda/prepare', '/api/foods/usda/123/personal-version/review', '/api/foods/usda/123/personal-version'):
            assert safe.post(route, content=body, headers=headers | {'Content-Type': 'application/json'}).status_code == 422


def test_migration_twice_preserves_personal_and_legacy_rows(lane):
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-migrate')
    def snapshot():
        with db.connect() as conn:
            return {table: [tuple(row) for row in conn.execute('SELECT * FROM '+table)] for table in ('foods', 'nutrition_entries', 'usda_source_snapshots', 'personal_food_versions', 'personal_food_revisions', 'personal_food_save_operations')}
    before = snapshot()
    db.init_db(); db.init_db()
    assert snapshot() == before

@pytest.mark.parametrize('cell', ['factor', 'observation', 'normalized', 'portion', 'source_extra', 'receipt_shape', 'receipt_revision', 'projection_verified'])
def test_forged_hash_valid_evidence_rejected(lane, cell):
    from app import personal_foods as pf
    client, headers = lane
    prepared = prepare(client, headers)
    _, commit = save(client, headers, request(prepared), 'food-version-forged')
    with db.connect() as conn:
        if cell == 'projection_verified':
            conn.execute('UPDATE foods SET verified=0')
        elif cell.startswith('receipt'):
            conn.execute('DROP TRIGGER personal_food_save_operations_no_update')
            receipt = json.loads(conn.execute('SELECT result_json FROM personal_food_save_operations').fetchone()[0])
            if cell == 'receipt_shape':
                receipt['unexpected'] = 'forged'
            else:
                receipt['revision'] = True
            conn.execute('UPDATE personal_food_save_operations SET result_json=?', (pf.canonical(receipt),))
        else:
            value = prepared['original']
            if cell == 'factor': value['derivation']['protein_g']['factor'] = 1
            if cell == 'observation': value['source']['observations'][0]['amount'] = 800
            if cell == 'normalized': value['normalized']['protein_g'] = 9
            if cell == 'portion': value['portion_selection']['index'] = 999
            if cell == 'source_extra': value['source']['unexpected'] = {'private': 'forged'}
            conn.execute('DROP TRIGGER usda_source_snapshots_no_update')
            conn.execute('UPDATE usda_source_snapshots SET envelope_json=?,fingerprint=?', (pf.canonical(value), pf.fingerprint(value)))
    response = client.post('/api/foods/usda/123/personal-version', json=commit, headers=headers)
    assert response.status_code == 503, response.text


@pytest.mark.parametrize('grams', [True, 0.001])
def test_provider_unusable_portion_rejected(lane, monkeypatch, grams):
    client, headers = lane
    raw = {'fdcId': 123, 'dataType': 'Foundation', 'description': 'Potatoes',
           'foodPortions': [{'portionDescription': 'one', 'gramWeight': grams}]}
    monkeypatch.setattr(usda, 'urlopen', lambda *a, **k: ProviderReply(json.dumps(raw).encode()))
    response = client.post('/api/foods/usda/prepare', json={'fdc_id': 123}, headers=headers)
    assert response.status_code == 422, response.text
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM usda_source_snapshots').fetchone()[0] == 0


@pytest.mark.parametrize('override,status', [
    ({'fdcId': 456}, 404), ({'fdcId': True}, 404),
    ({'dataType': 'Branded'}, 404), ({'food': []}, 404),
    ({'foodNutrients': [{'nutrientNumber': '203', 'value': float('nan')}]}, 422),
    ({'foodNutrients': [{'nutrientNumber': '203', 'value': float('inf')}]}, 422),
    ({'foodNutrients': [{'nutrientNumber': '203', 'value': {'nested': 1}}]}, 422),
    ({'foodPortions': [{'gramWeight': float('inf')}]}, 422),
])
def test_provider_identity_and_scalar_characterization(lane, monkeypatch, override, status):
    client, headers = lane
    raw = {'fdcId': 123, 'dataType': 'Foundation', 'description': 'Potatoes'} | override
    monkeypatch.setattr(usda, 'urlopen', lambda *a, **k: ProviderReply(json.dumps(raw).encode()))
    response = client.post('/api/foods/usda/prepare', json={'fdc_id': 123}, headers=headers)
    assert response.status_code == status, response.text
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM usda_source_snapshots').fetchone()[0] == 0


@pytest.mark.parametrize('foods', [None, {}, [True], [{'fdcId': 456}]])
def test_fallback_bad_collection_characterization(lane, monkeypatch, foods):
    from urllib.error import HTTPError
    client, headers = lane
    calls = []
    def provider(req, **kwargs):
        calls.append(req.full_url)
        if '/food/123' in req.full_url:
            raise HTTPError(req.full_url, 404, 'synthetic', Message(), io.BytesIO())
        return ProviderReply(json.dumps({'foods': foods}).encode())
    monkeypatch.setattr(usda, 'urlopen', provider)
    response = client.post('/api/foods/usda/prepare', json={'fdc_id': 123, 'query': 'potatoes'}, headers=headers)
    assert response.status_code == (422 if not isinstance(foods, list) else 404)
    assert len(calls) == 2
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM usda_source_snapshots').fetchone()[0] == 0


@pytest.mark.parametrize('same_key', [True, False])
def test_simultaneous_first_save_serialized(lane, same_key):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException
    from app import personal_foods
    client, headers = lane
    payload = request(prepare(client, headers))
    reviewed = client.post('/api/foods/usda/123/personal-version/review', json=payload, headers=headers).json()
    barrier = Barrier(2)
    def worker(index):
        commit = payload | {'review_fingerprint': reviewed['review_fingerprint'], 'idempotency_key': 'food-version-race'+str(0 if same_key else index)}
        barrier.wait()
        try:
            with db.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return personal_foods.save(conn, 'owner', 123, commit)
        except HTTPException as exc:
            return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, [0, 1]))
    if same_key:
        assert sorted(result['duplicate'] for result in results) == [False, True]
        assert results[0]['accepted'] == results[1]['accepted']
    else:
        assert sum(result == 409 for result in results) == 1
    with db.connect() as conn:
        for table in ('foods', 'personal_food_versions', 'personal_food_revisions', 'personal_food_save_operations'):
            assert conn.execute('SELECT count(*) FROM '+table).fetchone()[0] == 1
