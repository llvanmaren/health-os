import json
from app import db, foods
from test_personal_foods import lane, prepare, request, save

DATE = '2026-01-15'


def selected(client):
    return client.get('/api/foods/search?q=My').json()['foods'][0]


def batch_request(food):
    return {'meal': 'Lunch', 'items': [{'food_id': food['id'], 'quantity': 100, 'unit': 'g', 'catalog_fingerprint': food['review_fingerprint'], 'expected_personal_revision': food['personal_version']['revision']}]}


def test_personal_batch_freezes_provenance_unknowns_and_stale_review(lane):
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-provenance')
    food = selected(client)
    payload = batch_request(food)
    reviewed = client.post(f'/api/nutrition/{DATE}/batch-review', json=payload, headers=headers)
    assert reviewed.status_code == 200, reviewed.text
    snapshot = reviewed.json()['entries'][0]['portion']['food']
    assert snapshot['personal_version'] == food['personal_version']
    assert snapshot['personal_version']['food_id'] == food['id']
    commit = payload | {'review_fingerprint': reviewed.json()['review_fingerprint'], 'idempotency_key': 'batch-personal-provenance'}
    added = client.post(f'/api/nutrition/{DATE}/batch', json=commit, headers=headers)
    assert added.status_code == 200, added.text
    entry_id = added.json()['ids'][0]
    with db.connect() as conn:
        before = conn.execute('SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?', (entry_id,)).fetchone()[0]
    newer = request(prepare(client, headers))
    newer['food']['protein_g'] = 50
    save(client, headers, newer, 'food-version-provenance-new')
    assert client.post(f'/api/nutrition/{DATE}/batch-review', json=payload, headers=headers).status_code == 409
    assert client.post(f'/api/nutrition/{DATE}/batch', json=commit, headers=headers).json()['duplicate'] is True
    with db.connect() as conn:
        assert conn.execute('SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?', (entry_id,)).fetchone()[0] == before
        knowledge = json.loads(conn.execute("SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key=?", (str(entry_id),)).fetchone()[0])['nutrients']
        assert knowledge['calories']['value'] is None
        assert knowledge['sugar_g']['value'] == 0
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET username='foreign'")
    assert client.post(f'/api/nutrition/{DATE}/batch', json=commit, headers=headers).status_code == 409


def test_recipe_capture_keeps_personal_revision_after_save(lane):
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-recipe')
    food = selected(client)
    payload = {'name': 'Synthetic recipe', 'yield_quantity': 1, 'yield_unit': 'serving', 'ingredients': [{'food_id': food['id'], 'quantity': 100, 'unit': 'g', 'expected_personal_revision': 1}]}
    response = client.post('/api/recipes', json=payload, headers=headers)
    assert response.status_code == 200, response.text
    ingredient = response.json()['recipe']['ingredients'][0]
    assert ingredient['personal_version'] == food['personal_version']
    newer = request(prepare(client, headers))
    newer['food']['protein_g'] = 50
    save(client, headers, newer, 'food-version-recipe-new')
    assert client.post('/api/recipes', json=payload, headers=headers).status_code == 409
    detail = client.get(f"/api/recipes/{response.json()['id']}").json()['recipe']
    assert detail['ingredients'][0]['personal_version']['revision'] == 1
    assert detail['totals']['protein_g'] == 1.2
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET username='foreign'")
    assert client.post('/api/recipes', json=payload, headers=headers).status_code == 404


def test_legacy_add_personal_requires_revision_and_usage_is_owner_bound(lane):
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-direct-add')
    food = selected(client)
    payload = {'meal': 'Lunch', 'food_id': food['id'], 'quantity': 100, 'unit': 'g'}
    assert client.post(f'/api/nutrition/{DATE}/log-food', json=payload, headers=headers).status_code == 428
    with db.connect() as conn:
        foods.bump_food_usage(conn, food['id'])
        foods.bump_food_usage(conn, food['id'], owner='foreign')
        assert foods.get_food(conn, food['id'], owner='owner')['use_count'] == 0
    payload['expected_personal_revision'] = 1
    added = client.post(f'/api/nutrition/{DATE}/log-food', json=payload, headers=headers)
    assert added.status_code == 200, added.text
    with db.connect() as conn:
        snapshot = json.loads(conn.execute('SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?', (added.json()['id'],)).fetchone()[0])
        assert snapshot['food']['personal_version']['revision'] == 1
