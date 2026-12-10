import json
import pytest
from fastapi import HTTPException
from app import db, foods
from test_personal_foods import lane, prepare, request, save
from test_personal_provenance import selected, batch_request, DATE


def add(client, headers, food):
    payload = batch_request(food)
    review = client.post(f'/api/nutrition/{DATE}/batch-review', json=payload, headers=headers)
    assert review.status_code == 200, review.text
    commit = payload | {'review_fingerprint': review.json()['review_fingerprint'], 'idempotency_key': 'batch-core-closure'}
    response = client.post(f'/api/nutrition/{DATE}/batch', json=commit, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()['ids'][0]


def test_historical_repeat_after_personal_save_preserves_values_metadata_usage(lane):
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-core-first')
    food = selected(client)
    entry_id = add(client, headers, food)
    with db.connect() as conn:
        old_portion = conn.execute('SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?', (entry_id,)).fetchone()[0]
        old_knowledge = conn.execute("SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key=?", (str(entry_id),)).fetchone()[0]
    newer = request(prepare(client, headers))
    newer['food']['protein_g'] = 50
    save(client, headers, newer, 'food-version-core-new')
    preview = client.get(f'/api/nutrition/entries/{entry_id}/repeat/preview').json()['preview']
    payload = {'expected_revision': preview['revision'], 'idempotency_key': 'repeat-core-closure', 'target_date': '2026-01-16', 'target_meal': 'Dinner'}
    repeat = client.post(f'/api/nutrition/entries/{entry_id}/repeat', json=payload, headers=headers)
    assert repeat.status_code == 200, repeat.text
    with db.connect() as conn:
        new_id = repeat.json()['id']
        assert conn.execute('SELECT protein_g FROM nutrition_entries WHERE id=?', (new_id,)).fetchone()[0] == 1.2
        assert conn.execute('SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?', (new_id,)).fetchone()[0] == old_portion
        assert conn.execute("SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key=?", (str(new_id),)).fetchone()[0] == old_knowledge
        assert foods.get_food(conn, food['id'], owner='owner')['use_count'] == 2
    assert client.post(f'/api/nutrition/entries/{entry_id}/repeat', json=payload, headers=headers).json()['duplicate'] is True
    with db.connect() as conn:
        assert foods.get_food(conn, food['id'], owner='owner')['use_count'] == 2
        conn.execute("UPDATE auth_sessions SET username='foreign'")
    # Historical owner-only diary architecture is not generalized account isolation;
    # foreign replay may not recover this personal-bound receipt.
    assert client.post(f'/api/nutrition/entries/{entry_id}/repeat', json=payload, headers=headers).status_code == 409


@pytest.mark.parametrize('tamper', ['nutrient', 'provenance', 'missing', 'stale'])
def test_central_personal_log_rejects_incoherent_dictionary_without_writes(lane, tamper):
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-core-log')
    food = selected(client)
    if tamper == 'nutrient':
        food['protein_g'] = 999
    elif tamper == 'provenance':
        food['personal_version']['source_fingerprint'] = 'a' * 64
    elif tamper == 'missing':
        del food['personal_version']
    else:
        newer = request(prepare(client, headers))
        newer['food']['protein_g'] = 50
        save(client, headers, newer, 'food-version-core-log-new')
    with db.connect() as conn:
        before = conn.total_changes
        with pytest.raises(HTTPException) as exc:
            foods.log_food_entry(conn, entry_date=DATE, meal='Lunch', food=food, grams=100,
                                 serving_desc='100 g', quantity=100, unit='g', owner='owner')
        assert exc.value.status_code == 409
        assert conn.total_changes == before
        assert conn.execute('SELECT count(*) FROM nutrition_entries').fetchone()[0] == 0
        assert foods.get_food(conn, food['id'], owner='owner')['use_count'] == 0


def test_reviewed_single_item_add_stale_commit_has_zero_writes(lane):
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-core-add')
    food = selected(client)
    payload = batch_request(food)
    review = client.post(f'/api/nutrition/{DATE}/batch-review', json=payload, headers=headers)
    assert review.status_code == 200
    commit = payload | {'review_fingerprint': review.json()['review_fingerprint'], 'idempotency_key': 'batch-core-stale'}
    newer = request(prepare(client, headers))
    newer['food']['protein_g'] = 50
    save(client, headers, newer, 'food-version-core-add-new')
    response = client.post(f'/api/nutrition/{DATE}/batch', json=commit, headers=headers)
    assert response.status_code == 409, response.text
    with db.connect() as conn:
        for table in ('nutrition_entries', 'nutrition_entry_portions', 'nutrition_batch_operations'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
        assert foods.get_food(conn, food['id'], owner='owner')['use_count'] == 0


def test_recipe_logged_portion_freezes_ingredient_provenance_and_repeats(lane):
    client, headers = lane
    save(client, headers, request(prepare(client, headers)), 'food-version-core-recipe')
    food = selected(client)
    response = client.post('/api/recipes', headers=headers, json={'name': 'Synthetic frozen recipe', 'yield_quantity': 1, 'yield_unit': 'serving', 'ingredients': [{'food_id': food['id'], 'quantity': 100, 'unit': 'g', 'expected_personal_revision': 1}]})
    assert response.status_code == 200, response.text
    recipe_id = response.json()['id']
    newer = request(prepare(client, headers))
    newer['food']['protein_g'] = 50
    save(client, headers, newer, 'food-version-core-recipe-new')
    review = client.get(f'/api/recipes/{recipe_id}/preview?portions=1&target_meal=Lunch&target_date={DATE}').json()
    response = client.post(f'/api/recipes/{recipe_id}/log', headers=headers, json={'meal': 'Lunch', 'portions': 1, 'target_date': DATE, 'review_fingerprint': review['review_fingerprint'], 'idempotency_key': 'recipe-core-closure'})
    assert response.status_code == 200, response.text
    entry_id = response.json()['id']
    with db.connect() as conn:
        portion = conn.execute('SELECT snapshot_json FROM nutrition_entry_recipe_provenance WHERE entry_id=?', (entry_id,)).fetchone()
        assert portion is not None, 'Recipe diary log lost frozen ingredient provenance'
        snapshot = json.loads(portion[0])
        assert snapshot['recipe']['ingredients'][0]['personal_version'] == food['personal_version']
        assert snapshot['recipe']['ingredients'][0]['protein_g'] == 1.2
    preview = client.get(f'/api/nutrition/entries/{entry_id}/repeat/preview').json()['preview']
    repeated = client.post(f'/api/nutrition/entries/{entry_id}/repeat', headers=headers, json={'expected_revision': preview['revision'], 'idempotency_key': 'repeat-core-recipe'})
    assert repeated.status_code == 200, repeated.text
    with db.connect() as conn:
        assert conn.execute('SELECT snapshot_json FROM nutrition_entry_recipe_provenance WHERE entry_id=?', (repeated.json()['id'],)).fetchone()[0] == portion[0]
