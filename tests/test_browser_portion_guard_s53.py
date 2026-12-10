"""S53 item 4: a very large portion in Review food needs a second tap.

Over 2,000 g or 3,000 kcal, the first tap on Add shows one line above the
button and adds nothing; the second tap adds it. No hard block, no server
change. Quick-add ("+" on a row) is unaffected. kcal in #review-totals reads
with a thousands separator. Synthetic fixtures only.
"""
import pytest
from playwright.sync_api import expect
from tests.browser_bounds import bounded
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_date,
)

RICE = "Synthetic jasmine rice"
DAY = "2026-10-15"


def seed_rice(page):
    """A catalog food with a 200 g serving, 130 kcal per 100 g, usual portion 100 g.

    Seeded through the signed-in page's own api(), which carries its CSRF token.
    """
    body = {"meal": "Dinner", "quantity": 100, "unit": "g",
            "food": {"name": RICE, "serving_quantity_g": 200, "serving_label": "1 cup",
                     "calories_kcal": 130, "protein_g": 2.7, "carbs_g": 28, "fat_g": 0.3}}
    result = page.evaluate(bounded(
        "body => api('/api/nutrition/2026-10-09/log-food', {method: 'POST', body: JSON.stringify(body)})"), body)
    assert result.get("ok") is True, result


def entries(client):
    return client.get(f"/api/nutrition/{DAY}/entries").json()["entries"]


def open_rice(page):
    page.click('[data-target="nutrition-panel"]')
    select_date(page, DAY)
    page.click('[data-add-meal="Dinner"]')
    expect(page.locator("#food-finder-modal")).to_be_visible()
    page.fill("#food-search-input", RICE)
    row = page.locator("#food-search-results .food-result-row").filter(has_text=RICE).first
    expect(row).to_be_visible()
    return row


def review_rice(page, quantity, unit):
    row = open_rice(page)
    row.locator(".food-result").first.click()
    expect(page.locator("#food-review-modal")).to_be_visible()
    page.select_option("#review-unit", unit)
    page.fill("#review-quantity", str(quantity))
    expect(page.locator("#review-add-button")).to_be_enabled()


@pytest.mark.parametrize("width", [430])
def test_180_servings_needs_a_second_tap(fullpage, width, evidence_dir):  # noqa: F811
    page, client, _calls, errors = fullpage
    seed_rice(page)
    page.set_viewport_size({"width": width, "height": 932})
    review_rice(page, 180, "serving")
    totals = page.locator("#review-totals")
    expect(totals).to_contain_text("46,800")
    warning = page.locator(".review-portion-warning")
    expect(warning).to_be_hidden()

    page.click("#review-add-button")
    expect(warning).to_be_visible()
    expect(warning).to_have_text("That is 36,000 g and 46,800 kcal. Tap again to add it anyway.")
    # The line sits above the button.
    assert warning.bounding_box()["y"] + warning.bounding_box()["height"] <= page.locator("#review-add-button").bounding_box()["y"] + 0.5
    page.wait_for_timeout(600)
    expect(page.locator("#food-review-modal")).to_be_visible()
    assert entries(client) == []
    page.screenshot(path=str(evidence_dir / "s53-portion-warning-430.png"))

    # Changing the amount asks again; restoring it and tapping twice adds it.
    page.fill("#review-quantity", "181")
    expect(warning).to_be_hidden()
    page.fill("#review-quantity", "180")
    page.click("#review-add-button")
    expect(warning).to_be_visible()
    page.click("#review-add-button")
    expect(page.locator("#food-review-modal")).to_be_hidden()
    logged = entries(client)
    assert [(e["food_name"], round(e["calories"])) for e in logged] == [(RICE, 46800)], logged
    assert not errors, errors


@pytest.mark.parametrize("width", [430])
def test_180_grams_adds_in_one_tap_and_quick_add_is_unaffected(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    seed_rice(page)
    page.set_viewport_size({"width": width, "height": 932})
    review_rice(page, 180, "g")
    page.click("#review-add-button")
    expect(page.locator("#food-review-modal")).to_be_hidden()
    expect(page.locator(".review-portion-warning")).to_be_hidden()
    assert [(e["food_name"], round(e["calories"])) for e in entries(client)] == [(RICE, 234)]

    # Quick-add: one tap on "+", no Review food, no warning.
    if page.locator("#food-finder-modal").is_visible():
        page.click("#close-food-finder")
    row = open_rice(page)
    row.locator(".quick-add-toggle").click()
    expect(page.locator("#finder-quick-add")).to_contain_text(f"Added 180 g {RICE}")  # the usual portion is the last one logged
    expect(page.locator("#food-review-modal")).to_be_hidden()
    assert len(entries(client)) == 2
    assert not errors, errors
