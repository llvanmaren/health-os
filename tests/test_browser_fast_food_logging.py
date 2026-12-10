"""Fast logging through existing review/write owners, synthetic HTTP fixtures only."""
import re

import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_date,
)


@pytest.mark.parametrize("width", [390, 1440])
def test_destination_portions_manual_and_repeat(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({'width': width, 'height': 900})
    page.click('[data-target="nutrition-panel"]')
    select_date(page, '2026-10-15')
    add = page.locator('[data-add-meal="Breakfast"]')
    repeat = page.locator('[data-repeat-meal="Breakfast"]')
    # S39 (spec §3.5): the empty meal is one quiet "Add breakfast" row, and
    # Repeat yesterday moved into the Add food sheet, beside Saved meals.
    expect(repeat).to_have_count(1)
    expect(repeat).to_be_hidden()
    a = add.bounding_box()
    assert a['width'] >= 44 and a['height'] >= 44
    expect(page.locator('[data-meal-key=Breakfast] .empty-meal-title')).to_have_text('Breakfast')
    assert add.evaluate('n => parseFloat(getComputedStyle(n).borderRadius) < 100')
    add.click()
    expect(page.locator('#finder-meal')).to_have_value('Breakfast')
    expect(page.locator('#finder-search-mode > .finder-hint')).to_have_text('Search foods or choose a recent favourite.')
    expect(page.locator('[data-finder-saved-meals]')).to_be_visible()
    expect(repeat).to_be_visible()
    s, b = page.locator('[data-finder-saved-meals]').bounding_box(), repeat.bounding_box()
    assert b['width'] >= 44 and b['height'] >= 44
    assert s['y'] + s['height'] <= b['y']
    page.fill('#food-search-input', 'Synthetic acceptance 390')
    row = page.locator('#food-search-results .food-result').filter(has_text='Synthetic acceptance 390')
    expect(page.locator('.favorite-toggle').first).to_have_attribute('aria-label', re.compile('Synthetic acceptance 390'))
    row.first.click()
    expect(page.locator('#review-add-button')).to_be_enabled()
    page.fill('#review-quantity', '150')
    page.select_option('#review-unit', 'g')
    expect(page.locator('#review-add-button')).to_have_text('Add 150 g to Breakfast')
    expect(page.locator('#review-totals')).to_contain_text('150')
    # S26/B10: the quick-portion segmented control is gone; Amount + Unit is
    # the one portion owner, and it still drives the Add button's quote.
    expect(page.locator('#review-portion-presets')).to_have_count(0)
    expect(page.locator('[data-portion-amount]')).to_have_count(0)
    page.fill('#review-quantity', '1')
    page.select_option('#review-unit', 'serving')
    expect(page.locator('#review-unit')).to_have_value('serving')
    expect(page.locator('#review-quantity')).to_have_value('1')
    expect(page.locator('#review-add-button')).to_have_text('Add 1 serving to Breakfast')
    page.fill('#review-quantity', '100')
    page.select_option('#review-unit', 'g')
    expect(page.locator('#review-unit')).to_have_value('g')
    page.select_option('#review-meal','Dinner')
    expect(page.locator('#review-add-button')).to_have_text('Add 100 g to Dinner')
    page.click('#close-food-review')
    if not page.locator('#food-finder-modal').is_visible(): page.click('#open-food-search')
    page.click('#finder-mode-manual')
    expect(page.locator('#review-name-input')).to_be_visible()
    expect(page.locator('#finder-manual-start')).to_have_count(0)
    page.click('#close-food-review')
    if not page.locator('#food-finder-modal').is_visible(): page.click('[data-add-meal="Breakfast"]')
    page.click('[data-repeat-meal="Breakfast"]')
    expect(page.locator('#food-finder-modal')).to_be_hidden()
    expect(page.locator('#copy-confirm-btn')).to_be_visible()
    expect(page.locator('#copy-source-date')).to_have_value('2026-10-14')
    expect(page.locator('#copy-target-date')).to_have_value('2026-10-15')
    expect(page.locator('#copy-preview')).to_contain_text('Synthetic acceptance 390')
    assert not client.get('/api/nutrition/2026-10-15/entries').json()['entries']
    select_date(page, '2026-10-20')
    expect(page.locator('[data-repeat-meal]')).to_have_count(0)
    assert not errors

@pytest.mark.parametrize("width", [390])
def test_generic_default_no_serving_and_saved_meals(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.click('[data-target="nutrition-panel"]')
    page.click('#open-food-search')
    expected = page.evaluate('defaultMealForNow()')
    expect(page.locator('#finder-meal')).to_have_value(expected)
    page.click('[data-finder-saved-meals]')
    # S46: Saved meals open inside the sheet instead of closing it.
    expect(page.locator('#food-finder-modal')).to_be_visible()
    expect(page.locator('#food-finder-modal #saved-meals-list')).to_be_visible()
    page.click('#close-food-finder')
    expect(page.locator('.saved-meals-card #saved-meals-list')).to_have_count(1)
    page.click('#open-food-search')
    page.evaluate("openReview({name:'Synthetic no serving', source:'user', calories_kcal:200, protein_g:10}, {meal:'Lunch'})")
    assert page.locator('#review-unit option[value=serving]').evaluate('option => option.disabled')
    expect(page.locator('[data-portion-amount]')).to_have_count(0)
    page.fill('#review-quantity','150')
    expect(page.locator('#review-totals')).to_contain_text('300 kcal')
    expect(page.locator('#review-totals')).to_contain_text('15 g')
    expect(page.locator('#review-add-button')).to_have_text('Add 150 g to Lunch')
    page.fill('#review-quantity','')
    expect(page.locator('#review-totals')).to_contain_text('valid amount')
    assert not errors
