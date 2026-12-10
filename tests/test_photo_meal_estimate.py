"""Reviewed photo estimates reuse diary storage and correction provenance."""
import subprocess
import uuid
from pathlib import Path
import pytest
from test_entry_correction_api import session


def test_photo_arithmetic():
    subprocess.run(['node', 'tests/assets/photo_meal_estimate_check.mjs'], check=True)


def test_photo_entry_provenance_unknowns_and_corrections(session):
    client, headers = session
    body = dict(date='2026-10-22', meal='Dinner', food_name='Photo meal', serving='1 meal', calories=450,
                source='photo_estimate', notes='Rice 100 g · ? kcal')
    response = client.post('/api/nutrition/2026-10-22/entries', json=body, headers=headers)
    assert response.status_code == 200, response.text
    entry_id = response.json()['id']
    entry = next(row for row in response.json()['diary']['entries'] if row['id'] == entry_id)
    assert entry['source'] == 'photo_estimate'
    assert entry['notes'] == body['notes']
    assert entry['nutrient_knowledge']['protein_g']['value'] is None
    path = f'/api/nutrition/entries/{entry_id}'
    for revision, action in enumerate(['edit', 'delete', 'restore']):
        correction = dict(action=action, expected_revision=revision, date=body['date'], meal='Lunch', notes=body['notes'], multiplier=1)
        review = client.post(path+'/correction-review', json=correction, headers=headers)
        assert review.status_code == 200, review.text
        correction.update(review_fingerprint=review.json()['review_fingerprint'], idempotency_key='photo-'+uuid.uuid4().hex)
        result = client.post(path+'/correction', json=correction, headers=headers)
        assert result.status_code == 200, result.text
        if action != 'delete':
            assert result.json()['entry']['source'] == 'photo_estimate'
            assert result.json()['entry']['notes'] == body['notes']
    for invalid in [dict(source='openai'), dict(notes='x'*501)]:
        rejected = client.post('/api/nutrition/2026-10-22/entries', json={**body, **invalid}, headers=headers)
        assert rejected.status_code == 422
