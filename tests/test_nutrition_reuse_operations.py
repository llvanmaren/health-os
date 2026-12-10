"""Astra S4: reviewed, replay-safe saved-meal and recipe mutations."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from test_api import auth_headers, client
from test_recipes import clear_all as clear_recipes
from test_recipes import make_recipe
from test_saved_meals import clear_all as clear_templates
from test_saved_meals import save_meal, seed_entry

from app.db import connect, init_db
from app.main import app

DATE = "2026-09-12"


def template_review(headers, template_id, *, meal="Lunch", day=DATE):
    response = client.get(
        f"/api/meal-templates/{template_id}/preview",
        params={"target_meal": meal, "target_date": day}, headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def template_apply(headers, template_id, review, key="saved-reuse-0001", **changes):
    payload = {
        "target_meal": review["target"]["meal"],
        "target_date": review["target"]["date"],
        "review_fingerprint": review["review_fingerprint"],
        "idempotency_key": key,
    }
    payload.update(changes)
    return client.post(f"/api/meal-templates/{template_id}/apply", json=payload, headers=headers)


def recipe_review(headers, recipe_id, *, portions=1, meal="Dinner", day=DATE, notes=""):
    response = client.get(
        f"/api/recipes/{recipe_id}/preview",
        params={"portions": portions, "target_meal": meal, "target_date": day, "notes": notes},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def recipe_log(headers, recipe_id, review, key="recipe-reuse-0001", **changes):
    payload = {
        "meal": review["target"]["meal"], "target_date": review["target"]["date"],
        "portions": review["plan"]["portions"], "notes": review["notes"],
        "review_fingerprint": review["review_fingerprint"], "idempotency_key": key,
    }
    payload.update(changes)
    return client.post(f"/api/recipes/{recipe_id}/log", json=payload, headers=headers)


@pytest.fixture(autouse=True)
def clean_reuse_state():
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_reuse_receipts")
    yield


def test_preview_is_read_only_fingerprinted_and_commit_requires_complete_review():
    clear_templates(); headers = auth_headers(); seed_entry()
    template_id = save_meal(headers).json()["id"]
    review = template_review(headers, template_id)
    assert len(review["review_fingerprint"]) == 64
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_reuse_receipts").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 1
    endpoint = f"/api/meal-templates/{template_id}/apply"
    assert client.post(endpoint, json={"target_meal": "Lunch", "target_date": DATE}, headers=headers).status_code == 428
    assert client.post(endpoint, json={
        "target_meal": "Lunch", "target_date": DATE,
        "review_fingerprint": "bad", "idempotency_key": "saved-reuse-bad",
    }, headers=headers).status_code == 422
    assert client.post(endpoint, json={
        "target_meal": "Lunch", "review_fingerprint": review["review_fingerprint"],
        "idempotency_key": "saved-reuse-nodate",
    }, headers=headers).status_code == 428


def test_saved_meal_lost_response_retry_is_exactly_once_and_preserves_knowledge():
    clear_templates(); headers = auth_headers(); seed_entry()
    template_id = save_meal(headers).json()["id"]
    review = template_review(headers, template_id)
    first = template_apply(headers, template_id, review).json()
    replay = template_apply(headers, template_id, review).json()
    assert first["duplicate"] is False and replay["duplicate"] is True
    assert replay["ids"] == first["ids"]
    assert first["original_ids"] == replay["original_ids"] == first["ids"]
    assert first["current_dates"] == replay["current_dates"] == [DATE]
    assert first["added"] == replay["added"] == 1
    with connect() as conn:
        assert conn.execute("SELECT use_count FROM meal_templates WHERE id=?", (template_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM nutrition_reuse_receipts WHERE idempotency_key='saved-reuse-0001'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE date=?", (DATE,)).fetchone()[0] == 1
        knowledge = conn.execute(
        "SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key=?",
            (str(first["ids"][0]),),
        ).fetchone()
        assert knowledge is not None


def test_recipe_replay_survives_source_delete_and_result_correction_or_delete():
    clear_recipes(); headers = auth_headers(); recipe_id = make_recipe(headers)[0].json()["id"]
    review = recipe_review(headers, recipe_id, notes="post workout")
    first = recipe_log(headers, recipe_id, review).json()
    assert first["original_ids"] == [first["id"]]
    assert first["current_dates"] == [DATE]
    correction_path = f"/api/nutrition/entries/{first['id']}"
    edit = {
        "action": "edit", "expected_revision": 0, "date": "2026-09-13",
        "meal": "Lunch", "notes": "corrected after recipe log", "multiplier": 2,
    }
    edit_review = client.post(
        correction_path + "/correction-review", json=edit, headers=headers
    ).json()
    corrected = client.post(
        correction_path + "/correction",
        json={**edit, "review_fingerprint": edit_review["review_fingerprint"],
              "idempotency_key": "recipe-result-edit-01"}, headers=headers,
    )
    assert corrected.status_code == 200, corrected.text
    with connect() as conn:
        conn.execute("DELETE FROM recipes WHERE id=?", (recipe_id,))
    replay = recipe_log(headers, recipe_id, review).json()
    assert replay["duplicate"] is True and replay["id"] == first["id"]
    assert replay["plan"] == first["plan"]
    assert replay["original_ids"] == first["original_ids"]
    assert replay["current_dates"] == ["2026-09-13"]
    assert set(replay["contexts"]) == {DATE, "2026-09-13"}
    current = replay["contexts"]["2026-09-13"]["diary"]["entries"]
    assert next(row for row in current if row["id"] == first["id"])["notes"] == "corrected after recipe log"

    delete = {
        "action": "delete", "expected_revision": 1, "date": "2026-09-13",
        "meal": "Lunch", "notes": "corrected after recipe log", "multiplier": 2,
    }
    delete_review = client.post(
        correction_path + "/correction-review", json=delete, headers=headers
    ).json()
    deleted = client.post(
        correction_path + "/correction",
        json={**delete, "review_fingerprint": delete_review["review_fingerprint"],
              "idempotency_key": "recipe-result-delete-01"}, headers=headers,
    )
    assert deleted.status_code == 200 and deleted.json()["entry"] is None
    deleted_replay = recipe_log(headers, recipe_id, review).json()
    assert deleted_replay["duplicate"] is True
    assert deleted_replay["original_ids"] == [first["id"]]
    assert deleted_replay["current_dates"] == []
    assert set(deleted_replay["contexts"]) == {DATE}
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE id=?", (first["id"],)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM nutrition_reuse_receipts WHERE idempotency_key='recipe-reuse-0001'").fetchone()[0] == 1


def test_source_change_archive_and_delete_before_first_commit_are_rejected_without_writes():
    clear_templates(); headers = auth_headers(); seed_entry(); tid = save_meal(headers).json()["id"]
    reviewed = template_review(headers, tid)
    with connect() as conn:
        conn.execute("UPDATE meal_template_items SET calories=calories+1 WHERE template_id=?", (tid,))
    assert template_apply(headers, tid, reviewed, key="saved-stale-edit").status_code == 409
    reviewed2 = template_review(headers, tid)
    client.patch(f"/api/meal-templates/{tid}", json={"is_archived": True}, headers=headers)
    assert template_apply(headers, tid, reviewed2, key="saved-stale-archive").status_code == 409

    clear_recipes(); rid = make_recipe(headers)[0].json()["id"]
    rreview = recipe_review(headers, rid)
    with connect() as conn:
        conn.execute("DELETE FROM recipes WHERE id=?", (rid,))
    assert recipe_log(headers, rid, rreview, key="recipe-stale-delete").status_code == 404
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_reuse_receipts").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE date=?", (DATE,)).fetchone()[0] == 0


def test_action_namespaced_key_collisions_and_changed_requests_return_409():
    clear_recipes(); headers = auth_headers(); rid = make_recipe(headers)[0].json()["id"]
    review = recipe_review(headers, rid)
    ok = recipe_log(headers, rid, review, key="shared-action-key"); assert ok.status_code == 200
    assert recipe_log(headers, rid, review, key="shared-action-key", portions=2).status_code == 409

    clear_templates(); seed_entry(); tid = save_meal(headers).json()["id"]
    treview = template_review(headers, tid)
    assert template_apply(headers, tid, treview, key="shared-action-key").status_code == 409


def test_shared_reuse_key_collisions_conflict_but_batch_and_body_ledgers_are_independent():
    clear_recipes(); headers = auth_headers(); rid = make_recipe(headers)[0].json()["id"]
    review = recipe_review(headers, rid)
    with connect() as conn:
        conn.execute(
            "INSERT INTO nutrition_reuse_receipts VALUES (?,?,?,CURRENT_TIMESTAMP)",
            ("copy-collision-key", "c" * 64, '{}'),
        )
        conn.execute(
            "INSERT INTO nutrition_reuse_receipts VALUES (?,?,?,CURRENT_TIMESTAMP)",
            ("repeat-collision-key", "d" * 64, '{}'),
        )
        conn.execute(
            "INSERT INTO nutrition_batch_operations VALUES (?,?,?,CURRENT_TIMESTAMP)",
            ("separate-ledger-key", "b" * 64, '[]'),
        )
        conn.execute(
            """INSERT INTO body_metric_operations
               (idempotency_key,request_fingerprint,operation_kind,target_metric_id,
                result_metric_id,result_revision,protocol)
               VALUES (?,?, 'create', NULL, 1, 0, 'test')""",
            ("separate-ledger-key", "a" * 64),
        )
    assert recipe_log(headers, rid, review, key="copy-collision-key").status_code == 409
    assert recipe_log(headers, rid, review, key="repeat-collision-key").status_code == 409
    independent = recipe_log(headers, rid, review, key="separate-ledger-key")
    assert independent.status_code == 200, independent.text
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_reuse_receipts WHERE idempotency_key='separate-ledger-key'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM nutrition_batch_operations WHERE idempotency_key='separate-ledger-key'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM body_metric_operations WHERE idempotency_key='separate-ledger-key'").fetchone()[0] == 1


def test_recipe_review_binds_notes_date_serving_and_source_definition():
    clear_recipes(); headers = auth_headers(); rid = make_recipe(headers)[0].json()["id"]
    review = recipe_review(headers, rid, notes="reviewed")
    for key, change in [
        ("recipe-changed-notes", {"notes": "other"}),
        ("recipe-changed-date", {"target_date": "2026-09-14"}),
        ("recipe-changed-serving", {"portions": 2}),
    ]:
        assert recipe_log(headers, rid, review, key=key, **change).status_code == 409
    with connect() as conn:
        conn.execute("UPDATE recipe_ingredients SET calories_kcal=calories_kcal+10 WHERE recipe_id=?", (rid,))
    assert recipe_log(headers, rid, review, key="recipe-source-edited").status_code == 409


def test_new_key_is_an_intentional_second_use_and_new_connection_replays_old_key():
    clear_templates(); headers = auth_headers(); seed_entry(); tid = save_meal(headers).json()["id"]
    review = template_review(headers, tid)
    first = template_apply(headers, tid, review, key="saved-first-use-01").json()
    second = template_apply(headers, tid, review, key="saved-second-use-01").json()
    assert first["duplicate"] is False and second["duplicate"] is False
    assert first["ids"] != second["ids"]
    with TestClient(app) as fresh:
        login = fresh.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        replay = fresh.post(
            f"/api/meal-templates/{tid}/apply",
            json={"target_meal": review["target"]["meal"],
                  "target_date": review["target"]["date"],
                  "review_fingerprint": review["review_fingerprint"],
                  "idempotency_key": "saved-first-use-01"},
            headers={"X-CSRF-Token": login.json()["csrf_token"]},
        ).json()
    assert replay["duplicate"] is True and replay["ids"] == first["ids"]
    with connect() as conn:
        assert conn.execute("SELECT use_count FROM meal_templates WHERE id=?", (tid,)).fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM nutrition_reuse_receipts WHERE idempotency_key LIKE 'saved-%-use-01'").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE date=?", (DATE,)).fetchone()[0] == 2


def test_mid_batch_failure_rolls_back_entries_knowledge_usage_and_receipt():
    clear_templates(); headers = auth_headers()
    seed_entry(name="First")
    seed_entry(name="Second")
    tid = save_meal(headers).json()["id"]
    review = template_review(headers, tid)
    with connect() as conn:
        conn.execute("""CREATE TRIGGER s4_injected_failure BEFORE INSERT ON nutrition_entries
            WHEN NEW.food_name='Second' BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    try:
        response = template_apply(headers, tid, review, key="saved-rollback-01")
        assert response.status_code >= 500, response.text
    finally:
        with connect() as conn:
            conn.execute("DROP TRIGGER s4_injected_failure")
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE date=?", (DATE,)).fetchone()[0] == 0
        assert conn.execute("SELECT use_count FROM meal_templates WHERE id=?", (tid,)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM nutrition_reuse_receipts WHERE idempotency_key='saved-rollback-01'").fetchone()[0] == 0


def test_simultaneous_same_key_connections_create_one_recipe_row():
    clear_recipes(); headers = auth_headers(); rid = make_recipe(headers)[0].json()["id"]
    review = recipe_review(headers, rid)
    payload = {
        "meal": "Dinner", "target_date": DATE, "portions": 1, "notes": "",
        "review_fingerprint": review["review_fingerprint"], "idempotency_key": "recipe-race-0001",
    }
    def post_once(_):
        with TestClient(app) as racing:
            login = racing.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
            return racing.post(f"/api/recipes/{rid}/log", json=payload,
                               headers={"X-CSRF-Token": login.json()["csrf_token"]})
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post_once, range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    bodies = [r.json() for r in responses]
    assert {b["duplicate"] for b in bodies} == {False, True}
    assert bodies[0]["id"] == bodies[1]["id"]
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM nutrition_entries WHERE date=?", (DATE,)).fetchone()[0] == 1
        assert conn.execute("SELECT use_count FROM recipes WHERE id=?", (rid,)).fetchone()[0] == 1


def test_old_clients_recipe_missing_contract_fields_get_428_and_auth_csrf_still_win():
    clear_recipes(); headers = auth_headers(); rid = make_recipe(headers)[0].json()["id"]
    endpoint = f"/api/recipes/{rid}/log"
    old = {"meal": "Dinner", "portions": 1, "target_date": DATE}
    assert client.post(endpoint, json=old, headers=headers).status_code == 428
    assert client.post(endpoint, json=old).status_code in (401, 403)
    client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    assert client.post(endpoint, json=old).status_code == 403
