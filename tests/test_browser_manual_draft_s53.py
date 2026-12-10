"""S53 item 3: a manual custom food is kept when its sheet closes.

Page memory only (the check-in rule: kept while this app remains open). A
successful add, sign-out and the visible Clear drop it; it never reaches
localStorage or sessionStorage. Synthetic fixtures only.
"""
import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_seeded_date,
)

NAME = "Synthetic bar"


def open_manual(page):
    if not page.locator("#food-finder-modal").is_visible():
        page.click("#open-food-search")
    expect(page.locator("#food-finder-modal")).to_be_visible()
    page.click("#finder-mode-manual")
    expect(page.locator("#food-review-modal")).to_be_visible()


def close_review(page):
    page.click("#close-food-review")
    expect(page.locator("#food-review-modal")).to_be_hidden()
    if page.locator("#food-finder-modal").is_visible():
        page.click("#close-food-finder")
    expect(page.locator("#food-finder-modal")).to_be_hidden()


def storage_mentions(page):
    return page.evaluate("""name => [localStorage, sessionStorage].some(store =>
      Object.keys(store).some(key => String(store.getItem(key)).includes(name)))""", NAME)


@pytest.mark.parametrize("width", [430])
def test_manual_food_survives_close_and_clears_after_add(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": 430, "height": 932})
    select_seeded_date(page)
    open_manual(page)
    page.fill("#review-name-input", NAME)
    page.fill("#review-cal-input", "400")
    close_review(page)
    assert storage_mentions(page) is False

    open_manual(page)
    expect(page.locator("#review-name-input")).to_have_value(NAME)
    expect(page.locator("#review-cal-input")).to_have_value("400")
    expect(page.locator(".manual-draft-kept")).to_be_visible()
    expect(page.locator("#review-food-name")).to_have_text(NAME)

    # Add it to Lunch: the draft is spent.
    page.select_option("#review-meal", "Lunch")
    add = page.locator("#review-add-button")
    expect(add).to_contain_text("Lunch")
    add.click()
    expect(page.locator("#food-review-modal")).to_be_hidden()
    lunch = client.get("/api/nutrition/2026-10-14/entries").json()["meals"]["Lunch"]["entries"]
    assert any(entry["food_name"] == NAME for entry in lunch), lunch
    open_manual(page)
    expect(page.locator("#review-name-input")).to_have_value("")
    expect(page.locator("#review-cal-input")).to_have_value("")
    expect(page.locator(".manual-draft-kept")).to_be_hidden()
    assert not errors, errors


@pytest.mark.parametrize("width", [430])
def test_clear_and_sign_out_drop_the_manual_draft(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": 430, "height": 932})
    open_manual(page)
    page.fill("#review-name-input", NAME)
    page.fill("#review-cal-input", "400")
    close_review(page)

    # The visible Clear empties the fields and forgets the draft.
    open_manual(page)
    expect(page.locator("#review-name-input")).to_have_value(NAME)
    page.locator(".manual-draft-clear").click()
    expect(page.locator("#review-name-input")).to_have_value("")
    expect(page.locator("#review-cal-input")).to_have_value("")
    expect(page.locator(".manual-draft-kept")).to_be_hidden()
    close_review(page)
    open_manual(page)
    expect(page.locator("#review-name-input")).to_have_value("")

    # Typed again, then sign out and back in: gone.
    page.fill("#review-name-input", NAME)
    page.fill("#review-cal-input", "400")
    close_review(page)
    page.locator("#logout").dispatch_event("click")
    page.wait_for_selector("#login-card:not(.hidden)")
    page.fill("#username", "owner")
    page.fill("#password", "correct horse battery staple")
    page.click("#login-submit")
    page.wait_for_selector("#app-card:not(.hidden)")
    page.click("[data-target=nutrition-panel]")
    open_manual(page)
    expect(page.locator("#review-name-input")).to_have_value("")
    expect(page.locator("#review-cal-input")).to_have_value("")
    assert storage_mentions(page) is False
    assert not errors, errors
