from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path

from fastapi.routing import APIRoute
from pydantic import BaseModel

from app import main

SLICE1_SCHEMA_CONTRACT_SHA256 = "9fad9517880750a66323068021fd855a1a07602fd435d20942afa3964b17c24f"
DAILY_NUTRITION_SCHEMA_CONTRACT_SHA256 = "da9129aeb1be4263e3d673cbc9ebefb6f922a2f28fe7c1890746fe8c3552cc27"
SUGGESTION_DECISION_CONTRACT_SHA256 = "757b2074659db6efecea0aff6a0c41486c83a4694853da60ce2f6f0b498e0b69"
# Repinned once the handler documented its one regeneration. The hash covers
# the route description too, and that prose is the *only* delta: the path, the
# method, the request body and the three-field WeeklyNoteRequest schema are
# byte-identical, which the assertions around the hash still check by name.
WEEKLY_NOTE_CONTRACT_SHA256 = "0fbd0c4704fafe1f8cdb260e4c663ccda1ec5dc04f8c7cfc6350baf1d2b0b4ad"

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads(
    (ROOT / "tests/contracts/api_route_manifest_v78.json").read_text(encoding="utf-8")
)

# Issue #22 phase 2 appends exactly these two routes after every pre-existing
# route. They are asserted by content (path/methods/name/status_code) and by
# position (the last two entries), not by a hardcoded absolute index, since
# the absolute index also counts non-APIRoute entries (e.g. the /static
# mount) that are not this contract's concern.
NEW_ROUTES_SUFFIX = [
    {"path": "/api/foods/cnf/search", "methods": ["GET"], "name": "search_cnf_reference_foods", "status_code": None},
    {
        "path": "/api/nutrition/{entry_date}/log-cnf-food",
        "methods": ["POST"],
        "name": "log_cnf_food",
        "status_code": None,
    },
]

# The only new OpenAPI contract surface phase 2 introduces: two additive
# paths and one additive request-body schema (the search route takes no body
# model). Excluding exactly these reproduces the pre-phase-2 projection
# byte-for-byte, proving every pre-existing path/schema is unchanged.
# Reliable meal logging appends only its reviewed catalog batch routes.
NEW_ROUTES_SUFFIX += [
    {"path": "/api/nutrition/{entry_date}/batch-review", "methods": ["POST"], "name": "review_catalog_meal", "status_code": None},
    {"path": "/api/nutrition/{entry_date}/batch", "methods": ["POST"], "name": "log_catalog_meal", "status_code": None},
]
NEW_ROUTES_SUFFIX += [
    {"path": "/api/nutrition/entries/{entry_id}/edit", "methods": ["GET"], "name": "read_logged_entry", "status_code": None},
    {"path": "/api/nutrition/entries/{entry_id}/correction-review", "methods": ["POST"], "name": "review_logged_entry", "status_code": None},
    {"path": "/api/nutrition/entries/{entry_id}/correction", "methods": ["POST"], "name": "correct_logged_entry", "status_code": None},
]
NEW_ROUTES_SUFFIX += [
    {"path": "/api/body-metrics/{metric_id}/delete-review", "methods": ["GET"], "name": "review_body_metric_delete", "status_code": None},
    {"path": "/api/body-metrics/{metric_id}/restore-review", "methods": ["GET"], "name": "review_body_metric_restore", "status_code": None},
    {"path": "/api/body-metrics/{metric_id}/correction", "methods": ["POST"], "name": "correct_body_metric", "status_code": None},
]
NEW_ROUTES_SUFFIX += [
    {"path": "/api/workouts/{workout_id}/delete-review", "methods": ["GET"], "name": "review_workout_delete", "status_code": None},
    {"path": "/api/workouts/{workout_id}/restore-review", "methods": ["GET"], "name": "review_workout_restore", "status_code": None},
    {"path": "/api/workouts/{workout_id}/correction", "methods": ["POST"], "name": "correct_workout", "status_code": None},
]
NEW_ROUTES_SUFFIX += [
    {"path": "/api/nutrition/{entry_date}/delete-review", "methods": ["GET"], "name": "review_nutrition_summary_delete", "status_code": None},
    {"path": "/api/nutrition/{entry_date}/restore-review", "methods": ["GET"], "name": "review_nutrition_summary_restore", "status_code": None},
    {"path": "/api/nutrition/{entry_date}/correction", "methods": ["POST"], "name": "correct_nutrition_summary", "status_code": None},
]
# Append-only owner nutrition guidance; preserve the historical prefix.
NEW_ROUTES_SUFFIX += [
    {"path": "/api/coaching/daily-nutrition", "methods": ["GET"], "name": "daily_nutrition", "status_code": None},
]
# Weight explorer adds exactly one read-only path, without new model schemas.
WEIGHTS_PATH = "/api/weights"
TRENDS_ROUTE = {"path": "/api/trends", "methods": ["GET"], "name": "trends", "status_code": None}
BARCODE_CORRECTION_ROUTE = {"path": "/api/foods/barcode/{barcode}/correction", "methods": ["POST"], "name": "correct_barcode_candidate", "status_code": None}
# S14 appends exactly one read: the owner's full data export. Certified on its
# own hash below, then projected away like every other additive surface.
EXPORT_ROUTE = {"path": "/api/export", "methods": ["GET"], "name": "export_owner_data", "status_code": None}
EXPORT_CONTRACT_SHA256 = "ba4df907b44b9e05929c520e6cbf32d3924b284d29c7ff21cbd7a6ab0db0da64"
# S17 appends exactly the four cardio-session routes, in this order, after the
# S14 export. Certified on their own hash below, then projected away like every
# other additive surface, so every pre-existing path and schema hashes unchanged.
CARDIO_ROUTES = [
    {"path": "/api/cardio-sessions", "methods": ["GET"], "name": "list_cardio_sessions", "status_code": None},
    {"path": "/api/cardio-sessions", "methods": ["POST"], "name": "create_cardio_session", "status_code": None},
    {"path": "/api/cardio-sessions/{session_id}", "methods": ["PUT"], "name": "update_cardio_session", "status_code": None},
    {"path": "/api/cardio-sessions/{session_id}", "methods": ["DELETE"], "name": "delete_cardio_session", "status_code": None},
]
CARDIO_PATHS = ["/api/cardio-sessions", "/api/cardio-sessions/{session_id}"]
# S22 moved this pin once, and the diff against `main` is the one optional
# `idempotency_key` property asserted below plus three descriptions — a route
# docstring *is* the OpenAPI description. Same two paths, same four methods,
# same three required fields, additionalProperties still false, every one of
# them asserted below. Nothing else structural moved.
CARDIO_CONTRACT_SHA256 = "4f39a57f34e1496f666c5b7385e045fca67c317a318738929e2642e9ee29a14e"
# S19 appends exactly the five daily-checklist routes, in this order, after the
# S17 cardio sessions. Certified on their own hash below, then projected away
# like every other additive surface, so every pre-existing path and schema
# hashes unchanged.
CHECKLIST_ROUTES = [
    {"path": "/api/checklist", "methods": ["GET"], "name": "read_checklist", "status_code": None},
    {"path": "/api/checklist/items", "methods": ["POST"], "name": "create_checklist_item", "status_code": None},
    {"path": "/api/checklist/items/{item_id}", "methods": ["PUT"], "name": "update_checklist_item", "status_code": None},
    {"path": "/api/checklist/items/{item_id}/position", "methods": ["POST"], "name": "move_checklist_item", "status_code": None},
    {"path": "/api/checklist/items/{item_id}/check", "methods": ["PUT"], "name": "check_checklist_item", "status_code": None},
]
CHECKLIST_PATHS = [
    "/api/checklist", "/api/checklist/items", "/api/checklist/items/{item_id}",
    "/api/checklist/items/{item_id}/position", "/api/checklist/items/{item_id}/check",
]
CHECKLIST_MODELS = ["ChecklistCheckRequest", "ChecklistItemRequest", "ChecklistMoveRequest"]
# S22 moved this pin once, and the diff against `main` is two strings: the edit
# route's docstring gained the restore-is-a-new-item paragraph and the check
# route's gained its future-date sentence. Same five paths, same methods, same
# three models with the same properties and required fields,
# additionalProperties still false, all asserted below. Prose only.
CHECKLIST_CONTRACT_SHA256 = "7b7137a69e02de98840a457114708dd1a4b18bb6ff42f8b25ebbd6121276c600"
# S18 appends exactly the four sleep-night routes, in this order, after the S19
# daily checklist. Certified on their own hash below, then projected away like
# every other additive surface, so every pre-existing path and schema hashes
# unchanged.
SLEEP_ROUTES = [
    {"path": "/api/sleep-nights", "methods": ["GET"], "name": "list_sleep_nights", "status_code": None},
    {"path": "/api/sleep-nights", "methods": ["POST"], "name": "save_sleep_night", "status_code": None},
    {"path": "/api/sleep-nights/{night_id}", "methods": ["PUT"], "name": "update_sleep_night", "status_code": None},
    {"path": "/api/sleep-nights/{night_id}", "methods": ["DELETE"], "name": "delete_sleep_night", "status_code": None},
]
SLEEP_PATHS = ["/api/sleep-nights", "/api/sleep-nights/{night_id}"]
# S20 moved this pin once, and the diff against `main` is one string: the save
# route's docstring gained its BEGIN IMMEDIATE paragraph, and a route docstring
# *is* the OpenAPI description. Nothing structural moved — same two paths, same
# four methods, same five properties, same three required fields,
# additionalProperties still false, all asserted above. Prose only.
SLEEP_CONTRACT_SHA256 = "474c4783bd7e9069b8c8b98203d7fe2c75c3f2246cc65393e61d351ab7e548a5"
# S52 appends exactly one read after the S18 sleep nights: one lift's logged
# sessions, newest first, with its best set and estimated 1RM. It takes no body
# and declares no model, so it adds no component schema. Certified on its own
# hash below, then projected away like every other additive surface, so every
# pre-existing path and schema hashes unchanged.
EXERCISE_HISTORY_ROUTE = {"path": "/api/exercises/history", "methods": ["GET"], "name": "read_exercise_history", "status_code": None}
EXERCISE_HISTORY_CONTRACT_SHA256 = "897a9b9562a1519810708963fe904b657d6e0c4ffab5d050c3839c172e5d1ce9"
SUGGESTION_DECISION_PATH = "/api/coaching/weekly-suggestion/decision"
NEW_ROUTES_SUFFIX += [
    {"path": WEIGHTS_PATH, "methods": ["GET"], "name": "weight_measurements", "status_code": None},
]
NEW_PATHS = {route["path"] for route in NEW_ROUTES_SUFFIX}
NEW_SCHEMA_NAMES = {"CnfAddRequest", "BatchReview", "BatchCommit", "BatchItem", "ChangeRequest", "CommitChange", "Replacement", "CommitCorrection", "CommitWorkoutCorrection", "CommitNutritionDayCorrection"}

# S13 appends exactly one write: the owner's Approve / Not now on the one weekly
# coaching suggestion. Declared after NEW_PATHS/NEW_SCHEMA_NAMES on purpose —
# the predecessor projection certifies this path and its model on their own hash
# and then removes them, so they are deliberately not expected to survive it.
NEW_ROUTES_SUFFIX += [
    {"path": SUGGESTION_DECISION_PATH, "methods": ["POST"],
     "name": "post_weekly_suggestion_decision", "status_code": None},
]
# S13 step 2 appends exactly one more write: the optional weekly note. Same
# treatment — certified on its own hash below, then projected away.
WEEKLY_NOTE_PATH = "/api/coaching/weekly-note"
NEW_ROUTES_SUFFIX += [
    {"path": WEEKLY_NOTE_PATH, "methods": ["POST"],
     "name": "post_weekly_note", "status_code": None},
]


# S27 adds exactly one route, and it publishes no new API surface: HEAD on the
# static root, so an uptime monitor reads the shell's status instead of a 405
# (code review #10 residue). It is declared immediately after the GET it
# delegates to and kept out of the schema, which is why the OpenAPI contract
# hashes below did not move at all. Asserted by content and by position, then
# projected away so the historical route prefix still compares byte-for-byte.
ROOT_HEAD_ROUTE = {"path": "/", "methods": ["HEAD"], "name": "index_head", "status_code": None}


PERSONAL_ROUTES = [
    {"path": "/api/foods/personal", "methods": ["GET"], "name": "read_personal_food_library", "status_code": None},
    {'path': '/api/foods/{food_id}', 'methods': ['GET'], 'name': 'read_catalog_food', 'status_code': None},
    {'path': '/api/foods/usda/prepare', 'methods': ['POST'], 'name': 'prepare_personal_usda', 'status_code': None},
    {'path': '/api/foods/usda/{fdc_id}/personal-version', 'methods': ['GET'], 'name': 'read_personal_usda', 'status_code': None},
    {'path': '/api/foods/usda/{fdc_id}/personal-version/review', 'methods': ['POST'], 'name': 'review_personal_usda', 'status_code': None},
    {'path': '/api/foods/usda/{fdc_id}/personal-version', 'methods': ['POST'], 'name': 'save_personal_usda', 'status_code': None},
]

def _predecessor_openapi():
    import copy
    document = copy.deepcopy(main.app.openapi())
    # Issue #309 adds only plate meal context; the label contract stays closed.
    schemas = document['components']['schemas']
    correction = document['paths'].pop(BARCODE_CORRECTION_ROUTE['path'])
    assert set(correction) == {'post'}
    assert correction['post']['requestBody']['content']['application/json']['schema'] == {'$ref': '#/components/schemas/BarcodeCorrectionRequest'}
    assert schemas.pop('BarcodeCorrectionRequest')['required'] == ['food', 'original']
    snapshot = schemas.pop('OffCorrectionSnapshot')
    assert 'fetched_at' in snapshot['properties']
    plate = schemas.pop('PlateVisionAnalysisRequest')
    note = plate['properties'].pop('note')
    assert note == {
        'anyOf': [{'type': 'string', 'maxLength': 200}, {'type': 'null'}],
        'title': 'Note',
    }
    assert 'note' not in plate.get('required', [])
    assert plate.pop('title') == 'PlateVisionAnalysisRequest'
    assert plate.pop('description') == 'Ephemeral meal context; never stored in the spend ledger.'
    label = schemas['VisionAnalysisRequest']
    assert plate == {key: value for key, value in label.items() if key not in ('title', 'description')}
    assert label['additionalProperties'] is False
    new_description = 'One confirmed photo. Only the plate subclass accepts an optional meal note.'
    old_description = 'One confirmed photo. There is no field for a note, prompt, or free text.'
    assert label['description'].startswith(new_description)
    label['description'] = label['description'].replace(new_description, old_description, 1)
    plate_body = document['paths']['/api/nutrition/meal-photo/analyze']['post']['requestBody']['content']['application/json']
    assert plate_body['schema'] == {'$ref': '#/components/schemas/PlateVisionAnalysisRequest'}
    plate_body['schema'] = {'$ref': '#/components/schemas/VisionAnalysisRequest'}
    assert document['paths']['/api/nutrition-label/analyze']['post']['requestBody']['content']['application/json']['schema'] == plate_body['schema']
    # Evening check-in adds only an optional fat goal to the JSON settings model.
    fat_goal = document['components']['schemas']['Goals']['properties'].pop('fat_g')
    assert fat_goal == {
        'anyOf': [{'type': 'number', 'minimum': 0.0}, {'type': 'null'}],
        'title': 'Fat G',
    }
    # Certify the four additive S17 cardio paths and their one request model,
    # then project them away. Cardio is a new table and a new surface: it must
    # not be able to change any sentence the earlier contract already makes.
    cardio_paths = {path: document['paths'].pop(path) for path in CARDIO_PATHS}
    cardio_schema = document['components']['schemas'].pop('CardioSession')
    assert sorted(cardio_paths['/api/cardio-sessions']) == ['get', 'post']
    assert sorted(cardio_paths['/api/cardio-sessions/{session_id}']) == ['delete', 'put']
    # No field for calories burned, heart rate, pace or a device id: the server
    # would have to invent every one of them. S22 adds exactly one field, and it
    # is not about the session at all — it is the client's own name for one
    # intended save, so a double tap logs one walk (code review N7). It stays
    # optional, so a client that does not send it is logging a session rather
    # than failing to.
    assert sorted(cardio_schema['properties']) == [
        'activity', 'date', 'distance_km', 'duration_min', 'effort',
        'idempotency_key', 'note'
    ]
    assert cardio_schema['properties']['idempotency_key'] == {
        'anyOf': [
            {'type': 'string', 'maxLength': 200, 'minLength': 8,
             'pattern': '^[A-Za-z0-9._~-]+$'},
            {'type': 'null'},
        ],
        'title': 'Idempotency Key',
    }
    assert cardio_schema['additionalProperties'] is False
    assert cardio_schema['required'] == ['date', 'activity', 'duration_min']
    assert _contract_hash(
        cardio_paths, {'schemas': {'CardioSession': cardio_schema}}
    ) == CARDIO_CONTRACT_SHA256
    # Certify the five additive S19 checklist paths and their three request
    # models, then project them away. The checklist is two new tables and a new
    # surface: it must not be able to change any sentence the earlier contract
    # already makes.
    checklist_paths = {path: document['paths'].pop(path) for path in CHECKLIST_PATHS}
    checklist_schemas = {name: document['components']['schemas'].pop(name) for name in CHECKLIST_MODELS}
    assert sorted(checklist_paths['/api/checklist']) == ['get']
    assert sorted(checklist_paths['/api/checklist/items']) == ['post']
    assert sorted(checklist_paths['/api/checklist/items/{item_id}']) == ['put']
    assert sorted(checklist_paths['/api/checklist/items/{item_id}/position']) == ['post']
    assert sorted(checklist_paths['/api/checklist/items/{item_id}/check']) == ['put']
    # An item is a name and whether it still counts. No schedule, weekday mask,
    # target count or streak: the owner is given no way to state any of them.
    assert sorted(checklist_schemas['ChecklistItemRequest']['properties']) == ['archived', 'name']
    assert checklist_schemas['ChecklistItemRequest']['required'] == ['name']
    assert sorted(checklist_schemas['ChecklistCheckRequest']['properties']) == ['date', 'done']
    assert sorted(checklist_schemas['ChecklistMoveRequest']['properties']) == ['direction']
    assert all(schema['additionalProperties'] is False for schema in checklist_schemas.values())
    assert _contract_hash(
        checklist_paths, {'schemas': checklist_schemas}
    ) == CHECKLIST_CONTRACT_SHA256
    # Certify the four additive S18 sleep paths and their one request model,
    # then project them away, for the same reason as cardio above.
    sleep_paths = {path: document['paths'].pop(path) for path in SLEEP_PATHS}
    sleep_schema = document['components']['schemas'].pop('SleepNight')
    assert sorted(sleep_paths['/api/sleep-nights']) == ['get', 'post']
    assert sorted(sleep_paths['/api/sleep-nights/{night_id}']) == ['delete', 'put']
    # No field for a duration, a sleep score, stages, HRV or a device: the
    # duration is computed from the two times, and the rest are not observed.
    assert sorted(sleep_schema['properties']) == [
        'bed_time', 'note', 'quality', 'wake_date', 'wake_time'
    ]
    assert sleep_schema['additionalProperties'] is False
    assert sleep_schema['required'] == ['wake_date', 'bed_time', 'wake_time']
    assert _contract_hash(
        sleep_paths, {'schemas': {'SleepNight': sleep_schema}}
    ) == SLEEP_CONTRACT_SHA256
    # Certify the one read-only S52 lift history before projecting it away: a
    # GET with no request body and no new schema.
    lift_history = document['paths'].pop(EXERCISE_HISTORY_ROUTE['path'])
    assert set(lift_history) == {'get'}
    assert 'requestBody' not in lift_history['get']
    # Three query parameters plus the session cookie every owner read declares.
    assert [(item['name'], item['in']) for item in lift_history['get']['parameters']] == [
        ('exercise', 'query'), ('limit', 'query'), ('offset', 'query'), ('health_os_session', 'cookie'),
    ]
    assert _contract_hash({EXERCISE_HISTORY_ROUTE['path']: lift_history}, {}) == EXERCISE_HISTORY_CONTRACT_SHA256
    # Certify the one read-only S14 addition before projecting it away. It takes
    # no parameters and declares no model, so it adds no component schema.
    data_export = document['paths'].pop(EXPORT_ROUTE['path'])
    assert set(data_export) == {'get'}
    assert 'requestBody' not in data_export['get']
    assert _contract_hash({EXPORT_ROUTE['path']: data_export}, {}) == EXPORT_CONTRACT_SHA256
    # Certify only the named read-only addition before projecting it away.
    trends = document['paths'].pop(TRENDS_ROUTE['path'])
    assert _contract_hash({TRENDS_ROUTE['path']: trends}, {}) == (
        'eca0f64ed7a515379870564da3e10eec23f79b831a7c2827653f31fbd2c1f69c'
    )
    for route in PERSONAL_ROUTES:
        methods = document['paths'][route['path']]
        del methods[route['methods'][0].lower()]
        if not methods:
            del document['paths'][route['path']]
    for name in ('LogFoodRequest', 'RecipeIngredientInput', 'BatchItem'):
        field = document['components']['schemas'][name]['properties'].pop('expected_personal_revision')
        assert field == {'anyOf': [{'type': 'integer', 'exclusiveMinimum': 0.0}, {'type': 'null'}], 'title': 'Expected Personal Revision'}
    # S13 adds two optional own-target fields to the coaching profile snapshot:
    # a signed weekly rate and a goal weight, both nullable and never required.
    profile = document['components']['schemas']['CoachingProfileRequest']
    for field, title, bounds in (
        ('target_rate_kg_per_week', 'Target Rate Kg Per Week', (-1.0, 0.75)),
        ('goal_weight_kg', 'Goal Weight Kg', (20.0, 400.0)),
    ):
        added = profile['properties'].pop(field)
        assert added == {
            'anyOf': [{'type': 'number', 'minimum': bounds[0], 'maximum': bounds[1]},
                      {'type': 'null'}],
            'title': title,
        }, (field, added)
        assert field not in profile.get('required', [])
    # Certify the one additive write path and its one request model, then project
    # them away so every pre-existing path and schema hashes unchanged.
    decision = document['paths'].pop(SUGGESTION_DECISION_PATH)
    decision_schema = document['components']['schemas'].pop('WeeklySuggestionDecisionRequest')
    assert _contract_hash(
        {SUGGESTION_DECISION_PATH: decision},
        {'schemas': {'WeeklySuggestionDecisionRequest': decision_schema}},
    ) == SUGGESTION_DECISION_CONTRACT_SHA256
    note = document['paths'].pop(WEEKLY_NOTE_PATH)
    note_schema = document['components']['schemas'].pop('WeeklyNoteRequest')
    # The note request has no field for text, a prompt, a model or a number:
    # the server owns every one of those, so the request model is three values.
    assert sorted(note_schema['properties']) == ['date', 'suggestion_id', 'week_start']
    assert note_schema['additionalProperties'] is False
    assert _contract_hash(
        {WEEKLY_NOTE_PATH: note},
        {'schemas': {'WeeklyNoteRequest': note_schema}},
    ) == WEEKLY_NOTE_CONTRACT_SHA256
    # v117 adds only an optional, restricted provenance discriminator to manual entries.
    source = document['components']['schemas']['NutritionEntry']['properties'].pop('source')
    assert source == {'type': 'string', 'enum': ['manual', 'photo_estimate'], 'title': 'Source', 'default': 'manual'}
    assert 'source' not in document['components']['schemas']['NutritionEntry'].get('required', [])
    return document


def _route_manifest() -> list[dict[str, object]]:
    return [
        {
            "index": index,
            "path": route.path_format,
            "methods": sorted(route.methods or []),
            "name": route.name,
            "status_code": route.status_code,
        }
        for index, route in enumerate(main.app.routes)
        if isinstance(route, APIRoute)
    ]


def _contract_hash(paths: dict, components: dict) -> str:
    contract = {"paths": paths, "components": components}
    payload = json.dumps(
        contract,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _openapi_contract_hash() -> str:
    openapi = main.app.openapi()
    return _contract_hash(openapi.get("paths", {}), openapi.get("components", {}))


def _old_projection_contract_hash() -> str:
    """Recompute the exact pre-phase-2 hash by excluding only what's additive."""
    openapi = _predecessor_openapi()
    old_paths = {path: value for path, value in openapi.get("paths", {}).items() if path not in NEW_PATHS}
    components = openapi.get("components", {})
    old_components = {
        **components,
        "schemas": {
            name: value
            for name, value in components.get("schemas", {}).items()
            if name not in NEW_SCHEMA_NAMES
        },
    }
    # v89 deliberately adds revision/review requirements to existing reuse.
    # Project those exact fields out to retain the earlier unaffected contract.
    import copy
    old_components = copy.deepcopy(old_components)
    for name, fields in {
        'RepeatEntryRequest': ['expected_revision'],
        'CopyNutritionRequest': ['review_fingerprint', 'idempotency_key'],
        # Astra Slice 4 deliberately makes saved-meal apply and recipe log
        # explicit reviewed, replay-safe commits.
        'ApplyMealTemplateRequest': ['review_fingerprint', 'idempotency_key'],
        'LogRecipeRequest': ['review_fingerprint', 'idempotency_key'],
    }.items():
        for field in fields:
            old_components['schemas'][name]['properties'].pop(field)
    old_components['schemas']['ApplyMealTemplateRequest']['description'] = (
        "Append a template's snapshot items into a target meal on a target date.\n\n"
        "``target_date`` defaults to today (the diary's default date). Applying is\n"
        "always append-only: nothing on the target day is read for deletion/overwrite."
    )
    old_components['schemas']['LogRecipeRequest']['description'] = (
        "Log a chosen number/amount of portions of a recipe into the diary.\n\n"
        "``portions`` is in the recipe's yield unit (servings or grams). ``target_date``\n"
        "defaults to today. Logging is always append-only: nothing on the target day\n"
        "is read for deletion/overwrite."
    )
    old_paths['/api/meal-templates/{template_id}/apply']['post']['description'] = (
        "Append a template's snapshot items into the target day/meal (append-only)."
    )
    old_paths['/api/recipes/{recipe_id}/log']['post']['description'] = (
        "Append one immutable diary snapshot for a chosen portion of a recipe."
    )
    old_paths['/api/recipes/{recipe_id}/preview']['get']['description'] = (
        "Preview the scaled ingredient/nutrition totals for a portion, writing nothing."
    )
    recipe_preview = old_paths['/api/recipes/{recipe_id}/preview']['get']['parameters']
    old_paths['/api/recipes/{recipe_id}/preview']['get']['parameters'] = [
        parameter for parameter in recipe_preview if parameter.get('name') != 'notes'
    ]
    # Astra Slice 1 deliberately requires replay identity for body creates and
    # replay identity plus a revision precondition for body edits.
    for field in ('idempotency_key', 'expected_revision'):
        old_components['schemas']['BodyMetric']['properties'].pop(field)
        old_components['schemas']['Workout']['properties'].pop(field)
    workout_update = old_paths['/api/workouts/{workout_id}']['put']
    workout_update['parameters'] = [
        parameter
        for parameter in workout_update.get('parameters', [])
        if parameter.get('name') not in {'expected_revision', 'idempotency_key'}
    ]
    return _contract_hash(old_paths, old_components)


def test_task8_route_order_methods_names_and_status_codes_are_pinned() -> None:
    routes = _route_manifest()
    names = [route["name"] for route in routes]
    assert names.count("index_head") == 1
    assert names.count("index") == 1
    # One root policy, two methods: HEAD sits directly behind the GET route
    # whose handler it calls, and the GET route itself is untouched.
    assert names.index("index") + 1 == names.index("index_head")
    assert {key: value for key, value in routes[names.index("index")].items()
            if key != 'index'} == {"path": "/", "methods": ["GET"], "name": "index", "status_code": None}
    assert {key: value for key, value in routes[names.index("index_head")].items()
            if key != 'index'} == ROOT_HEAD_ROUTE
    routes = [route for route in routes if route["name"] != "index_head"]
    assert {key: value for key, value in routes[-1].items() if key != 'index'} == EXERCISE_HISTORY_ROUTE
    assert sum(route['path'] == EXERCISE_HISTORY_ROUTE['path'] for route in routes) == 1
    routes = routes[:-1]
    assert [{key: value for key, value in route.items() if key != 'index'}
            for route in routes[-4:]] == SLEEP_ROUTES
    for sleep_route in SLEEP_ROUTES:
        assert sum(route['path'] == sleep_route['path']
                   and route['methods'] == sleep_route['methods'] for route in routes) == 1
    routes = routes[:-4]
    assert [{key: value for key, value in route.items() if key != 'index'}
            for route in routes[-5:]] == CHECKLIST_ROUTES
    for checklist_route in CHECKLIST_ROUTES:
        assert sum(route['path'] == checklist_route['path']
                   and route['methods'] == checklist_route['methods'] for route in routes) == 1
    routes = routes[:-5]
    assert [{key: value for key, value in route.items() if key != 'index'}
            for route in routes[-4:]] == CARDIO_ROUTES
    for cardio_route in CARDIO_ROUTES:
        assert sum(route['path'] == cardio_route['path']
                   and route['methods'] == cardio_route['methods'] for route in routes) == 1
    routes = routes[:-4]
    assert {key: value for key, value in routes[-1].items() if key != 'index'} == EXPORT_ROUTE
    assert sum(route['path'] == EXPORT_ROUTE['path'] for route in routes) == 1
    routes = routes[:-1]
    assert {key: value for key, value in routes[-1].items() if key != 'index'} == BARCODE_CORRECTION_ROUTE
    assert sum(route['path'] == BARCODE_CORRECTION_ROUTE['path'] for route in routes) == 1
    routes = routes[:-1]
    assert {key: value for key, value in routes[-1].items() if key != 'index'} == TRENDS_ROUTE
    assert sum(route['path'] == TRENDS_ROUTE['path'] for route in routes) == 1
    routes = routes[:-1]
    additions = [{k:v for k,v in route.items() if k != 'index'} for route in routes if route['name'] in {r['name'] for r in PERSONAL_ROUTES}]
    assert additions == PERSONAL_ROUTES
    routes = [route for route in routes if route['name'] not in {r['name'] for r in PERSONAL_ROUTES}]
    assert MANIFEST["route_count"] == 90
    old_prefix = [{key: value for key, value in route.items() if key != "index"} for route in routes[:90]]
    pinned = [{key: value for key, value in route.items() if key != "index"} for route in MANIFEST["routes"]]
    assert old_prefix == pinned

    new_suffix = [{key: value for key, value in route.items() if key != "index"} for route in routes[90:]]
    assert new_suffix == NEW_ROUTES_SUFFIX
    assert len(routes) == 110


def test_task8_openapi_request_and_response_contract_is_pinned() -> None:
    """Certify the exact additive path separately; retain all historical pins."""
    openapi = _predecessor_openapi()
    assert _contract_hash({WEIGHTS_PATH: openapi["paths"][WEIGHTS_PATH]}, {}) == (
        "783265d8832f445e7970ecdac4889c1c35fc24b93df90adae186509bfcb86b9b"
    )
    assert _contract_hash(
        {path: value for path, value in openapi["paths"].items() if path != WEIGHTS_PATH},
        openapi.get("components", {}),
    ) == DAILY_NUTRITION_SCHEMA_CONTRACT_SHA256
    assert _contract_hash(
        {path: value for path, value in openapi["paths"].items() if path not in {"/api/coaching/daily-nutrition", WEIGHTS_PATH}},
        openapi.get("components", {}),
    ) == SLICE1_SCHEMA_CONTRACT_SHA256
    assert _openapi_contract_hash() != MANIFEST["schema_contract_sha256"]
    # ...but excluding exactly that additive surface reproduces the original
    # pinned hash, proving no pre-existing path/schema changed.
    assert _old_projection_contract_hash() == MANIFEST["schema_contract_sha256"]
    openapi = _predecessor_openapi()
    assert NEW_PATHS <= set(openapi.get("paths", {}))
    assert NEW_SCHEMA_NAMES <= set(openapi.get("components", {}).get("schemas", {}))


def test_task8_main_keeps_legacy_request_model_reexports_during_extraction() -> None:
    exported = sorted(
        name
        for name, value in vars(main).items()
        if inspect.isclass(value)
        and issubclass(value, BaseModel)
        and value is not BaseModel
    )
    assert exported == sorted([
        *MANIFEST["main_model_reexports"], "PlateVisionAnalysisRequest",
        "BarcodeCorrectionRequest", "OffCorrectionSnapshot",
        "WeeklySuggestionDecisionRequest", "WeeklyNoteRequest", "CardioSession",
        *CHECKLIST_MODELS,
        "SleepNight",
    ])


def test_s52_lift_history_is_an_authenticated_read_only_owner_surface() -> None:
    from app import auth
    route = next(route for route in main.app.routes
                 if isinstance(route, APIRoute) and route.name == EXERCISE_HISTORY_ROUTE['name'])
    assert [item.call for item in route.dependant.dependencies] == [auth.require_user_read_only]
    assert route.methods == {'GET'}


def test_personal_food_successor_routes_use_exact_auth_and_body_contracts() -> None:
    """Additions are authenticated owner surfaces, never public provider metadata."""
    from app import auth
    document = main.app.openapi()
    routes = {route.name: route for route in main.app.routes if isinstance(route, APIRoute)}
    for expected in PERSONAL_ROUTES:
        route = routes[expected['name']]
        dependency = auth.require_user_read_only if expected['methods'] == ['GET'] else auth.require_csrf
        assert [item.call for item in route.dependant.dependencies] == [dependency]
        operation = document['paths'][expected['path']][expected['methods'][0].lower()]
        assert operation['responses']['200']['content']['application/json']['schema']['type'] == 'object'
        if expected['methods'] == ['POST']:
            assert operation['requestBody']['required'] is True
            assert operation['requestBody']['content']['application/json']['schema']['type'] == 'object'
        else:
            assert 'requestBody' not in operation
    assert routes['read_catalog_food'].path == '/api/foods/{food_id:int}'
    ordered = list(routes)
    assert ordered.index('read_personal_food_library') + 1 == ordered.index('read_catalog_food')
