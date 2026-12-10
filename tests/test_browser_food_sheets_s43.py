"""S43 sheets, part 1 (spec §2.10, §2.5, §2.2, §2.11, §2.12): synthetic fixtures only.

One sheet shell for every `.s6-sheet` (--surface over --scrim, --radius-sheet
corners, top only on the phone, no shadow, a 56px header with a 44px SVG close
icon); Add food on the segmented control, form fields, list rows, skeleton and
empty state; Review food with label-above fields, quiet units and a footer
whose primary is last and widest.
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

TOKEN = """name => { const n = document.createElement('i'); n.style.background = `var(${name})`;
  document.body.append(n); const value = getComputedStyle(n).backgroundColor; n.remove(); return value; }"""

SHELL = """sel => { const root = document.querySelector(sel), panel = root.firstElementChild;
  const head = panel.querySelector('.food-sheet-header, .modal-head, .purchase-review-header');
  const close = head.querySelector('button'), svg = close.querySelector('svg'), title = head.querySelector('h2');
  const p = getComputedStyle(panel), c = close.getBoundingClientRect(), s = svg && getComputedStyle(svg);
  return { scrim: getComputedStyle(root).backgroundColor, surface: p.backgroundColor, shadow: p.boxShadow,
    radii: [p.borderTopLeftRadius, p.borderTopRightRadius, p.borderBottomLeftRadius, p.borderBottomRightRadius],
    head: head.getBoundingClientRect().height, closeBox: [c.width, c.height, c.left - head.getBoundingClientRect().left],
    closeText: close.textContent.trim(), svg: s && [s.width, s.height, s.strokeWidth, s.fill],
    title: parseFloat(getComputedStyle(title).fontSize), titleCentre: Math.abs((title.getBoundingClientRect().left + title.getBoundingClientRect().right) / 2 - (panel.getBoundingClientRect().left + panel.getBoundingClientRect().right) / 2),
    body: parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--fs-body')) }; }"""


def check_shell(page, selector, phone):
    shell = page.evaluate(SHELL, selector)
    assert shell["scrim"] == page.evaluate(TOKEN, "--scrim"), shell
    assert shell["surface"] == page.evaluate(TOKEN, "--surface"), shell
    assert shell["shadow"] == "none", shell
    assert shell["radii"][:2] == ["28px", "28px"], shell
    assert shell["radii"][2:] == (["0px", "0px"] if phone else ["28px", "28px"]), shell
    assert 55.5 <= shell["head"] <= 57, shell
    assert shell["closeBox"][0] >= 44 and shell["closeBox"][1] >= 44 and shell["closeBox"][2] <= 16, shell
    assert shell["closeText"] == "" and shell["svg"] == ["22px", "22px", "1.75px", "none"], shell
    assert shell["title"] == shell["body"] and shell["titleCentre"] <= 2, shell


@pytest.mark.parametrize("width", [430, 1440])
def test_every_sheet_wears_one_shell(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    phone = width < 1024
    page.set_viewport_size({"width": width, "height": 932 if phone else 900})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    page.click("#open-food-search")
    check_shell(page, "#food-finder-modal", phone)
    page.click("#close-food-finder")
    open_local_catalog_review(page)
    check_shell(page, "#food-review-modal", phone)
    page.click("#close-food-review")
    if page.locator("#food-finder-modal").is_visible():
        page.click("#close-food-finder")
    page.click("[data-target=overview-panel]")
    for opener, sheet, close in (("#open-readiness", "#readiness-sheet", "#close-readiness"),
                                 ("#today-log-sleep", "#sleep-sheet", "#close-sleep"),
                                 ("#today-log-weigh", "#weight-sheet", "#close-weight-sheet")):
        page.click(opener)
        expect(page.locator(sheet)).to_be_visible()
        check_shell(page, sheet, phone)
        page.click(close)
        expect(page.locator(sheet)).to_be_hidden()
    if not phone:
        box = page.evaluate("() => { const r = document.querySelector('#food-finder-modal').firstElementChild; return r.getBoundingClientRect().width; }")
        assert box <= 560
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_add_food_segmented_fields_rows_and_states(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    # §2.12 loading: the first list of the page session is skeleton rows.
    held = []
    page.route("**/api/foods/search*", lambda route: held.append(route))
    page.click("#open-food-search")
    expect(page.locator("#food-search-results .skeleton-row")).to_have_count(3)
    # The status sentence is for a screen reader only; nothing painted says "Loading".
    expect(page.locator("#food-search-results [role=status] > .sr-only")).to_have_count(1)
    expect(page.locator("#food-search-results [role=status] > :not(.sr-only):not(.skeleton-row)")).to_have_count(0)
    page.unroute("**/api/foods/search*")
    for route in held:
        try:
            route.fulfill(json={"foods": []})
        except Exception:  # an earlier fixture handler may already own it
            pass
    page.click("#close-food-finder")
    page.click("#open-food-search")

    seg = page.evaluate("""() => { const t = document.querySelector('#finder-mode-tabs'), a = t.querySelector('.active');
      return {track: getComputedStyle(t).backgroundColor, chip: getComputedStyle(a).backgroundColor, ink: getComputedStyle(a).color,
              weight: getComputedStyle(a).fontWeight, h: a.getBoundingClientRect().height}; }""")
    assert seg["track"] == page.evaluate(TOKEN, "--surface-3"), seg
    assert seg["chip"] == page.evaluate(TOKEN, "--surface") and seg["ink"] == page.evaluate(TOKEN, "--ink"), seg
    assert seg["weight"] == "600" and seg["h"] >= 44, seg

    fields = page.evaluate("""() => { const wrap = document.querySelector('.food-search-wrap'), meal = document.querySelector('#finder-meal');
      const label = meal.closest('label'), w = getComputedStyle(wrap), m = getComputedStyle(meal);
      return {wrap: [wrap.getBoundingClientRect().height, w.borderTopWidth, w.borderRadius, !!wrap.querySelector('svg')],
              meal: [meal.getBoundingClientRect().height, m.borderTopWidth, m.borderRadius, parseFloat(m.fontSize)],
              labelAbove: label.getBoundingClientRect().top + 4 < meal.getBoundingClientRect().top,
              mealLeft: Math.abs(label.getBoundingClientRect().left - meal.getBoundingClientRect().left)}; }""")
    assert fields["wrap"][0] >= 48 and fields["wrap"][1:] == ["1px", "10px", True], fields
    assert fields["meal"][0] >= 48 and fields["meal"][1:3] == ["1px", "10px"] and fields["meal"][3] >= 16, fields
    assert fields["labelAbove"] and fields["mealLeft"] <= 1, fields

    page.evaluate("""() => { clearTimeout(foodSearchTimer); finderSearchGuard.invalidate(); renderFoodResults([
      {id: 901, name: 'Synthetic oats', brand: 'Synthetic mill', source: 'user', calories_kcal: 379, is_favorite: true},
      {id: 902, name: 'Synthetic rice', brand: '', source: 'user', calories_kcal: 130, is_favorite: false, last_quantity: 150, last_unit: 'g'}]); }""")
    rows = page.evaluate("""() => [...document.querySelectorAll('#food-search-results .food-result-row')].map(row => {
      const star = row.querySelector('.favorite-toggle'), b = star.getBoundingClientRect(), r = row.getBoundingClientRect();
      return {title: row.querySelector('.food-result-main').innerText, sub: row.querySelector('.food-result-sub').innerText,
              value: row.querySelector('.food-result-value').innerText.replace(/\\s+/g, ' '), star: [b.width, b.height],
              glyph: star.textContent.trim(), fill: getComputedStyle(star.querySelector('svg')).fill, height: r.height,
              unit: getComputedStyle(row.querySelector('.food-result-value .unit')).color}; })""")
    assert [r["title"] for r in rows] == ["Synthetic oats", "Synthetic rice"], rows
    assert rows[0]["sub"] == "Synthetic mill" and rows[1]["sub"] == "Usually 150 g", rows
    assert rows[0]["value"].startswith("379 kcal") and "per 100 g" in rows[0]["value"], rows
    for row in rows:
        assert row["star"][0] >= 44 and row["star"][1] >= 44 and row["glyph"] == "" and row["height"] >= 60, row
        assert row["unit"] == page.evaluate(TOKEN, "--ink-2"), row
    assert rows[0]["fill"] != "none" and rows[1]["fill"] == "none", rows
    expect(page.locator("#food-search-results h3").first).to_have_text("Favourites")
    # Group headers sit outside the rows, and "Saved meals" is a plain row.
    saved = page.locator("[data-finder-saved-meals]").evaluate("""n => { const s = getComputedStyle(n);
      return [n.getBoundingClientRect().height, s.borderTopWidth, s.backgroundColor, n.closest('.finder-shortcuts') !== null]; }""")
    assert saved[0] >= 56 and saved[1] == "0px" and saved[2] == "rgba(0, 0, 0, 0)" and saved[3], saved

    # §2.12 empty: one line and one action, routed by the sheet's own click owner.
    page.evaluate("() => renderFoodResults([])")
    empty = page.locator("#food-search-results .food-results-empty")
    expect(empty.locator("p")).to_have_text("No saved foods yet. Scan a barcode or add one manually.")
    expect(empty.locator("button")).to_have_count(1)
    empty.locator("button").click()
    expect(page.locator("#review-name-input")).to_be_visible()
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_review_food_fields_totals_and_footer(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    page.click("[data-target=nutrition-panel]"); select_seeded_date(page)
    open_local_catalog_review(page)
    expect(page.locator("#review-totals .unit").first).to_be_visible()
    review = page.evaluate("""() => { const q = document.querySelector('#review-quantity'), label = q.closest('label');
      const s = getComputedStyle(q), add = document.querySelector('#review-add-button'), list = document.querySelector('#review-queue-button');
      const a = add.getBoundingClientRect(), l = list.getBoundingClientRect(), unit = document.querySelector('#review-totals .unit');
      const edit = document.querySelector('#review-edit-food');
      return {field: [q.getBoundingClientRect().height, s.borderTopWidth, s.borderRadius, parseFloat(s.fontSize)],
              labelAbove: label.getBoundingClientRect().top + 4 < q.getBoundingClientRect().top,
              listVisible: list.checkVisibility(), listLeft: l.right <= a.left, addWider: a.width > l.width,
              sameRow: Math.abs(a.top - l.top) <= 1, addTall: a.height >= 52, listBorder: getComputedStyle(list).borderTopWidth,
              unit: getComputedStyle(unit).color, unitWeight: getComputedStyle(unit).fontWeight,
              edit: [edit.textContent.trim(), !!edit.querySelector('svg')]}; }""")
    assert review["field"][0] >= 48 and review["field"][1:3] == ["1px", "10px"] and review["field"][3] >= 16, review
    assert review["labelAbove"], review
    assert review["listVisible"] and review["listLeft"] and review["addWider"] and review["sameRow"], review
    assert review["addTall"] and review["listBorder"] == "1px", review
    assert review["unit"] == page.evaluate(TOKEN, "--ink-2") and review["unitWeight"] == "400", review
    assert review["edit"] == ["Edit food", True], review
    # The facts and the note stay behind their disclosure rows.
    expect(page.locator("#review-catalog-details")).not_to_have_attribute("open", "")
    expect(page.locator("#review-per100")).to_be_hidden()
    assert not errors
