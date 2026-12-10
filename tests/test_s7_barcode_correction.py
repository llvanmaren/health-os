"""First scan correction: synthetic database and provider only."""
import json
from fastapi.testclient import TestClient
from app import db, foods, off
from app.main import app
from test_personal_foods import lane

BARCODE = "1234567890123"
URL = f"/api/foods/barcode/{BARCODE}/correction"
ORIGINAL = dict(source="off", source_id=BARCODE, barcode=BARCODE,
                name="Penne Rigate 500 g", brand="Synthetic pasta", calories_kcal=500,
                protein_g=4, carbs_g=60, fat_g=12, fiber_g=None, sugar_g=2,
                saturated_fat_g=1, sodium_mg=10, serving_quantity_g=80,
                serving_label="80 g dry", verified=False)
CORRECTED = ORIGINAL | dict(name="Penne Rigate corrected", calories_kcal=350, protein_g=12, fat_g=2)
PAYLOAD = dict(food=CORRECTED, original=ORIGINAL)


def test_correction_snapshot_lookup_listing_and_history(lane, monkeypatch):
    client, headers = lane
    monkeypatch.setattr(off, "lookup_off_food", lambda *a, **kw: dict(ORIGINAL))
    assert client.get(f"/api/foods/barcode/{BARCODE}").json()["food"].get("id") is None
    prior = client.post('/api/nutrition/2026-10-14/log-food', headers=headers,
                        json=dict(meal='Lunch', quantity=100, unit='g', food=dict(name='Prior synthetic', calories_kcal=123))).json()
    response = client.post(URL, headers=headers, json=PAYLOAD)
    assert response.status_code == 200, response.text
    corrected = response.json()['food']
    assert corrected['source'] == 'user' and corrected['verified'] is True
    assert corrected['fiber_g'] is None
    with db.connect() as conn:
        rows = conn.execute('SELECT * FROM foods WHERE barcode=? ORDER BY id', (BARCODE,)).fetchall()
        assert len(rows) == 2
        original = dict(rows[0])
        for key, value in ORIGINAL.items():
            assert original[key] == value
        assert original['fetched_at']
        assert corrected['source_id'] == f"off:{original['id']}"
        assert conn.execute('SELECT count(*) FROM nutrition_entries').fetchone()[0] == 1
    assert client.get(f'/api/foods/barcode/{BARCODE}').json()['food'] == corrected
    for url in ['/api/foods/search?q=Penne', '/api/foods/search', '/api/foods/search?meal=Lunch', '/api/foods/personal']:
        matches = [f for f in client.get(url).json()['foods'] if f['barcode'] == BARCODE]
        assert [f['id'] for f in matches] == [corrected['id']]
    logged = client.post('/api/nutrition/2026-10-14/log-food', headers=headers,
                         json=dict(food_id=corrected['id'], meal='Dinner', quantity=100, unit='g'))
    assert logged.status_code == 200, logged.text
    diary = logged.json()['diary']
    assert diary['meals']['Lunch']['entries'] == prior['diary']['meals']['Lunch']['entries']
    entry = diary['meals']['Dinner']['entries'][0]
    assert entry['calories'] == 350 and entry['protein_g'] == 12 and entry['fat_g'] == 2
    # The legacy NOT NULL column is only a subtotal; authoritative knowledge
    # and the immutable portion snapshot must retain Unknown, never known zero.
    with db.connect() as conn:
        knowledge = json.loads(conn.execute("SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key=?", (str(entry['id']),)).fetchone()[0])
        snapshot = json.loads(conn.execute('SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?', (entry['id'],)).fetchone()[0])
    assert knowledge['nutrients']['fiber_g']['value'] is None
    assert knowledge['nutrients']['fiber_g']['unknown_count'] == 1
    assert knowledge['nutrients']['fiber_g']['known_count'] == 0
    assert snapshot['food']['fiber_g'] is None
    assert client.post(URL, headers=headers, json=PAYLOAD).status_code == 409
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM foods WHERE barcode=?', (BARCODE,)).fetchone()[0] == 2


def test_correction_auth_validation(lane):
    client, headers = lane
    with TestClient(app) as anonymous:
        assert anonymous.post(URL, json=PAYLOAD).status_code == 401
    assert client.post(URL, json=PAYLOAD).status_code == 403
    assert client.post('/api/foods/barcode/invalid/correction', headers=headers, json=PAYLOAD).status_code == 400
    for payload in [PAYLOAD | {'food': CORRECTED | {'barcode': '99999999'}},
                    PAYLOAD | {'original': ORIGINAL | {'barcode': '99999999'}},
                    PAYLOAD | {'original': ORIGINAL | {'source': 'user'}}]:
        assert client.post(URL, headers=headers, json=payload).status_code in (400, 422)
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM foods').fetchone()[0] == 0


def test_correction_transaction_rollback(lane, monkeypatch):
    client, headers = lane
    insert = foods.insert_food
    def fail_corrected(conn, food):
        if food['source'] == 'user':
            raise RuntimeError('synthetic second-write failure')
        return insert(conn, food)
    monkeypatch.setattr(foods, 'insert_food', fail_corrected)
    response = client.post(URL, headers=headers, json=PAYLOAD)
    assert response.status_code == 500
    assert response.json() == {'detail': 'Internal server error'}
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM foods').fetchone()[0] == 0
