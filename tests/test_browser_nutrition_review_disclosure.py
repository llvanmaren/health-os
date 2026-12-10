"""Disclosure-first catalog review acceptance against real local HTTP and SQLite."""

import json

import pytest
from playwright.sync_api import expect

from app import db
from test_browser_nutrition_desktop_composition import (
    SEEDED_DATE,
    select_date,
    evidence_dir,  # noqa: F401 - imported pytest fixture
    fullpage,
    lane,  # noqa: F401 - dependency of fullpage
)


def open_local_catalog_review(page):
    page.get_by_role("button", name="Add food").click()
    page.get_by_role("searchbox", name="Search foods").fill("Synthetic acceptance 390")
    page.locator("#food-search-results .food-result").filter(
        has_text="Synthetic acceptance 390"
    ).first.click()
    review = page.locator("#food-review-modal")
    expect(review).to_be_visible()
    expect(review).to_have_class(__import__("re").compile("catalog-add-review"))
    expect(page.locator('#review-add-button')).to_be_enabled()
    # S46: Add is live before the server review returns; callers that inspect
    # the reviewed state wait for the server's quote.
    expect(page.locator('#review-totals')).to_contain_text('Reviewed portion')
    return review


@pytest.mark.parametrize("width", [390])
def test_catalog_review_disclosure_preserves_intent_and_adds_exactly_once(
    fullpage, width, evidence_dir
):
    """Catches nesting Edit/notes or letting disclosure toggles mutate review intent."""
    page, client, provider_calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 852})
    api_requests = []
    page.on(
        "request",
        lambda request: api_requests.append(
            {"method": request.method, "url": request.url, "body": request.post_data}
        )
        if "/api/" in request.url
        else None,
    )
    review = open_local_catalog_review(page)

    notes = page.locator("#review-notes-details")
    note_input = page.get_by_role("textbox", name="Notes (optional)")
    source = page.locator("#review-catalog-details")
    edit = page.get_by_role("button", name="Edit food", exact=True)
    assert notes.count() == 1, "catalog review must expose one native optional-note disclosure"
    expect(notes).not_to_have_attribute("open", "")
    expect(edit).to_be_visible()
    assert source.locator("#review-edit-food").count() == 0
    assert page.locator("#review-edit-food + #review-portion-controls").count() == 1

    fields_before = page.evaluate(
        """() => Object.fromEntries(['review-quantity','review-unit','review-date','review-meal','review-notes-input']
          .map(id => [id, document.getElementById(id).value]))"""
    )
    # The finder's search is debounced, so `networkidle` can return in the
    # gap between the keystroke and the request it will make: the two extra
    # calls this test used to see were that earlier search landing late, not
    # anything the disclosures below did. Settle on a stable count instead,
    # which is a stricter precondition for the assertion that follows.
    page.wait_for_load_state("networkidle")
    settled = -1
    for _ in range(20):
        if settled == len(api_requests):
            break
        settled = len(api_requests)
        page.wait_for_timeout(250)
    request_count = len(api_requests)

    summary = page.get_by_text("Add note", exact=True)
    summary.focus()
    page.keyboard.press("Enter")
    expect(notes).to_have_attribute("open", "")
    page.keyboard.press("Space")
    expect(notes).not_to_have_attribute("open", "")
    # S26/B10: one disclosure now carries the nutrient facts and the source.
    assert source.get_by_text("Food details and source").count() == 0
    source.get_by_text("Nutrient facts & source", exact=True).click()
    expect(source).to_have_attribute("open", "")
    expect(source.locator("#review-facts-body .nutrient-value").first).to_be_visible()
    assert page.locator("#review-totals .nutrient-details").count() == 0
    source.get_by_text("Nutrient facts & source", exact=True).click()
    expect(source).not_to_have_attribute("open", "")

    assert len(api_requests) == request_count
    assert page.evaluate(
        """() => Object.fromEntries(['review-quantity','review-unit','review-date','review-meal','review-notes-input']
          .map(id => [id, document.getElementById(id).value]))"""
    ) == fields_before

    summary.click()
    note_input.fill("Synthetic disclosure note")
    expect(page.locator('#review-add-button')).to_be_enabled()
    expect(notes).to_have_attribute("open", "")
    expect(note_input).to_be_focused()
    # The automatic review completion is a repeated render; it must not close the
    # user-open disclosure or move focus away from the live textarea.
    expect(notes).to_have_attribute("open", "")
    expect(note_input).to_be_focused()

    note_input.evaluate("node => node.setCustomValidity('Resolve this note')")
    note_input.dispatch_event("input")
    expect(notes).to_have_attribute("open", "")
    note_input.evaluate("node => node.setCustomValidity('')")

    edit.click()
    expect(page.locator("#review-custom-fields")).to_be_visible()
    expect(page.get_by_role("button", name="Save correction")).to_be_visible()
    page.get_by_role("button", name="Cancel", exact=True).click()
    expect(review).to_have_class(__import__("re").compile("catalog-add-review"))
    expect(edit).to_be_visible()
    expect(notes).to_have_attribute("open", "")
    expect(note_input).to_have_value("Synthetic disclosure note")
    assert page.locator("#review-notes-details").count() == 1
    assert page.locator("#review-edit-food").count() == 1

    # Return through an accepted reusable Save too: neither return may retype notes
    # or auto-Add; the original populated draft is the regression oracle.
    edit.click()
    page.get_by_role("button", name="Save correction", exact=True).click()
    expect(review).to_have_class(__import__("re").compile("catalog-add-review"))
    expect(notes).to_have_attribute("open", "")
    expect(note_input).to_have_value("Synthetic disclosure note")
    assert not any("/log-food" in item["url"] for item in api_requests)
    page.get_by_role("spinbutton", name="Amount").fill("125")
    page.get_by_role("combobox", name="Unit").select_option("g")
    page.get_by_role("combobox", name="Meal").select_option("Dinner")
    expect(page.locator('#review-add-button')).to_be_enabled()

    with db.connect() as conn:
        before = conn.execute(
            "SELECT count(*) FROM nutrition_entries WHERE date=? AND food_name=?",
            (SEEDED_DATE, "Synthetic acceptance 390"),
        ).fetchone()[0]

    expect(page.locator("#review-add-button")).to_have_text("Add 125 g to Dinner")
    page.locator("#review-add-button").click()
    expect(review).to_be_hidden()

    with db.connect() as conn:
        rows = conn.execute(
            """SELECT id,date,meal,food_name,serving,food_id,source,notes
               FROM nutrition_entries WHERE date=? AND food_name=? ORDER BY id""",
            (SEEDED_DATE, "Synthetic acceptance 390"),
        ).fetchall()
        assert len(rows) == before + 1
        entry = dict(rows[-1])
        assert entry == {
            "id": entry["id"],
            "date": SEEDED_DATE,
            "meal": "Dinner",
            "food_name": "Synthetic acceptance 390",
            "serving": "125 g",
            "food_id": entry["food_id"],
            "source": "user",
            "notes": "Synthetic disclosure note",
        }
        portion = json.loads(
            conn.execute(
                "SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?",
                (entry["id"],),
            ).fetchone()[0]
        )
        assert portion["quantity"] == 125
        assert portion["unit"] == "g"

    response = client.get(f"/api/nutrition/{SEEDED_DATE}/entries")
    assert response.status_code == 200
    matching = [
        item
        for item in response.json()["entries"]
        if item["id"] == entry["id"]
    ]
    assert len(matching) == 1
    assert matching[0]["notes"] == "Synthetic disclosure note"
    assert matching[0]["source"] == "user"

    page.reload()
    page.get_by_role("button", name="Nutrition").click()
    select_date(page, SEEDED_DATE)
    expect(page.locator("#nutrition-diary")).to_contain_text("Synthetic disclosure note")
    assert not provider_calls
    assert not errors
