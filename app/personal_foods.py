"""Owner-bound USDA originals, reviewed revisions and durable save receipts.

This foundation does not yet authorize personal rows in every legacy consumer.
Do not expose a client editor until the consumer inventory is closed.
"""
import hashlib
import json
import math
import re

from fastapi import HTTPException
from . import foods, usda
from .nutrition_math import NUTRIENT_KEYS

EDITABLE = ('name', 'brand', *NUTRIENT_KEYS, 'serving_quantity_g', 'serving_label')
REVIEW_KEYS = {'schema_version', 'source_snapshot_id', 'source_fingerprint',
               'expected_revision', 'expected_version_fingerprint', 'food'}


def reject(code, message):
    raise HTTPException(code, detail=message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def identity(value):
    if type(value) is not int or not 0 < value <= 9007199254740991:
        reject(422, 'Invalid FDC identity')
    return value


def validate(payload, save=False):
    keys = REVIEW_KEYS | ({'review_fingerprint', 'idempotency_key'} if save else set())
    if set(payload) != keys or type(payload['schema_version']) is not int or payload['schema_version'] != 1:
        reject(422, 'Invalid correction schema')
    if type(payload['expected_revision']) is not int or not 0 <= payload['expected_revision'] <= 9007199254740991:
        reject(422, 'Invalid expected revision')
    identity(payload['source_snapshot_id'])
    for key in ('source_fingerprint', 'expected_version_fingerprint') + (('review_fingerprint',) if save else ()):
        if not isinstance(payload[key], str) or not re.fullmatch('[a-f0-9]{64}', payload[key]):
            reject(422, 'Invalid fingerprint')
    food = payload['food']
    if not isinstance(food, dict) or set(food) != set(EDITABLE):
        reject(422, 'All editable fields, including nulls, are required')
    for key in ('name', 'brand', 'serving_label'):
        if not isinstance(food[key], str) or len(food[key]) > 200:
            reject(422, 'Invalid food text')
    if not food['name'].strip() or food['name'] != food['name'].strip():
        reject(422, 'Food name is required without surrounding whitespace')
    for key in (*NUTRIENT_KEYS, 'serving_quantity_g'):
        value = food[key]
        if value is not None and (type(value) not in (int, float) or value < 0 or value > 1e9 or not math.isfinite(value)):
            reject(422, 'Invalid nutrient or serving value')
    grams = food['serving_quantity_g']
    if grams is not None and grams <= 0 or bool(food['serving_label']) != (grams is not None):
        reject(422, 'A labelled serving requires positive grams and a label')
    if save and (not isinstance(payload['idempotency_key'], str) or not re.fullmatch(r'food-version-[A-Za-z0-9_-]{1,100}', payload['idempotency_key'])):
        reject(422, 'Invalid operation key')


def scalar(value, limit=200):
    if value is not None and (type(value) not in (str, int, float, bool) or
                              isinstance(value, str) and len(value) > limit or
                              type(value) is int and abs(value) > 10**100 or
                              type(value) is float and not math.isfinite(value)):
        reject(422, 'Unusable bounded provider scalar')
    return value


def collection(raw, key, limit=512):
    value = raw.get(key, [])
    if not isinstance(value, list) or len(value) > limit:
        reject(422, 'Unusable bounded provider collection')
    return value


def acquire(fdc_id, query=''):
    mode = 'detail'
    try:
        raw = usda.fetch_usda_food(fdc_id)
        if not isinstance(raw, dict):
            reject(422, 'Unusable provider detail')
        raw = raw.get('food', raw)
    except usda.UsdaNotFound:
        if not usda.is_substantive_query(query):
            raise
        mode = 'search_fallback'
        results = usda.fetch_usda_search(query, page_size=usda.MAX_PAGE_SIZE)
        if not isinstance(results, dict):
            reject(422, 'Unusable provider search')
        candidates = collection(results, 'foods', usda.MAX_PAGE_SIZE)
        raw = next((f for f in candidates if isinstance(f, dict) and type(f.get('fdcId')) is int and f['fdcId'] == fdc_id), {})
    if not isinstance(raw, dict) or type(raw.get('fdcId')) is not int or raw['fdcId'] != fdc_id:
        raise usda.UsdaNotFound('Selected USDA identity unavailable')
    # Project before normalization: unrelated nested provider fields never enter evidence.
    clean = {'fdcId': fdc_id}
    for key in ('dataType', 'description', 'lowercaseDescription', 'brandOwner', 'brandName'):
        value = scalar(raw.get(key))
        if value is not None and not isinstance(value, str):
            reject(422, 'Unusable provider text')
        if value is not None:
            clean[key] = value
    observations = []
    clean['foodNutrients'] = []
    for index, item in enumerate(collection(raw, 'foodNutrients')):
        if not isinstance(item, dict):
            observations.append({'index': index, 'number': None, 'unit': None, 'raw_amount': None, 'amount': None, 'reason': 'malformed_observation'})
            continue
        nested = item.get('nutrient', {})
        if not isinstance(nested, dict):
            reject(422, 'Unusable provider nutrient')
        number = scalar(item.get('nutrientNumber') or nested.get('number'))
        unit = scalar(item.get('unitName') or nested.get('unitName') or '')
        amount = scalar(item.get('value') if item.get('value') is not None else item.get('amount'))
        if not isinstance(unit, str):
            reject(422, 'Unusable provider unit')
        n = str(number).strip() if number is not None else None
        u = unit.strip().upper()
        parsed = None if isinstance(amount, bool) else usda._positive(amount)
        reason = 'missing_identifier' if n is None else 'missing_amount' if amount is None else 'invalid_amount' if parsed is None else None
        obs = {'index': index, 'number': n, 'raw_number': number, 'unit': u, 'raw_unit': unit, 'raw_amount': amount, 'amount': parsed, 'reason': reason}
        if n in {*usda._NUTRIENT_NUMBERS, '208', '268'} or n is None:
            observations.append(obs)
        clean['foodNutrients'].append({'nutrientNumber': n, 'unitName': u, 'value': parsed})
    portions = []
    for key, label_key in (('foodMeasures', 'disseminationText'), ('foodPortions', 'portionDescription')):
        clean[key] = []
        for index, portion in enumerate(collection(raw, key, 128)):
            if not isinstance(portion, dict):
                reject(422, 'Unusable provider portion')
            label, grams = scalar(portion.get(label_key)), scalar(portion.get('gramWeight'))
            if label is not None and not isinstance(label, str):
                reject(422, 'Unusable provider portion label')
            if isinstance(grams, bool):
                reject(422, 'Boolean provider portion weight')
            clean[key].append({label_key: label, 'gramWeight': grams})
            portions.append({'collection': key, 'index': index, 'label': label, 'raw_grams': grams, 'grams': None if isinstance(grams, bool) else usda._positive(grams)})
    normalized = usda.normalize_usda_food(clean)
    if normalized is None:
        raise usda.UsdaNotFound('Selected USDA food unavailable')
    validate_stored_food({k: normalized[k] for k in EDITABLE})
    derivation = derive(observations)
    chosen = next((o for o in portions if o['grams'] is not None and o['grams'] > 0 and isinstance(o['label'], str) and o['label'].strip() and o['label'].strip().casefold() != 'quantity not specified'), None)
    envelope = {'schema_version': 1, 'normalization_version': 'usda-v2',
                'source': {'fdc_id': fdc_id, 'data_type': normalized['data_type'],
                           'description': normalized['name'], 'brand': normalized['brand'],
                           'acquisition_mode': mode, 'fetched_at': normalized['fetched_at'],
                           'attribution': usda.ATTRIBUTION, 'url': f'https://fdc.nal.usda.gov/food-details/{fdc_id}/nutrients',
                           'observations': observations, 'portions': portions},
                'normalized': {k: normalized[k] for k in EDITABLE}, 'derivation': derivation,
                'portion_selection': {'rule': 'first positive labelled non-placeholder portion',
                                      'collection': chosen['collection'] if chosen else None, 'index': chosen['index'] if chosen else None,
                                      'grams': normalized['serving_quantity_g'], 'label': normalized['serving_label']}}
    if len(canonical(envelope).encode()) > 65536:
        reject(422, 'Source evidence exceeds bounded envelope')
    return envelope


def derive(observations):
    derivation = {}
    for key in NUTRIENT_KEYS:
        selected, factor, reason = None, None, 'missing_observation'
        candidates = [o for o in observations if (o['number'] in ('208', '268') if key == 'calories_kcal' else usda._NUTRIENT_NUMBERS.get(o['number']) == key)]
        if key == 'calories_kcal':
            candidates.sort(key=lambda o: o['number'] != '208')
        for obs in candidates:
            if obs['reason']:
                reason = obs['reason']; continue
            unit = obs['unit'].replace('µ', 'U')
            units = {'KCAL': 1, '': 1} if obs['number'] == '208' else {'KJ': 1 / 4.184, '': 1 / 4.184} if obs['number'] == '268' else {'MG': 1, '': 1, 'G': 1000, 'UG': .001, 'MCG': .001} if key == 'sodium_mg' else {'G': 1, '': 1, 'MG': .001, 'UG': .000001, 'MCG': .000001}
            if unit not in units:
                reason = 'unsupported_unit'; continue
            selected, factor, reason = obs, units[unit], None
            break
        assumed = None if not selected or selected['unit'] else 'KCAL' if selected['number'] == '208' else 'KJ' if selected['number'] == '268' else 'MG' if key == 'sodium_mg' else 'G'
        derivation[key] = {'observation': selected, 'factor': factor, 'assumed_unit': assumed,
                           'rule': 'amount * factor' if selected else None, 'rounding': 'Python round(value, 1)', 'unknown_reason': reason}
    return derivation


def validate_stored_food(food):
    validate({'schema_version': 1, 'source_snapshot_id': 1, 'source_fingerprint': 'a'*64,
              'expected_revision': 0, 'expected_version_fingerprint': 'a'*64, 'food': food})


def validate_evidence(original):
    """Recompute claims from bounded raw observations, without provider I/O."""
    source = original['source']
    if type(original['schema_version']) is not int or original['normalization_version'] != 'usda-v2':
        raise ValueError('Unsupported evidence schema')
    if set(source) != {'fdc_id', 'data_type', 'description', 'brand', 'acquisition_mode', 'fetched_at', 'attribution', 'url', 'observations', 'portions'} or type(source['fdc_id']) is not int:
        raise ValueError
    if not isinstance(source['fetched_at'], str) or not 1 <= len(source['fetched_at']) <= 80:
        raise ValueError
    observations = collection(source, 'observations')
    previous = -1
    for obs in observations:
        index = obs['index']
        if type(index) is not int or not previous < index < 512:
            raise ValueError
        previous = index
        if obs.get('reason') == 'malformed_observation':
            if canonical(obs) != canonical({'index': index, 'number': None, 'unit': None, 'raw_amount': None, 'amount': None, 'reason': 'malformed_observation'}):
                raise ValueError
            continue
        if set(obs) != {'index', 'number', 'raw_number', 'unit', 'raw_unit', 'raw_amount', 'amount', 'reason'}:
            raise ValueError
        number, unit, amount = (scalar(obs[k]) for k in ('raw_number', 'raw_unit', 'raw_amount'))
        if not isinstance(unit, str):
            raise ValueError
        number = str(number).strip() if number is not None else None
        parsed = None if isinstance(amount, bool) else usda._positive(amount)
        reason = 'missing_identifier' if number is None else 'missing_amount' if amount is None else 'invalid_amount' if parsed is None else None
        expected = {'index': index, 'number': number, 'raw_number': obs['raw_number'], 'unit': unit.strip().upper(), 'raw_unit': unit, 'raw_amount': amount, 'amount': parsed, 'reason': reason}
        if canonical(obs) != canonical(expected) or number not in {*usda._NUTRIENT_NUMBERS, '208', '268', None}:
            raise ValueError
    expected_derivation = derive(observations)
    if canonical(original['derivation']) != canonical(expected_derivation):
        raise ValueError
    for key, claim in expected_derivation.items():
        obs = claim['observation']
        expected = round(obs['amount'] * claim['factor'], 1) if obs else None
        if original['normalized'][key] != expected:
            raise ValueError
    portions = collection(source, 'portions', 256)
    counters = {'foodMeasures': 0, 'foodPortions': 0}
    chosen = None
    seen_detail = False
    for portion in portions:
        if set(portion) != {'collection', 'index', 'label', 'raw_grams', 'grams'}:
            raise ValueError
        kind = portion['collection']
        if kind not in counters or type(portion['index']) is not int or portion['index'] != counters[kind] or counters[kind] >= 128 or kind == 'foodMeasures' and seen_detail:
            raise ValueError
        seen_detail |= kind == 'foodPortions'
        counters[kind] += 1
        label, raw = scalar(portion['label']), scalar(portion['raw_grams'])
        if label is not None and not isinstance(label, str) or isinstance(raw, bool):
            raise ValueError
        grams = usda._positive(raw)
        if canonical(grams) != canonical(portion['grams']):
            raise ValueError
        if chosen is None and grams is not None and grams > 0 and isinstance(label, str) and label.strip() and label.strip().casefold() != 'quantity not specified':
            chosen = portion
    expected = {'rule': 'first positive labelled non-placeholder portion', 'collection': chosen['collection'] if chosen else None, 'index': chosen['index'] if chosen else None, 'grams': round(chosen['grams'], 1) if chosen else None, 'label': chosen['label'].strip() if chosen else ''}
    if canonical(original['portion_selection']) != canonical(expected) or original['normalized']['serving_quantity_g'] != expected['grams'] or original['normalized']['serving_label'] != expected['label']:
        raise ValueError


def validate_receipt(conn, owner, fdc_id, payload, receipt, request_hash):
    try:
        accepted = json.loads(receipt['result_json'])
        if set(accepted) != {'version_id', 'food_id', 'revision', 'fingerprint', 'source_snapshot_id', 'idempotency_key', 'request_fingerprint'}:
            raise ValueError
        for key in ('version_id', 'food_id', 'revision', 'source_snapshot_id'):
            identity(accepted[key])
        if accepted['idempotency_key'] != payload['idempotency_key'] or accepted['request_fingerprint'] != request_hash or accepted['fingerprint'] != fingerprint(payload['food']) or accepted['source_snapshot_id'] != payload['source_snapshot_id']:
            raise ValueError
        version = conn.execute('SELECT * FROM personal_food_versions WHERE id=? AND owner=? AND fdc_id=?', (accepted['version_id'], owner, fdc_id)).fetchone()
        revision = conn.execute('SELECT * FROM personal_food_revisions WHERE version_id=? AND revision=?', (accepted['version_id'], accepted['revision'])).fetchone()
        if not version or not revision or version['food_id'] != accepted['food_id'] or version['source_snapshot_id'] != accepted['source_snapshot_id'] or revision['fingerprint'] != accepted['fingerprint'] or canonical(json.loads(revision['payload_json'])) != canonical(payload['food']):
            raise ValueError
        return accepted
    except (ValueError, KeyError, TypeError, OverflowError, HTTPException, RecursionError):
        reject(503, 'Stored save receipt unavailable')


def state(conn, owner, fdc_id, snapshot_id=None):
    version = conn.execute('SELECT * FROM personal_food_versions WHERE owner=? AND fdc_id=?', (owner, fdc_id)).fetchone()
    if version:
        snapshot_id = version['source_snapshot_id']
    if snapshot_id is None:
        row = conn.execute('SELECT id FROM usda_source_snapshots WHERE owner=? AND fdc_id=? ORDER BY id LIMIT 1', (owner, fdc_id)).fetchone()
        snapshot_id = row['id'] if row else None
    source = conn.execute('SELECT * FROM usda_source_snapshots WHERE id=? AND owner=? AND fdc_id=?', (snapshot_id, owner, fdc_id)).fetchone()
    if source is None:
        reject(503 if version else 404, 'Prepared USDA original not found')
    try:
        original = json.loads(source['envelope_json'])
        if fingerprint(original) != source['fingerprint']:
            raise ValueError
        if set(original) != {'schema_version', 'normalization_version', 'source', 'normalized', 'derivation', 'portion_selection'} or original['schema_version'] != 1 or original['normalization_version'] not in ('usda-v1', 'usda-v2'):
            raise ValueError
        evidence = original['source']
        if evidence['fdc_id'] != fdc_id or evidence['data_type'] not in usda.ALLOWED_DATA_TYPES or evidence['acquisition_mode'] not in ('detail', 'search_fallback') or evidence['url'] != f'https://fdc.nal.usda.gov/food-details/{fdc_id}/nutrients' or evidence['attribution'] != usda.ATTRIBUTION:
            raise ValueError
        if set(original['derivation']) != set(NUTRIENT_KEYS):
            raise ValueError
        validate_evidence(original)
        baseline = original['normalized']
        validate_stored_food(baseline)
        if baseline['name'] != evidence['description'] or baseline['brand'] != evidence['brand']:
            raise ValueError
        revision = 0
        if version:
            row = conn.execute('SELECT * FROM personal_food_revisions WHERE version_id=? AND revision=?', (version['id'], version['revision'])).fetchone()
            baseline = json.loads(row['payload_json'])
            if fingerprint(baseline) != row['fingerprint']:
                raise ValueError
            validate_stored_food(baseline)
            revision = version['revision']
            if type(revision) is not int or revision < 1:
                raise ValueError
            revisions = conn.execute('SELECT count(*),min(revision),max(revision) FROM personal_food_revisions WHERE version_id=?', (version['id'],)).fetchone()
            if tuple(revisions) != (revision, 1, revision):
                raise ValueError
            projection = foods.get_food(conn, version['food_id'], owner=owner)
            if projection is None or any(projection[k] != baseline[k] for k in EDITABLE) or projection['source'] != 'user' or projection['source_id'] != str(fdc_id) or projection['barcode'] != '' or projection['verified'] is not True:
                raise ValueError
    except (ValueError, KeyError, TypeError, OverflowError, HTTPException, RecursionError):
        reject(503, 'Stored correction evidence unavailable')
    return {'fdc_id': fdc_id, 'source_snapshot_id': source['id'], 'source_fingerprint': source['fingerprint'],
            'expected_revision': revision, 'expected_version_fingerprint': fingerprint(baseline),
            'baseline': baseline, 'original': original,
            'food': foods.get_food(conn, version['food_id'], owner=owner) if version else None,
            'version_id': version['id'] if version else None}


def review(conn, owner, fdc_id, payload):
    validate(payload)
    current = state(conn, owner, fdc_id, payload['source_snapshot_id'])
    for key in ('source_snapshot_id', 'source_fingerprint', 'expected_revision', 'expected_version_fingerprint'):
        if current[key] != payload[key]:
            reject(409, 'Correction baseline is stale; read and review again')
    changes = {k: {'before': current['original']['normalized'][k], 'after': payload['food'][k]}
               for k in EDITABLE if current['original']['normalized'][k] != payload['food'][k]}
    return {'food': payload['food'], 'changes': changes,
            'review_fingerprint': fingerprint({'protocol': 'personal-usda-v1', 'owner': owner, 'fdc_id': fdc_id, 'request': payload}),
            'add_requires_independent_review': True}


def save(conn, owner, fdc_id, payload):
    validate(payload, save=True)
    semantic = {k: v for k, v in payload.items() if k != 'idempotency_key'}
    request_hash = fingerprint({'protocol': 'personal-usda-v1', 'owner': owner, 'fdc_id': fdc_id, 'request': semantic})
    key = payload['idempotency_key']
    receipt = conn.execute('SELECT * FROM personal_food_save_operations WHERE owner=? AND idempotency_key=?', (owner, key)).fetchone()
    if receipt:
        if receipt['request_fingerprint'] != request_hash:
            reject(409, 'Operation key already used for different content')
        accepted = validate_receipt(conn, owner, fdc_id, payload, receipt, request_hash)
        return {'accepted': accepted, 'duplicate': True, 'current': state(conn, owner, fdc_id)}
    review_payload = {k: payload[k] for k in REVIEW_KEYS}
    reviewed = review(conn, owner, fdc_id, review_payload)
    if reviewed['review_fingerprint'] != payload['review_fingerprint']:
        reject(409, 'Reviewed correction fingerprint mismatch')
    current = state(conn, owner, fdc_id, payload['source_snapshot_id'])
    version_id = current['version_id']
    revision = current['expected_revision']
    food_hash = fingerprint(payload['food'])
    if not version_id:
        stored = foods.insert_food(conn, payload['food'] | {'source': 'user', 'source_id': str(fdc_id), 'barcode': '', 'verified': True})
        food_id = stored['id']
        version_id = conn.execute('INSERT INTO personal_food_versions(owner,fdc_id,food_id,source_snapshot_id,revision) VALUES (?,?,?,?,0)',
                                  (owner, fdc_id, food_id, current['source_snapshot_id'])).lastrowid
    else:
        food_id = current['food']['id']
    if revision == 0 or current['expected_version_fingerprint'] != food_hash:
        revision += 1
        conn.execute('UPDATE foods SET ' + ','.join(k+'=?' for k in EDITABLE) + ',updated_at=CURRENT_TIMESTAMP WHERE id=?',
                     (*[payload['food'][k] for k in EDITABLE], food_id))
        conn.execute('INSERT INTO personal_food_revisions(version_id,revision,payload_json,fingerprint) VALUES (?,?,?,?)',
                     (version_id, revision, canonical(payload['food']), food_hash))
        conn.execute('UPDATE personal_food_versions SET revision=? WHERE id=?', (revision, version_id))
    accepted = {'version_id': version_id, 'food_id': food_id, 'revision': revision, 'fingerprint': food_hash,
                'source_snapshot_id': current['source_snapshot_id'], 'idempotency_key': key, 'request_fingerprint': request_hash}
    conn.execute('INSERT INTO personal_food_save_operations(owner,idempotency_key,request_fingerprint,result_json) VALUES (?,?,?,?)',
                 (owner, key, request_hash, canonical(accepted)))
    return {'accepted': accepted, 'duplicate': False, 'current': state(conn, owner, fdc_id)}
