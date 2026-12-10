"""API tests for Pantry + shopping v1.

Covers auth/CSRF, the strictly read-only GET on both an initialized and a
pre-slice database, server-side validation, low-stock derivation without
writes, the idempotent adjustment ledger (replay/conflict/no negative stock),
archive behavior, shopping CRUD/status, and shopping preferences.
"""
from __future__ import annotations

import sqlite3

from app import db
from app.db import connect
from test_api import auth_headers, client


def _create_item(headers, **over):
    payload = dict(
        name="Rolled oats",
        category="Grains",
        unit="g",
        current_quantity=1000,
        reorder_threshold=200,
        target_quantity=1500,
        quality_notes="",
    )
    payload.update(over)
    response = client.post("/api/pantry/items", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["item"]


def test_pantry_get_requires_auth():
    client.cookies.clear()
    response = client.get("/api/pantry")
    assert response.status_code == 401


def test_pantry_mutations_require_csrf():
    auth_headers()  # establish a valid session cookie on the shared client
    response = client.post(
        "/api/pantry/items",
        json={"name": "No CSRF", "unit": "g", "current_quantity": 1, "reorder_threshold": 1, "target_quantity": 1},
        headers={"X-CSRF-Token": "wrong"},
    )
    # A wrong/missing token must be rejected regardless of a valid session cookie.
    assert response.status_code == 403


def test_pantry_get_returns_private_no_store():
    headers = auth_headers()
    response = client.get("/api/pantry", headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"


def test_pantry_get_shape_and_defaults_on_initialized_schema():
    headers = auth_headers()
    response = client.get("/api/pantry", headers=headers)
    body = response.json()
    for key in ("preferences", "pantry_items", "low_stock", "shopping_list", "counts"):
        assert key in body
    assert body["counts"]["low_stock"] == len(body["low_stock"])
    assert body["counts"]["open_shopping"] == len(body["shopping_list"])
    assert body["preferences"]["animal_product_preference"] == "standard"


def test_create_and_get_pantry_item():
    headers = auth_headers()
    item = _create_item(headers, name="Chickpeas", unit="kg", current_quantity=3.5, reorder_threshold=1, target_quantity=5)
    response = client.get("/api/pantry", headers=headers)
    names = [row["name"] for row in response.json()["pantry_items"]]
    assert "Chickpeas" in names
    assert item["active"] is True


def test_create_pantry_item_rejects_invalid_unit():
    headers = auth_headers()
    response = client.post(
        "/api/pantry/items",
        json={"name": "Bad unit", "unit": "gallon", "current_quantity": 1, "reorder_threshold": 1, "target_quantity": 1},
        headers=headers,
    )
    assert response.status_code == 422


def test_create_pantry_item_rejects_target_below_threshold():
    headers = auth_headers()
    response = client.post(
        "/api/pantry/items",
        json={"name": "Bad target", "unit": "g", "current_quantity": 1, "reorder_threshold": 10, "target_quantity": 5},
        headers=headers,
    )
    assert response.status_code == 422


def test_create_pantry_item_rejects_non_finite_quantity():
    headers = auth_headers()
    raw = client.post(
        "/api/pantry/items",
        content='{"name": "Infinite", "unit": "g", "current_quantity": Infinity, "reorder_threshold": 1, "target_quantity": 10}',
        headers={**headers, "Content-Type": "application/json"},
    )
    assert raw.status_code == 422


def test_create_pantry_item_rejects_overlong_name():
    headers = auth_headers()
    response = client.post(
        "/api/pantry/items",
        json={"name": "x" * 121, "unit": "g", "current_quantity": 1, "reorder_threshold": 1, "target_quantity": 1},
        headers=headers,
    )
    assert response.status_code == 422


def test_update_pantry_item_cannot_set_current_quantity_directly():
    headers = auth_headers()
    item = _create_item(headers, name="No direct quantity edit", current_quantity=10)
    response = client.put(
        f"/api/pantry/items/{item['id']}",
        json={
            "name": "No direct quantity edit",
            "category": "",
            "unit": "g",
            "reorder_threshold": 1,
            "target_quantity": 10,
            "quality_notes": "",
            "current_quantity": 99999,
        },
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()["item"]
    assert body["current_quantity"] == 10  # unchanged: quantity only moves via /adjust


def test_low_stock_is_derived_and_get_never_writes():
    headers = auth_headers()
    item = _create_item(headers, name="Low stock watch", current_quantity=5, reorder_threshold=50, target_quantity=100)
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) AS n FROM shopping_list_items").fetchone()["n"]
        before_adjustments = conn.execute("SELECT COUNT(*) AS n FROM pantry_adjustments").fetchone()["n"]
    for _ in range(3):
        response = client.get("/api/pantry", headers=headers)
        low_ids = {row["id"] for row in response.json()["low_stock"]}
        assert item["id"] in low_ids
    with connect() as conn:
        after = conn.execute("SELECT COUNT(*) AS n FROM shopping_list_items").fetchone()["n"]
        after_adjustments = conn.execute("SELECT COUNT(*) AS n FROM pantry_adjustments").fetchone()["n"]
    assert before == after
    assert before_adjustments == after_adjustments


def test_adjust_restock_and_use_and_set():
    headers = auth_headers()
    item = _create_item(headers, name="Adjust me", current_quantity=100)

    restock = client.post(
        f"/api/pantry/items/{item['id']}/adjust",
        json={"request_id": "adj-restock-0001", "operation": "restock", "amount": 25, "notes": ""},
        headers=headers,
    )
    assert restock.status_code == 200, restock.text
    assert restock.json()["item"]["current_quantity"] == 125

    use = client.post(
        f"/api/pantry/items/{item['id']}/adjust",
        json={"request_id": "adj-use-00001", "operation": "use", "amount": 40, "notes": ""},
        headers=headers,
    )
    assert use.status_code == 200
    assert use.json()["item"]["current_quantity"] == 85

    set_op = client.post(
        f"/api/pantry/items/{item['id']}/adjust",
        json={"request_id": "adj-set-000001", "operation": "set", "amount": 3, "notes": "recount"},
        headers=headers,
    )
    assert set_op.status_code == 200
    assert set_op.json()["item"]["current_quantity"] == 3


def test_adjust_use_rejects_negative_resulting_stock():
    headers = auth_headers()
    item = _create_item(headers, name="Small stock", current_quantity=5)
    response = client.post(
        f"/api/pantry/items/{item['id']}/adjust",
        json={"request_id": "adj-negative-001", "operation": "use", "amount": 999, "notes": ""},
        headers=headers,
    )
    assert response.status_code == 422
    with connect() as conn:
        row = conn.execute("SELECT current_quantity FROM pantry_items WHERE id = ?", (item["id"],)).fetchone()
    assert row["current_quantity"] == 5  # unchanged


def test_adjust_exact_replay_returns_original_without_reapplying():
    headers = auth_headers()
    item = _create_item(headers, name="Replay me", current_quantity=100)
    payload = {"request_id": "adj-replay-00001", "operation": "restock", "amount": 20, "notes": ""}
    first = client.post(f"/api/pantry/items/{item['id']}/adjust", json=payload, headers=headers)
    assert first.status_code == 200
    assert first.json()["duplicate"] is False

    replay = client.post(f"/api/pantry/items/{item['id']}/adjust", json=payload, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True

    final = client.get("/api/pantry", headers=headers)
    matched = next(row for row in final.json()["pantry_items"] if row["id"] == item["id"])
    assert matched["current_quantity"] == 120  # applied exactly once


def test_adjust_reused_key_different_payload_returns_409():
    headers = auth_headers()
    item = _create_item(headers, name="Conflict me", current_quantity=100)
    payload = {"request_id": "adj-conflict-0001", "operation": "restock", "amount": 20, "notes": ""}
    first = client.post(f"/api/pantry/items/{item['id']}/adjust", json=payload, headers=headers)
    assert first.status_code == 200

    conflicting = dict(payload)
    conflicting["amount"] = 999
    response = client.post(f"/api/pantry/items/{item['id']}/adjust", json=conflicting, headers=headers)
    assert response.status_code == 409


def test_adjust_rejects_invalid_item_id():
    headers = auth_headers()
    response = client.post(
        "/api/pantry/items/987654321/adjust",
        json={"request_id": "adj-missing-item01", "operation": "restock", "amount": 1, "notes": ""},
        headers=headers,
    )
    assert response.status_code == 404


def test_archive_pantry_item_hides_it_from_active_and_low_stock():
    headers = auth_headers()
    item = _create_item(headers, name="Archive target", current_quantity=1, reorder_threshold=50, target_quantity=100)
    response = client.post(f"/api/pantry/items/{item['id']}/archive", headers=headers)
    assert response.status_code == 200
    assert response.json()["item"]["active"] is False

    view = client.get("/api/pantry", headers=headers).json()
    assert item["id"] not in {row["id"] for row in view["pantry_items"]}
    assert item["id"] not in {row["id"] for row in view["low_stock"]}


def test_archive_missing_item_returns_404():
    headers = auth_headers()
    response = client.post("/api/pantry/items/987654321/archive", headers=headers)
    assert response.status_code == 404


def test_shopping_item_create_update_complete_remove():
    headers = auth_headers()
    create = client.post(
        "/api/shopping/items",
        json={"name": "Paper towels", "quantity": 2, "unit": "package", "quality_notes": ""},
        headers=headers,
    )
    assert create.status_code == 200, create.text
    item = create.json()["item"]
    assert item["checked"] is False

    update = client.put(
        f"/api/shopping/items/{item['id']}",
        json={"name": "Paper towels (bulk)", "quantity": 1, "unit": "package", "quality_notes": "any brand"},
        headers=headers,
    )
    assert update.status_code == 200
    assert update.json()["item"]["name"] == "Paper towels (bulk)"

    view_before = client.get("/api/pantry", headers=headers).json()
    assert item["id"] in {row["id"] for row in view_before["shopping_list"]}

    complete = client.post(f"/api/shopping/items/{item['id']}/complete", headers=headers)
    assert complete.status_code == 200
    assert complete.json()["item"]["checked"] is True

    view_after = client.get("/api/pantry", headers=headers).json()
    assert item["id"] not in {row["id"] for row in view_after["shopping_list"]}

    remove = client.post(f"/api/shopping/items/{item['id']}/remove", headers=headers)
    assert remove.status_code == 200

    remove_again = client.post(f"/api/shopping/items/{item['id']}/remove", headers=headers)
    assert remove_again.status_code == 404


def test_shopping_item_rejects_overlong_name_and_bad_unit():
    headers = auth_headers()
    bad_name = client.post(
        "/api/shopping/items",
        json={"name": "x" * 121, "quantity": 1, "unit": "", "quality_notes": ""},
        headers=headers,
    )
    assert bad_name.status_code == 422

    bad_unit = client.post(
        "/api/shopping/items",
        json={"name": "Fine name", "quantity": 1, "unit": "gallon", "quality_notes": ""},
        headers=headers,
    )
    assert bad_unit.status_code == 422


def test_shopping_preferences_default_and_update_round_trip():
    headers = auth_headers()
    response = client.put(
        "/api/pantry/shopping-preferences",
        json={
            "animal_product_preference": "prefer_pasture_raised",
            "beef_preference": "require_grass_fed",
            "organic_preference": "prefer",
            "notes": "no pork",
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()["preferences"]
    assert body["animal_product_preference"] == "prefer_pasture_raised"
    assert body["beef_preference"] == "require_grass_fed"

    view = client.get("/api/pantry", headers=headers).json()
    assert view["preferences"] == body


def test_shopping_preferences_reject_invalid_enum_value():
    headers = auth_headers()
    response = client.put(
        "/api/pantry/shopping-preferences",
        json={
            "animal_product_preference": "not_a_real_choice",
            "beef_preference": "standard",
            "organic_preference": "standard",
            "notes": "",
        },
        headers=headers,
    )
    assert response.status_code == 422


def test_pantry_get_is_strictly_read_only_on_pre_slice_database(monkeypatch, tmp_path):
    headers = auth_headers()
    # A database that predates this slice must report empty pantry state; it
    # must never gain the tables merely because something read from it.
    legacy_path = tmp_path / "pantry_pre_slice.db"
    with db.connect_read_only() as source, sqlite3.connect(legacy_path) as destination:
        source.backup(destination)
    legacy = sqlite3.connect(legacy_path)
    legacy.execute("DROP TABLE IF EXISTS pantry_adjustments")
    legacy.execute("DROP TABLE IF EXISTS shopping_list_items")
    legacy.execute("DROP TABLE IF EXISTS pantry_items")
    legacy.commit()
    legacy.close()

    monkeypatch.setattr(db, "DB_PATH", legacy_path)

    response = client.get("/api/pantry", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["pantry_items"] == []
    assert body["low_stock"] == []
    assert body["shopping_list"] == []
    assert body["counts"] == {"open_shopping": 0, "low_stock": 0}

    check = sqlite3.connect(legacy_path)
    tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    check.close()
    assert "pantry_items" not in tables
    assert "shopping_list_items" not in tables
    assert "pantry_adjustments" not in tables
