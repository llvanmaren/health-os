"""Frozen v75 purchased-shopping-item to pantry contract."""
from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app import db, pantry
from app.db import connect
from test_api import auth_headers, client


def _shopping(headers, **over):
    payload = {"name": "Greek yogurt", "quantity": 2.5, "unit": "package", "quality_notes": "plain"}
    payload.update(over)
    response = client.post("/api/shopping/items", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["item"]


def _pantry(headers, **over):
    payload = {"name": "Yogurt", "category": "Dairy", "unit": "package", "current_quantity": 1,
               "reorder_threshold": 1, "target_quantity": 4, "quality_notes": "cold"}
    payload.update(over)
    response = client.post("/api/pantry/items", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["item"]


def _review(headers, item_id):
    response = client.get(f"/api/shopping/items/{item_id}/purchase-review", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _purchase_payload(review, action, *, request_id="purchase-test-0001", pantry_item_id=None, pantry_fp=None):
    body = {"request_id": request_id, "shopping_review_fingerprint": review["shopping_review_fingerprint"], "action": action}
    if pantry_item_id is not None:
        body["pantry_item_id"] = pantry_item_id
        body["pantry_review_fingerprint"] = pantry_fp
    return body


def test_v75_receipt_schema_constraints_and_immutability():
    with connect() as conn:
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='shopping_purchase_receipts'").fetchone()
        assert sql is not None
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO shopping_purchase_receipts(request_id,fingerprint,shopping_item_id,action,source_snapshot_json,result_snapshot_json) VALUES (?,?,?,?,?,?)",
                         ("short", "0" * 64, 1, "mark_only", "{}", "{}"))
        conn.execute("INSERT INTO shopping_purchase_receipts(request_id,fingerprint,shopping_item_id,action,source_snapshot_json,result_snapshot_json) VALUES (?,?,?,?,?,?)",
                     ("purchase-valid-001", "0" * 64, 1, "mark_only", '{"x":1}', '{"x":1}'))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE shopping_purchase_receipts SET action='add_new' WHERE request_id='purchase-valid-001'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM shopping_purchase_receipts WHERE request_id='purchase-valid-001'")


@pytest.mark.parametrize("action,pantry_item_id,adjustment_id", [
    ("mark_only", 1, None),
    ("add_new", 1, 1),
    ("restock_existing", 1, None),
])
def test_v75_receipt_action_result_shape_is_database_enforced(action, pantry_item_id, adjustment_id):
    with connect() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO shopping_purchase_receipts(request_id,fingerprint,shopping_item_id,action,pantry_item_id,pantry_adjustment_id,source_snapshot_json,result_snapshot_json) VALUES (?,?,?,?,?,?,?,?)",
            (f"purchase-invalid-{action}", "0" * 64, 1, action, pantry_item_id, adjustment_id, "{}", "{}"),
        )


def test_v75_schema_migration_preserves_existing_pantry_rows(monkeypatch, tmp_path: Path):
    headers = auth_headers()
    source = _shopping(headers, name="Migration shopping")
    item = _pantry(headers, name="Migration pantry")
    path = tmp_path / "pre-v75.db"
    with db.connect_read_only() as src, sqlite3.connect(path) as dst:
        src.backup(dst)
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER IF EXISTS trg_shopping_purchase_receipts_no_update")
    raw.execute("DROP TRIGGER IF EXISTS trg_shopping_purchase_receipts_no_delete")
    raw.execute("DROP TABLE shopping_purchase_receipts")
    before = {
        "pantry": raw.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0],
        "shopping": raw.execute("SELECT COUNT(*) FROM shopping_list_items").fetchone()[0],
        "adjustments": raw.execute("SELECT COUNT(*) FROM pantry_adjustments").fetchone()[0],
    }
    raw.commit()
    raw.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    check = sqlite3.connect(path)
    assert check.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0] == before["pantry"]
    assert check.execute("SELECT COUNT(*) FROM shopping_list_items").fetchone()[0] == before["shopping"]
    assert check.execute("SELECT COUNT(*) FROM pantry_adjustments").fetchone()[0] == before["adjustments"]
    assert check.execute("SELECT name FROM sqlite_master WHERE name='shopping_purchase_receipts'").fetchone()
    assert check.execute("SELECT name FROM pantry_items WHERE id=?", (item["id"],)).fetchone()[0] == "Migration pantry"
    assert check.execute("SELECT name FROM shopping_list_items WHERE id=?", (source["id"],)).fetchone()[0] == "Migration shopping"
    check.close()


def test_purchase_review_is_read_only_on_pre_v75_database(monkeypatch, tmp_path):
    headers = auth_headers()
    source = _shopping(headers)
    path = tmp_path / "v74.db"
    with db.connect_read_only() as src, sqlite3.connect(path) as dst:
        src.backup(dst)
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER IF EXISTS trg_shopping_purchase_receipts_no_update")
    raw.execute("DROP TRIGGER IF EXISTS trg_shopping_purchase_receipts_no_delete")
    raw.execute("DROP TABLE shopping_purchase_receipts")
    raw.commit(); raw.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    response = client.get(f"/api/shopping/items/{source['id']}/purchase-review", headers=headers)
    assert response.status_code == 200
    check = sqlite3.connect(path)
    assert check.execute("SELECT COUNT(*) FROM shopping_list_items").fetchone()[0] >= 1
    assert check.execute("SELECT name FROM sqlite_master WHERE name='shopping_purchase_receipts'").fetchone() is None
    check.close()


def test_review_exact_unit_candidates_and_fixed_add_preview():
    headers = auth_headers(); source = _shopping(headers)
    exact = _pantry(headers, unit="package", current_quantity=3)
    _pantry(headers, name="Wrong unit", unit="item")
    archived = _pantry(headers, name="Archived", unit="package")
    assert client.post(f"/api/pantry/items/{archived['id']}/archive", headers=headers).status_code == 200
    review = _review(headers, source["id"])
    assert review["shopping"] == {"id": source["id"], "name": "Greek yogurt", "quantity": 2.5, "unit": "package", "quality_notes": "plain"}
    candidate_ids = {x["pantry_item"]["id"] for x in review["restock_candidates"]}
    assert exact["id"] in candidate_ids
    assert archived["id"] not in candidate_ids
    assert all(x["pantry_item"]["unit"] == "package" and x["pantry_item"]["active"] for x in review["restock_candidates"])
    candidate = next(x for x in review["restock_candidates"] if x["pantry_item"]["id"] == exact["id"])
    assert candidate["current_quantity"] == 3 and candidate["resulting_quantity"] == 5.5
    assert len(candidate["pantry_review_fingerprint"]) == 64
    assert review["add_new_preview"] == {"name": "Greek yogurt", "category": "", "unit": "package", "current_quantity": 2.5,
                                         "reorder_threshold": 0, "target_quantity": 2.5, "quality_notes": "plain", "food_id": None}
    assert all(review["actions"][key]["available"] for key in ("restock_existing", "add_new", "mark_only"))


def test_blank_unit_review_allows_mark_only_only():
    headers = auth_headers(); source = _shopping(headers, unit="")
    review = _review(headers, source["id"])
    assert review["actions"]["mark_only"]["available"] is True
    assert review["actions"]["restock_existing"]["available"] is False
    assert review["actions"]["add_new"]["available"] is False
    assert review["restock_candidates"] == [] and review["add_new_preview"] is None
    assert "unit" in review["actions"]["add_new"]["reason"].lower()


@pytest.mark.parametrize("action", ["restock_existing", "add_new", "mark_only"])
def test_all_three_purchase_actions_apply_exact_reviewed_result(action):
    headers = auth_headers(); source = _shopping(headers)
    review = _review(headers, source["id"])
    if action == "restock_existing":
        target = _pantry(headers, current_quantity=1)
        review = _review(headers, source["id"])
        candidate = next(x for x in review["restock_candidates"] if x["pantry_item"]["id"] == target["id"])
        body = _purchase_payload(review, action, request_id=f"purchase-{action}-01", pantry_item_id=target["id"], pantry_fp=candidate["pantry_review_fingerprint"])
    else:
        body = _purchase_payload(review, action, request_id=f"purchase-{action}-01")
    response = client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, private"
    result = response.json(); assert result["duplicate"] is False
    receipt = result["receipt"]
    assert receipt["source_snapshot"] == review["shopping"]
    assert receipt["result_snapshot"]["shopping"]["checked"] is True
    if action == "mark_only":
        assert receipt["pantry_item_id"] is None and receipt["result_snapshot"]["pantry_item"] is None
    else:
        p = receipt["result_snapshot"]["pantry_item"]
        assert p["current_quantity"] == 3.5 if action == "restock_existing" else p == review["add_new_preview"] | {"id": p["id"], "active": True}
    assert source["id"] not in {x["id"] for x in client.get("/api/pantry", headers=headers).json()["shopping_list"]}


def test_exact_replay_survives_source_removal_and_target_archive():
    headers = auth_headers(); source = _shopping(headers); target = _pantry(headers)
    review = _review(headers, source["id"]); cand = next(x for x in review["restock_candidates"] if x["pantry_item"]["id"] == target["id"])
    body = _purchase_payload(review, "restock_existing", request_id="purchase-replay-001", pantry_item_id=target["id"], pantry_fp=cand["pantry_review_fingerprint"])
    first = client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers)
    assert first.status_code == 200
    assert client.post(f"/api/shopping/items/{source['id']}/remove", headers=headers).status_code == 200
    assert client.post(f"/api/pantry/items/{target['id']}/archive", headers=headers).status_code == 200
    replay = client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers)
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    assert replay.json()["receipt"] == first.json()["receipt"]


def test_request_key_conflict_and_stale_reviews_write_nothing():
    headers = auth_headers(); source = _shopping(headers); review = _review(headers, source["id"])
    body = _purchase_payload(review, "mark_only", request_id="purchase-conflict-01")
    assert client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers).status_code == 200
    other = _shopping(headers, name="Other"); other_review = _review(headers, other["id"])
    conflict = client.post(f"/api/shopping/items/{other['id']}/purchase", json=_purchase_payload(other_review, "mark_only", request_id="purchase-conflict-01"), headers=headers)
    assert conflict.status_code == 409
    stale = _shopping(headers, name="Stale"); stale_review = _review(headers, stale["id"])
    assert client.put(f"/api/shopping/items/{stale['id']}", json={"name":"Edited","quantity":1,"unit":"package","quality_notes":""}, headers=headers).status_code == 200
    response = client.post(f"/api/shopping/items/{stale['id']}/purchase", json=_purchase_payload(stale_review, "mark_only", request_id="purchase-stale-001"), headers=headers)
    assert response.status_code == 409
    assert stale["id"] in {x["id"] for x in client.get("/api/pantry", headers=headers).json()["shopping_list"]}


def test_stale_pantry_target_and_overflow_fail_closed():
    headers = auth_headers(); source = _shopping(headers); target = _pantry(headers, current_quantity=pantry.MAX_QUANTITY - 1)
    with connect() as conn:
        adjustments_before = conn.execute("SELECT COUNT(*) FROM pantry_adjustments WHERE request_id LIKE 'shopping-purchase:%'").fetchone()[0]
    review = _review(headers, source["id"]); cand = next(x for x in review["restock_candidates"] if x["pantry_item"]["id"] == target["id"])
    body = _purchase_payload(review, "restock_existing", request_id="purchase-overflow-01", pantry_item_id=target["id"], pantry_fp=cand["pantry_review_fingerprint"])
    response = client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers)
    assert response.status_code == 422
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM shopping_purchase_receipts WHERE request_id=?", (body["request_id"],)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM pantry_adjustments WHERE request_id LIKE 'shopping-purchase:%'").fetchone()[0] == adjustments_before


def test_add_new_respects_active_item_cap_and_leaves_source_open(monkeypatch):
    headers = auth_headers()
    source = _shopping(headers, name="Cap source")
    review = _review(headers, source["id"])
    with connect() as conn:
        active_count = conn.execute("SELECT COUNT(*) FROM pantry_items WHERE active=1").fetchone()[0]
    monkeypatch.setattr(pantry, "MAX_ACTIVE_PANTRY_ITEMS", active_count)
    body = _purchase_payload(review, "add_new", request_id="purchase-cap-limit")
    response = client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers)
    assert response.status_code == 422
    with connect() as conn:
        assert conn.execute("SELECT checked FROM shopping_list_items WHERE id=?", (source["id"],)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM shopping_purchase_receipts WHERE request_id=?", (body["request_id"],)).fetchone()[0] == 0


def test_max_length_purchase_request_id_restock_uses_bounded_adjustment_key():
    headers = auth_headers()
    source = _shopping(headers, name="Long key source")
    target = _pantry(headers, name="Long key target")
    review = _review(headers, source["id"])
    candidate = next(x for x in review["restock_candidates"] if x["pantry_item"]["id"] == target["id"])
    body = _purchase_payload(
        review,
        "restock_existing",
        request_id="p" * 200,
        pantry_item_id=target["id"],
        pantry_fp=candidate["pantry_review_fingerprint"],
    )
    response = client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers)
    assert response.status_code == 200, response.text
    adjustment_id = response.json()["receipt"]["pantry_adjustment_id"]
    with connect() as conn:
        adjustment_key = conn.execute(
            "SELECT request_id FROM pantry_adjustments WHERE id=?", (adjustment_id,)
        ).fetchone()[0]
    assert adjustment_key.startswith("shopping-purchase:")
    assert len(adjustment_key) <= 200
    replay = client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers)
    assert replay.status_code == 200 and replay.json()["duplicate"] is True


def test_success_updates_derived_low_stock_without_touching_nutrition():
    headers = auth_headers()
    source = _shopping(headers, name="Derived source", quantity=2, unit="item")
    target = _pantry(headers, name="Derived target", unit="item", current_quantity=0, reorder_threshold=1, target_quantity=3)
    with connect() as conn:
        nutrition_before = conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0]
    review = _review(headers, source["id"])
    candidate = next(x for x in review["restock_candidates"] if x["pantry_item"]["id"] == target["id"])
    body = _purchase_payload(review, "restock_existing", request_id="purchase-derived-low", pantry_item_id=target["id"], pantry_fp=candidate["pantry_review_fingerprint"])
    assert client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers).status_code == 200
    view = client.get("/api/pantry", headers=headers).json()
    assert target["id"] not in {item["id"] for item in view["low_stock"]}
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == nutrition_before


@pytest.mark.parametrize("change", ["edit", "adjust", "archive"])
def test_any_pantry_target_change_after_review_is_stale(change):
    headers = auth_headers()
    source = _shopping(headers, name=f"Stale target {change}")
    target = _pantry(headers, name=f"Target {change}")
    review = _review(headers, source["id"])
    candidate = next(x for x in review["restock_candidates"] if x["pantry_item"]["id"] == target["id"])
    if change == "edit":
        response = client.put(f"/api/pantry/items/{target['id']}", json={
            "name": target["name"] + " edited", "category": target["category"], "unit": target["unit"],
            "reorder_threshold": target["reorder_threshold"], "target_quantity": target["target_quantity"],
            "quality_notes": target["quality_notes"], "food_id": target["food_id"],
        }, headers=headers)
    elif change == "adjust":
        response = client.post(f"/api/pantry/items/{target['id']}/adjust", json={
            "request_id": f"pantry-stale-{change}", "operation": "restock", "amount": 1, "notes": "",
        }, headers=headers)
    else:
        response = client.post(f"/api/pantry/items/{target['id']}/archive", headers=headers)
    assert response.status_code == 200
    body = _purchase_payload(review, "restock_existing", request_id=f"purchase-stale-target-{change}", pantry_item_id=target["id"], pantry_fp=candidate["pantry_review_fingerprint"])
    assert client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers).status_code == 409
    with connect() as conn:
        assert conn.execute("SELECT checked FROM shopping_list_items WHERE id=?", (source["id"],)).fetchone()[0] == 0


@pytest.mark.parametrize("change", ["complete", "remove"])
def test_source_completion_or_removal_after_review_is_stale(change):
    headers = auth_headers()
    source = _shopping(headers, name=f"Stale source {change}")
    review = _review(headers, source["id"])
    assert client.post(f"/api/shopping/items/{source['id']}/{change}", headers=headers).status_code == 200
    body = _purchase_payload(review, "mark_only", request_id=f"purchase-stale-source-{change}")
    assert client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers).status_code == 409


def test_auth_csrf_private_cache_strict_request_and_legacy_mark_only():
    headers = auth_headers(); source = _shopping(headers); review_response = client.get(f"/api/shopping/items/{source['id']}/purchase-review", headers=headers)
    assert review_response.status_code == 200 and review_response.headers["cache-control"] == "no-store, private"
    review = review_response.json()
    client.cookies.clear()
    assert client.get(f"/api/shopping/items/{source['id']}/purchase-review").status_code == 401
    auth_headers()
    no_csrf = client.post(f"/api/shopping/items/{source['id']}/purchase", json=_purchase_payload(review, "mark_only"), headers={"X-CSRF-Token":"wrong"})
    assert no_csrf.status_code == 403 and no_csrf.headers["cache-control"] == "no-store, private"
    headers = auth_headers()
    extra = _purchase_payload(review, "mark_only", request_id="purchase-extra-001") | {"name":"client controlled"}
    response = client.post(f"/api/shopping/items/{source['id']}/purchase", json=extra, headers=headers)
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store, private"
    legacy = _shopping(headers, name="Legacy")
    before = len(client.get("/api/pantry", headers=headers).json()["pantry_items"])
    assert client.post(f"/api/shopping/items/{legacy['id']}/complete", headers=headers).status_code == 200
    assert len(client.get("/api/pantry", headers=headers).json()["pantry_items"]) == before


def test_purchase_request_action_combinations_and_blank_stocking_rejected():
    headers = auth_headers(); source = _shopping(headers, unit=""); review = _review(headers, source["id"])
    bad = _purchase_payload(review, "add_new", request_id="purchase-blank-001")
    assert client.post(f"/api/shopping/items/{source['id']}/purchase", json=bad, headers=headers).status_code == 422
    combo = _purchase_payload(review, "mark_only", request_id="purchase-combo-001", pantry_item_id=1, pantry_fp="0"*64)
    assert client.post(f"/api/shopping/items/{source['id']}/purchase", json=combo, headers=headers).status_code == 422


@pytest.mark.parametrize("action,stage", [
    ("restock_existing", "pantry_adjustment"),
    ("add_new", "pantry_creation"),
    ("mark_only", "shopping_completion"),
    ("add_new", "receipt_insertion"),
])
def test_fault_at_each_write_stage_rolls_back_every_effect(monkeypatch, action, stage):
    headers = auth_headers(); source = _shopping(headers, name=f"Atomic {stage}")
    target = _pantry(headers, name=f"Atomic target {stage}", current_quantity=2)
    review = _review(headers, source["id"])
    body = _purchase_payload(review, action, request_id=f"purchase-fault-{stage}")
    if action == "restock_existing":
        candidate = next(x for x in review["restock_candidates"] if x["pantry_item"]["id"] == target["id"])
        body.update(pantry_item_id=target["id"], pantry_review_fingerprint=candidate["pantry_review_fingerprint"])
    with connect() as conn:
        pantry_before = conn.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0]
        adjustment_before = conn.execute("SELECT COUNT(*) FROM pantry_adjustments").fetchone()[0]
    def fail(checkpoint):
        if checkpoint == stage:
            raise RuntimeError(f"fault at {stage}")
    monkeypatch.setattr(pantry, "_purchase_checkpoint", fail)
    response = client.post(f"/api/shopping/items/{source['id']}/purchase", json=body, headers=headers)
    assert response.status_code == 500
    with connect() as conn:
        assert conn.execute("SELECT checked FROM shopping_list_items WHERE id=?", (source["id"],)).fetchone()[0] == 0
        assert conn.execute("SELECT current_quantity FROM pantry_items WHERE id=?", (target["id"],)).fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0] == pantry_before
        assert conn.execute("SELECT COUNT(*) FROM pantry_adjustments").fetchone()[0] == adjustment_before
        assert conn.execute("SELECT COUNT(*) FROM shopping_purchase_receipts WHERE request_id=?", (body["request_id"],)).fetchone()[0] == 0


def test_same_request_id_different_action_is_conflict_without_side_effect():
    headers = auth_headers(); source = _shopping(headers, name="Conflict action"); review = _review(headers, source["id"])
    first = _purchase_payload(review, "mark_only", request_id="purchase-action-conflict")
    assert client.post(f"/api/shopping/items/{source['id']}/purchase", json=first, headers=headers).status_code == 200
    conflict = _purchase_payload(review, "add_new", request_id="purchase-action-conflict")
    response = client.post(f"/api/shopping/items/{source['id']}/purchase", json=conflict, headers=headers)
    assert response.status_code == 409
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM shopping_purchase_receipts WHERE request_id=?", (first["request_id"],)).fetchone()[0] == 1


def test_concurrent_same_key_has_one_write_and_validated_exact_replay(tmp_path):
    path = tmp_path / "race.db"
    seed = sqlite3.connect(path); seed.row_factory = sqlite3.Row; seed.executescript(db.SCHEMA)
    source = pantry.create_shopping_item(seed, name="Race", quantity=2, unit="item", quality_notes="")
    review = pantry.purchase_review(seed, source["id"]); seed.commit(); seed.close()
    barrier = threading.Barrier(2)
    def run():
        conn = sqlite3.connect(path, timeout=5); conn.row_factory = sqlite3.Row
        try:
            barrier.wait()
            with conn:
                return pantry.confirm_purchase(conn, source["id"], request_id="purchase-race-exact",
                    shopping_review_fingerprint=review["shopping_review_fingerprint"], action="mark_only")
        finally:
            conn.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run(), range(2)))
    assert sorted(result["duplicate"] for result in results) == [False, True]
    check = sqlite3.connect(path)
    assert check.execute("SELECT COUNT(*) FROM shopping_purchase_receipts").fetchone()[0] == 1
    assert check.execute("SELECT checked FROM shopping_list_items WHERE id=?", (source["id"],)).fetchone()[0] == 1
    check.close()


def test_concurrent_different_keys_against_one_review_have_one_effect(tmp_path):
    path = tmp_path / "different-keys-race.db"
    seed = sqlite3.connect(path)
    seed.row_factory = sqlite3.Row
    seed.executescript(db.SCHEMA)
    source = pantry.create_shopping_item(seed, name="Race once", quantity=2, unit="item", quality_notes="")
    review = pantry.purchase_review(seed, source["id"])
    seed.commit()
    seed.close()
    barrier = threading.Barrier(2)

    def run(index):
        conn = sqlite3.connect(path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            barrier.wait()
            with conn:
                try:
                    result = pantry.confirm_purchase(
                        conn,
                        source["id"],
                        request_id=f"purchase-race-different-{index}",
                        shopping_review_fingerprint=review["shopping_review_fingerprint"],
                        action="mark_only",
                    )
                    return ("ok", result)
                except pantry.PantryConflict as exc:
                    return ("conflict", str(exc))
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, range(2)))
    assert sorted(kind for kind, _ in results) == ["conflict", "ok"]
    check = sqlite3.connect(path)
    assert check.execute("SELECT COUNT(*) FROM shopping_purchase_receipts").fetchone()[0] == 1
    assert check.execute("SELECT checked FROM shopping_list_items WHERE id=?", (source["id"],)).fetchone()[0] == 1
    check.close()
