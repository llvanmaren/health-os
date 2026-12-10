"""Diary refinement on the authenticated app, using only seeded synthetic data."""
import os
import json
import re
from pathlib import Path
import pytest
from playwright.sync_api import expect
import test_browser_personal_food_first_use as native
from test_browser_nutrition_desktop_composition import lane

EVIDENCE = Path(__file__).resolve().parents[2] / "nutrition-visual-evidence"

@pytest.fixture
def diary(lane, monkeypatch, request):
    monkeypatch.setattr(native, "EVIDENCE", EVIDENCE)
    client, headers = lane
    response = client.put('/api/goals', headers=headers, json={"calorie_target":2300,"protein_target_g":180,"carbs_target_g":250,"fat_target_g":70})
    assert response.status_code == 200, response.text
    generator = native.fullpage.__wrapped__(lane, monkeypatch, request)
    state = next(generator)
    page = state[0]
    page.set_viewport_size({"width": request.node.callspec.params["width"], "height": request.node.callspec.params["height"]})
    if page.locator("#nutrition-day-picker").count():
        page.locator("#nutrition-day-picker > summary").click()
    page.fill("#nutrition-date", "2026-10-14")
    page.locator("#nutrition-date").dispatch_event("change")
    expect(page.locator("#nutrition-diary")).to_contain_text("Unknown nutrient garden bowl")
    if page.locator("#nutrition-day-picker[open]").count():
        page.locator("#nutrition-day-picker > summary").click()
    yield state
    generator.close()

@pytest.mark.parametrize("width,height", [(430,932),(1440,900)])
def test_diary_hierarchy_and_reachable_actions(diary, width, height):
    page, client, provider_calls, errors = diary
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    expect(page.locator('#app-card > .tab-nav')).to_be_visible()
    page.locator('#open-food-search').focus()
    stage = os.environ.get("NUTRITION_CAPTURE_STAGE", "final")
    page.screenshot(path=str(EVIDENCE / f"{stage}-{width}x{height}-full.png"), full_page=True)
    page.screenshot(path=str(EVIDENCE / f"{stage}-{width}x{height}-viewport.png"))
    # The tools tail renders its own cards: no disclosure heading with nothing
    # beneath it, and nothing visible that is only a label.
    expect(page.locator("#nutrition-library > summary")).to_have_count(0)
    # S39: the heading is the Library list group's visible header (spec §2.1).
    heading = page.locator("#nutrition-library-heading")
    expect(heading).to_have_text("Library")
    expect(heading).to_be_visible()
    expect(page.locator("#nutrition-library > section.card > details > summary")).to_have_count(5)
    expect(page.locator(".meal-group")).to_have_count(4)
    expect(page.locator(".meal-group[open]")).to_have_count(0)
    expect(page.locator(".nutrition-protein-target")).to_have_count(0)
    expect(page.locator("#nutrition-dashboard [role=progressbar]")).to_have_count(2)
    # S39: the summary shared with Today -- one calorie bar, one Protein bar, Carbs and Fat as numbers.
    expect(page.locator("#nutrition-dashboard .today-energy [role=progressbar]")).to_have_count(1)
    expect(page.locator("#nutrition-dashboard .today-macro:first-child [role=progressbar]")).to_have_count(1)
    expect(page.locator("#nutrition-dashboard .today-macro:not(:first-child) [role=progressbar]")).to_have_count(0)
    expect(page.locator("#nutrition-day-label")).to_contain_text("Oct")
    page.locator("#nutrition-previous-day").click()
    expect(page.locator("#nutrition-date")).to_have_value("2026-10-13")
    page.locator("#nutrition-next-day").click()
    expect(page.locator("#nutrition-date")).to_have_value("2026-10-14")
    expect(page.locator("#nutrition-diary")).to_contain_text("Unknown nutrient garden bowl")
    meal = page.locator(".meal-group[data-meal-key=Lunch]")
    meal.locator(":scope > summary").focus()
    page.keyboard.press("Enter")
    expect(meal).to_have_attribute("open", "")
    # S26/B19: the three actions are behind one overflow toggle per entry, and
    # every one of them is still reachable from it by keyboard.
    toggle = meal.locator("[data-action=entry-actions]").first
    expect(toggle).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    for action in ("edit-nutrition-entry", "repeat-nutrition-entry", "delete-nutrition-entry"):
        expect(meal.locator(f"[data-action={action}]").first).to_be_hidden()
    toggle.focus()
    page.keyboard.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    for action in ("edit-nutrition-entry", "repeat-nutrition-entry", "delete-nutrition-entry"):
        expect(meal.locator(f"[data-action={action}]").first).to_be_visible()
    page.keyboard.press("Escape")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_be_focused()
    toggle.click()
    expect(meal.locator("[data-action=edit-nutrition-entry]").first).to_be_visible()
    page.locator("#nutrition-date").dispatch_event("change")
    expect(meal).to_have_attribute("open", "")
    page.locator("#open-food-search").click()
    expect(page.locator("#food-finder-modal")).to_be_visible()
    for control in ("finder-mode-search", "finder-mode-scan", "finder-mode-label", "finder-mode-manual"):
        expect(page.locator(f"#{control}")).to_be_visible()
    expect(page.locator("#plate-reference")).to_be_hidden()
    page.click("#finder-mode-label")
    expect(page.locator("#label-photo-input")).to_be_visible()
    page.get_by_role("button", name="Meal", exact=True).click()
    expect(page.locator("#plate-photo-input")).to_be_visible()
    page.locator("#close-food-finder").click()
    expect(page.locator("#open-food-search")).to_be_focused()
    for selector in ("#pantry-shopping-card", ".copy-nutrition-card", ".saved-meals-card", ".recipes-card", ".manual-nutrition-card"):
        summary = page.locator(selector + " > summary")
        expect(summary).to_be_visible()
        summary.click()
        expect(page.locator(selector)).to_have_attribute("open", "")
        summary.click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    targets = page.locator("#nutrition-panel button:visible, #nutrition-panel summary:visible").evaluate_all("nodes => nodes.map(n => ({text:n.innerText, height:n.getBoundingClientRect().height}))")
    assert all(t["height"] >= 44 for t in targets), targets
    page.emulate_media(reduced_motion="reduce")
    assert not provider_calls and not errors and not console_errors

@pytest.mark.parametrize("width,height", [(320,740),(768,1024)])
def test_date_empty_states_and_resize(diary, width, height):
    page, client, provider_calls, errors = diary
    picker = page.locator("#nutrition-day-picker")
    picker.locator(":scope > summary").click()
    page.fill("#nutrition-date", "2026-10-10")
    page.locator("#nutrition-date").dispatch_event("change")
    expect(page.locator("#nutrition-dashboard")).to_contain_text("Nothing logged yet")
    expect(page.locator("#nutrition-dashboard")).not_to_contain_text("Unknown")
    expect(page.locator(".nutrition-uncertainty")).to_have_count(0)
    expect(page.locator(".meal-group[open]")).to_have_count(0)
    expect(page.locator("#nutrition-dashboard [role=progressbar]")).to_have_count(0)
    page.fill("#nutrition-date", "2026-10-12")
    page.locator("#nutrition-date").dispatch_event("change")
    expect(page.locator("#nutrition-diary")).to_contain_text("Unknown nutrient fixture")
    expect(page.locator("#nutrition-dashboard [role=progressbar]")).to_have_count(0)
    page.locator("#nutrition-today").click()
    expect(picker).not_to_have_attribute("open", "")
    expect(page.locator("#nutrition-day-label")).to_be_focused()
    expect(page.locator("#nutrition-day-label")).to_contain_text("Today")
    for w in (320, 768, 1440, 430):
        page.set_viewport_size({"width":w,"height":932})
        expect(page.locator(".meal-group[open]")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.add_style_tag(content="html {font-size:200% !important}")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors and not provider_calls


@pytest.mark.parametrize("width,height", [(430,932),(1280,800),(1440,900),(1920,1080),(2560,1440)])
def test_polish_frame_and_macro_lines(diary, width, height):
    page, client, provider_calls, errors = diary
    # S1 replaces the signed-in eyebrow with this shared header; keep exact axes.
    boxes = page.evaluate("""() => Object.fromEntries(Object.entries({
        shell: '.shell', header: '#app-card > .page-header', nav: '#app-card > .tab-nav',
        summary: '.nutrition-primary-card', diary: '.nutrition-diary-card',
        library: '#nutrition-library', add: '#open-food-search'
    }).map(([key, selector]) => {
        const r = document.querySelector(selector).getBoundingClientRect();
        return [key, {left:r.left, right:r.right, width:r.width}];
    }))""")
    if width >= 1024:
        assert boxes['shell']['width'] <= 1440
        # S34 (design sprint slice 2, §2.9/§1.4): the desktop rail is 232px,
        # so the content column starts at 232 and the 40px --page-gutter puts
        # the first card at 272. (Ledger slice 1 had 240 + 48.)
        assert boxes['shell']['left'] == 232
        assert boxes['header']['left'] == boxes['shell']['left'] + 40
        assert abs(boxes['summary']['left'] - boxes['header']['left']) < 1
        assert boxes['nav']['left'] == 0 and boxes['nav']['right'] == 232
        # S39: Today's composition -- summary and meals share the 7fr left
        # column, Library is the 5fr right column; the outer edges are the
        # title row's. The primary action sits on the group's 24px inset.
        assert abs(boxes['library']['right'] - boxes['header']['right']) < 1
        assert abs(boxes['diary']['left'] - boxes['summary']['left']) < 1
        assert abs(boxes['diary']['width'] - boxes['summary']['width']) < 1
        assert abs(boxes['library']['width'] / boxes['summary']['width'] - 5 / 7) < .01
        assert abs(boxes['add']['left'] - (boxes['summary']['left'] + 24)) < 1
        assert boxes['add']['width'] >= 220
    for nutrient in ('carbs', 'fat'):
        macro = page.locator('#nutrition-dashboard .today-macro').nth(1 if nutrient == 'carbs' else 2)
        expect(macro.locator('.today-macro-label')).to_have_text(nutrient.capitalize())
        expect(macro.locator('strong')).to_have_text(re.compile(r'^\d+(?:\.\d+)? g$'))
        expect(macro.locator('.macro-note')).to_have_text('incomplete')
        expect(macro.locator('strong')).to_have_attribute('title', re.compile('known.*incomplete'))
    page.screenshot(path=str(EVIDENCE / f'polish-{width}x{height}.png'))
    (EVIDENCE / f'polish-{width}x{height}-edges.json').write_text(json.dumps(boxes, indent=2))
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not errors and not provider_calls
