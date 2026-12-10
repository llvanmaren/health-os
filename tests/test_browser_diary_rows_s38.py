"""S38: the diary's meal-total row and the per-item "…", as a browser check.

The meal-total "… nutrient details" row (the last row of each meal card) sat
flush with the card edge with its chevron hanging off the item rows' column;
it now takes their insets. Each item's "…" moved up onto its name line so the
name, numbers and details row read as one block, keeping its 44px target.

The nutrition fixture serves the shell from disk over a throwaway SQLite with
invented foods. No real health data is involved.
"""
import pytest

from test_browser_food_sheet_diary_s26 import open_lunch_entry
from test_browser_nutrition_desktop_composition import evidence_dir, fullpage, lane  # noqa: F401

RECT = "el => { const b = el.getBoundingClientRect(); return {top: b.top, bottom: b.bottom, left: b.left, right: b.right, width: b.width, height: b.height}; }"


@pytest.mark.parametrize("width", [375, 430])
def test_the_meal_total_row_sits_on_the_item_rows_insets(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 900})
    meal = open_lunch_entry(page)
    entry = meal.locator(".food-entry").first
    item = entry.locator(":scope > .nutrient-details > summary").evaluate(RECT)
    total = meal.locator(".meal-group-body > .nutrient-details > summary").evaluate(RECT)
    # Same left inset, same right edge (the chevron is at the summary's end).
    assert abs(item["left"] - total["left"]) <= 0.5 and abs(item["right"] - total["right"]) <= 0.5, (item, total)
    assert total["height"] >= 44
    # "…" is on the name line, a 44px target, clear of the name and serving.
    toggle = entry.locator(".entry-actions-toggle").evaluate(RECT)
    name = entry.locator(".food-entry-content > strong").evaluate(
        "e => { const b = e.getBoundingClientRect(); return {top: b.top, bottom: b.bottom, textRight: b.right - parseFloat(getComputedStyle(e).paddingRight)}; }")
    assert toggle["width"] >= 44 and toggle["height"] >= 44, toggle
    assert toggle["top"] <= name["top"] + 0.5 and toggle["bottom"] >= name["bottom"] - 0.5, (toggle, name)
    assert name["textRight"] <= toggle["left"] + 0.5, (toggle, name)
    # The item reads as one block: its details row follows the numbers.
    content = entry.locator(".food-entry-content").evaluate(RECT)
    assert 0 <= item["top"] - content["bottom"] <= 8, (content, item)
    # Opening "…" leaves it where it was in the row (the page may scroll the
    # menu into view) and puts the actions under it.
    in_row = "e => e.getBoundingClientRect().top - e.closest('.food-entry').getBoundingClientRect().top"
    offset = entry.locator(".entry-actions-toggle").evaluate(in_row)
    entry.locator(".entry-actions-toggle").click()
    assert abs(entry.locator(".entry-actions-toggle").evaluate(in_row) - offset) <= 0.5
    toggle = entry.locator(".entry-actions-toggle").evaluate(RECT)
    menu = entry.locator(".entry-actions-menu").evaluate(RECT)
    # S48 (declared re-point): the actions are a popover anchored to "…" --
    # under it, or above it when the bottom tab bar would cover them.
    if entry.locator(".entry-actions-menu").evaluate("n => n.classList.contains('opens-up')"):
        assert menu["bottom"] <= toggle["top"] + 0.5, (menu, toggle)
    else:
        assert menu["top"] >= toggle["bottom"] - 0.5, (menu, toggle)
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
    assert not errors
