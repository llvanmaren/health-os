"""S26 static contracts for the food review sheet (B10) and diary actions (B19).

These are the cheap guards that fail in a second rather than in a browser run:
the markup order the sheet depends on, the one disclosure, the retired
quick-portion control, the single clock-derived meal default, and the shape of
the per-entry overflow menu.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "static" / "index.html").read_text()
APP_JS = (ROOT / "app" / "static" / "app.js").read_text()
CSS = (ROOT / "app" / "static" / "styles.css").read_text()


def _offset(needle: str, source: str = INDEX) -> int:
    position = source.find(needle)
    assert position >= 0, f"missing {needle!r}"
    return position


# --------------------------------------------------------------------------
# B10 — the review sheet
# --------------------------------------------------------------------------

def test_the_review_sheet_leads_with_amount_unit_meal_and_the_add_bar():
    assert (
        _offset('id="review-portion-controls"')
        < _offset('id="review-destination-controls"')
        < _offset('id="review-totals"')
        < _offset('id="review-notes-details"')
        < _offset('id="review-catalog-details"')
    )
    # Add is the pinned footer of the sheet, below the scrolling body.
    assert _offset('id="review-catalog-details"') < _offset('id="review-commit-action"')
    assert ".review-commit-bar" in CSS


def test_one_disclosure_carries_the_nutrient_facts_and_the_source():
    assert INDEX.count('<summary>Nutrient facts &amp; source</summary>') == 1
    assert "Food details and source" not in INDEX
    # The facts are the body of that one disclosure, not a nested second one.
    assert "function nutrientFactsMarkup(" in APP_JS
    assert APP_JS.count('return `<details class="nutrient-details">') == 1
    catalog = APP_JS[APP_JS.index("function renderCatalogAdd"):
                     APP_JS.index("async function reviewCatalogAdd")]
    assert "reviewFactsBody.innerHTML = nutrientFactsMarkup(review" in catalog
    assert "nutrientDisclosureMarkup" not in catalog
    assert "Full nutrient facts" not in catalog
    # The local preview the manual/CNF/label sheets show is a different sheet
    # and keeps its own disclosure; it must not gain a second one either.
    preview = APP_JS[APP_JS.index("function updateReviewTotals"):
                     APP_JS.index("function focusFoodReviewDialog")]
    assert preview.count("nutrientDisclosureMarkup(") == 1


def test_the_quick_portion_segmented_control_is_retired_everywhere():
    for marker in ("review-portion-presets", "portion-presets", "data-portion-amount",
                   "data-portion-unit", "Quick portions"):
        assert marker not in INDEX, marker
        assert marker not in APP_JS, marker
        assert marker not in CSS, marker


def test_the_meal_default_is_the_clock_and_every_review_route_passes_it_on():
    assert "function defaultMealForNow()" in APP_JS
    # The one hardcoded meal default is gone: a cleared list asks the clock.
    assert "$('#meal-draft-meal').value = defaultMealForNow();" in APP_JS
    assert "$('#meal-draft-meal').value = 'Lunch';" not in APP_JS
    # No route into the review sheet may leave the meal to a stale fallback.
    for handoff in (
        "openReview(data.food, { custom: false, meal: $('#finder-meal').value });",
        "openReview({ name: '', brand: '', barcode: clean, source: 'user' },"
        " { custom: true, meal: $('#finder-meal').value, message: detail });",
    ):
        assert handoff in APP_JS, handoff
    assert "openReview(data.food, { custom: false });" not in APP_JS
    assert "$('#review-meal').value = options.meal || mealDraft.meal" in APP_JS


# --------------------------------------------------------------------------
# B19 — diary entry actions
# --------------------------------------------------------------------------

def test_the_three_diary_actions_live_behind_one_overflow_toggle():
    block = APP_JS.split("<article class=\"food-entry\">", 1)[1].split("</article>", 1)[0]
    assert block.count('data-action="entry-actions"') == 1
    assert 'class="entry-actions-menu"' in block
    assert block.count("hidden>") == 1
    # The toggle precedes the menu it reveals, which is how it is found.
    assert block.index('data-action="entry-actions"') < block.index('class="entry-actions-menu"')
    for action in ("edit-nutrition-entry", "repeat-nutrition-entry", "delete-nutrition-entry"):
        assert block.count(f'data-action="{action}"') == 1, action
        assert block.index('class="entry-actions-menu"') < block.index(f'data-action="{action}"')
    # The labels screen readers read out are unchanged by the move.
    for label in ("Edit logged entry ", "Duplicate ", "Delete ", "Actions for "):
        assert f'aria-label="{label}' in block, label


def test_the_overflow_menu_is_announced_and_closes_without_leaving_the_row():
    assert 'aria-expanded="false"' in APP_JS
    for owner in ("function expandEntryActions(", "function collapseEntryActions(",
                  "function toggleEntryActions("):
        assert owner in APP_JS, owner
    assert "toggle?.setAttribute('aria-expanded', 'true');" in APP_JS
    assert "toggle?.setAttribute('aria-expanded', 'false');" in APP_JS
    # Exactly one menu open at a time.
    assert ".entry-actions-menu:not([hidden])" in APP_JS
    # Escape closes it and hands focus back to the toggle, not out of the diary.
    escape = APP_JS.split("$('#nutrition-diary').addEventListener('keydown'", 1)[1].split("});", 1)[0]
    assert "event.key !== 'Escape'" in escape
    assert "collapseEntryActions(menu)" in escape
    assert "toggle?.focus()" in escape
    # A re-render closes the menu, so focus restoration reopens the owning one.
    assert "expandEntryActions(action.closest('.entry-actions-menu'))" in APP_JS


def test_the_overflow_menu_keeps_the_rows_tap_and_scroll_clearances():
    assert ".food-entry > .mini-actions:has(> .entry-actions-menu)" in CSS
    assert ".food-entry > .mini-actions > .entry-actions-menu[hidden] { display: none; }" in CSS
    # Every action in the row, not only the toggle, clears the fixed phone nav.
    assert "#nutrition-panel #nutrition-diary .mini-actions button {" in CSS
    assert "#nutrition-panel #nutrition-diary .mini-actions > button {" not in CSS
    # The 44 px floor still reaches the buttons inside the menu.
    assert ".food-entry > .mini-actions button," in CSS
    assert "min-height: 44px" in CSS
    assert "#nutrition-panel button, #nutrition-panel summary { min-height: 44px; }" in CSS
