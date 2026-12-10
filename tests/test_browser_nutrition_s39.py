"""S39 Nutrition tab (spec §3.5): synthetic fixtures only.

One summary component shared with Today; meals as one list group of rows with
a 44px "+" each; empty meals as one quiet row; Repeat yesterday inside the Add
food sheet; Library as one list group of plain rows; at >=64rem Today's 7fr /
5fr columns with both groups starting under the title.
"""
import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_date,
)


@pytest.mark.parametrize("width", [430, 1440])
def test_nutrition_is_the_today_summary_and_two_list_groups(fullpage, width):  # noqa: F811
    page, _client, provider_calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932 if width < 1024 else 900})

    # One component: Today and Nutrition print the same summary for the same day.
    shared = page.evaluate("""() => {
      const data = {nutrition: nutrientRecordFromValues({calories: 1328, protein_g: 97, carbs_g: 150, fat_g: 40}),
        goals: {calorie_target: 2800, protein_target_g: 150}};
      renderTodayNutrition(data); renderNutritionDashboard(data);
      const today = document.querySelector('.today-nutrition-visual .today-nutrition-layout').outerHTML;
      const nutrition = document.querySelector('#nutrition-dashboard .today-nutrition-layout').outerHTML;
      return {same: today === nutrition, text: document.querySelector('#nutrition-dashboard').innerText};
    }""")
    assert shared["same"], shared
    assert "1,328" in shared["text"] and "of 2,800 kcal" in shared["text"] and "1,472 left" in shared["text"]

    select_date(page, "2026-10-14")
    expect(page.locator("#nutrition-diary .meal-group")).to_have_count(4)
    rows = page.evaluate("""() => [...document.querySelectorAll('#nutrition-diary .meal-group > summary')].map(row => {
      const add = row.querySelector('[data-add-meal]').getBoundingClientRect(), box = row.getBoundingClientRect();
      return {empty: row.classList.contains('empty-meal-actions'), text: row.innerText.replace(/\\s+/g, ' ').trim(),
        add: {w: add.width, h: add.height, right: add.right}, height: box.height, right: box.right,
        value: row.querySelector('.meal-energy')?.innerText || null};
    })""")
    for row in rows:
        assert row["add"]["w"] >= 44 and row["add"]["h"] >= 44, row
        if row["empty"]:
            assert row["text"].startswith("Add "), row
            assert row["height"] >= 56, row
        else:
            assert row["value"] and row["height"] >= 60, row
    # The "+" sits in one column down the group, empty rows included.
    assert max(r["add"]["right"] for r in rows) - min(r["add"]["right"] for r in rows) <= 1, rows

    library = page.evaluate("""() => {
      const cards = [...document.querySelectorAll('#nutrition-library > section.card')].map(c => c.getBoundingClientRect());
      const heading = document.querySelector('#nutrition-library-heading').getBoundingClientRect();
      return {count: cards.length, gaps: cards.slice(1).map((c, i) => c.top - cards[i].bottom), heading: heading.height};
    }""")
    assert library["count"] == 5 and all(abs(gap) <= 0.5 for gap in library["gaps"]), library
    assert library["heading"] > 1, library
    expect(page.locator("#pantry-shopping-counts")).to_contain_text("to buy")

    boxes = page.evaluate("""() => Object.fromEntries(Object.entries({title: '#app-card > .page-header',
        summary: '.nutrition-summary-body', meals: '#nutrition-diary', library: '#nutrition-library',
        prev: '#nutrition-previous-day', next: '#nutrition-next-day', label: '#nutrition-day-label'})
      .map(([k, s]) => [k, document.querySelector(s).getBoundingClientRect().toJSON()]))""")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for key in ("prev", "next"):
        assert boxes[key]["width"] >= 44 and boxes[key]["height"] >= 44, boxes[key]
    # The day header is one line: both arrows and the date share a centre line.
    centre = lambda b: b["top"] + b["height"] / 2  # noqa: E731
    assert abs(centre(boxes["prev"]) - centre(boxes["label"])) <= 2 and abs(centre(boxes["next"]) - centre(boxes["label"])) <= 2
    if width >= 1024:
        assert abs(boxes["summary"]["left"] - boxes["title"]["left"]) <= 1, boxes
        assert abs(boxes["library"]["right"] - boxes["title"]["right"]) <= 1, boxes
        assert boxes["library"]["left"] > boxes["summary"]["right"], boxes
        assert abs(boxes["meals"]["left"] - boxes["summary"]["left"]) <= 1, boxes
        assert boxes["library"]["top"] < boxes["summary"]["top"], boxes
    else:
        assert boxes["summary"]["bottom"] < boxes["meals"]["top"] < boxes["library"]["top"], boxes
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [430])
def test_repeat_yesterday_is_in_the_add_food_sheet(fullpage, width):  # noqa: F811
    page, client, provider_calls, errors = fullpage
    select_date(page, "2026-10-15")
    repeat = page.locator('[data-repeat-meal="Breakfast"]')
    expect(repeat).to_have_count(1)
    # Not on the page: the diary row is the one quiet "Add breakfast" row.
    expect(page.locator('#nutrition-diary [data-repeat-meal]')).to_have_count(0)
    expect(page.locator('[data-meal-key="Breakfast"] > summary')).to_contain_text("Add breakfast")
    page.locator('[data-add-meal="Breakfast"]').click()
    expect(repeat).to_be_visible()
    expect(repeat).to_have_text("Repeat yesterday's breakfast")
    repeat.click()
    expect(page.locator("#food-finder-modal")).to_be_hidden()
    expect(page.locator("#copy-confirm-btn")).to_be_focused()
    expect(page.locator("#copy-source-date")).to_have_value("2026-10-14")
    assert not client.get("/api/nutrition/2026-10-15/entries").json()["entries"]
    # Opened from Today, the sheet reads that day itself (S46); with nothing
    # logged the day before, it still carries no Repeat yesterday row.
    page.locator("#close-food-finder").click() if page.locator("#food-finder-modal").is_visible() else None
    page.locator('.tab-button[data-target="overview-panel"]').first.click()
    page.locator("#today-log-food").click()
    expect(page.locator("#food-finder-modal")).to_be_visible()
    expect(page.locator("#finder-repeat-yesterday")).to_be_hidden()
    assert not provider_calls and not errors
