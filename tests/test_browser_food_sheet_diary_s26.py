"""S26: the food review sheet above the fold, and diary actions behind one menu.

Backlog rows B10 and B19 of ``~/work/FABLE-HOS-VISUAL-2026-11-04.md`` (regular
person #3-#4, designer #9). The structural halves are pinned statically in
``tests/test_phase1_food_review.py`` and
``tests/test_static_food_sheet_diary_s26.py``; what can only be proved in a
browser is what this file drives: that the owner sees Amount / Unit / Meal /
Add without scrolling at the phone size, that the meal he is logging into is
the same on both sheets whichever way he reached the review, and that the three
per-entry actions are still completely reachable from the keyboard once they
live behind one toggle.

The shell, styles and script come from disk and every write goes to the
fixture's throwaway SQLite. There is no real health data here.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from app import db
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    SEEDED_DATE,
    evidence_dir,
    fullpage,
    lane,
    select_date,
)
from tests.browser_bounds import bounded

PHONE = {"width": 430, "height": 932}
ACTIONS = ("edit-nutrition-entry", "repeat-nutrition-entry", "delete-nutrition-entry")
BARCODE = "4061458000000"


def open_catalog_review(page, name="Synthetic acceptance 390"):
    if not page.locator("#food-finder-modal").is_visible():
        page.click("#open-food-search")
    page.fill("#food-search-input", name)
    page.locator("#food-search-results .food-result").filter(has_text=name).first.click()
    expect(page.locator("#review-add-button")).to_be_enabled()


# --------------------------------------------------------------------------
# B10 — the review sheet
# --------------------------------------------------------------------------

@pytest.mark.parametrize("width", [430])
def test_amount_unit_meal_and_add_are_above_the_fold(fullpage, width):  # noqa: F811
    """B10: the four things a log needs fit the phone without scrolling."""
    page, _client, _calls, errors = fullpage
    page.set_viewport_size(dict(PHONE))
    page.click('[data-target="nutrition-panel"]')
    select_date(page, SEEDED_DATE)
    open_catalog_review(page)

    for selector in ("#review-portion-controls", "#review-destination-controls",
                     "#review-commit-action"):
        box = page.locator(selector).bounding_box()
        assert box and box["y"] >= 0, (selector, box)
        assert box["y"] + box["height"] <= PHONE["height"], (selector, box)
    # The sheet body is not scrolled to get there.
    assert page.locator("#food-review-modal .review-body").evaluate("node => node.scrollTop") == 0
    # Unit sits beside Amount, and Meal beside the diary date, in that order.
    assert page.locator("#review-portion-controls").evaluate(
        "node => node.nextElementSibling.id === 'review-destination-controls'"
    )

    # Exactly one disclosure carries everything else, and it starts closed.
    disclosures = page.locator("#food-review-modal .review-body > details:visible")
    assert disclosures.count() == 2  # "Nutrient facts & source" + "Add note"
    facts = page.locator("#review-catalog-details")
    expect(facts).not_to_have_attribute("open", "")
    expect(facts.locator(":scope > summary")).to_have_text("Nutrient facts & source")
    assert page.locator("#review-totals .nutrient-details").count() == 0
    assert page.locator("#review-facts-body").is_hidden()
    facts.locator(":scope > summary").click()
    expect(page.locator("#review-facts-body")).to_be_visible()
    expect(page.locator("#review-per100")).to_be_visible()
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_the_duplicate_quick_portion_control_is_gone(fullpage, width):  # noqa: F811
    """B10: Amount + Unit is the only portion owner; the preset row said it twice."""
    page, _client, _calls, errors = fullpage
    page.set_viewport_size(dict(PHONE))
    page.click('[data-target="nutrition-panel"]')
    select_date(page, SEEDED_DATE)
    open_catalog_review(page)

    assert page.locator("#review-portion-presets").count() == 0
    assert page.locator("[data-portion-amount]").count() == 0
    assert page.locator('[aria-label="Quick portions"]').count() == 0
    # Amount and Unit still drive the quote on the Add button and the totals.
    page.fill("#review-quantity", "150")
    page.select_option("#review-unit", "g")
    expect(page.locator("#review-add-button")).to_have_text(
        f"Add 150 g to {page.locator('#review-meal').input_value()}"
    )
    expect(page.locator("#review-totals")).to_contain_text("150")
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_the_meal_comes_from_the_clock_and_agrees_on_both_sheets(fullpage, width):  # noqa: F811
    """B10: one meal default, and a scanned food never lands in another meal."""
    page, _client, _calls, errors = fullpage
    page.set_viewport_size(dict(PHONE))
    page.click('[data-target="nutrition-panel"]')
    select_date(page, SEEDED_DATE)

    expected = page.evaluate("defaultMealForNow()")
    assert expected in ("Breakfast", "Lunch", "Dinner", "Snacks")
    page.click("#open-food-search")
    expect(page.locator("#finder-meal")).to_have_value(expected)
    page.click("#close-food-finder")

    # A cleared meal list takes the same default rather than a hardcoded Lunch.
    page.evaluate("clearMealDraft()")
    expect(page.locator("#meal-draft-meal")).to_have_value(expected)

    # Whatever the finder shows is what the review sheet writes to, by every
    # route into the sheet: search, a barcode that is known, and one that is not.
    other = next(meal for meal in ("Breakfast", "Lunch", "Dinner", "Snacks") if meal != expected)
    with db.connect() as conn:
        conn.execute("UPDATE foods SET barcode=? WHERE name=?",
                     (BARCODE, "Synthetic acceptance 390"))
    page.click("#open-food-search")
    page.select_option("#finder-meal", other)
    open_catalog_review(page)
    expect(page.locator("#review-meal")).to_have_value(other)
    page.click("#close-food-review")

    for barcode in (BARCODE, "0000000000000"):
        if not page.locator("#food-finder-modal").is_visible():
            page.click("#open-food-search")
        page.select_option("#finder-meal", other)
        page.evaluate(bounded("code => lookupBarcode(code)"), barcode)
        expect(page.locator("#food-review-modal")).to_be_visible()
        expect(page.locator("#review-meal")).to_have_value(other)
        page.click("#close-food-review")
    assert not errors


# --------------------------------------------------------------------------
# B19 — diary entry actions
# --------------------------------------------------------------------------

def open_lunch_entry(page):
    page.click('[data-target="nutrition-panel"]')
    select_date(page, SEEDED_DATE)
    meal = page.locator('.meal-group[data-meal-key="Lunch"]')
    if not meal.evaluate("node => node.open"):
        meal.locator(":scope > summary").click()
    expect(meal).to_have_attribute("open", "")
    return meal


@pytest.mark.parametrize("width", [430])
def test_entry_actions_hide_behind_one_toggle_and_stay_keyboard_reachable(fullpage, width):  # noqa: F811
    """B19: one "…" per entry instead of three permanent pills, nothing lost."""
    page, _client, _calls, errors = fullpage
    page.set_viewport_size(dict(PHONE))
    meal = open_lunch_entry(page)
    entries = meal.locator(".food-entry")
    assert entries.count() >= 1
    row = entries.first
    toggle = row.locator("[data-action=entry-actions]")

    # One trailing control per row, big enough to tap, and nothing else.
    expect(toggle).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    box = toggle.bounding_box()
    assert box and box["height"] >= 44 and box["width"] >= 44, box
    assert row.locator(".mini-actions button:visible").count() == 1
    for action in ACTIONS:
        expect(row.locator(f"[data-action={action}]")).to_be_hidden()

    # Tab reaches the toggle, Enter opens it, and the three actions then follow
    # it in the keyboard order with their original accessible names.
    toggle.focus()
    expect(toggle).to_be_focused()
    page.keyboard.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    reached = []
    for _ in range(3):
        page.keyboard.press("Tab")
        reached.append(page.evaluate(
            "() => ({action: document.activeElement.dataset.action,"
            " label: document.activeElement.getAttribute('aria-label')})"
        ))
    assert [item["action"] for item in reached] == list(ACTIONS), reached
    assert all(item["label"] for item in reached), reached
    for action in ACTIONS:
        expect(row.locator(f"[data-action={action}]")).to_be_visible()

    # Escape closes it where it stands and leaves focus on the row's toggle.
    page.keyboard.press("Escape")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_be_focused()
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_only_one_entry_menu_is_open_and_a_refresh_keeps_the_focused_action(fullpage, width):  # noqa: F811
    """B19: the menu is a per-row state, and a diary re-read does not lose focus."""
    page, _client, _calls, errors = fullpage
    page.set_viewport_size(dict(PHONE))
    page.click('[data-target="nutrition-panel"]')
    select_date(page, SEEDED_DATE)
    breakfast = page.locator('.meal-group[data-meal-key="Breakfast"]')
    breakfast.locator(":scope > summary").click()
    expect(breakfast).to_have_attribute("open", "")
    toggles = breakfast.locator("[data-action=entry-actions]")
    assert toggles.count() >= 2

    toggles.nth(0).click()
    expect(toggles.nth(0)).to_have_attribute("aria-expanded", "true")
    # S48 (declared re-point): the open menu now floats over the next row,
    # so its "…" is reached from the keyboard rather than through the popover.
    toggles.nth(1).focus()
    page.keyboard.press("Enter")
    expect(toggles.nth(1)).to_have_attribute("aria-expanded", "true")
    expect(toggles.nth(0)).to_have_attribute("aria-expanded", "false")
    assert page.locator("#nutrition-diary .entry-actions-menu:not([hidden])").count() == 1

    # An owned diary re-render reopens the menu that holds focus (otherwise the
    # focus-restore target would be display:none and focus would land nowhere).
    edit = breakfast.locator("[data-action=edit-nutrition-entry]").nth(1)
    edit.focus()
    expect(edit).to_be_focused()
    entry_id = edit.get_attribute("data-id")
    page.locator("#nutrition-date").dispatch_event("change")
    expect(page.locator("#nutrition-diary")).to_contain_text("Known zero mineral water")
    restored = page.evaluate(
        "() => ({action: document.activeElement.dataset.action,"
        " id: document.activeElement.dataset.id,"
        " shown: !document.activeElement.closest('.entry-actions-menu')?.hidden})"
    )
    assert restored == {"action": "edit-nutrition-entry", "id": entry_id, "shown": True}, restored
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_delete_from_the_menu_still_reaches_the_reviewed_removal(fullpage, width):  # noqa: F811
    """B19: moving Delete behind the toggle must not weaken its confirmation."""
    page, _client, _calls, errors = fullpage
    page.set_viewport_size(dict(PHONE))
    meal = open_lunch_entry(page)
    row = meal.locator(".food-entry").first
    row.locator("[data-action=entry-actions]").click()
    delete = row.locator("[data-action=delete-nutrition-entry]")
    expect(delete).to_be_visible()
    assert delete.get_attribute("data-server-write") == ""
    delete.click()
    # Removal is still a reviewed operation, not a write on the first tap.
    expect(page.locator("#entry-correction-modal")).to_be_visible()
    expect(page.locator("#entry-correction-name")).to_contain_text("Unknown nutrient garden bowl")
    page.keyboard.press("Escape")
    expect(page.locator("#entry-correction-modal")).to_be_hidden()
    assert not errors
