"""S53 item 8: the food row "…" is the workout ⋯ — same icon, size and ink.

It was a small pale text ellipsis. Now: an SVG three-dot icon whose computed
colour equals the workout exercise ⋯ in light and dark, a 44 × 44 target, and
>= 4.5:1 contrast against the row. Synthetic fixtures only.
"""
import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_seeded_date,
)

PAINT = """node => {
  const rgb = text => (text.match(/[\\d.]+/g) || []).map(Number);
  const background = el => { for (let n = el; n; n = n.parentElement) {
      const c = rgb(getComputedStyle(n).backgroundColor); if (c.length === 3 || (c.length === 4 && c[3] > 0)) return c.slice(0, 3); }
    return [255, 255, 255]; };
  const lum = ([r, g, b]) => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const ink = rgb(getComputedStyle(node).color).slice(0, 3), bg = background(node);
  const [hi, lo] = [lum(ink), lum(bg)].sort((a, b) => b - a);
  const box = node.getBoundingClientRect(), icon = node.querySelector('svg');
  const iconBox = icon && icon.getBoundingClientRect();
  return {color: getComputedStyle(node).color, contrast: (hi + 0.05) / (lo + 0.05), width: box.width, height: box.height,
          icon: icon ? {w: Math.round(iconBox.width), h: Math.round(iconBox.height), dots: icon.querySelectorAll('circle').length,
                        fill: getComputedStyle(icon).fill} : null,
          text: node.textContent.trim()};
}"""


def workout_toggle_paint(page):
    page.click("[data-target=workouts-panel]")
    expect(page.locator("#workouts-panel")).to_be_visible()
    if page.locator("#start-workout").is_visible():
        page.click("#start-workout")
    page.evaluate("() => { document.querySelector('#sets').replaceChildren(); addExerciseGroup('Squat', 1); }")
    toggle = page.locator('.exercise-block[data-exercise="Squat"] .exercise-menu-toggle')
    expect(toggle).to_be_visible()
    return toggle.evaluate(PAINT)


def food_toggle_paint(page):
    page.click("[data-target=nutrition-panel]")
    select_seeded_date(page)
    group = page.locator('.meal-group[data-meal-key="Dinner"]')
    if not group.evaluate("node => node.open"):
        group.locator(":scope > summary").click()
    toggle = group.locator(".food-entry .entry-actions-toggle").first
    expect(toggle).to_be_visible()
    return toggle.evaluate(PAINT)


@pytest.mark.parametrize("width", [430])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_food_row_menu_matches_the_workout_menu(fullpage, width, scheme, evidence_dir):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    page.emulate_media(color_scheme=scheme)
    food = food_toggle_paint(page)
    page.screenshot(path=str(evidence_dir / f"s53-food-row-menu-{scheme}.png"))
    workout = workout_toggle_paint(page)
    assert food["text"] == "", food
    assert food["icon"] == workout["icon"] == {"w": 22, "h": 22, "dots": 3, "fill": food["color"]}, (food, workout)
    assert food["color"] == workout["color"], (food, workout)
    assert food["width"] >= 44 and food["height"] >= 44, food
    assert food["contrast"] >= 4.5, food
    assert not errors, errors
