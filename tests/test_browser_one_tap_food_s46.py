"""S46: log a usual food in one tap, with Undo (synthetic fixtures only).

Add food rows with a stored usual portion carry a 44px "+" that logs that
portion to the sheet's meal and day through the reviewed batch contract,
keeps the sheet open and offers Undo (the diary's reviewed Delete) on one
quiet line for about six seconds. Review food totals no longer wait on the
server and the server review follows typing. Saved meals open inside the
sheet; Repeat yesterday shows when the sheet is opened from Today.
"""
import re
import threading

import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_date,
)

NAME = "Synthetic acceptance 390"
EMPTY_DAY = "2026-10-15"


def entries(client, date, meal=None):
    diary = client.get(f"/api/nutrition/{date}/entries").json()
    rows = diary["entries"]
    return [row for row in rows if meal is None or row["meal"] == meal]


def open_breakfast_finder(page, query=NAME):
    page.click('[data-target="nutrition-panel"]')
    select_date(page, EMPTY_DAY)
    page.click('[data-add-meal="Breakfast"]')
    expect(page.locator("#food-finder-modal")).to_be_visible()
    expect(page.locator("#finder-meal")).to_have_value("Breakfast")
    page.fill("#food-search-input", query)
    row = page.locator("#food-search-results .food-result-row").filter(has_text=query).first
    expect(row).to_be_visible()
    return row


def base(page):
    return page.url.split("/", 3)[0] + "//" + page.url.split("/", 3)[2]


def api_log(page):
    calls = []
    page.on("request", lambda r: calls.append((r.method, r.url.split("/api/", 1)[-1])) if "/api/" in r.url else None)
    return calls


@pytest.mark.parametrize("width", [430])
def test_one_tap_adds_the_usual_portion_and_undo_removes_exactly_it(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    calls = api_log(page)
    row = open_breakfast_finder(page)
    plus = row.locator(".quick-add-toggle")
    expect(plus).to_have_attribute("aria-label", f"Add 100 g {NAME} to Breakfast")
    box = plus.bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44, box
    assert plus.evaluate("n => !!n.querySelector('svg') && n.textContent.trim() === ''")
    plus.click()
    line = page.locator("#finder-quick-add")
    expect(line).to_contain_text(f"Added 100 g {NAME} to Breakfast")
    expect(line.get_by_role("button", name="Undo")).to_be_visible()
    # The sheet stays open and Review food never opened.
    expect(page.locator("#food-finder-modal")).to_be_visible()
    expect(page.locator("#food-review-modal")).to_be_hidden()
    added = entries(client, EMPTY_DAY)
    assert [(e["meal"], e["food_name"]) for e in added] == [("Breakfast", NAME)], added
    assert sum(1 for m, u in calls if m == "POST" and u.endswith("/batch")) == 1, calls
    # The line sits at the bottom of the sheet, inside it.
    geo = page.evaluate("""() => { const l = document.querySelector('#finder-quick-add').getBoundingClientRect();
      const s = document.querySelector('#food-finder-modal > .food-sheet').getBoundingClientRect();
      return {gap: s.bottom - l.bottom, inside: l.top >= s.top && l.bottom <= s.bottom + 0.5}; }""")
    assert geo["inside"] and geo["gap"] <= 40, geo
    # Undo deletes exactly that entry, once, however often it is tapped.
    undo = line.get_by_role("button", name="Undo")
    undo.evaluate("n => { n.click(); n.click(); }")
    expect(line).to_contain_text(f"Removed {NAME} from Breakfast")
    assert entries(client, EMPTY_DAY) == []
    assert sum(1 for m, u in calls if m == "POST" and u.endswith("/correction")) == 1, calls
    expect(page.locator("#food-finder-modal")).to_be_visible()
    # The same food can be added again right after (a deliberate second add).
    page.wait_for_timeout(800)
    plus.click()
    expect(line).to_contain_text(f"Added 100 g {NAME} to Breakfast")
    assert len(entries(client, EMPTY_DAY)) == 1
    # About six seconds later the line (and its Undo) is gone.
    expect(line).to_be_hidden(timeout=9000)
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_double_tap_on_plus_adds_once(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    row = open_breakfast_finder(page)
    row.locator(".quick-add-toggle").dblclick()
    expect(page.locator("#finder-quick-add")).to_contain_text("Added 100 g")
    page.wait_for_timeout(500)
    assert len(entries(client, EMPTY_DAY)) == 1
    page.wait_for_timeout(500)  # past the double-tap window
    # Two synchronous taps as well: the second meets the in-flight owner.
    row.locator(".quick-add-toggle").evaluate("n => { n.click(); n.click(); }")
    page.wait_for_timeout(1500)
    assert len(entries(client, EMPTY_DAY)) <= 2
    page.wait_for_timeout(500)
    assert [e["food_name"] for e in entries(client, EMPTY_DAY)] == [NAME, NAME]
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_rows_without_a_usual_portion_have_no_plus_and_open_review(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    open_breakfast_finder(page)
    page.evaluate("""() => { clearTimeout(foodSearchTimer); finderSearchGuard.invalidate(); renderFoodResults([
      {id: 901, name: 'Synthetic oats', brand: '', source: 'user', calories_kcal: 379, is_favorite: true, review_fingerprint: 'a'.repeat(64)},
      {id: 902, name: 'Synthetic rice', source: 'user', calories_kcal: 130, is_favorite: false, last_quantity: 2, last_unit: 'serving', review_fingerprint: 'b'.repeat(64)},
      {id: 903, name: 'Synthetic tea', source: 'user', calories_kcal: 1, is_favorite: false, last_quantity: 250, last_unit: 'g', review_fingerprint: 'c'.repeat(64)}]); }""")
    rows = page.locator("#food-search-results .food-result-row")
    expect(rows).to_have_count(3)
    # No usual portion, or a serving with no serving size: no "+".
    expect(rows.nth(0).locator(".quick-add-toggle")).to_have_count(0)
    expect(rows.nth(1).locator(".quick-add-toggle")).to_have_count(0)
    expect(rows.nth(2).locator(".quick-add-toggle")).to_have_count(1)
    # Stars stay in one column whether or not a row has a "+".
    stars = rows.locator(".favorite-toggle").evaluate_all("ns => ns.map(n => Math.round(n.getBoundingClientRect().right))")
    assert len(set(stars)) == 1, stars
    # The row itself still opens Review food.
    page.fill("#food-search-input", "")
    page.fill("#food-search-input", NAME)
    row = page.locator("#food-search-results .food-result-row").filter(has_text=NAME).first
    row.locator(".food-result").click()
    expect(page.locator("#food-review-modal")).to_be_visible()
    assert entries(client, EMPTY_DAY) == []
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_offline_one_tap_adds_nothing_and_says_so(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    row = open_breakfast_finder(page)
    page.context.set_offline(True)
    try:
        row.locator(".quick-add-toggle").click()
        expect(page.locator("#finder-quick-add")).to_have_text("No connection, not added.")
    finally:
        page.context.set_offline(False)
    assert entries(client, EMPTY_DAY) == []
    # A server refusal is an error line and nothing is added.
    page.route("**/api/nutrition/*/batch-review", lambda route: route.fulfill(status=409, json={"detail": "Food changed. Review again."}))
    row.locator(".quick-add-toggle").click()
    expect(page.locator("#finder-quick-add")).to_contain_text("not added")
    assert entries(client, EMPTY_DAY) == []
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_review_add_is_live_before_the_server_review_and_review_is_debounced(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    row = open_breakfast_finder(page)
    held, lock = [], threading.Lock()

    def hold(route):
        with lock:
            held.append(route)
    page.route("**/api/nutrition/*/batch-review", hold)
    row.locator(".food-result").click()
    review = page.locator("#food-review-modal")
    expect(review).to_be_visible()
    # Phone totals and a live Add while the server review is still out.
    expect(page.locator("#review-add-button")).to_be_enabled()
    expect(page.locator("#review-totals")).to_contain_text("100 kcal")
    page.fill("#review-quantity", "")
    page.locator("#review-quantity").press_sequentially("150", delay=40)
    expect(page.locator("#review-totals")).to_contain_text("150 kcal")
    expect(page.locator("#review-add-button")).to_have_text("Add 150 g to Breakfast")
    expect(page.locator("#review-add-button")).to_be_enabled()
    page.wait_for_timeout(700)
    with lock:
        reviews = [r.request.post_data for r in held]
    # One review at open plus one after typing stops, not one per keystroke.
    assert len(reviews) == 2, reviews
    assert '"quantity":150' in reviews[-1], reviews
    page.click("#review-add-button")
    expect(page.locator("#review-add-button")).to_have_text("Adding…")
    assert entries(client, EMPTY_DAY) == []
    with lock:
        for route in held:
            route.continue_()
    page.unroute("**/api/nutrition/*/batch-review")
    expect(review).to_be_hidden()
    added = entries(client, EMPTY_DAY)
    assert [(e["meal"], e["food_name"]) for e in added] == [("Breakfast", NAME)], added
    assert re.search(r"150", added[0]["serving"]), added
    assert not errors


@pytest.mark.parametrize("width", [430, 1440])
def test_saved_meals_open_inside_the_sheet(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932 if width < 1024 else 900})
    open_breakfast_finder(page)
    page.click("[data-finder-saved-meals]")
    expect(page.locator("#food-finder-modal")).to_be_visible()
    expect(page.locator("#finder-saved-mode")).to_be_visible()
    expect(page.locator("#finder-search-mode")).to_be_hidden()
    expect(page.locator("#finder-saved-title")).to_be_focused()
    expect(page.locator("#finder-saved-host #saved-meals-list")).to_have_count(1)
    expect(page.locator("#saved-meals-list")).to_contain_text("No saved meals yet")
    expect(page.locator(".saved-meals-card")).not_to_have_attribute("open", "")
    page.click("[data-finder-saved-back]")
    expect(page.locator("#finder-search-mode")).to_be_visible()
    expect(page.locator("#finder-saved-mode")).to_be_hidden()
    page.click("[data-finder-saved-meals]")
    page.click("#close-food-finder")
    # Closing the sheet puts the list back in the Nutrition card.
    expect(page.locator(".saved-meals-card #saved-meals-list")).to_have_count(1)
    expect(page.locator(".saved-meals-card #apply-meal-panel")).to_have_count(1)
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_repeat_yesterday_shows_when_opened_from_today(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    headers = {"X-CSRF-Token": page.evaluate("csrfToken")}
    today, yesterday = page.evaluate("""() => { const d = new Date(); const y = new Date(); y.setDate(d.getDate() - 1);
      return [localDateYmd(d), localDateYmd(y)]; }""")
    for meal in ("Breakfast", "Lunch", "Dinner", "Snacks"):
        response = page.request.post(f"{base(page)}/api/nutrition/{yesterday}/log-food", headers=headers, data={
            "meal": meal, "quantity": 100, "unit": "g",
            "food": {"name": f"Synthetic yesterday {meal.lower()}", "serving_quantity_g": 100, "serving_label": "100 g", "calories_kcal": 100}})
        assert response.status == 200, response.text()
    response = page.request.post(f"{base(page)}/api/nutrition/{today}/log-food", headers=headers, data={
        "meal": "Lunch", "quantity": 100, "unit": "g",
        "food": {"name": "Synthetic today lunch", "serving_quantity_g": 100, "serving_label": "100 g", "calories_kcal": 100}})
    assert response.status == 200, response.text()
    page.click('.tab-button[data-target="overview-panel"]')
    page.click("#today-log-food")
    expect(page.locator("#food-finder-modal")).to_be_visible()
    repeat = page.locator("#finder-repeat-yesterday")
    expect(repeat).to_be_visible()
    # Lunch is already logged today, so it is not offered.
    expect(repeat.locator("[data-repeat-meal]")).to_have_count(3)
    expect(repeat.locator('[data-repeat-meal="Lunch"]')).to_have_count(0)
    repeat.locator('[data-repeat-meal="Dinner"]').click()
    expect(page.locator("#food-finder-modal")).to_be_hidden()
    expect(page.locator("#nutrition-panel")).to_be_visible()
    expect(page.locator("#copy-confirm-btn")).to_be_visible()
    expect(page.locator("#copy-source-date")).to_have_value(yesterday)
    expect(page.locator("#copy-target-meal")).to_have_value("Dinner")
    expect(page.locator("#copy-preview")).to_contain_text("Synthetic yesterday dinner")
    assert [e["meal"] for e in entries(client, today)] == ["Lunch"]
    assert not errors


@pytest.mark.parametrize("size,keyboard", [((430, 932), 336), ((375, 667), 260)])
def test_undo_line_sits_above_the_keyboard(fullpage, size, keyboard, evidence_dir):  # noqa: F811
    from test_browser_food_sheets_keyboard_s43b import KEYBOARD, shoot
    page, client, _calls, errors = fullpage
    width, height = size
    page.set_viewport_size({"width": width, "height": height})
    row = open_breakfast_finder(page)
    page.locator("#food-search-input").focus()
    visible = height - keyboard
    page.evaluate(KEYBOARD, [visible, 0])
    expect(page.locator("body")).to_have_class(re.compile("software-keyboard-open"))
    row.locator(".quick-add-toggle").click()
    line = page.locator("#finder-quick-add")
    expect(line).to_contain_text(f"Added 100 g {NAME} to Breakfast")
    # The tap leaves the field (iOS closes the keyboard); back in the search
    # box for the next food, the keyboard is up again with the line showing.
    page.wait_for_timeout(700)
    page.locator("#food-search-input").focus()
    page.evaluate(KEYBOARD, [visible, 0])
    expect(page.locator("body")).to_have_class(re.compile("software-keyboard-open"))
    expect(line).to_be_visible()
    rect = line.evaluate("n => n.getBoundingClientRect().toJSON()")
    assert rect["top"] >= 0 and rect["bottom"] <= visible + 1 and visible - rect["bottom"] <= 2, (rect, visible)
    undo = line.get_by_role("button", name="Undo")
    ub = undo.bounding_box()
    assert ub["height"] >= 44 and ub["y"] + ub["height"] <= visible + 1, ub
    shoot(page, str(evidence_dir / f"s46-undo-keyboard-{width}.png"), 0, visible)
    undo.click()
    expect(line).to_contain_text(f"Removed {NAME} from Breakfast")
    assert entries(client, EMPTY_DAY) == []
    assert not errors
