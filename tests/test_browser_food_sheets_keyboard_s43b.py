"""S43B: Add food and Review food fit above the iPhone keyboard (synthetic fixtures only).

iOS Safari does not shrink the layout viewport when the software keyboard
opens; only `window.visualViewport` shrinks. Chromium cannot open that
keyboard, so these cases simulate it the same way: the visual viewport's
height (and pan offset) is overridden on the instance and its `resize` event
is fired, with a keyboard field focused. Under that keyboard every
`.s6-sheet` must fit the visual viewport: header at the top, the sheet body is
the only scroll container and ends at the keyboard, the footer sits on it.
"""
import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_seeded_date,
)
from test_browser_nutrition_review_disclosure import open_local_catalog_review

KEYBOARD = """([height, top]) => { const vv = window.visualViewport;
  Object.defineProperty(vv, 'height', {configurable: true, get: () => height});
  Object.defineProperty(vv, 'offsetTop', {configurable: true, get: () => top});
  vv.dispatchEvent(new Event('resize')); }"""

GEOMETRY = """([sel, bodySel, footSel]) => { const root = document.querySelector(sel), panel = root.firstElementChild;
  const box = n => { if (!n) return null; const r = n.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, height: r.height}; };
  const body = panel.querySelector(bodySel), s = getComputedStyle(body), doc = document.scrollingElement;
  return {panel: box(panel), head: box(panel.querySelector('.food-sheet-header')), body: box(body), foot: box(footSel && panel.querySelector(footSel)),
          bodyScrolls: ['auto', 'scroll'].includes(s.overflowY) && body.scrollHeight > body.clientHeight + 1,
          docScrolls: doc.scrollHeight > window.innerHeight + 1 && getComputedStyle(document.body).overflowY !== 'hidden'}; }"""

ROWS = [{"id": 900 + i, "name": f"Synthetic apple {i}", "brand": "Synthetic orchard", "source": "user",
         "calories_kcal": 52 + i, "is_favorite": i == 0} for i in range(12)]


def shoot(page, path, top, bottom):
    """Evidence only: paint a grey block where the keyboard would be, then remove it."""
    page.evaluate("""([top, bottom]) => { const k = document.createElement('div'); k.id = 's43b-keyboard';
      k.style.cssText = `position:fixed;left:0;right:0;top:${bottom}px;bottom:0;background:#c8ccd2;z-index:2147483647;pointer-events:none`;
      document.body.append(k); }""", [top, bottom])
    page.screenshot(path=path)
    page.evaluate("() => document.querySelector('#s43b-keyboard').remove()")


def inside(rect, top, bottom):
    return rect is not None and rect["top"] >= top - 1 and rect["bottom"] <= bottom + 1


@pytest.mark.parametrize("size,keyboard", [((430, 932), 336), ((375, 667), 260)])
def test_add_food_results_sit_above_the_keyboard(fullpage, size, keyboard, evidence_dir):  # noqa: F811
    page, _client, _calls, errors = fullpage
    width, height = size
    page.set_viewport_size({"width": width, "height": height})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    page.click("#open-food-search")
    search = page.locator("#food-search-input")
    search.fill("Apple")
    page.evaluate("""rows => { clearTimeout(foodSearchTimer); finderSearchGuard.invalidate(); renderFoodResults(rows); updateUsdaFallback('Apple'); }""", ROWS)
    search.focus()
    visible = height - keyboard
    page.evaluate(KEYBOARD, [visible, 0])
    expect(page.locator("body")).to_have_class(__import__("re").compile("software-keyboard-open"))
    shoot(page, str(evidence_dir / f"s43b-add-food-keyboard-{width}.png"), 0, visible)
    geo = page.evaluate(GEOMETRY, ["#food-finder-modal", "#finder-search-mode", None])
    # The sheet fits the visual viewport: header at the top, body ends at the keyboard.
    assert inside(geo["panel"], 0, visible) and geo["head"]["top"] <= 1, geo
    assert inside(geo["body"], geo["head"]["bottom"], visible), geo
    assert geo["bodyScrolls"] and not geo["docScrolls"], geo
    first = page.locator("#food-search-results .food-result-row").first.evaluate(
        "n => { const r = n.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, height: r.height}; }")
    assert inside(first, 0, visible), (first, geo)
    # "For meal" stays; the empty-state hint does not show over a typed query.
    assert inside(page.locator("#finder-meal").evaluate("n => n.getBoundingClientRect().toJSON()"), 0, visible)
    assert inside(search.evaluate("n => n.getBoundingClientRect().toJSON()"), 0, visible)
    expect(page.locator("#finder-search-mode > .finder-hint")).to_be_hidden()
    expect(page.locator("#usda-search-btn")).to_be_visible()
    # The results list scrolls with the keyboard open, inside the sheet.
    last = page.evaluate("""() => { const body = document.querySelector('#finder-search-mode'); body.scrollTop = body.scrollHeight;
      const rows = document.querySelectorAll('#food-search-results .food-result-row');
      return rows[rows.length - 1].getBoundingClientRect().toJSON(); }""")
    assert inside(last, 0, visible) and page.evaluate("document.scrollingElement.scrollTop") == 0, last

    # Keyboard closed again: the approved layout comes back unchanged.
    page.evaluate("() => { document.querySelector('#finder-search-mode').scrollTop = 0; }")
    page.evaluate(KEYBOARD, [height, 0])
    page.evaluate("() => document.activeElement.blur()")
    expect(page.locator("body")).not_to_have_class(__import__("re").compile("software-keyboard-open"))
    closed = page.evaluate(GEOMETRY, ["#food-finder-modal", "#finder-search-mode", None])
    assert abs(closed["panel"]["bottom"] - height) <= 1, closed
    # With the query cleared the hint is back for the empty search.
    search.fill("")
    expect(page.locator("#finder-search-mode > .finder-hint")).to_be_visible()
    assert not errors


@pytest.mark.parametrize("size,keyboard,pan", [((430, 932), 336, 0), ((430, 932), 336, 120), ((375, 667), 260, 0)])
def test_review_food_add_stays_above_the_keyboard(fullpage, size, keyboard, pan, evidence_dir):  # noqa: F811
    page, _client, _calls, errors = fullpage
    width, height = size
    page.set_viewport_size({"width": width, "height": height})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    open_local_catalog_review(page)
    quantity = page.locator("#review-quantity")
    quantity.focus()
    visible = height - keyboard
    page.evaluate(KEYBOARD, [visible, pan])
    expect(page.locator("body")).to_have_class(__import__("re").compile("software-keyboard-open"))
    shoot(page, str(evidence_dir / f"s43b-review-food-keyboard-{width}-pan{pan}.png"), pan, pan + visible)
    geo = page.evaluate(GEOMETRY, ["#food-review-modal", ".review-body", ".review-commit-bar"])
    top, bottom = pan, pan + visible
    assert inside(geo["panel"], top, bottom) and abs(geo["head"]["top"] - top) <= 1, geo
    # Footer directly above the keyboard; the body scrolls between header and footer.
    assert inside(geo["foot"], top, bottom) and abs(geo["foot"]["bottom"] - bottom) <= 1, geo
    assert inside(geo["body"], geo["head"]["bottom"], geo["foot"]["top"]), geo
    assert geo["bodyScrolls"] and not geo["docScrolls"], geo
    add = page.locator("#review-add-button").evaluate("n => n.getBoundingClientRect().toJSON()")
    amount = quantity.evaluate("n => n.getBoundingClientRect().toJSON()")
    assert inside(add, top, bottom), (add, geo)
    assert inside(amount, geo["body"]["top"], geo["body"]["bottom"]), (amount, geo)
    expect(quantity).to_be_focused()

    # Keyboard closed: the footer goes back to the bottom of the screen.
    page.evaluate(KEYBOARD, [height, 0])
    page.evaluate("() => document.activeElement.blur()")
    closed = page.evaluate(GEOMETRY, ["#food-review-modal", ".review-body", ".review-commit-bar"])
    assert abs(closed["panel"]["bottom"] - height) <= 1 and abs(closed["foot"]["bottom"] - height) <= 1, closed
    assert not errors
