"""Static regression tests for Pantry + shopping v1 (PWA v72).

Contract: no sixth top-level nav tab. A compact, default-collapsed "Pantry &
shopping" surface is nested inside the existing Nutrition tab, after Today's
food and before the secondary recipe/template tools. It shows open-shopping
and low-stock counts at a glance; expanding exposes the manual shopping list,
the derived low-stock list, pantry inventory with explicit
restock/use/set/archive controls, and shopping preferences. Copy must be
honest that food-log auto-depletion is not active in v1.
"""

from test_delivery_identity_v110 import assert_content_digest_identity
import re
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
SW = (STATIC / "service-worker.js").read_text(encoding="utf-8")
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")


def _region(start_marker, end_marker, text=INDEX):
    return text.split(start_marker, 1)[1].split(end_marker, 1)[0]


def _nutrition_region():
    return _region('<section id="nutrition-panel"', '<section id="trends-panel"')


def test_no_sixth_top_level_nav_tab():
    nav = _region('<nav class="tab-nav"', "</nav>")
    assert nav.count('class="tab-button') == 5
    assert "pantry" not in nav.lower()
    assert "shopping" not in nav.lower()


def test_pantry_card_is_nested_in_nutrition_between_diary_and_copy_card():
    nutrition = _nutrition_region()
    diary_index = nutrition.index('id="nutrition-diary"')
    pantry_index = nutrition.index('id="pantry-shopping-card"')
    copy_index = nutrition.index('class="copy-nutrition-card"')
    assert diary_index < pantry_index < copy_index


def test_pantry_card_is_default_collapsed_details():
    nutrition = _nutrition_region()
    card_open_tag = nutrition[nutrition.index("<details id=\"pantry-shopping-card\""):]
    tag_end = card_open_tag.index(">")
    assert "open" not in card_open_tag[:tag_end]


def test_pantry_summary_shows_counts_at_a_glance():
    nutrition = _nutrition_region()
    summary = _region('id="pantry-shopping-card"', "</summary>", nutrition)
    assert 'id="pantry-shopping-counts"' in summary


def test_pantry_copy_is_honest_about_no_diary_auto_depletion():
    nutrition = _nutrition_region()
    card = _region('id="pantry-shopping-card"', "</details>", nutrition)
    lowered = card.lower()
    assert "does not" in lowered or "not active" in lowered or "not yet" in lowered
    assert "diary" in lowered or "food log" in lowered or "food diary" in lowered


def test_pantry_exposes_low_stock_shopping_and_inventory_sections():
    nutrition = _nutrition_region()
    card = _region('id="pantry-shopping-card"', 'class="copy-nutrition-card"', nutrition)
    for element_id in (
        "pantry-low-stock-list",
        "shopping-list",
        "shopping-item-name",
        "shopping-item-add-btn",
        "pantry-item-list",
        "pantry-item-name",
        "pantry-item-unit",
        "pantry-item-add-btn",
    ):
        assert f'id="{element_id}"' in card, f"missing #{element_id}"


def test_shopping_rows_lead_and_add_form_is_default_collapsed():
    nutrition = _nutrition_region()
    card = _region('id="pantry-shopping-card"', 'class="copy-nutrition-card"', nutrition)
    shopping_index = card.index('id="shopping-list"')
    low_stock_index = card.index('id="pantry-low-stock-list"')
    add_index = card.index('id="shopping-item-add-details"')
    inventory_index = card.index('id="pantry-item-list"')
    preferences_index = card.index('id="pantry-preferences-details"')
    assert shopping_index < low_stock_index < add_index < inventory_index < preferences_index
    add_tag = card[add_index:card.index(">", add_index)]
    assert "open" not in add_tag
    assert "Add item" in _region('id="shopping-item-add-details"', "</summary>", card)


def test_manual_shopping_quantity_matches_positive_api_contract():
    nutrition = _nutrition_region()
    quantity = _region('id="shopping-item-quantity"', "/>", nutrition)
    assert 'min="0.1"' in quantity


def test_manual_shopping_purchase_opens_explicit_review():
    fn_start = INDEX.index("function shoppingItemRowHtml(")
    fn_end = INDEX.index("\n    }\n", fn_start)
    fn = INDEX[fn_start:fn_end]
    assert "Got it" not in fn
    assert "Review purchase" in fn


def test_shopping_add_success_is_pending_safe_and_focuses_canonical_row():
    fn = _region("async function addShoppingItem()", "\n    }", INDEX)
    assert "shoppingItemAddPending" in fn
    assert "button.disabled = true" in fn
    assert "const result = await api('/api/shopping/items'" in fn
    assert "renderCanonicalShoppingItem(result.item)" in fn
    assert fn.index("renderCanonicalShoppingItem(result.item)") < fn.index("await loadPantry()")
    assert "await loadPantry()" in fn
    assert "catch (refreshErr)" in fn
    assert "Saved" in fn and "reload before adding it again" in fn
    assert "result.item.id" in fn
    assert "focus({ preventScroll: true })" in fn
    assert "scrollIntoView({ block: 'nearest' })" in fn
    assert "details.open = false" in fn
    assert "setValue('#shopping-item-unit', '')" in fn
    assert "button.disabled = false" in fn


def test_pantry_unit_selects_are_restricted_to_the_seven_units():
    nutrition = _nutrition_region()
    unit_select = _region('id="pantry-item-unit"', "</select>", nutrition)
    values = re.findall(r'value="([^"]*)"', unit_select)
    assert values == ["", "g", "kg", "ml", "l", "item", "serving", "package", "__custom__"]


def test_pantry_preferences_controls_present_with_bounded_notes():
    nutrition = _nutrition_region()
    card = _region('id="pantry-shopping-card"', 'class="copy-nutrition-card"', nutrition)
    for element_id in (
        "pantry-pref-animal",
        "pantry-pref-beef",
        "pantry-pref-organic",
        "pantry-pref-notes",
        "pantry-preferences-save-btn",
    ):
        assert f'id="{element_id}"' in card, f"missing #{element_id}"
    notes_field = _region('id="pantry-pref-notes"', "</textarea>", card)
    assert 'maxlength="500"' in notes_field


def test_pantry_item_controls_meet_the_tap_floor():
    # Controls use the shared --tap token (defined as 44px) rather than a
    # literal pixel value, matching the app-wide tap-floor convention.
    match = re.search(r"\.pantry-item-controls\s+button\s*\{[^}]*min-height:\s*([^;]+);", STYLES)
    assert match, "expected a min-height rule for .pantry-item-controls button"
    value = match.group(1).strip()
    if value == "var(--tap)":
        tap_match = re.search(r"--tap:\s*(\d+)px", STYLES)
        assert tap_match and int(tap_match.group(1)) >= 44
    else:
        assert int(re.match(r"(\d+)px", value).group(1)) >= 44


def test_pantry_render_functions_escape_user_text():
    fn_start = INDEX.index("function pantryItemRowHtml(")
    fn_end = INDEX.index("\n    }\n", fn_start)
    fn = INDEX[fn_start:fn_end]
    assert "escapeHtml(item.name)" in fn


def test_shopping_render_function_escapes_user_text():
    fn_start = INDEX.index("function shoppingItemRowHtml(")
    fn_end = INDEX.index("\n    }\n", fn_start)
    fn = INDEX[fn_start:fn_end]
    assert "escapeHtml(item.name)" in fn


def test_tab_entry_refresh_loads_pantry_on_nutrition_panel():
    nutrition_switch = _region("if (targetId === 'nutrition-panel')", ";\n      if", INDEX)
    assert "loadPantry()" in nutrition_switch


def test_pantry_get_uses_shared_api_helper_no_horizontal_overflow_hooks():
    # The card reuses the existing mobile-first .card/.form/.two-col scaffolding
    # (already covered by the app-wide zero-overflow harness) rather than
    # introducing new fixed widths.
    assert "loadPantry" in INDEX
    assert "await api('/api/pantry'" in INDEX


def test_pantry_loader_rejects_stale_or_logged_out_responses():
    loader = _region("async function loadPantry()", "\n    }", INDEX)
    assert "const requestId = ++pantryRequestId" in loader
    assert "const generation = authViewGeneration" in loader
    assert "logoutPending" in loader
    assert "requestId !== pantryRequestId" in loader
    assert "generation !== authViewGeneration" in loader


def test_adjustment_amount_must_be_finite_before_request():
    handler = _region("const amountInput", "adjustPantryItem(itemId, op, amount);", INDEX)
    assert "Number.isFinite(amount)" in handler


def test_v75_shell_cache_is_coherent():
    assert_content_digest_identity()
    assert f'src="/static/label-capture.js?v={SHELL_VERSION}"' in INDEX
    assert f'src="/static/meal-photo.js?v={SHELL_VERSION}"' in INDEX
    assert f'src="/static/four-week-training-proposal.js?v={SHELL_VERSION}"' in INDEX
    assert f'src="/static/vision-review.js?v={SHELL_VERSION}"' in INDEX
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SW
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SW
    assert f"'/static/label-capture.js?v={SHELL_VERSION}'" in SW
    assert f"'/static/meal-photo.js?v={SHELL_VERSION}'" in SW
    assert f"'/static/four-week-training-proposal.js?v={SHELL_VERSION}'" in SW
    assert f"'/static/vision-review.js?v={SHELL_VERSION}'" in SW
    assert "v71" not in SW
    assert "v=71" not in INDEX


def test_v70_and_v71_prior_behavior_markers_preserved():
    # These slices' functional contracts must survive this additive change.
    assert "health-os-workout-weight-unit-v1" in INDEX
    assert 'data-workout-weight-unit="kg"' in INDEX
    assert 'data-workout-weight-unit="lb"' in INDEX
