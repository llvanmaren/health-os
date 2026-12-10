"""S48: two phone bugs from the owner's iPhone check of v158 (synthetic fixtures only).

1. The diary row's "…" opened Edit / Duplicate / Delete in the row's flow and
   pushed the row's nutrient details link and the next foods down. It is now
   the workout ⋯ menu's popover: it floats over the rows (nothing moves), sits
   under "…" or flips above it near the bottom tab bar, stays on screen, and
   closes on an outside tap, Escape or a chosen action, with focus back on "…".
2. With the keyboard up, a tap on a sheet button did nothing until the
   keyboard was dismissed. The field blurs between pointerdown and click; the
   keyboard layout (S43B) was dropped right there, the sheet resized and the
   button left the finger. A focus change alone now holds the layout until
   the visual viewport actually grows back. The keyboard is simulated the
   S43B way (visualViewport height overridden + `resize`), and the tap is a
   real pointer: pointerdown -> focusout -> pointerup -> click.
"""
import re

import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_seeded_date,
)
from test_browser_nutrition_review_disclosure import open_local_catalog_review

RECT = "n => { const r = n.getBoundingClientRect(); return {top: r.top + scrollY, bottom: r.bottom + scrollY, left: r.left, right: r.right, vtop: r.top, vbottom: r.bottom}; }"

KEYBOARD = """([height, top]) => { const vv = window.visualViewport;
  Object.defineProperty(vv, 'height', {configurable: true, get: () => height});
  Object.defineProperty(vv, 'offsetTop', {configurable: true, get: () => top});
  vv.dispatchEvent(new Event('resize')); }"""

# Records the real event order of one tap and where its target was at
# pointerdown and at click.
TAP_PROBE = """sel => { const log = []; window.__s48tap = log;
  const box = () => { const n = document.querySelector(sel); if (!n) return null; const r = n.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right}; };
  for (const type of ['pointerdown', 'focusout', 'pointerup', 'click']) {
    document.addEventListener(type, e => log.push({type, box: box(), keyboard: document.body.classList.contains('software-keyboard-open'),
      target: e.target?.closest?.(sel) ? 'target' : (e.target?.className || e.target?.tagName || '')}), true);
  } }"""


def open_meal(page, meal):
    group = page.locator(f'.meal-group[data-meal-key="{meal}"]')
    if not group.evaluate("node => node.open"):
        group.locator(":scope > summary").click()
    expect(group).to_have_attribute("open", "")
    return group


def tap(page, locator):
    box = locator.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.up()


@pytest.mark.parametrize("size", [(375, 812), (430, 932), (1440, 900)])
def test_diary_menu_floats_over_the_rows_and_nothing_moves(fullpage, size, evidence_dir):  # noqa: F811
    page, _client, _calls, errors = fullpage
    width, height = size
    page.set_viewport_size({"width": width, "height": height})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    breakfast = open_meal(page, "Breakfast")
    entries = breakfast.locator(".food-entry")
    assert entries.count() >= 2
    first, second = entries.nth(0), entries.nth(1)
    toggle = first.locator(".entry-actions-toggle")
    menu = first.locator(".entry-actions-menu")
    details = first.locator(":scope > .nutrient-details > summary")
    total = breakfast.locator(".meal-group-body > .nutrient-details > summary")
    lunch = page.locator('.meal-group[data-meal-key="Lunch"] > summary')
    before = {name: loc.evaluate(RECT) for name, loc in
              {"toggle": toggle, "details": details, "next": second, "total": total, "lunch": lunch}.items()}

    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(menu).to_be_visible()
    assert menu.evaluate("n => getComputedStyle(n).position") == "absolute"
    after = {name: loc.evaluate(RECT) for name, loc in
             {"toggle": toggle, "details": details, "next": second, "total": total, "lunch": lunch}.items()}
    # Nothing under it moved: the row's details link, the next food, the
    # meal's total row and the next meal are where they were.
    for name in before:
        assert abs(after[name]["top"] - before[name]["top"]) <= 0.5, (name, before[name], after[name])
    box = menu.evaluate(RECT)
    t = after["toggle"]
    # Anchored to "…": under it (above it when the tab bar would cover it),
    # right edges together, inside the screen.
    if menu.evaluate("n => n.classList.contains('opens-up')"):
        assert 0 <= t["top"] - box["bottom"] <= 8, (box, t)
    else:
        assert 0 <= box["top"] - t["bottom"] <= 8, (box, t)
    assert box["vtop"] >= 0 and box["vbottom"] <= height, box
    assert abs(box["right"] - t["right"]) <= 1 or box["right"] <= width - 8 + 0.5, (box, t)
    assert box["left"] >= 8 - 0.5 and box["right"] <= width - 8 + 0.5, box
    # It floats over the rows: its items are what a finger hits there.
    for action in ("edit-nutrition-entry", "repeat-nutrition-entry", "delete-nutrition-entry"):
        hit = menu.locator(f"[data-action={action}]").evaluate(
            "n => { const r = n.getBoundingClientRect(); return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === n; }")
        assert hit, (action, menu.locator(f"[data-action={action}]").evaluate(
            "n => { const r = n.getBoundingClientRect(); const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return [r.toJSON(), e && (e.outerHTML.slice(0, 120)), innerHeight]; }"))
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=str(evidence_dir / f"s48-diary-menu-{width}.png"))

    # An outside tap closes it.
    tap(page, page.locator("#page-title"))
    expect(menu).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    # Escape closes it and focus is back on "…".
    toggle.click()
    expect(menu).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(toggle).to_be_focused()
    # Keyboard: Enter opens it, Tab walks its actions, Tab out folds it (it
    # never sits over the control that now has focus).
    page.keyboard.press("Enter")
    expect(menu).to_be_visible()
    for _ in range(3):
        page.keyboard.press("Tab")
    assert page.evaluate("() => document.activeElement.dataset.action") == "delete-nutrition-entry"
    page.keyboard.press("Tab")
    assert menu.evaluate("n => n.hidden")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    # Choosing an action closes it; the sheet it opened hands focus back to "…".
    toggle.click()
    menu.locator("[data-action=repeat-nutrition-entry]").click()
    expect(menu).to_be_hidden()
    expect(page.locator("#repeat-review-modal")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#repeat-review-modal")).to_be_hidden()
    expect(toggle).to_be_focused()
    # Delete keeps its reviewed confirmation.
    toggle.click()
    menu.locator("[data-action=delete-nutrition-entry]").click()
    expect(menu).to_be_hidden()
    expect(page.locator("#entry-correction-modal")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#entry-correction-modal")).to_be_hidden()
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_diary_menu_flips_above_the_tab_bar(fullpage, width, evidence_dir):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": 430, "height": 932})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    snacks = open_meal(page, "Snacks")
    toggle = snacks.locator(".food-entry .entry-actions-toggle").first
    menu = snacks.locator(".food-entry .entry-actions-menu").first
    nav_top = page.locator(".tab-nav").evaluate("n => n.getBoundingClientRect().top")
    # Park "…" just above the tab bar.
    toggle.evaluate("(n, navTop) => { const r = n.getBoundingClientRect(); window.scrollBy(0, r.bottom - (navTop - 24)); }", nav_top)
    t = toggle.evaluate(RECT)
    assert nav_top - 80 <= t["vbottom"] <= nav_top, (t, nav_top)
    dinner_before = page.locator('.meal-group[data-meal-key="Dinner"] > summary').evaluate(RECT)
    toggle.dispatch_event("click")
    expect(menu).to_be_visible()
    expect(menu).to_have_class(re.compile("opens-up"))
    box = menu.evaluate(RECT)
    assert box["vbottom"] <= t["vtop"] + 0.5 and box["vbottom"] <= nav_top, (box, t)
    assert box["vtop"] >= 0, box
    assert abs(page.locator('.meal-group[data-meal-key="Dinner"] > summary').evaluate(RECT)["top"] - dinner_before["top"]) <= 0.5
    hit = menu.locator("[data-action=edit-nutrition-entry]").evaluate(
        "n => { const r = n.getBoundingClientRect(); return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === n; }")
    assert hit
    page.screenshot(path=str(evidence_dir / "s48-diary-menu-430-up.png"))
    assert not errors


@pytest.mark.parametrize("size,keyboard", [((430, 932), 336), ((375, 667), 260)])
def test_first_tap_on_a_result_row_works_with_the_keyboard_up(fullpage, size, keyboard):  # noqa: F811
    page, _client, _calls, errors = fullpage
    width, height = size
    page.set_viewport_size({"width": width, "height": height})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    page.click("#open-food-search")
    search = page.locator("#food-search-input")
    search.fill("Synthetic acceptance 390")
    expect(page.locator("#food-search-results .food-result").filter(has_text="Synthetic acceptance 390").first).to_be_visible()
    # Tap the top row: ranking (meal slot, usual foods) varies with the clock,
    # so a named row can sit under the keyboard on a short phone.
    row = page.locator("#food-search-results .food-result").first
    expect(row).to_be_visible()
    search.focus()
    page.evaluate(KEYBOARD, [height - keyboard, 0])
    expect(page.locator("body")).to_have_class(re.compile("software-keyboard-open"))
    page.evaluate(TAP_PROBE, "#food-search-results .food-result")
    tap(page, row)
    log = page.evaluate("window.__s48tap")
    order = [item["type"] for item in log]
    # The real iOS order: the field blurs between the finger going down and the click.
    assert order.index("pointerdown") < order.index("focusout") < order.index("pointerup") < order.index("click"), order
    down = next(item for item in log if item["type"] == "pointerdown")
    click = next(item for item in log if item["type"] == "click")
    assert click["box"] == down["box"], (down, click)
    assert click["keyboard"] and click["target"] == "target", click
    # One tap opened Review food.
    expect(page.locator("#food-review-modal")).to_be_visible()
    assert not errors


@pytest.mark.parametrize("size,keyboard", [((430, 932), 336), ((375, 667), 260)])
def test_first_tap_on_review_add_works_with_the_keyboard_up(fullpage, size, keyboard):  # noqa: F811
    page, _client, _calls, errors = fullpage
    width, height = size
    page.set_viewport_size({"width": width, "height": height})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    open_local_catalog_review(page)
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    quantity = page.locator("#review-quantity")
    quantity.focus()
    page.evaluate(KEYBOARD, [height - keyboard, 0])
    expect(page.locator("body")).to_have_class(re.compile("software-keyboard-open"))
    add = page.locator("#review-add-button")
    expect(add).to_be_enabled()
    page.evaluate(TAP_PROBE, "#review-add-button")
    tap(page, add)
    log = page.evaluate("window.__s48tap")
    down = next(item for item in log if item["type"] == "pointerdown")
    click = next((item for item in log if item["type"] == "click"), None)
    assert click and click["box"] == down["box"] and click["target"] == "target", (down, click, log)
    # One tap added the food: one write, and the sheet closed.
    expect(page.locator("#food-review-modal")).to_be_hidden()
    assert len(writes) == 1 and writes[0].endswith("/api/nutrition/2026-10-14/batch"), writes
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_keyboard_layout_holds_between_fields_and_clears_when_the_keyboard_closes(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": 430, "height": 932})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    open_local_catalog_review(page)
    page.locator("#review-quantity").focus()
    page.evaluate(KEYBOARD, [596, 0])
    body = page.locator("body")
    expect(body).to_have_class(re.compile("software-keyboard-open"))
    # Field to field: the class is never dropped, not even for a frame.
    page.evaluate("""() => { window.__s48drops = 0; new MutationObserver(() => {
      if (!document.body.classList.contains('software-keyboard-open')) window.__s48drops += 1; })
      .observe(document.body, {attributes: true, attributeFilter: ['class']}); }""")
    page.evaluate("() => { document.querySelector('#review-notes-details').open = true; }")
    page.locator("#review-notes-input").focus()
    page.locator("#review-quantity").focus()
    page.wait_for_timeout(800)
    assert page.evaluate("window.__s48drops") == 0
    expect(body).to_have_class(re.compile("software-keyboard-open"))
    # The keyboard closes (✓ / swipe): the viewport grows back and it clears.
    page.evaluate("() => document.activeElement.blur()")
    expect(body).to_have_class(re.compile("software-keyboard-open"))
    page.evaluate(KEYBOARD, [932, 0])
    expect(body).not_to_have_class(re.compile("software-keyboard-open"))
    # Blur with no viewport change at all (no resize ever comes): it settles off.
    page.locator("#review-quantity").focus()
    page.evaluate(KEYBOARD, [596, 0])
    expect(body).to_have_class(re.compile("software-keyboard-open"))
    page.evaluate("() => document.activeElement.blur()")
    expect(body).not_to_have_class(re.compile("software-keyboard-open"), timeout=2000)
    # pagehide clears it at once.
    page.locator("#review-quantity").focus()
    page.evaluate("() => window.visualViewport.dispatchEvent(new Event('resize'))")
    expect(body).to_have_class(re.compile("software-keyboard-open"))
    page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pagehide'))")
    expect(body).not_to_have_class(re.compile("software-keyboard-open"))
    assert not errors
