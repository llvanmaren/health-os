"""Pantry unit contract v1 (issue #169) — domain-level rules.

The contract is deliberately narrow: seven stable canonical storage keys, an
explicit ``custom:<text>`` escape hatch whose visible text (and case) is
preserved verbatim, spelling/case alias normalization that never touches a
number, and **no** conversion matrix at all. Ambiguous real-world words (oz,
cup, scoop, pack, …) are rejected rather than guessed, and Pantry unit identity
is frozen after creation so an edit can never silently re-denominate stock.
"""
from __future__ import annotations

import json

import pytest

from app import pantry
from app.db import connect


def _new_item(conn, **over):
    base = dict(
        name="Unit contract oats",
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


def _confirm(item_id, **kwargs):
    """Run one purchase the way a request does: its own connection + transaction."""
    conn = connect()
    try:
        result = pantry.confirm_purchase(conn, item_id, **kwargs)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# --- Canonical vocabulary ----------------------------------------------------

def test_canonical_units_keep_the_seven_stable_storage_keys():
    assert pantry.CANONICAL_PANTRY_UNITS == ("g", "kg", "ml", "l", "item", "serving", "package")
    # The legacy tuple name stays an alias so older callers keep working.
    assert pantry.PANTRY_UNITS == pantry.CANONICAL_PANTRY_UNITS
    assert pantry.SHOPPING_UNITS == ("", *pantry.CANONICAL_PANTRY_UNITS)


def test_unit_options_expose_the_decided_entry_vocabulary_in_order():
    options = pantry.unit_options()
    assert [option["key"] for option in options] == list(pantry.CANONICAL_PANTRY_UNITS)
    assert [option["entry_label"] for option in options] == [
        "Grams (g)",
        "Kilograms (kg)",
        "Millilitres (mL)",
        "Litres (L)",
        "Items",
        "Servings",
        "Packages",
    ]
    by_key = {option["key"]: option for option in options}
    assert by_key["g"]["display_singular"] == by_key["g"]["display_plural"] == "g"
    assert by_key["ml"]["display_singular"] == "mL"
    assert by_key["l"]["display_plural"] == "L"
    assert (by_key["item"]["display_singular"], by_key["item"]["display_plural"]) == ("item", "items")
    assert (by_key["serving"]["display_singular"], by_key["serving"]["display_plural"]) == ("serving", "servings")
    assert (by_key["package"]["display_singular"], by_key["package"]["display_plural"]) == ("package", "packages")


def test_unit_options_are_a_defensive_copy():
    first = pantry.unit_options()
    first[0]["entry_label"] = "mutated"
    assert pantry.unit_options()[0]["entry_label"] == "Grams (g)"


# --- Alias normalization (spelling/case only, never quantities) ---------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("g", "g"), ("G", "g"), (" g ", "g"), ("gram", "g"), ("grams", "g"), ("Grams", "g"),
        ("kg", "kg"), ("KG", "kg"), ("kilogram", "kg"), ("kilograms", "kg"),
        ("ml", "ml"), ("mL", "ml"), ("milliliter", "ml"), ("milliliters", "ml"),
        ("millilitre", "ml"), ("millilitres", "ml"),
        ("l", "l"), ("L", "l"), ("liter", "l"), ("liters", "l"), ("litre", "l"), ("litres", "l"),
        ("item", "item"), ("Items", "item"),
        ("serving", "serving"), ("SERVINGS", "serving"),
        ("package", "package"), ("Packages", "package"),
    ],
)
def test_normalize_unit_key_accepts_spelling_and_case_aliases(raw, expected):
    assert pantry.normalize_unit_key(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["oz", "OZ", "fl oz", "cup", "cups", "tbsp", "tsp", "piece", "pieces", "pcs",
     "pack", "packs", "bottle", "bottles", "can", "cans", "scoop", "scoops",
     "lb", "unit", "units", "each", "g/ml", "🥄"],
)
def test_normalize_unit_key_rejects_ambiguous_and_unknown_unprefixed_values(raw):
    with pytest.raises(pantry.PantryValidation):
        pantry.normalize_unit_key(raw)


def test_ambiguous_unit_rejection_points_at_the_explicit_custom_escape_hatch():
    with pytest.raises(pantry.PantryValidation) as excinfo:
        pantry.normalize_unit_key("scoop")
    assert "custom:" in str(excinfo.value)
    # …and the explicit form is accepted, unchanged and case-significant.
    assert pantry.normalize_unit_key("custom:scoop") == "custom:scoop"


def test_blank_unit_is_only_valid_when_explicitly_allowed():
    with pytest.raises(pantry.PantryValidation):
        pantry.normalize_unit_key("")
    with pytest.raises(pantry.PantryValidation):
        pantry.normalize_unit_key("   ")
    assert pantry.normalize_unit_key("", allow_blank=True) == ""
    assert pantry.normalize_unit_key("   ", allow_blank=True) == ""
    assert pantry.normalize_unit_key(None, allow_blank=True) == ""


def test_normalize_unit_key_rejects_non_string_values():
    for value in (5, 5.0, True, [], {}):
        with pytest.raises(pantry.PantryValidation):
            pantry.normalize_unit_key(value)
    with pytest.raises(pantry.PantryValidation):
        pantry.normalize_unit_key(None)


def test_there_is_no_conversion_matrix_between_units():
    # Nothing in the module maps one canonical key onto another.
    for key in pantry.CANONICAL_PANTRY_UNITS:
        assert pantry.normalize_unit_key(key) == key
    for source, forbidden in (("g", "kg"), ("kg", "g"), ("ml", "l"), ("l", "ml"),
                              ("package", "item"), ("item", "package")):
        assert pantry.normalize_unit_key(source) != forbidden
    assert not hasattr(pantry, "convert_unit")
    assert not hasattr(pantry, "UNIT_CONVERSIONS")


# --- Explicit custom units ---------------------------------------------------

def test_custom_unit_preserves_visible_text_and_case():
    assert pantry.normalize_unit_key("custom:Scoop") == "custom:Scoop"
    assert pantry.normalize_unit_key("custom:scoop") == "custom:scoop"
    assert pantry.normalize_unit_key("custom:Scoop") != pantry.normalize_unit_key("custom:scoop")


def test_custom_unit_trims_outer_and_collapses_internal_whitespace():
    assert pantry.normalize_unit_key("custom:  Heaping  scoop  ") == "custom:Heaping scoop"
    assert pantry.normalize_unit_key("custom:Heaping\tscoop") == "custom:Heaping scoop"
    assert pantry.normalize_unit_key("custom:Heaping\nscoop") == "custom:Heaping scoop"


def test_custom_unit_collapses_all_unicode_separators_and_rejects_pure_unicode_whitespace():
    assert pantry.normalize_unit_key("custom:\u2003Heaping\u00a0\u2028scoop\u3000") == "custom:Heaping scoop"
    for whitespace in ("\u00a0", "\u2003", "\u2028", "\u2029", "\u3000"):
        with pytest.raises(pantry.PantryValidation, match="visible text"):
            pantry.normalize_unit_key(f"custom:{whitespace}")


def test_custom_unit_rejects_every_unicode_other_category():
    forbidden = {
        "control": "\x07",       # Cc
        "format": "\u200b",      # Cf
        "unassigned": "\u0378",  # Cn
        "private-use": "\ue000", # Co
        "surrogate": "\ud800",   # Cs
    }
    for character in forbidden.values():
        with pytest.raises(pantry.PantryValidation, match="control|invisible|visible"):
            pantry.normalize_unit_key(f"custom:sco{character}op")


def test_custom_unit_rejects_empty_overlong_and_control_text():
    with pytest.raises(pantry.PantryValidation):
        pantry.normalize_unit_key("custom:")
    with pytest.raises(pantry.PantryValidation):
        pantry.normalize_unit_key("custom:   ")
    with pytest.raises(pantry.PantryValidation):
        pantry.normalize_unit_key("custom:" + "x" * 41)
    assert pantry.normalize_unit_key("custom:" + "x" * 40) == "custom:" + "x" * 40
    assert pantry.normalize_unit_key("custom:" + "🧺" * 40) == "custom:" + "🧺" * 40
    with pytest.raises(pantry.PantryValidation):
        pantry.normalize_unit_key("custom:" + "🧺" * 41)
    for control in (
        "\x00", "\x07", "\x0b", "\x0c", "\x1b", "\x7f",  # C0/DEL controls
        # invisible/format characters
        "\u0085", "\u200b", "\u200e", "\u202e", "\ufeff",
    ):
        with pytest.raises(pantry.PantryValidation, match="control"):
            pantry.normalize_unit_key(f"custom:sco{control}op")
        with pytest.raises(pantry.PantryValidation, match="control"):
            pantry.normalize_unit_key(f"custom:{control}")
    for invisible_only in ("\u034f", "\ufe0f", "\u3164"):
        with pytest.raises(pantry.PantryValidation, match="visible"):
            pantry.normalize_unit_key(f"custom:{invisible_only}")


def test_custom_unit_never_normalizes_into_a_canonical_key():
    assert pantry.normalize_unit_key("custom:grams") == "custom:grams"
    assert pantry.normalize_unit_key("custom:g") == "custom:g"
    assert pantry.normalize_unit_key("custom:g") != "g"


def test_nested_custom_prefix_is_treated_as_ordinary_visible_text():
    assert pantry.normalize_unit_key("custom:custom:scoop") == "custom:custom:scoop"


# --- Display labels ----------------------------------------------------------

def test_format_unit_label_uses_compact_measures_regardless_of_quantity():
    for quantity in (0, 1, 2, 1000):
        assert pantry.format_unit_label("g", quantity) == "g"
        assert pantry.format_unit_label("kg", quantity) == "kg"
        assert pantry.format_unit_label("ml", quantity) == "mL"
        assert pantry.format_unit_label("l", quantity) == "L"


def test_format_unit_label_is_quantity_aware_for_countable_units():
    assert pantry.format_unit_label("item", 1) == "item"
    assert pantry.format_unit_label("item", 2) == "items"
    assert pantry.format_unit_label("item", 0) == "items"
    assert pantry.format_unit_label("item", 1.5) == "items"
    assert pantry.format_unit_label("serving", 1) == "serving"
    assert pantry.format_unit_label("serving", 3) == "servings"
    assert pantry.format_unit_label("package", 1) == "package"
    assert pantry.format_unit_label("package", 2) == "packages"


def test_format_unit_label_without_a_quantity_uses_the_singular_base_form():
    assert pantry.format_unit_label("item") == "item"
    assert pantry.format_unit_label("serving") == "serving"
    assert pantry.format_unit_label("package") == "package"
    assert pantry.format_unit_label("ml") == "mL"


def test_format_unit_label_returns_custom_text_verbatim_and_never_pluralizes():
    assert pantry.format_unit_label("custom:Scoop", 1) == "Scoop"
    assert pantry.format_unit_label("custom:Scoop", 5) == "Scoop"
    assert pantry.format_unit_label("custom:<img src=x>", 5) == "<img src=x>"


def test_format_unit_label_for_blank_and_unknown_stored_keys_is_lossless():
    assert pantry.format_unit_label("", 2) == ""
    # A key a future/rolled-back build cannot interpret is rendered raw, never
    # collapsed onto a canonical unit.
    assert pantry.format_unit_label("oz", 2) == "oz"


def test_blank_shopping_unit_has_one_decided_display_message():
    assert pantry.BLANK_UNIT_DISPLAY == "Unit not set — Pantry stocking unavailable."


# --- Domain create/update validation ----------------------------------------

def test_create_item_normalizes_aliases_without_changing_quantities():
    with connect() as conn:
        item = _new_item(conn, name="Alias oats", unit="Grams", current_quantity=1234.5,
                         reorder_threshold=200.0, target_quantity=2000.0)
    assert item["unit"] == "g"
    assert item["current_quantity"] == 1234.5
    assert item["reorder_threshold"] == 200.0
    assert item["target_quantity"] == 2000.0


def test_create_item_stores_explicit_custom_units():
    with connect() as conn:
        item = _new_item(conn, name="Custom whey", unit="custom:Scoop", current_quantity=30.0)
        stored = conn.execute("SELECT unit FROM pantry_items WHERE id = ?", (item["id"],)).fetchone()["unit"]
    assert item["unit"] == "custom:Scoop"
    assert stored == "custom:Scoop"


def test_create_item_rejects_unknown_and_malformed_units_before_writing():
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0]
        for bad in ("oz", "", "custom:", "custom:" + "x" * 41, "custom:bad\x00text"):
            with pytest.raises(pantry.PantryValidation):
                _new_item(conn, name="Rejected", unit=bad)
        after = conn.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0]
    assert after == before


def test_create_shopping_item_normalizes_and_allows_legacy_blank():
    with connect() as conn:
        aliased = pantry.create_shopping_item(conn, name="Alias milk", quantity=2, unit="Litres", quality_notes="")
        blank = pantry.create_shopping_item(conn, name="Legacy blank", quantity=3, unit="", quality_notes="")
        custom = pantry.create_shopping_item(conn, name="Custom scoops", quantity=4, unit="custom:Scoop", quality_notes="")
    assert aliased["unit"] == "l"
    assert aliased["quantity"] == 2
    assert blank["unit"] == ""
    assert custom["unit"] == "custom:Scoop"


def test_create_shopping_item_rejects_unknown_units():
    with connect() as conn:
        with pytest.raises(pantry.PantryValidation):
            pantry.create_shopping_item(conn, name="Bad", quantity=1, unit="cup", quality_notes="")


# --- Frozen Pantry unit identity --------------------------------------------

def test_update_item_accepts_an_equivalent_alias_for_the_stored_unit():
    with connect() as conn:
        item = _new_item(conn, name="Frozen alias oats", unit="g")
        updated = pantry.update_item(
            conn, item["id"], name="Frozen alias oats", category="Grains", unit="Grams",
            reorder_threshold=100.0, target_quantity=900.0, quality_notes="steel cut", food_id=None,
        )
    assert updated["unit"] == "g"
    assert updated["quality_notes"] == "steel cut"


def test_update_item_conflicts_on_a_unit_change_and_writes_nothing():
    with connect() as conn:
        item = _new_item(conn, name="Frozen unit oats", unit="g", current_quantity=800.0,
                         reorder_threshold=200.0, target_quantity=1500.0, quality_notes="original")
        adjusted = pantry.apply_adjustment(
            conn, item["id"], request_id="freeze-unit-adjust-1", operation="use", amount=100.0, notes="cooked",
        )
        before = dict(conn.execute("SELECT * FROM pantry_items WHERE id = ?", (item["id"],)).fetchone())
        adjustments_before = [
            dict(row) for row in conn.execute(
                "SELECT * FROM pantry_adjustments WHERE pantry_item_id = ? ORDER BY id", (item["id"],)
            )
        ]
        with pytest.raises(pantry.PantryConflict):
            pantry.update_item(
                conn, item["id"], name="Renamed", category="Changed", unit="kg",
                reorder_threshold=1.0, target_quantity=2.0, quality_notes="changed", food_id=None,
            )
        after = dict(conn.execute("SELECT * FROM pantry_items WHERE id = ?", (item["id"],)).fetchone())
        adjustments_after = [
            dict(row) for row in conn.execute(
                "SELECT * FROM pantry_adjustments WHERE pantry_item_id = ? ORDER BY id", (item["id"],)
            )
        ]
    assert adjusted["duplicate"] is False
    assert after == before
    assert adjustments_after == adjustments_before


def test_update_item_conflicts_when_moving_between_custom_and_canonical():
    with connect() as conn:
        item = _new_item(conn, name="Custom frozen", unit="custom:Scoop")
        for attempt in ("g", "custom:scoop", "custom:Scoops"):
            with pytest.raises(pantry.PantryConflict):
                pantry.update_item(
                    conn, item["id"], name="Custom frozen", category="", unit=attempt,
                    reorder_threshold=0.0, target_quantity=0.0, quality_notes="", food_id=None,
                )
        still = pantry.get_item(conn, item["id"])
    assert still["unit"] == "custom:Scoop"


def test_update_item_rejects_an_invalid_unit_before_the_freeze_check():
    with connect() as conn:
        item = _new_item(conn, name="Invalid update unit", unit="g")
        with pytest.raises(pantry.PantryValidation):
            pantry.update_item(
                conn, item["id"], name="Invalid update unit", category="", unit="oz",
                reorder_threshold=0.0, target_quantity=0.0, quality_notes="", food_id=None,
            )
        assert pantry.get_item(conn, item["id"])["unit"] == "g"


def test_update_item_still_returns_none_for_a_missing_item():
    with connect() as conn:
        assert pantry.update_item(
            conn, 999999, name="Nope", category="", unit="g",
            reorder_threshold=0.0, target_quantity=0.0, quality_notes="", food_id=None,
        ) is None


# --- Presentation labels stay out of stored identity -------------------------

def test_item_rows_carry_a_presentation_unit_label():
    with connect() as conn:
        grams = _new_item(conn, name="Label oats", unit="g", current_quantity=1000.0)
        packages = _new_item(conn, name="Label packs", unit="package", current_quantity=1.0,
                             reorder_threshold=0.0, target_quantity=1.0)
        custom = _new_item(conn, name="Label scoops", unit="custom:Scoop", current_quantity=3.0,
                           reorder_threshold=0.0, target_quantity=3.0)
        shopping = pantry.create_shopping_item(conn, name="Label milk", quantity=2, unit="l", quality_notes="")
        legacy = pantry.create_shopping_item(conn, name="Label legacy", quantity=2, unit="", quality_notes="")
    assert grams["unit_label"] == "g"
    assert packages["unit_label"] == "package"
    assert custom["unit_label"] == "Scoop"
    assert shopping["unit_label"] == "L"
    assert legacy["unit_label"] == ""


def test_labels_are_excluded_from_snapshots_and_fingerprints():
    with connect() as conn:
        item = _new_item(conn, name="Fingerprint oats", unit="g", current_quantity=500.0)
        shopping = pantry.create_shopping_item(conn, name="Fingerprint milk", quantity=2, unit="l", quality_notes="")
        pantry_snap = pantry.pantry_snapshot(item)
        shopping_snap = pantry.shopping_snapshot(shopping)
        preview = pantry.add_new_preview(shopping_snap)
    assert "unit_label" not in pantry_snap
    assert "unit_label" not in shopping_snap
    assert "unit_label" not in preview
    assert set(pantry_snap) == {
        "id", "food_id", "name", "category", "unit", "current_quantity",
        "reorder_threshold", "target_quantity", "quality_notes", "active",
    }
    assert set(shopping_snap) == {"id", "name", "quantity", "unit", "quality_notes"}


def test_v75_snapshot_fingerprints_are_byte_stable():
    # Frozen v75 bytes: any change here silently invalidates shipped receipts.
    shopping = {"id": 1, "name": "Oats", "quantity": 2, "unit": "g", "quality_notes": ""}
    assert pantry.canonical_json(shopping) == (
        '{"id":1,"name":"Oats","quality_notes":"","quantity":2,"unit":"g"}'
    )
    assert pantry.snapshot_fingerprint(shopping) == pantry.operation_fingerprint(
        {"schema_version": 1, "snapshot": shopping}
    )
    assert pantry.PURCHASE_SCHEMA_VERSION == 1


# --- Purchase identity stays exact stored-key equality -----------------------

def test_custom_exact_unit_purchase_adds_the_source_quantity_unchanged():
    with connect() as conn:
        target = _new_item(conn, name="Exact scoops", unit="custom:Scoop", current_quantity=3.0,
                           reorder_threshold=0.0, target_quantity=10.0)
        shopping = pantry.create_shopping_item(conn, name="Exact scoops", quantity=4, unit="custom:Scoop", quality_notes="")
        review = pantry.purchase_review(conn, shopping["id"])
        matched = [c for c in review["restock_candidates"] if c["pantry_item"]["id"] == target["id"]]
        assert matched, "an exact custom-unit pantry item must be a candidate"
        assert matched[0]["resulting_quantity"] == 7
    result = _confirm(
        shopping["id"], request_id="custom-exact-purchase-1",
        shopping_review_fingerprint=review["shopping_review_fingerprint"],
        action="restock_existing", pantry_item_id=target["id"],
        pantry_review_fingerprint=matched[0]["pantry_review_fingerprint"],
    )
    with connect() as conn:
        stocked = pantry.get_item(conn, target["id"])
    assert result["duplicate"] is False
    assert stocked["current_quantity"] == 7.0
    assert stocked["unit"] == "custom:Scoop"


def test_case_different_custom_units_never_cross_match_and_write_nothing():
    with connect() as conn:
        lower = _new_item(conn, name="case-lower scoops", unit="custom:scoop", current_quantity=2.0,
                          reorder_threshold=0.0, target_quantity=10.0)
        shopping = pantry.create_shopping_item(conn, name="case-upper scoops", quantity=5,
                                               unit="custom:Scoop", quality_notes="")
        review = pantry.purchase_review(conn, shopping["id"])
        candidate_ids = {c["pantry_item"]["id"] for c in review["restock_candidates"]}
        assert lower["id"] not in candidate_ids
        assert all(c["pantry_item"]["unit"] == "custom:Scoop" for c in review["restock_candidates"])
    with pytest.raises(pantry.PantryValidation):
        _confirm(
            shopping["id"], request_id="custom-case-mismatch-1",
            shopping_review_fingerprint=review["shopping_review_fingerprint"],
            action="restock_existing", pantry_item_id=lower["id"],
            pantry_review_fingerprint=pantry.snapshot_fingerprint(pantry.pantry_snapshot(lower)),
        )
    with connect() as conn:
        after = pantry.get_item(conn, lower["id"])
        receipts = conn.execute(
            "SELECT COUNT(*) FROM shopping_purchase_receipts WHERE request_id = ?",
            ("custom-case-mismatch-1",),
        ).fetchone()[0]
        still_open = pantry.get_shopping_item(conn, shopping["id"])
    assert after["current_quantity"] == 2.0
    assert receipts == 0
    assert still_open["checked"] is False


def test_canonical_and_custom_units_never_cross_match():
    with connect() as conn:
        grams = _new_item(conn, name="cross grams", unit="g", current_quantity=100.0,
                          reorder_threshold=0.0, target_quantity=500.0)
        shopping = pantry.create_shopping_item(conn, name="cross grams", quantity=50,
                                               unit="custom:g", quality_notes="")
        review = pantry.purchase_review(conn, shopping["id"])
    assert grams["id"] not in {c["pantry_item"]["id"] for c in review["restock_candidates"]}


def test_purchase_review_reports_units_for_display_without_touching_identity():
    with connect() as conn:
        target = _new_item(conn, name="Review label scoops", unit="custom:Scoop", current_quantity=1.0,
                           reorder_threshold=0.0, target_quantity=9.0)
        shopping = pantry.create_shopping_item(conn, name="Review label scoops", quantity=2,
                                               unit="custom:Scoop", quality_notes="")
        review = pantry.purchase_review(conn, shopping["id"])
        rebuilt = pantry.snapshot_fingerprint(pantry.shopping_snapshot(pantry.get_shopping_item(conn, shopping["id"])))
    assert review["shopping_unit_label"] == "Scoop"
    assert review["add_new_unit_label"] == "Scoop"
    assert review["unit_options"] == pantry.unit_options()
    assert "unit_label" not in review["shopping"]
    assert "unit_label" not in review["add_new_preview"]
    assert review["shopping_review_fingerprint"] == rebuilt
    candidate = [c for c in review["restock_candidates"] if c["pantry_item"]["id"] == target["id"]][0]
    assert candidate["unit_label"] == "Scoop"
    assert "unit_label" not in candidate["pantry_item"]
    assert candidate["pantry_review_fingerprint"] == pantry.snapshot_fingerprint(candidate["pantry_item"])


def test_blank_shopping_review_reports_the_decided_blank_message():
    with connect() as conn:
        shopping = pantry.create_shopping_item(conn, name="Blank review", quantity=1, unit="", quality_notes="")
        review = pantry.purchase_review(conn, shopping["id"])
    assert review["shopping_unit_label"] == ""
    assert review["actions"]["restock_existing"]["available"] is False
    assert review["actions"]["add_new"]["available"] is False
    assert review["actions"]["mark_only"]["available"] is True


# --- v75 receipt replay ------------------------------------------------------

def test_v75_receipt_replays_byte_equivalently_after_the_unit_contract():
    with connect() as conn:
        target = _new_item(conn, name="Replay oats", unit="custom:Replay measure", current_quantity=100.0,
                           reorder_threshold=0.0, target_quantity=1000.0)
        shopping = pantry.create_shopping_item(conn, name="Replay oats", quantity=250, unit="custom:Replay measure", quality_notes="organic")
        review = pantry.purchase_review(conn, shopping["id"])
        candidate = [c for c in review["restock_candidates"] if c["pantry_item"]["id"] == target["id"]][0]
    payload = dict(
        request_id="v75-replay-receipt-1",
        shopping_review_fingerprint=review["shopping_review_fingerprint"],
        action="restock_existing", pantry_item_id=target["id"],
        pantry_review_fingerprint=candidate["pantry_review_fingerprint"],
    )
    first = _confirm(shopping["id"], **payload)
    with connect() as conn:
        stored = conn.execute(
            "SELECT source_snapshot_json, result_snapshot_json, fingerprint FROM shopping_purchase_receipts "
            "WHERE request_id = ?", ("v75-replay-receipt-1",),
        ).fetchone()
    replay = _confirm(shopping["id"], **payload)
    with connect() as conn:
        after = pantry.get_item(conn, target["id"])
    assert first["duplicate"] is False and replay["duplicate"] is True
    assert replay["receipt"] == first["receipt"]
    assert after["current_quantity"] == 350.0  # applied exactly once
    source = json.loads(stored["source_snapshot_json"])
    assert set(source) == {"id", "name", "quantity", "unit", "quality_notes"}
    assert stored["source_snapshot_json"] == pantry.canonical_json(source)
    result = json.loads(stored["result_snapshot_json"])
    assert set(result) == {"shopping", "pantry_item", "pantry_adjustment"}
    assert "unit_label" not in result["shopping"]
    assert "unit_label" not in result["pantry_item"]


def test_stale_shopping_fingerprint_still_fails_closed_with_zero_writes():
    with connect() as conn:
        shopping = pantry.create_shopping_item(conn, name="Stale row", quantity=1, unit="custom:Stale measure", quality_notes="")
        review = pantry.purchase_review(conn, shopping["id"])
        pantry.update_shopping_item(conn, shopping["id"], name="Stale row", quantity=9, unit="g", quality_notes="")
    with pytest.raises(pantry.PantryConflict):
        _confirm(
            shopping["id"], request_id="stale-unit-contract-1",
            shopping_review_fingerprint=review["shopping_review_fingerprint"], action="mark_only",
        )
    with connect() as conn:
        row = pantry.get_shopping_item(conn, shopping["id"])
        receipts = conn.execute(
            "SELECT COUNT(*) FROM shopping_purchase_receipts WHERE request_id = ?", ("stale-unit-contract-1",),
        ).fetchone()[0]
    assert row["checked"] is False
    assert receipts == 0
