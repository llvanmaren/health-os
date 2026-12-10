"""Static contract for the Pantry unit vocabulary / PWA v76 (issue #169).

Every Pantry, low-stock, shopping, and purchase-review surface must read the
unit from one shared formatter and escape it, because a unit is now free text
the user typed. Both add forms must make the user choose a unit rather than
silently defaulting to grams (Pantry) or blank (shopping).
"""
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text()
INDEX_SCRIPT = (STATIC / "app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
SW = (STATIC / "service-worker.js").read_text()

SHELL_ASSETS = ("styles.css", "label-capture.js", "meal-photo.js",
                "four-week-training-proposal.js", "vision-review.js")
ENTRY_LABELS = ("Grams (g)", "Kilograms (kg)", "Millilitres (mL)", "Litres (L)",
                "Items", "Servings", "Packages")


def region(start, end, text=INDEX):
    return text.split(start, 1)[1].split(end, 1)[0]


def unit_block():
    return region("// >>> PANTRY_UNIT_V76", "// <<< PANTRY_UNIT_V76")


# --- Entry vocabulary ---------------------------------------------------------

def test_pantry_unit_select_uses_the_decided_vocabulary_and_a_forced_choice():
    select = region('<select id="pantry-item-unit"', "</select>")
    assert 'value="" disabled selected' in select
    assert "Choose a unit" in select
    for key, label in zip(("g", "kg", "ml", "l", "item", "serving", "package"), ENTRY_LABELS):
        assert f'value="{key}"' in select
        assert f">{label}</option>" in select
    assert 'value="__custom__"' in select
    assert "Other unit" in select
    # The old bare abbreviations are gone from the entry list.
    assert ">ml</option>" not in select
    assert ">item</option>" not in select


def test_shopping_unit_select_forces_a_choice_and_drops_the_blank_option():
    select = region('<select id="shopping-item-unit"', "</select>")
    assert 'value="" disabled selected' in select
    assert "Choose a unit" in select
    assert "unspecified" not in select
    for label in ENTRY_LABELS:
        assert f">{label}</option>" in select
    assert 'value="__custom__"' in select


def test_both_forms_expose_a_labelled_server_validated_custom_unit_input():
    for prefix in ("pantry", "shopping"):
        wrapper = region(f'id="{prefix}-item-custom-unit-field"', "</label>")
        assert 'class="hidden' in wrapper or "hidden" in wrapper.split(">", 1)[0]
        assert f'id="{prefix}-item-custom-unit"' in wrapper
        assert "maxlength=" not in wrapper
        assert "Custom unit" in wrapper


def test_no_pantry_or_shopping_edit_ui_was_added():
    # This slice adds unit entry only; editing a saved row stays out of scope.
    assert 'data-pantry-op="edit"' not in INDEX
    assert 'data-shopping-op="edit"' not in INDEX


# --- One shared, escaped formatter -------------------------------------------

def test_shared_formatter_block_mirrors_the_domain_vocabulary():
    block = unit_block()
    for label in ENTRY_LABELS:
        assert f"'{label}'" in block
    assert "const CUSTOM_UNIT_PREFIX = 'custom:'" in block
    assert "CUSTOM_UNIT_MAX_LENGTH = 40" in block
    assert "Unit not set — Pantry stocking unavailable." in block
    assert "function formatUnitLabel(" in block
    assert "function formatQuantityWithUnit(" in block
    assert "function customUnitValue(" in block
    assert "function selectedUnitValue(" in block
    assert "function customUnitControlState(" in block
    # No client-side conversion may exist.
    for forbidden in ("* 1000", "/ 1000", "toKg", "toGrams", "convertUnit"):
        assert forbidden not in block


def test_every_row_renderer_reads_the_shared_formatter():
    for function_name in ("pantryItemRowHtml(", "lowStockRowHtml(", "shoppingItemRowHtml(",
                          "shoppingItemRowElement("):
        body = region(f"function {function_name}", "\n    }")
        assert "formatQuantityWithUnit(" in body or "formatUnitLabel(" in body, function_name
        assert "item.unit}" not in body, f"{function_name} interpolates a raw unit"
    review = region("function renderPurchaseReview(", "\n    }")
    assert "formatQuantityWithUnit(" in review or "formatUnitLabel(" in review
    assert "review.shopping.unit ||" not in review


def test_custom_unit_text_is_never_interpolated_unescaped():
    for function_name in ("pantryItemRowHtml(", "lowStockRowHtml(", "shoppingItemRowHtml("):
        body = region(f"function {function_name}", "\n    }")
        assert "escapeHtml(" in body, f"{function_name} must escape HTML output"
    review = region("function renderPurchaseReview(", "\n    }")
    assert "formatQuantityWithUnit(" in review
    assert "escapeHtml(qty)" in review
    assert "escapeHtml(formatQuantityWithUnit(" in review
    # The DOM-built shopping row uses textContent, which cannot execute markup.
    element = region("function shoppingItemRowElement(", "\n    }")
    assert "innerHTML" not in element
    assert "textContent" in element


def test_blank_unit_shopping_rows_state_that_stocking_is_unavailable():
    for function_name in ("shoppingItemRowHtml(", "shoppingItemRowElement("):
        body = region(f"function {function_name}", "\n    }")
        assert "BLANK_UNIT_DISPLAY" in body, function_name


def test_adjustment_controls_name_the_visible_unit():
    body = region("function pantryItemRowHtml(", "\n    }")
    aria = [line for line in body.splitlines() if "aria-label" in line and "pantry-adjust-amount" in line]
    assert aria, "the adjustment amount input must stay labelled"
    assert "formatUnitLabel(" in body
    assert "escapeHtml(" in aria[0]
    assert "Adjustment amount for" in aria[0]


def test_add_forms_send_the_resolved_unit_and_refuse_an_unchosen_one():
    for function_name, message_id in (("addPantryItem(", "#pantry-item-message"),
                                      ("addShoppingItem(", "#shopping-item-message")):
        body = region(f"async function {function_name}", "\n    }\n")
        assert "selectedUnitValue(" in body, function_name
        assert "Choose a unit" in body, function_name
        assert message_id in body


def test_custom_unit_input_visibility_is_driven_by_the_pure_state_helper():
    handler = region("// >>> PANTRY_UNIT_V76_CONTROLS", "// <<< PANTRY_UNIT_V76_CONTROLS")
    assert "customUnitControlState(" in handler
    assert "#pantry-item-unit" in handler
    assert "#shopping-item-unit" in handler
    assert "required" in handler
    assert "hidden" in handler


# --- Shell coherence ----------------------------------------------------------

def test_v76_shell_is_coherent():
    for path in SHELL_ASSETS:
        assert f'/static/{path}?v={SHELL_VERSION}' in INDEX
        assert f"'/static/{path}?v={SHELL_VERSION}" in SW
        assert f'/static/{path}?v=75' not in INDEX
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SW
    assert "personal-health-os-v75" not in SW
