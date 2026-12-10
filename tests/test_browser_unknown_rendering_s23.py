"""S23 — the "Unknown" rendering pass, rendered.

Real Chromium against the authenticated app over the synthetic lane shared with
the Nutrition composition suite, at the phone width the backlog was shot at.
Four claims the sources alone cannot make (rows B5 and B16 of
~/work/FABLE-HOS-VISUAL-2026-11-04.md, shots e06, p24, p25, p27, p29, p34):

  B5  an empty day reads "Nothing logged yet" with no "Unknown" anywhere and no
      incompleteness note; a day with partial macros keeps exactly one
      incompleteness note and one coverage line; an unknown nutrient paints an
      em dash whose accessible name still says what is unknown.
  B16 the tools tail renders its five cards instead of a heading with nothing
      beneath it, and the photo file control is painted rather than left as the
      browser's own grey "Choose File".
"""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect

import test_browser_personal_food_first_use as native
from test_browser_nutrition_desktop_composition import lane, select_date  # noqa: F401

# Harness captures stay out of the repository. One level only: the shared
# fixture creates this with a plain mkdir(), without parents.
EVIDENCE = Path(__file__).resolve().parents[2] / "hos-s23-evidence-harness"
DASH = "—"
EMPTY_DAY = "2026-10-10"
PARTIAL_DAY = "2026-10-14"
UNKNOWN_DAY = "2026-10-12"


@pytest.fixture
def nutrition(lane, monkeypatch, request):  # noqa: F811
    monkeypatch.setattr(native, "EVIDENCE", EVIDENCE)
    client, headers = lane
    response = client.put("/api/goals", headers=headers,
                          json={"calorie_target": 2300, "protein_target_g": 180,
                                "carbs_target_g": 250, "fat_target_g": 70})
    assert response.status_code == 200, response.text
    generator = native.fullpage.__wrapped__(lane, monkeypatch, request)
    state = next(generator)
    page = state[0]
    page.set_viewport_size({"width": request.node.callspec.params["width"], "height": 932})
    page.click("[data-target=nutrition-panel]")
    select_date(page, PARTIAL_DAY)
    expect(page.locator("#nutrition-diary")).to_contain_text("garden bowl")
    yield state
    generator.close()


@pytest.mark.parametrize("width", [430])
def test_empty_day_is_quiet(nutrition, width):
    page, _client, provider_calls, errors = nutrition
    select_date(page, EMPTY_DAY)
    dashboard = page.locator("#nutrition-dashboard")
    expect(dashboard).to_contain_text("Nothing logged yet")
    assert "Unknown" not in dashboard.inner_text()
    assert "incomplete" not in dashboard.inner_text().lower()
    expect(page.locator(".nutrition-uncertainty")).to_have_count(0)
    # S39 (spec §2.12): an empty day is one line and the group's "Log food"
    # button -- no row of dashes and no coverage line for nothing.
    assert dashboard.inner_text().strip() == "Nothing logged yet"
    assert dashboard.locator(".today-nutrition-layout").count() == 0
    assert dashboard.locator(".daily-nutrient-coverage").count() == 0
    expect(page.locator("#open-food-search")).to_have_text("Log food")
    expect(page.locator("#open-food-search")).to_be_visible()
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [430])
def test_partial_day_states_its_incompleteness_once(nutrition, width):
    page, _client, provider_calls, errors = nutrition
    select_date(page, PARTIAL_DAY)
    dashboard = page.locator("#nutrition-dashboard")
    expect(page.locator(".nutrition-uncertainty")).to_have_count(1)
    assert dashboard.locator(".daily-nutrient-coverage").count() == 1
    # Carbs and fat are part-known on this day: the tile shows the known total,
    # never a dash and never a sentence.
    carbs = dashboard.locator(".today-macro").nth(1)
    assert carbs.locator(".today-macro-label").inner_text() == "Carbs"
    assert carbs.locator(".today-macro-value strong").inner_text() == "111 g"
    assert carbs.locator(".macro-note").inner_text() == "incomplete"
    # No entry row and no meal summary repeats the day's coverage line.
    assert page.locator("#nutrition-diary .nutrient-status").count() == 0
    lunch = page.locator('#nutrition-diary [data-meal-key="Lunch"]')
    # S39: the meal's kcal is the row's value, the macros are the second line;
    # together they still dash twice, and the line's name keeps the sentences.
    summary = lunch.locator(":scope > summary small")
    row = summary.inner_text() + lunch.locator(":scope > summary .meal-energy").inner_text()
    assert row.count(DASH) == 2, row
    assert "Unknown" in summary.get_attribute("aria-label")
    lunch.locator(":scope > summary").click()
    entry = lunch.locator(".food-entry").first
    entry.locator(".nutrient-details > summary").click()
    details = entry.locator(".nutrient-details")
    assert details.locator(".nutrient-coverage-note").count() == 0
    assert details.locator(".nutrient-coverage-scope").count() == 0
    assert "Missing values are unknown" not in details.inner_text()
    dashed = details.locator('.nutrient-value[title="Unknown carbs"]')
    assert dashed.count() == 1 and dashed.inner_text() == DASH
    # The sentences survive exactly once, on the day summary.
    day = page.locator(".nutrition-day-details")
    day.locator(":scope > summary").click()
    assert day.locator(".nutrient-coverage-note").count() == 1
    assert day.locator(".nutrient-coverage-scope").count() == 1
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [430])
def test_a_day_nobody_logged_nutrients_for_is_eight_dashes(nutrition, width):
    page, _client, provider_calls, errors = nutrition
    select_date(page, UNKNOWN_DAY)
    day = page.locator(".nutrition-day-details")
    day.locator(":scope > summary").click()
    assert day.locator(".nutrient-value").all_inner_texts() == [DASH] * 8
    assert day.locator("li small").count() == 0
    assert day.locator('.nutrient-value[aria-label="Unknown sodium"]').count() == 1
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [430, 1440])
def test_tools_tail_and_photo_control_are_finished_surfaces(nutrition, width):
    page, _client, provider_calls, errors = nutrition
    library = page.locator("#nutrition-library")
    expect(library.locator(":scope > summary")).to_have_count(0)
    heading = page.locator("#nutrition-library-heading")
    # S39: the heading is the Library list group's visible header (spec §2.1).
    expect(heading).to_have_text("Library")
    expect(heading).to_be_visible()
    cards = library.locator(":scope > section.card > details > summary")
    expect(cards).to_have_count(5)
    for index in range(5):
        box = cards.nth(index).bounding_box()
        assert box and box["height"] >= 44, (index, box)

    page.click("#open-food-search")
    page.click("#finder-mode-label")
    control = page.locator("#label-photo-input")
    expect(control).to_be_visible()
    # Chromium does not resolve getComputedStyle() for ::file-selector-button,
    # so the proof is that the loaded stylesheet carries a rule this very
    # control matches, with the painted declarations on it.
    painted = control.evaluate(
        """node => {
          const own = getComputedStyle(node);
          // Chrome may serialize the pseudo-element under its -webkit- alias.
          const rules = [...document.styleSheets].flatMap(sheet => [...sheet.cssRules])
            .filter(rule => rule.selectorText && rule.selectorText.includes('photo-picker')
              && rule.selectorText.includes('file-')
              && node.matches(rule.selectorText.split('::')[0]));
          return {height: node.getBoundingClientRect().height, fontSize: own.fontSize,
            rules: rules.map(rule => ({selector: rule.selectorText, text: rule.style.cssText}))};
        }"""
    )
    assert painted["height"] >= 44, painted
    assert float(painted["fontSize"].rstrip("px")) >= 16, painted
    assert len(painted["rules"]) == 1, painted
    rule = painted["rules"][0]["text"]
    for declaration in ("background: var(--surface-2)", "border: 1px solid var(--border)",
                        "border-radius: var(--radius-sm)", "font-weight: var(--fw-semibold)"):
        assert declaration in rule, (declaration, rule)
    assert not provider_calls and not errors
