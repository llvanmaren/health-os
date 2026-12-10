"""Synthetic catalog-only reviewed batch contract; no production data."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import main
from app.db import connect
from app.foods import insert_food

client = TestClient(main.app)
DATE = "2026-01-15"


@pytest.fixture
def batch():
    client.cookies.clear()
    auth = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    headers = {"X-CSRF-Token": auth.json()["csrf_token"]}
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM nutrition_batch_operations")
        conn.execute("DELETE FROM foods")
        foods = [
            insert_food(
                conn,
                {
                    "name": f"Synthetic food {i}",
                    "source": "user",
                    "calories_kcal": 123,
                    "protein_g": 12.3,
                    "carbs_g": 23.4,
                    "fat_g": 4.5,
                    "fiber_g": 3.2,
                    "sugar_g": 2.1,
                    "saturated_fat_g": 1.2,
                    "sodium_mg": 45.6,
                    "serving_quantity_g": 37,
                    "serving_label": "test scoop",
                },
            )
            for i in range(3)
        ]
    return headers, foods


def request(foods):
    return {
        "meal": "Lunch",
        "items": [
            {
                "food_id": f["id"],
                "quantity": 1.5,
                "unit": "serving",
                "notes": "synthetic",
                "catalog_fingerprint": f.get("review_fingerprint", "a" * 64),
            }
            for f in foods
        ],
    }


def review(headers, payload):
    response = client.post(
        f"/api/nutrition/{DATE}/batch-review", json=payload, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def commit(headers, payload, reviewed, key="batch-test-0001"):
    return client.post(
        f"/api/nutrition/{DATE}/batch",
        headers=headers,
        json={
            **payload,
            "idempotency_key": key,
            "review_fingerprint": reviewed["review_fingerprint"],
        },
    )


def state():
    with connect() as conn:
        return (
            [tuple(r) for r in conn.execute("SELECT * FROM nutrition_entries")],
            [
                tuple(r)
                for r in conn.execute(
                    "SELECT id,use_count,last_quantity,last_unit FROM foods"
                )
            ],
        )


def test_three_reviewed_rows_totals_and_metadata(batch):
    headers, foods = batch
    p = request(foods)
    before = state()
    r = review(headers, p)
    assert state() == before, "review and cancel write nothing"
    response = commit(headers, p, r)
    assert response.status_code == 200, response.text
    result = response.json()
    assert len(set(result["ids"])) == 3
    assert result["diary"]["totals"] == r["totals"]
    assert result["diary"]["totals"]["calories"] == 204
    with connect() as conn:
        portions = conn.execute(
            "SELECT snapshot_json FROM nutrition_entry_portions ORDER BY entry_id"
        ).fetchall()
        assert len(portions) == 3
        snapshot = json.loads(portions[0][0])
        assert (
            snapshot["quantity"] == 1.5
            and snapshot["unit"] == "serving"
            and snapshot["grams"] == 55.5
        )
        assert snapshot["food"]["calories_kcal"] == 123
        assert snapshot["food"]["source"] == "user"
        assert snapshot["food"]["serving_label"] == "test scoop"
        assert [r[0] for r in conn.execute("SELECT use_count FROM foods")] == [1, 1, 1]


def test_replay_after_catalog_change_and_entry_deletion(batch):
    headers, foods = batch
    p = request(foods)
    r = review(headers, p)
    first = commit(headers, p, r).json()
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries WHERE id=?", (first["ids"][0],))
        conn.execute("UPDATE foods SET calories_kcal=999")
    before = state()
    second = commit(headers, p, r)
    assert second.status_code == 200
    assert second.json()["ids"] == first["ids"] and second.json()["duplicate"] is True
    assert len(second.json()["diary"]["entries"]) == 2
    assert state() == before


@pytest.mark.parametrize(
    "change", ["order", "quantity", "notes", "meal", "snapshot", "date"]
)
def test_same_key_different_content_conflicts(batch, change):
    headers, foods = batch
    p = request(foods)
    r = review(headers, p)
    assert commit(headers, p, r).status_code == 200
    before = state()
    p = copy.deepcopy(p)
    if change == "order":
        p["items"].reverse()
    elif change == "quantity":
        p["items"][0]["quantity"] = 2
    elif change == "notes":
        p["items"][0]["notes"] = "other"
    elif change == "meal":
        p["meal"] = "Dinner"
    elif change == "snapshot":
        p["items"][0]["catalog_fingerprint"] = "b" * 64
    if change == "date":
        response = client.post(
            "/api/nutrition/2026-01-16/batch",
            headers=headers,
            json={
                **p,
                "idempotency_key": "batch-test-0001",
                "review_fingerprint": r["review_fingerprint"],
            },
        )
    else:
        response = commit(headers, p, r)
    assert response.status_code == 409
    assert state() == before


@pytest.mark.parametrize("change", ["nutrient", "serving", "provenance", "delete"])
def test_catalog_changed_after_review_requires_rereview(batch, change):
    headers, foods = batch
    p = request(foods)
    r = review(headers, p)
    with connect() as conn:
        sql = {
            "nutrient": "UPDATE foods SET calories_kcal=456",
            "serving": "UPDATE foods SET serving_quantity_g=12",
            "provenance": "UPDATE foods SET source_version='changed'",
            "delete": "DELETE FROM foods",
        }[change]
        conn.execute(sql)
    before = state()
    assert commit(headers, p, r).status_code == 409
    assert state() == before


@pytest.mark.parametrize(
    "invalid",
    ["empty", "oversize", "quantity", "unit", "missing", "spoof", "fingerprint"],
)
def test_invalid_item_writes_nothing(batch, invalid):
    headers, foods = batch
    p = request(foods)
    if invalid == "empty":
        p["items"] = []
    elif invalid == "oversize":
        p["items"] *= 7
    elif invalid == "quantity":
        p["items"][-1]["quantity"] = 0
    elif invalid == "unit":
        p["items"][-1]["unit"] = "cups"
    elif invalid == "missing":
        p["items"][-1]["food_id"] = 999999
    elif invalid == "spoof":
        p["items"][-1]["calories"] = 1
    else:
        p["items"][-1]["catalog_fingerprint"] = "b" * 64
    before = state()
    response = commit(
        headers, p, {"review_fingerprint": "a" * 64}, "invalid-batch-0001"
    )
    assert response.status_code in (409, 422)
    assert state() == before


def test_late_failure_rolls_back_rows_usage_metadata_and_receipt(batch):
    headers, foods = batch
    p = request(foods)
    r = review(headers, p)
    before = state()
    with connect() as conn:
        conn.execute(
            f"CREATE TRIGGER batch_test_failure BEFORE INSERT ON nutrition_entries WHEN NEW.food_id={foods[-1]['id']} BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
        )
    try:
        with TestClient(main.app, raise_server_exceptions=False) as failing:
            failing.cookies.update(client.cookies)
            response = failing.post(
                f"/api/nutrition/{DATE}/batch",
                headers=headers,
                json={
                    **p,
                    "idempotency_key": "late-failure-0001",
                    "review_fingerprint": r["review_fingerprint"],
                },
            )
        assert response.status_code == 500
        assert state() == before
        with connect() as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM nutrition_entry_portions"
                ).fetchone()[0]
                == 0
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM nutrition_batch_operations WHERE idempotency_key='late-failure-0001'"
                ).fetchone()[0]
                == 0
            )
    finally:
        with connect() as conn:
            conn.execute("DROP TRIGGER batch_test_failure")
    assert commit(headers, p, r, "late-failure-0001").status_code == 200


def test_concurrent_replay_deliberate_duplicates_and_fresh_operation(batch):
    headers, foods = batch
    p = request([foods[0]] * 3)
    r = review(headers, p)
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(lambda _: commit(headers, p, r, "concurrent-batch-0001"), range(2))
        )
    assert [x.status_code for x in results] == [200, 200]
    assert results[0].json()["ids"] == results[1].json()["ids"]
    assert len(state()[0]) == 3
    assert commit(headers, p, r, "deliberate-second-0001").status_code == 200
    assert len(state()[0]) == 6


def test_batch_auth_csrf_private_errors(batch):
    headers, foods = batch
    p = request(foods)
    r = review(headers, p)
    assert commit({}, p, r).status_code == 403
    client.cookies.clear()
    response = commit(headers, p, r)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store, private"
