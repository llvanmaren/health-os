"""Shipped Slice 5A hierarchy, zoom and exact composited contrast.

All traffic and food data are synthetic and intercepted by Scenario.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "catalog_add_browser_check", ROOT / "tests/quality/catalog_add_browser_check.py"
)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
Scenario = MODULE.Scenario

CONTRAST_SCRIPT = """element => {
  const parse = value => {
    const match = value.match(/[\\d.]+/g).map(Number);
    return [match[0], match[1], match[2], match.length > 3 ? match[3] : 1];
  };
  const over = (front, back) => {
    const alpha = front[3] + back[3] * (1 - front[3]);
    return [0, 1, 2].map(i => (front[i] * front[3] + back[i] * back[3] * (1 - front[3])) / alpha).concat(alpha);
  };
  let backgrounds = [], node = element;
  while (node) { backgrounds.push(parse(getComputedStyle(node).backgroundColor)); node = node.parentElement; }
  let background = [255, 255, 255, 1];
  for (const layer of backgrounds.reverse()) background = over(layer, background);
  const foreground = over(parse(getComputedStyle(element).color), background);
  const luminance = rgb => {
    const channels = rgb.slice(0, 3).map(value => value / 255).map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
    return .2126 * channels[0] + .7152 * channels[1] + .0722 * channels[2];
  };
  const values = [luminance(foreground), luminance(background)].sort((a, b) => b - a);
  return {ratio: (values[0] + .05) / (values[1] + .05), foreground, background};
}"""


def verify_layout(browser, width: int, theme: str, zoom: int = 100) -> None:
    scenario = Scenario(browser, width=width, theme=theme)
    scenario.open()
    page = scenario.page
    if zoom == 200:
        page.add_style_tag(content="html { font-size: 32px !important; }")
    details = page.locator("#review-catalog-details")
    assert details.is_visible() and not details.evaluate("element => element.open")
    assert page.locator("#review-per100").is_hidden()
    assert page.locator("#review-edit-food").is_hidden()
    # S26/B10: portion, destination, then the totals the Add button quotes.
    assert page.locator("#review-totals").evaluate(
        "element => element.previousElementSibling.id === 'review-destination-controls'"
        " && element.previousElementSibling.previousElementSibling.id === 'review-portion-controls'"
    )
    assert page.locator("#review-facts-body").is_hidden()
    text = page.locator("#review-totals").inner_text()
    assert "Calories\n49 kcal" in text and "Protein\n4.8 g" in text
    assert "Complete" in text
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    if width == 430 and zoom == 100:
        # B10: Amount, Unit, Meal and Add are all above the fold at 430x932.
        for selector in ("#review-portion-controls", "#review-destination-controls",
                         "#review-totals", "#review-commit-action"):
            box = page.locator(selector).bounding_box()
            assert box and box["y"] >= 0 and box["y"] + box["height"] <= 932, (selector, box)
    if width == 320 and zoom == 200:
        details.scroll_into_view_if_needed()
        assert details.bounding_box()["width"] <= 320
        page.locator("#review-catalog-details summary").click()
        assert page.locator("#review-per100").is_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert page.locator("#confirm-food-review").is_hidden()
        for selector in ("#review-add-button",):
            page.locator(selector).scroll_into_view_if_needed()
            assert page.locator(selector).bounding_box()["width"] <= 320
    for selector in ("#review-totals .reviewed-portion", "#review-totals .nutrient-value", "#review-totals .nutrient-status"):
        contrast = page.locator(selector).first.evaluate(CONTRAST_SCRIPT)
        assert contrast["ratio"] >= 4.5, (theme, width, zoom, selector, contrast)
    scenario.close()


def verify_details_and_other_flow_restoration(browser) -> None:
    scenario = Scenario(browser)
    scenario.open()
    page = scenario.page
    page.locator("#review-catalog-details summary").click()
    page.locator("#review-edit-food").click()
    assert page.locator("#review-catalog-details").is_hidden()
    assert page.locator("#review-per100").evaluate(
        "element => element.nextElementSibling.id === 'review-edit-food'"
    )
    page.locator("#review-cancel-edit").click()
    page.locator("#review-add-button:not([disabled])").wait_for()
    assert page.locator("#review-catalog-details").is_visible()
    page.locator("#close-food-review").click()
    candidate = {**scenario.food, "id": None, "source": "usda", "source_id": "synthetic"}
    page.evaluate("food => openReview(food)", candidate)
    assert page.locator("#review-catalog-details").is_hidden()
    assert page.locator("#review-per100").is_visible()
    assert page.locator("#review-totals").evaluate(
        "element => element.nextElementSibling.id === 'review-message'"
    )
    scenario.close()


def verify_server_invalidation_and_incomplete_outcome(browser) -> None:
    scenario = Scenario(browser)
    with scenario.conn:
        scenario.conn.execute("UPDATE foods SET sodium_mg=NULL")
    scenario.open()
    page = scenario.page
    assert "7 of 8 nutrients complete" in page.locator("#review-totals").inner_text()
    # B10: one disclosure, and the unknown nutrient is inside it.
    assert page.locator("#review-totals .nutrient-details").count() == 0
    assert not page.locator("#review-catalog-details").evaluate("element => element.open")
    page.locator("#review-catalog-details summary").click()
    assert "Unknown sodium" in page.locator("#review-facts-body").inner_text()
    assert "Missing ·" not in page.locator("#review-facts-body").inner_text()
    assert page.locator("#review-facts-body .nutrient-coverage-note[role='note']").count() == 1
    scenario.hold_review = True
    page.locator("#review-quantity").fill("2")
    page.wait_for_timeout(80)
    assert len(scenario.held) == 1
    assert page.locator("#confirm-food-review").is_disabled()
    assert page.locator("#review-add-button").is_disabled()
    route, reviewed = scenario.held.pop()
    route.fulfill(json=reviewed)
    page.locator("#review-add-button:not([disabled])").wait_for()
    assert reviewed["entries"][0]["serving"] in page.locator("#review-totals").inner_text()
    scenario.close()


def verify_manual_label_and_cnf_isolation(browser) -> None:
    scenario = Scenario(browser)
    scenario.open()
    page = scenario.page
    page.locator("#close-food-review").click()
    for options in ({"custom": True}, {"custom": True, "fromLabel": True}):
        page.evaluate("options => openReview({name: '', source: 'user'}, options)", options)
        assert page.locator("#review-catalog-details").is_hidden()
        assert page.locator("#review-custom-fields").is_visible()
        add = page.locator("#review-add-button")
        if add.is_disabled():
            assert options.get("fromLabel")
        else:
            add.click()
            assert "Enter a food name" in page.locator("#review-message").inner_text()
        page.evaluate("closeFoodReview({force: true})")

    candidate = {
        "reference_food_id": 2, "food_code": 10,
        "name_en": "Synthetic CNF reference", "name_fr": "Référence synthétique",
        "attribution": "Synthetic Open Government Licence attribution.",
        "source_url": "https://example.test/cnf", "licence_url": "https://example.test/licence",
        "nutrients": {"calories_kcal": 52},
        "portions": [{"portion_id": 100, "label_en": "1 medium", "label_fr": "", "gram_weight": 182}],
        "addable": False, "missing_requirements": ["sugar_g"],
        "review_fingerprint": "a" * 64,
    }
    page.evaluate(
        "candidate => openReview({name: candidate.name_en, source: 'cnf', cnf_candidate: candidate}, {cnf: true})",
        candidate,
    )
    assert page.locator("#review-catalog-details").is_hidden()
    assert page.locator("#review-cnf-attribution").is_visible()
    assert "Reference only" in page.locator("#review-cnf-limitation").inner_text()
    assert page.locator("#confirm-food-review").is_hidden()
    assert page.locator("#review-add-button").is_hidden()
    scenario.close()


def verify_status_contrast(browser, theme: str) -> None:
    scenario = Scenario(browser, width=1280, theme=theme)
    scenario.open()
    page = scenario.page
    page.locator("#today-details").evaluate("element => element.open = true")
    label = page.locator("#status-summary span").first
    assert label.count() == 1
    contrast = label.evaluate(CONTRAST_SCRIPT)
    assert contrast["ratio"] >= 4.5, (theme, contrast)
    scenario.close()


def verify_commit_context(browser) -> None:
    scenario = Scenario(browser, width=430)
    scenario.open()
    page = scenario.page
    context = page.locator("#review-commit-context")
    action = page.locator("#review-add-button")
    assert page.locator("#confirm-food-review").is_hidden()
    assert "Synthetic catalog oats" in context.inner_text()
    assert "Breakfast" in context.inner_text() or "Lunch" in context.inner_text() or "Dinner" in context.inner_text() or "Snacks" in context.inner_text()
    assert page.locator("#review-date").input_value() in context.inner_text()
    assert "serving" in context.inner_text()
    for node in (context, action):
        box = node.bounding_box()
        assert box and box["y"] >= 0 and box["y"] + box["height"] <= 932, box
    page.locator("#review-quantity").fill("2")
    page.locator("#review-meal").select_option("Lunch")
    page.locator("#review-date").fill("2026-01-14")
    page.locator("#review-date").dispatch_event("change")
    assert "2 serving" in context.inner_text()
    assert "Lunch" in context.inner_text() and "2026-01-14" in context.inner_text()
    action.click()
    page.locator("#food-review-modal").wait_for(state="hidden")
    assert len(scenario.writes) == 1 and scenario.writes[0][0].endswith("/batch")
    assert scenario.writes[0][0].split("/")[3] == "2026-01-14"
    entry = scenario.conn.execute("SELECT date, meal FROM nutrition_entries").fetchone()
    assert tuple(entry) == ("2026-01-14", "Lunch")
    scenario.close()


def verify_stale_context_and_manual_scroll(browser) -> None:
    scenario = Scenario(browser, width=320)
    scenario.open()
    page = scenario.page
    page.add_style_tag(content="html { font-size: 32px !important; }")
    scenario.hold_review = True
    page.locator("#review-date").fill("2026-01-12")
    page.locator("#review-date").dispatch_event("change")
    page.wait_for_function("() => document.querySelector('#review-commit-destination').textContent.includes('2026-01-12')")
    page.wait_for_timeout(80)
    page.locator("#review-date").fill("2026-01-13")
    page.locator("#review-date").dispatch_event("change")
    page.wait_for_timeout(80)
    assert len(scenario.held) == 2
    stale, latest = scenario.held
    stale[0].fulfill(json=stale[1])
    assert page.locator("#review-add-button").is_disabled()
    assert "2026-01-13" in page.locator("#review-commit-context").inner_text()
    latest[0].fulfill(json=latest[1])
    page.locator("#review-add-button:not([disabled])").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator("#review-add-button").focus()
    assert page.evaluate("document.activeElement.id") == "review-add-button"
    page.locator("#review-add-button").press("Space")
    page.locator("#food-review-modal").wait_for(state="hidden")
    assert len(scenario.writes) == 1 and scenario.writes[0][0].split("/")[3] == "2026-01-13"
    scenario.hold_review = False
    scenario.open()
    page.locator("#close-food-review").click()
    page.evaluate("() => openReview({name: 'Hand entered oats', source: 'user'}, {custom: true})")
    assert page.locator("#confirm-food-review").is_hidden()
    assert "Hand entered oats" in page.locator("#review-commit-context").inner_text()
    page.locator("#review-name-input").fill("Edited oats")
    assert "Edited oats" in page.locator("#review-commit-context").inner_text()
    page.locator("#review-custom-fields").evaluate("element => element.scrollIntoView()")
    assert page.locator("#review-add-button").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator("#review-date").fill("")
    page.locator("#review-date").dispatch_event("change")
    page.locator("#review-add-button").click()
    assert "Choose a diary date" in page.locator("#review-message").inner_text()
    assert len(scenario.writes) == 1
    scenario.close()


def verify_manual_default_view(browser) -> None:
    scenario = Scenario(browser, width=430)
    scenario.open()
    page = scenario.page
    page.locator("#close-food-review").click()
    page.evaluate("() => openReview({name: 'Hand entered oats', source: 'user'}, {custom: true})")
    context = page.locator("#review-commit-context")
    assert "Hand entered oats" in context.inner_text()
    assert page.locator("#review-date").input_value() in context.inner_text()
    assert page.locator("#review-meal").input_value() in context.inner_text()
    assert page.locator("#review-quantity").input_value() in context.inner_text()
    for selector in ("#review-commit-context", "#review-add-button"):
        box = page.locator(selector).bounding_box()
        assert box and box["y"] >= 0 and box["y"] + box["height"] <= 932
    assert page.locator("#confirm-food-review").is_hidden()
    scenario.close()


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, timeout=5000)
        for theme in ("light", "dark"):
            verify_layout(browser, 430, theme)
            verify_layout(browser, 320, theme, zoom=200)
            verify_layout(browser, 1280, theme)
            verify_status_contrast(browser, theme)
        verify_commit_context(browser)
        verify_manual_default_view(browser)
        verify_stale_context_and_manual_scroll(browser)
        verify_details_and_other_flow_restoration(browser)
        verify_server_invalidation_and_incomplete_outcome(browser)
        verify_manual_label_and_cnf_isolation(browser)
        browser.close()
    print("phase1 food review browser checks passed: 430x932@100%, 320x932@200%, 1280x932 light/dark")


if __name__ == "__main__":
    main()
