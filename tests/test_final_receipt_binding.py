"""Real review/Save bindings: owner/request semantic hash and no-op/replay."""
from app import personal_foods
from test_personal_foods import lane, prepare, request


def test_actual_review_receipt_binding_and_noop_newer_replay(lane):
    client, headers = lane
    baseline = prepare(client, headers)

    def submit(state, name, key):
        payload = request(state, name)
        review = client.post('/api/foods/usda/123/personal-version/review', json=payload, headers=headers)
        assert review.status_code == 200, review.text
        r = review.json()
        semantic = payload | {'review_fingerprint': r['review_fingerprint']}
        expected = personal_foods.fingerprint({'protocol': 'personal-usda-v1', 'owner': 'owner', 'fdc_id': 123, 'request': semantic})
        assert r['food_fingerprint'] == personal_foods.fingerprint(payload['food'])
        assert r['save_request_fingerprint'] == expected
        body = semantic | {'idempotency_key': key}
        saved = client.post('/api/foods/usda/123/personal-version', json=body, headers=headers)
        assert saved.status_code == 200, saved.text
        result = saved.json()
        assert result['accepted']['fingerprint'] == r['food_fingerprint']
        assert result['accepted']['request_fingerprint'] == expected
        return result, body

    first, _ = submit(baseline, 'Bound potatoes', 'food-version-binding-first')
    noop, frozen = submit(first['current'], 'Bound potatoes', 'food-version-binding-noop')
    assert noop['accepted']['revision'] == 1
    assert noop['current']['expected_revision'] == 1
    newer, _ = submit(noop['current'], 'Newer potatoes', 'food-version-binding-newer')
    assert newer['accepted']['revision'] == 2
    replay = client.post('/api/foods/usda/123/personal-version', json=frozen, headers=headers)
    assert replay.status_code == 200, replay.text
    result = replay.json()
    assert result['accepted'] == noop['accepted']
    assert result['current']['expected_revision'] == 2
    assert result['current']['baseline']['name'] == 'Newer potatoes'
    assert result['current']['expected_version_fingerprint'] != result['accepted']['fingerprint']
