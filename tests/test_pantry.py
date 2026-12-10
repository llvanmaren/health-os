"""Unit tests for app/pantry.py — pure domain logic over the pantry/shopping
tables, independent of the HTTP layer.

Pantry + shopping v1 (issue-driven slice): additive schema, a strictly
read-only derived low-stock view, and an idempotent adjustments ledger. This
module deliberately never infers consumption from the nutrition diary — usage
is always an explicit confirmed inventory adjustment.
"""
from __future__ import annotations

import math
import sqlite3

import pytest

from app import pantry
from app.db import connect


def _new_item(conn, **over):
    base = dict(
        name="Rolled oats",
        category="Grains",
        unit="g",
        current_quantity=1000.0,
        reorder_threshold=200.0,
        target_quantity=1500.0,
        quality_notes="",
        food_id=None,
    )
    base.update(over)
    return pantry.create_item(conn, **base)


def test_create_and_get_item_round_trips_fields():
    with connect() as conn:
        item = _new_item(conn, name="Chickpeas", category="Legumes", unit="kg", current_quantity=3.5)
        fetched = pantry.get_item(conn, item["id"])
    assert fetched["name"] == "Chickpeas"
    assert fetched["category"] == "Legumes"
    assert fetched["unit"] == "kg"
    assert fetched["current_quantity"] == 3.5
    assert fetched["active"] is True


def test_list_active_items_excludes_archived():
    with connect() as conn:
        keep = _new_item(conn, name="Keep me")
        drop = _new_item(conn, name="Archive me")
        pantry.archive_item(conn, drop["id"])
        active = pantry.list_active_items(conn)
    ids = {row["id"] for row in active}
    assert keep["id"] in ids
    assert drop["id"] not in ids


def test_low_stock_is_derived_from_active_items_only():
    with connect() as conn:
        low = _new_item(conn, name="Low stock oats", current_quantity=50.0, reorder_threshold=200.0, target_quantity=500.0)
        ok = _new_item(conn, name="Well stocked rice", current_quantity=900.0, reorder_threshold=200.0, target_quantity=500.0)
        archived_low = _new_item(conn, name="Archived low", current_quantity=1.0, reorder_threshold=200.0, target_quantity=500.0)
        pantry.archive_item(conn, archived_low["id"])
        low_stock = pantry.list_low_stock(conn)
    ids = {row["id"] for row in low_stock}
    assert low["id"] in ids
    assert ok["id"] not in ids
    assert archived_low["id"] not in ids


def test_low_stock_boundary_is_inclusive_at_threshold():
    with connect() as conn:
        item = _new_item(conn, current_quantity=200.0, reorder_threshold=200.0, target_quantity=500.0)
        low_stock = pantry.list_low_stock(conn)
    assert item["id"] in {row["id"] for row in low_stock}


def test_archive_item_returns_none_for_missing_id():
    with connect() as conn:
        assert pantry.archive_item(conn, 999999) is None


def test_update_item_preserves_current_quantity():
    with connect() as conn:
        item = _new_item(conn, current_quantity=42.0)
        updated = pantry.update_item(
            conn,
            item["id"],
            name="Renamed",
            category="Snacks",
            unit="g",
            reorder_threshold=1.0,
            target_quantity=5.0,
            quality_notes="prefer unsalted",
            food_id=None,
        )
    assert updated["name"] == "Renamed"
    assert updated["current_quantity"] == 42.0


def _create_committed_item(**over):
    """Create a pantry item in its own committed transaction.

    ``apply_adjustment`` must run inside a caller-owned ``BEGIN IMMEDIATE``
    transaction, and sqlite3 implicitly opens a transaction on the first DML
    statement (the INSERT below) — so item setup and the adjustment call must
    live in separate ``connect()`` blocks or ``BEGIN IMMEDIATE`` fails with
    "cannot start a transaction within a transaction".
    """
    with connect() as conn:
        return _new_item(conn, **over)


def test_apply_adjustment_restock_increases_quantity():
    item = _create_committed_item(current_quantity=100.0)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        result = pantry.apply_adjustment(
            conn, item["id"], request_id="restock-key-001", operation="restock", amount=50.0, notes=""
        )
    assert result["duplicate"] is False
    assert result["item"]["current_quantity"] == 150.0
    assert result["adjustment"]["previous_quantity"] == 100.0
    assert result["adjustment"]["new_quantity"] == 150.0


def test_apply_adjustment_use_decreases_quantity():
    item = _create_committed_item(current_quantity=100.0)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        result = pantry.apply_adjustment(
            conn, item["id"], request_id="use-key-001", operation="use", amount=30.0, notes=""
        )
    assert result["item"]["current_quantity"] == 70.0


def test_apply_adjustment_set_replaces_quantity():
    item = _create_committed_item(current_quantity=100.0)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        result = pantry.apply_adjustment(
            conn, item["id"], request_id="set-key-001", operation="set", amount=12.5, notes="corrected count"
        )
    assert result["item"]["current_quantity"] == 12.5


def test_apply_adjustment_use_rejects_negative_resulting_stock():
    item = _create_committed_item(current_quantity=10.0)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(pantry.PantryValidation):
            pantry.apply_adjustment(
                conn, item["id"], request_id="use-key-002", operation="use", amount=99.0, notes=""
            )


def test_apply_adjustment_rejects_missing_item():
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(pantry.PantryNotFound):
            pantry.apply_adjustment(
                conn, 987654321, request_id="missing-item-key", operation="restock", amount=1.0, notes=""
            )


def test_apply_adjustment_rejects_archived_item():
    item = _create_committed_item()
    with connect() as conn:
        pantry.archive_item(conn, item["id"])
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(pantry.PantryNotFound):
            pantry.apply_adjustment(
                conn, item["id"], request_id="archived-item-key", operation="restock", amount=1.0, notes=""
            )


def test_apply_adjustment_exact_replay_does_not_reapply():
    item = _create_committed_item(current_quantity=100.0)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        pantry.apply_adjustment(conn, item["id"], request_id="replay-key-001", operation="restock", amount=25.0, notes="")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        replay = pantry.apply_adjustment(
            conn, item["id"], request_id="replay-key-001", operation="restock", amount=25.0, notes=""
        )
    assert replay["duplicate"] is True
    with connect() as conn:
        current = pantry.get_item(conn, item["id"])
    assert current["current_quantity"] == 125.0  # applied exactly once


def test_apply_adjustment_reused_key_different_payload_conflicts():
    item = _create_committed_item(current_quantity=100.0)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        pantry.apply_adjustment(conn, item["id"], request_id="conflict-key-001", operation="restock", amount=25.0, notes="")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(pantry.PantryConflict):
            pantry.apply_adjustment(
                conn, item["id"], request_id="conflict-key-001", operation="restock", amount=99.0, notes=""
            )


def test_apply_adjustment_fails_closed_on_non_finite_stored_quantity():
    item = _create_committed_item(current_quantity=100.0)
    with connect() as conn:
        # Simulate a malformed legacy row bypassing normal app-level/CHECK
        # validation (e.g. a direct/legacy write with checks disabled).
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            "UPDATE pantry_items SET current_quantity = ? WHERE id = ?", (float("inf"), item["id"])
        )
        conn.execute("PRAGMA ignore_check_constraints = OFF")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(pantry.PantryConflict):
            pantry.apply_adjustment(
                conn, item["id"], request_id="malformed-row-key", operation="restock", amount=1.0, notes=""
            )


def test_shopping_item_crud_and_status():
    with connect() as conn:
        item = pantry.create_shopping_item(conn, name="Paper towels", quantity=2, unit="package", quality_notes="")
        assert item["checked"] is False
        updated = pantry.update_shopping_item(
            conn, item["id"], name="Paper towels (2-pack)", quantity=1, unit="package", quality_notes="any brand"
        )
        assert updated["name"] == "Paper towels (2-pack)"
        completed = pantry.set_shopping_item_checked(conn, item["id"], True)
        assert completed["checked"] is True
        open_items = pantry.list_open_shopping_items(conn)
        assert item["id"] not in {row["id"] for row in open_items}
        assert pantry.remove_shopping_item(conn, item["id"]) is True
        assert pantry.get_shopping_item(conn, item["id"]) is None


def test_load_preferences_defaults_when_unset():
    with connect() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = 'pantry_shopping_preferences'")
        preferences = pantry.load_preferences(conn)
    assert preferences == dict(pantry.DEFAULT_PREFERENCES)


def test_save_and_load_preferences_round_trip():
    with connect() as conn:
        saved = pantry.save_preferences(
            conn,
            {
                "animal_product_preference": "require_pasture_raised",
                "beef_preference": "prefer_grass_fed",
                "organic_preference": "when_value_makes_sense",
                "notes": "no shellfish",
            },
        )
        loaded = pantry.load_preferences(conn)
    assert loaded == saved
    assert loaded["animal_product_preference"] == "require_pasture_raised"


def test_load_preferences_fails_closed_on_malformed_stored_value():
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings(key, value) VALUES ('pantry_shopping_preferences', 'not json') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )
        preferences = pantry.load_preferences(conn)
    assert preferences == dict(pantry.DEFAULT_PREFERENCES)


def test_build_pantry_view_counts_match_lists():
    with connect() as conn:
        _new_item(conn, name="Low item", current_quantity=1.0, reorder_threshold=50.0, target_quantity=100.0)
        pantry.create_shopping_item(conn, name="Napkins", quantity=1, unit="item", quality_notes="")
        view = pantry.build_pantry_view(conn)
    assert view["counts"]["low_stock"] == len(view["low_stock"])
    assert view["counts"]["open_shopping"] == len(view["shopping_list"])
    assert "preferences" in view


def test_low_stock_view_never_writes(tmp_path):
    """Reading low-stock/pantry state must never create a shopping row."""
    with connect() as conn:
        _new_item(conn, name="Watched item", current_quantity=1.0, reorder_threshold=50.0, target_quantity=100.0)
        conn.execute("SELECT COUNT(*) AS n FROM shopping_list_items")
        before = conn.execute("SELECT COUNT(*) AS n FROM shopping_list_items").fetchone()["n"]
        pantry.build_pantry_view(conn)
        pantry.build_pantry_view(conn)
        after = conn.execute("SELECT COUNT(*) AS n FROM shopping_list_items").fetchone()["n"]
    assert before == after
