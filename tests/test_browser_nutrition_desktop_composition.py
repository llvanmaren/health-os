"""Authenticated responsive Nutrition composition against synthetic HTTP handlers."""

import json
import os
import hashlib
import subprocess
from pathlib import Path

import pytest
from playwright.sync_api import expect

import test_browser_personal_food_first_use as native
from app.main import app
from test_personal_foods import lane as base_lane
from tests.browser_bounds import bounded

SEEDED_DATE = "2026-10-14"


def select_seeded_date(page):
    select_date(page, SEEDED_DATE)


def select_date(page, date):
    picker = page.locator("#nutrition-day-picker")
    if picker.count() and not picker.evaluate("node => node.open"):
        picker.locator(":scope > summary").click()
    page.fill("#nutrition-date", date)
    page.locator("#nutrition-date").dispatch_event("change")
    expect(page.locator("#nutrition-date")).to_have_value(date)
    if picker.count() and picker.evaluate("node => node.open"):
        picker.locator(":scope > summary").click()


@pytest.fixture
def evidence_dir(tmp_path, monkeypatch):
    evidence = Path(os.environ.get("NUTRITION_REPAIR_EVIDENCE", tmp_path / "nutrition-desktop"))
    evidence.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(native, "EVIDENCE", evidence)
    return evidence


@pytest.fixture
def lane(tmp_path, monkeypatch):
    generator = base_lane.__wrapped__(tmp_path, monkeypatch)
    client, headers = next(generator)
    entries = [
        ("Breakfast", "Known zero mineral water", dict(calories_kcal=0, protein_g=0, carbs_g=0, fat_g=0)),
        ("Lunch", "Unknown nutrient garden bowl", dict(calories_kcal=420, protein_g=18, carbs_g=None, fat_g=None)),
        ("Dinner", "Partial nutrient tofu and vegetables", dict(calories_kcal=610, protein_g=36, carbs_g=72, fat_g=20)),
        ("Snacks", "Extraordinarily long synthetic almond blueberry oat snack with cacao nibs and pumpkin seeds", dict(calories_kcal=260, protein_g=11, carbs_g=29, fat_g=12)),
        ("Breakfast", "Synthetic acceptance 390", dict(calories_kcal=100, protein_g=10, carbs_g=10, fat_g=2)),
    ]
    for meal, name, nutrients in entries:
        response = client.post(
            "/api/nutrition/2026-10-14/log-food",
            headers=headers,
            json={
                "meal": meal,
                "quantity": 100,
                "unit": "g",
                "food": {
                    "name": name,
                    "serving_quantity_g": 100,
                    "serving_label": "100 g",
                    **nutrients,
                },
            },
        )
        assert response.status_code == 200, response.text
    state_entries = [
        ("2026-10-13", "Complete nutrient fixture", dict(calories_kcal=500, protein_g=30, carbs_g=55, fat_g=18,
                                                          fiber_g=8, sugar_g=6, saturated_fat_g=3, sodium_mg=420)),
        ("2026-10-12", "Unknown nutrient fixture", dict(calories_kcal=None, protein_g=None, carbs_g=None, fat_g=None)),
        ("2026-10-11", "All-zero nutrient fixture", dict(calories_kcal=0, protein_g=0, carbs_g=0, fat_g=0,
                                                          fiber_g=0, sugar_g=0, saturated_fat_g=0, sodium_mg=0)),
    ]
    for date, name, nutrients in state_entries:
        response = client.post(
            f"/api/nutrition/{date}/log-food",
            headers=headers,
            json={"meal": "Lunch", "quantity": 100, "unit": "g", "food": {
                "name": name, "serving_quantity_g": 100, "serving_label": "100 g", **nutrients,
            }},
        )
        assert response.status_code == 200, response.text
    try:
        yield client, headers
    finally:
        try:
            next(generator)
        except StopIteration:
            pass


@pytest.fixture
def fullpage(lane, monkeypatch, request, evidence_dir):
    generator = native.fullpage.__wrapped__(lane, monkeypatch, request)
    try:
        state = next(generator)
        page = state[0]
        select_seeded_date(page)
        yield state
    finally:
        generator.close()


def geometry(page):
    return page.evaluate(
        """() => {
          const box = selector => {
            const e = document.querySelector(selector), r = e.getBoundingClientRect();
            return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height,
              hidden:e.hidden,display:getComputedStyle(e).display};
          };
          const text = [...document.querySelectorAll(
            '#nutrition-panel:not(.hidden) .nutrition-date-picker, #open-food-search, '
            + '#nutrition-dashboard strong, #nutrition-diary .meal-group > summary, '
            + '#nutrition-diary .food-entry strong, #nutrition-diary .nutrient-details > summary, '
            + '#nutrition-diary .mini-actions button'
          )].filter(e => e.getClientRects().length).map(e => {
            const owner=e.getBoundingClientRect(), range=document.createRange();
            range.selectNodeContents(e);
            return {label:e.innerText.trim(), owner:{left:owner.left,right:owner.right,top:owner.top,bottom:owner.bottom},
              ranges:[...range.getClientRects()].filter(r=>r.width&&r.height)
                .map(r=>({left:r.left,right:r.right,top:r.top,bottom:r.bottom}))};
          });
          return {viewport:innerWidth,scroll:document.documentElement.scrollWidth,
            shell:box('.shell'), hero:box('#app-card > .page-header'), panel:box('#nutrition-panel'), nav:box('#app-card > .tab-nav'),
            primary:box('.nutrition-primary-card'), diary:box('.nutrition-diary-card'),
            workspace:box('#nutrition-panel > .nutrition-workspace'), secondary:box('.nutrition-secondary-tools'),
            hydration:box('#nutrition-hydration-status'), text};
        }"""
    )


def assert_text_contained(layout):
    for item in layout["text"]:
        owner = item["owner"]
        for rect in item["ranges"]:
            assert owner["left"] - 1 <= rect["left"] <= rect["right"] <= owner["right"] + 1, item
            assert owner["top"] - 1 <= rect["top"] <= rect["bottom"] <= owner["bottom"] + 1, item


FLUID_FLOW_SELECTORS = {
    # S39: the day's numbers are the summary shared with Today.
    "calories": "#nutrition-dashboard .today-energy",
    "macros": "#nutrition-dashboard .today-macro-bars",
    "protein": "#nutrition-dashboard .today-macro:first-child",
    "uncertainty": ".nutrition-uncertainty",
    "primary": ".nutrition-primary-card",
    "workspace": ".nutrition-workspace",
    "diary_card": ".nutrition-diary-card",
    "diary": "#nutrition-diary",
    "secondary": ".nutrition-secondary-tools",
    "heading": "#nutrition-selected-heading",
    "add": "#open-food-search",
    "date": "#nutrition-date",
    "nav": "#app-card > .tab-nav",
    # Keep the geometry receipt key while measuring the approved replacement header.
    "hero": "#app-card > .page-header",
    "dashboard": "#nutrition-panel #nutrition-dashboard",
    "details_panel": "#nutrition-panel #nutrition-dashboard > .dashboard-knowledge",
    "details": ".nutrition-day-details",
    "details_summary": ".nutrition-day-details > summary",
}


def fluid_flow_geometry(page):
    return page.evaluate(
        """selectors => {
          const rect = node => { const r = node.getBoundingClientRect(); return {
            x:r.x, y:r.y, width:r.width, height:r.height, top:r.top, right:r.right,
            bottom:r.bottom, left:r.left, documentTop:r.top + scrollY
          }; };
          const boxes = Object.fromEntries(Object.entries(selectors).map(([name, selector]) => {
            const node = document.querySelector(selector);
            return [name, node ? rect(node) : null];
          }));
          const wrapper = document.querySelector(selectors.details_panel);
          const summary = document.querySelector(selectors.details_summary);
          const wrapperStyle = getComputedStyle(wrapper);
          const summaryStyle = getComputedStyle(summary);
          return {
            boxes, scroll:{x:scrollX,y:scrollY},
            document:{width:document.documentElement.scrollWidth,height:document.documentElement.scrollHeight},
            rows:getComputedStyle(document.querySelector('#nutrition-dashboard')).gridTemplateRows,
            wrapper:{clientHeight:wrapper.clientHeight,scrollHeight:wrapper.scrollHeight,scrollTop:wrapper.scrollTop,
              overflow:wrapperStyle.overflow,overflowY:wrapperStyle.overflowY,
              role:wrapper.getAttribute('role'),tabindex:wrapper.getAttribute('tabindex'),
              ariaLabel:wrapper.getAttribute('aria-label'),hasKeyHandler:typeof wrapper.onkeydown==='function'},
            summary:{position:summaryStyle.position, height:summary.getBoundingClientRect().height},
            active:{tag:document.activeElement?.tagName,id:document.activeElement?.id || null,
              disclosure:document.activeElement?.parentElement?.dataset.disclosureKey || null}
          };
        }""",
        FLUID_FLOW_SELECTORS,
    )


def warning_paint_receipt(page):
    return page.evaluate(
        """() => {
          const warning=document.querySelector('.nutrition-uncertainty');
          const panel=document.querySelector('#nutrition-dashboard > .dashboard-knowledge');
          if (!warning) return {present:false};
          const wr=warning.getBoundingClientRect(), pr=panel.getBoundingClientRect();
          const intersection={
            width:Math.max(0, Math.min(wr.right, pr.right)-Math.max(wr.left, pr.left)),
            height:Math.max(0, Math.min(wr.bottom, pr.bottom)-Math.max(wr.top, pr.top)),
          };
          intersection.area=intersection.width*intersection.height;
          const inset=Math.min(3, wr.width/4, wr.height/4);
          const points=[
            [wr.left+wr.width/2,wr.top+wr.height/2],
            [wr.left+inset,wr.top+inset],
            [wr.right-inset,wr.bottom-inset],
          ];
          const hits=points.map(([x,y]) => {
            const stack=document.elementsFromPoint(x,y);
            return {x,y,top:stack[0]?.className || stack[0]?.tagName || null,
              warningPainted:stack.some(node => node===warning || warning.contains(node)),
              panelAbove:stack.indexOf(panel) >= 0 && stack.indexOf(panel) < stack.indexOf(warning)};
          });
          const style=getComputedStyle(warning);
          return {present:true,text:warning.textContent.trim(),rect:{left:wr.left,top:wr.top,right:wr.right,bottom:wr.bottom,
              width:wr.width,height:wr.height},panel:{left:pr.left,top:pr.top,right:pr.right,bottom:pr.bottom},
            intersection,hits,visibility:style.visibility,display:style.display,opacity:Number(style.opacity),
            clientRects:warning.getClientRects().length};
        }"""
    )


def assert_warning_painted_and_hittable(page):
    page.locator(".nutrition-uncertainty").scroll_into_view_if_needed()
    receipt = warning_paint_receipt(page)
    assert receipt["present"], receipt
    assert receipt["text"] == "Some nutrition data is incomplete", receipt
    assert receipt["visibility"] == "visible" and receipt["display"] != "none", receipt
    assert receipt["opacity"] == 1 and receipt["clientRects"] > 0, receipt
    assert receipt["rect"]["width"] > 0 and receipt["rect"]["height"] > 0, receipt
    assert receipt["intersection"]["area"] == 0, receipt
    assert all(hit["warningPainted"] and not hit["panelAbove"] for hit in receipt["hits"]), json.dumps(receipt)
    page.evaluate("""() => {
      const warning=document.querySelector('.nutrition-uncertainty');
      warning.dataset.pointerHits='0';
      warning.addEventListener('pointerdown', () => warning.dataset.pointerHits=String(Number(warning.dataset.pointerHits)+1), {once:true});
    }""")
    box = page.locator(".nutrition-uncertainty").bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    assert page.locator(".nutrition-uncertainty").get_attribute("data-pointer-hits") == "1", receipt
    return receipt


def assert_fluid_flow(before, opened, closed):
    for state in (before, opened, closed):
        dashboard = state["boxes"]["dashboard"]
        panel = state["boxes"]["details_panel"]
        assert abs(panel["left"] - dashboard["left"]) <= 1, state
        assert abs(panel["right"] - dashboard["right"]) <= 1, state
    for name in ("calories", "macros", "protein", "uncertainty", "heading", "date", "nav", "hero"):
        if before["boxes"][name] is None:
            continue
        dimensions = ("x", "width", "height", "y" if name == "nav" else "documentTop")
        for dimension in dimensions:
            assert abs(opened["boxes"][name][dimension] - before["boxes"][name][dimension]) <= 1, (
                name, dimension, before["boxes"][name][dimension], opened["boxes"][name][dimension]
            )
    primary_growth = opened["boxes"]["primary"]["height"] - before["boxes"]["primary"]["height"]
    panel_growth = opened["boxes"]["details_panel"]["height"] - before["boxes"]["details_panel"]["height"]
    assert primary_growth > 100 and abs(primary_growth - panel_growth) <= 1, (before, opened)
    add_displacement = opened["boxes"]["add"]["documentTop"] - before["boxes"]["add"]["documentTop"]
    assert abs(add_displacement - primary_growth) <= 1, (add_displacement, primary_growth)
    # S39: the meals sit under the summary in the same column, so they move
    # down by exactly the details' growth; Library (the other column) stays.
    for name in ("diary_card", "diary"):
        displacement = opened["boxes"][name]["documentTop"] - before["boxes"][name]["documentTop"]
        assert abs(displacement - primary_growth) <= 1, (name, displacement, primary_growth)
    displacement = opened["boxes"]["secondary"]["documentTop"] - before["boxes"]["secondary"]["documentTop"]
    assert abs(displacement) <= 1, ("secondary", displacement)
    assert before["boxes"]["details_panel"]["height"] <= before["summary"]["height"] + 2, before
    for name in before["boxes"]:
        if before["boxes"][name] is None:
            continue
        dimensions = ("x", "width", "height", "y" if name == "nav" else "documentTop")
        for dimension in dimensions:
            assert abs(closed["boxes"][name][dimension] - before["boxes"][name][dimension]) <= 1, (
                name, dimension, before["boxes"][name][dimension], closed["boxes"][name][dimension]
            )


def assert_native_flow_surface(state):
    assert state["wrapper"]["overflow"] == "visible", state
    assert state["wrapper"]["overflowY"] == "visible", state
    assert state["wrapper"]["scrollHeight"] <= state["wrapper"]["clientHeight"] + 1, state
    assert state["wrapper"]["scrollTop"] == 0, state
    assert state["wrapper"]["role"] is None and state["wrapper"]["tabindex"] is None, state
    assert state["wrapper"]["ariaLabel"] is None and not state["wrapper"]["hasKeyHandler"], state
    assert state["summary"]["position"] == "static", state


def secondary_card_geometry(page):
    return page.evaluate(
        """() => [...document.querySelectorAll(
          '#nutrition-panel .nutrition-secondary-tools > .card:has(> details)'
        )].map(card => {
          const summary = card.querySelector(':scope > details > summary');
          const cardStyle = getComputedStyle(card);
          const summaryStyle = getComputedStyle(summary);
          const cardRect = card.getBoundingClientRect();
          const summaryRect = summary.getBoundingClientRect();
          return {
            detailsClass: card.querySelector(':scope > details').className,
            cardHeight: cardRect.height,
            cardPaddingTop: cardStyle.paddingTop,
            cardPaddingBottom: cardStyle.paddingBottom,
            summaryHeight: summaryRect.height,
            summaryPaddingTop: summaryStyle.paddingTop,
            summaryPaddingBottom: summaryStyle.paddingBottom,
            summaryFontSize: summaryStyle.fontSize
          };
        })"""
    )


def ultrawide_legibility_geometry(page):
    return page.evaluate(
        """() => {
          const probe = selector => {
            const node = document.querySelector(selector);
            const style = getComputedStyle(node), rect = node.getBoundingClientRect();
            return {fontSize: style.fontSize, height: rect.height};
          };
          const rows = [...document.querySelectorAll('#nutrition-diary .food-entry')];
          const spread = selector => {
            const lefts = rows.map(row => row.querySelector(selector).getBoundingClientRect().left);
            return Math.max(...lefts) - Math.min(...lefts);
          };
          return {
            viewport: innerWidth, scrollWidth: document.documentElement.scrollWidth,
            foodName: probe('#nutrition-diary .food-entry-content > strong'),
            serving: probe('#nutrition-diary .food-serving'),
            nutrientLabel: probe('#nutrition-diary .nutrient-label'),
            nutrientValue: probe('#nutrition-diary .nutrient-value'),
            mealSummary: probe('#nutrition-diary .meal-group > summary'),
            nutrientSummary: probe('#nutrition-diary .nutrient-details > summary'),
            action: probe('#nutrition-diary .mini-actions button'),
            addFood: probe('#open-food-search'),
            addFoodLabel: probe('#open-food-search .capture-label'),
            dateLabel: probe('#nutrition-panel .nutrition-date-picker'),
            dateInput: probe('#nutrition-date'),
            secondarySummary: probe('#nutrition-panel .nutrition-secondary-tools details > summary'),
            nutritionTab: probe('.tab-button[data-target="nutrition-panel"]'),
            nutrientLeftSpread: spread('.nutrient-compact'),
            actionLeftSpread: spread('.mini-actions')
          };
        }"""
    )


def arm_desktop_media_change(page, expected):
    page.evaluate(
        """expected => {
          const media = matchMedia('(min-width: 64rem)');
          window.__nutritionDesktopMediaChange = new Promise(resolve => {
            const changed = event => {
              if (event.matches !== expected) return;
              media.removeEventListener('change', changed);
              resolve();
            };
            media.addEventListener('change', changed);
          });
        }""",
        expected,
    )


def wait_for_desktop_media_change(page):
    page.evaluate(bounded("() => window.__nutritionDesktopMediaChange"))


def focused_geometry(page):
    return page.evaluate(
        """() => {
          const e = document.activeElement;
          const r = e.getBoundingClientRect();
          const nav = document.querySelector('#app-card > .tab-nav');
          const nr = nav.getBoundingClientRect();
          const ident = node => node ? ({
            tag: node.tagName, id: node.id, action: node.dataset.action || null,
            entryId: node.dataset.id || null, disclosureKey: node.parentElement?.dataset.disclosureKey || null,
            label: node.getAttribute('aria-label'), text: (node.innerText || '').trim().slice(0, 180)
          }) : null;
          const ancestors = [];
          for (let node = e.parentElement; node; node = node.parentElement) {
            const style = getComputedStyle(node);
            if (/(auto|scroll|hidden|clip)/.test(style.overflowY)) {
              const box = node.getBoundingClientRect();
              ancestors.push({tag: node.tagName, id: node.id, className: node.className,
                top: box.top, bottom: box.bottom, overflowY: style.overflowY,
                containsFullRect: box.top <= r.top && r.bottom <= box.bottom});
            }
          }
          const points = [
            [r.left + r.width / 4, r.top + r.height / 4],
            [r.right - r.width / 4, r.top + r.height / 4],
            [r.left + r.width / 4, r.bottom - r.height / 4],
            [r.right - r.width / 4, r.bottom - r.height / 4],
            [r.left + r.width / 2, r.top + r.height / 2]
          ].map(([x, y]) => {
            const hit = document.elementFromPoint(x, y);
            return {x, y, hit: ident(hit), owned: hit === e || e.contains(hit)};
          });
          return {
            active: ident(e), rect: {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height},
            viewport: {width:innerWidth,height:innerHeight}, scrollY,
            nav: {left:nr.left,right:nr.right,top:nr.top,bottom:nr.bottom,position:getComputedStyle(nav).position},
            focusVisible: e.matches(':focus-visible'),
            ancestors, points,
            scrollMarginBlockEnd: getComputedStyle(e).scrollMarginBlockEnd
          };
        }"""
    )


def assert_native_focus_clear(geometry):
    rect, viewport, nav = geometry["rect"], geometry["viewport"], geometry["nav"]
    assert geometry["focusVisible"], geometry
    assert 0 <= rect["left"] < rect["right"] <= viewport["width"], geometry
    assert -0.5 <= rect["top"] < rect["bottom"] <= viewport["height"] + 0.5, geometry
    assert all(item["containsFullRect"] for item in geometry["ancestors"]), geometry
    if nav["position"] == "fixed":
        assert rect["bottom"] <= viewport["height"], geometry
        if viewport["width"] >= 1024:
            assert rect["left"] >= nav["right"], geometry
        else:
            assert rect["bottom"] <= nav["top"], geometry
    misses = [point for point in geometry["points"] if not point["owned"]]
    assert not misses, misses


def open_nutrition_with_native_keyboard(page):
    for _ in range(80):  # phone Today has more tab stops before the bottom nav
        page.keyboard.press("Tab")
        active = page.evaluate(
            """() => ({target: document.activeElement?.dataset.target || null,
              text: (document.activeElement?.innerText || '').trim()})"""
        )
        if active["target"] == "nutrition-panel" and active["text"] == "Nutrition":
            page.keyboard.press("Enter")
            expect(page.locator("#nutrition-panel:not(.hidden)")).to_be_visible()
            select_seeded_date(page)
            return
    pytest.fail("native Tab did not reach the Nutrition navigation button")


def pin_browser_clock(page, iso_date, simulated_browser_date):
    page.add_init_script(
        f"""(() => {{
          const RealDate = Date;
          const fixedTime = RealDate.parse('{iso_date}T12:00:00');
          globalThis.__simulatedBrowserDate = '{simulated_browser_date}';
          class FixedDate extends RealDate {{
            constructor(...args) {{ super(...(args.length ? args : [fixedTime])); }}
            static now() {{ return fixedTime; }}
          }}
          globalThis.Date = FixedDate;
        }})()"""
    )


@pytest.mark.parametrize("width", [390])
def test_native_keyboard_keeps_nutrition_actions_clear(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    simulated_browser_date = os.environ.get("SIMULATED_BROWSER_DATE", SEEDED_DATE)
    pin_browser_clock(page, SEEDED_DATE, simulated_browser_date)
    cells = [
        (320, 844, False), (320, 844, True),
        (390, 844, False), (390, 844, True),
        (430, 844, False), (430, 844, True),
        (680, 844, False), (681, 844, False),
        (844, 390, False), (1440, 900, False),
    ]
    receipt = []
    exact_name = "Synthetic acceptance 390"

    for viewport_width, viewport_height, enlarged in cells:
        page.set_viewport_size({"width": viewport_width, "height": viewport_height})
        page.reload()
        assert page.evaluate("globalThis.__simulatedBrowserDate") == simulated_browser_date
        assert page.evaluate("new Date().toISOString().slice(0, 10)") == SEEDED_DATE
        if enlarged:
            page.evaluate("document.documentElement.style.setProperty('font-size', '200%', 'important')")
        open_nutrition_with_native_keyboard(page)
        expect(page.locator("#nutrition-date")).to_have_value(SEEDED_DATE)
        expect(page.locator("#nutrition-diary")).to_contain_text(exact_name)

        cell = {
            "width": viewport_width,
            "height": viewport_height,
            "enlarged": enlarged,
            "targets": [],
        }
        seen_actions = set()
        seen_entry_disclosure = False
        breakfast_opened = False

        for _ in range(160):
            page.keyboard.press("Tab")
            geometry = focused_geometry(page)
            active = geometry["active"]

            if active["tag"] == "SUMMARY" and active["disclosureKey"] == "meal:Breakfast":
                assert_native_focus_clear(geometry)
                cell["targets"].append(geometry)
                if not breakfast_opened:
                    if not page.locator('[data-disclosure-key="meal:Breakfast"]').evaluate("node => node.open"):
                        page.keyboard.press("Enter")
                    breakfast_opened = True
                continue

            # S26/B19: the three actions are behind one overflow toggle. It is
            # a real tab stop with the same clearance, and opening it is what
            # puts Edit / Duplicate / Delete into the keyboard order.
            if active["entryId"] == "5" and active["action"] == "entry-actions":
                assert active["label"] == f"Actions for {exact_name}", geometry
                assert_native_focus_clear(geometry)
                cell["targets"].append(geometry)
                if page.locator(
                    '#nutrition-diary [data-action="entry-actions"][data-id="5"]'
                ).get_attribute("aria-expanded") == "false":
                    page.keyboard.press("Enter")
                continue

            if active["entryId"] == "5" and active["action"] in {
                "edit-nutrition-entry", "repeat-nutrition-entry", "delete-nutrition-entry"
            }:
                assert active["label"] in {
                    f"Edit logged entry {exact_name}", f"Duplicate {exact_name}", f"Delete {exact_name}"
                }, geometry
                assert_native_focus_clear(geometry)
                seen_actions.add(active["action"])
                cell["targets"].append(geometry)

                if active["action"] == "edit-nutrition-entry":
                    page.keyboard.press("Tab")
                    page.keyboard.press("Shift+Tab")
                    reverse = focused_geometry(page)
                    assert reverse["active"]["action"] == "edit-nutrition-entry", reverse
                    assert reverse["active"]["entryId"] == "5", reverse
                    assert_native_focus_clear(reverse)
                    cell["targets"].append({"direction": "reverse", **reverse})

                if active["action"] == "edit-nutrition-entry" and viewport_width == 390 and not enlarged:
                    page.keyboard.press("Enter")
                    expect(page.locator("#entry-correction-modal")).to_be_visible()
                    assert page.locator("#entry-correction-name").evaluate("n=>n.firstChild.textContent") == exact_name
                    expect(page.locator("#entry-correction-name .s6-entry-summary")).to_have_text("100 g · 100 kcal · P 10 g · C 10 g · F 2 g")
                    page.keyboard.press("Escape")
                    expect(page.locator("#entry-correction-modal")).to_be_hidden()
                    returned = focused_geometry(page)
                    # S48 (declared re-point): choosing an action closes the
                    # ⋯ menu (the workout menu's rule), so the sheet hands
                    # focus back to the row's "…", not to the hidden Edit.
                    assert returned["active"]["action"] == "entry-actions", returned
                    assert returned["active"]["entryId"] == "5", returned
                    page.keyboard.press("Enter")
                    page.keyboard.press("Tab")
                    assert focused_geometry(page)["active"]["action"] == "edit-nutrition-entry"
                continue

            if active["tag"] == "SUMMARY" and active["disclosureKey"] == "meal:Breakfast:entry:5":
                assert_native_focus_clear(geometry)
                cell["targets"].append(geometry)
                page.keyboard.press("Enter")
                assert page.locator('[data-disclosure-key="meal:Breakfast:entry:5"]').get_attribute("open") is not None
                page.keyboard.press("Enter")
                assert page.locator('[data-disclosure-key="meal:Breakfast:entry:5"]').get_attribute("open") is None
                seen_entry_disclosure = True

            if len(seen_actions) == 3 and seen_entry_disclosure:
                break

        assert breakfast_opened, cell
        assert seen_actions == {
            "edit-nutrition-entry", "repeat-nutrition-entry", "delete-nutrition-entry"
        }, cell
        assert seen_entry_disclosure, cell
        receipt.append(cell)

    (evidence_dir / "nutrition-native-focus-clearance.json").write_text(json.dumps(receipt, indent=2))

    visual_receipt = []
    for capture_width, capture_height, theme in (
        (390, 844, "light"), (390, 844, "dark"),
        (844, 390, "light"),
        (1024, 900, "light"), (1280, 900, "light"),
        (1440, 900, "light"), (1440, 900, "dark"),
        (1920, 1080, "light"), (2560, 1200, "light"),
    ):
        page.set_viewport_size({"width": capture_width, "height": capture_height})
        page.emulate_media(color_scheme=theme)
        page.reload()
        assert page.evaluate("globalThis.__simulatedBrowserDate") == simulated_browser_date
        assert page.evaluate("new Date().toISOString().slice(0, 10)") == SEEDED_DATE
        open_nutrition_with_native_keyboard(page)
        expect(page.locator("#nutrition-date")).to_have_value(SEEDED_DATE)
        expect(page.locator("#nutrition-diary")).to_contain_text(exact_name)
        capture = page.evaluate(
            """() => {
              const rect = element => { const r = element.getBoundingClientRect();
                return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height}; };
              const panel = document.querySelector('#nutrition-panel');
              return {viewport:{width:innerWidth,height:innerHeight}, scrollWidth:document.documentElement.scrollWidth,
                panel:rect(panel), diary:rect(document.querySelector('.nutrition-diary-card')),
                stylesheets:[...document.styleSheets].map(sheet => sheet.href).filter(Boolean),
                actionScrollMargin:getComputedStyle(document.querySelector(
                  '#nutrition-diary [data-action="edit-nutrition-entry"][data-id="5"]')).scrollMarginBlock};
            }"""
        )
        capture.update({"theme": theme, "image": f"nutrition-{capture_width}x{capture_height}-{theme}.png"})
        visual_receipt.append(capture)
        page.screenshot(path=str(evidence_dir / capture["image"]))

    page.set_viewport_size({"width": 1440, "height": 900})
    page.emulate_media(color_scheme="light")
    page.reload()
    open_nutrition_with_native_keyboard(page)
    long_name = "Extraordinarily long synthetic almond blueberry oat snack with cacao nibs and pumpkin seeds"
    page.locator("#nutrition-diary .meal-group").filter(has_text=long_name).locator(":scope > summary").click()
    # S26/B19: Delete is reached through the entry's overflow toggle.
    page.get_by_role("button", name=f"Actions for {long_name}", exact=True).click()
    page.get_by_role("button", name=f"Delete {long_name}", exact=True).click()
    # S53 (declared re-point): Delete opens in its confirm state; no review step.
    page.locator("#entry-correction-save:not([disabled])").click()
    page.locator("#entry-correction-modal").wait_for(state="hidden")
    expect(page.locator("#nutrition-entry-recovery")).to_be_visible()
    recovery_image = "nutrition-1440x900-recovery-light.png"
    page.screenshot(path=str(evidence_dir / recovery_image))
    visual_receipt.append({"width": 1440, "height": 900, "theme": "light", "state": "recovery", "image": recovery_image})
    (evidence_dir / "visual-capture-metadata.json").write_text(json.dumps(visual_receipt, indent=2))
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_nutrition_uses_fluid_common_axis_workspace(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    select_date(page, "2026-10-14")
    expect(page.locator("#nutrition-diary")).to_contain_text("Known zero mineral water")
    first_meal = page.locator("#nutrition-diary .meal-group").first
    first_meal.locator(":scope > summary").click()
    first_meal.locator(".nutrient-details > summary").first.click()

    layouts = {}
    for viewport_width, viewport_height in (
        (320, 844), (390, 844), (768, 900), (1023, 900), (1024, 900),
        (1025, 900), (1279, 900), (1280, 900), (1281, 900), (1440, 900),
        (1920, 1080), (2560, 1200), (844, 390),
    ):
        page.set_viewport_size({"width": viewport_width, "height": viewport_height})
        layout = geometry(page)
        layouts[f"{viewport_width}x{viewport_height}"] = layout
        assert layout["scroll"] <= viewport_width, layout
        assert layout["hydration"]["hidden"] or layout["hydration"]["display"] == "none"
        assert_text_contained(layout)
        if viewport_width < 1024:
            assert layout["shell"]["width"] <= 760.5, layout
            assert abs(layout["primary"]["left"] - layout["diary"]["left"]) <= 1, layout
            assert layout["primary"]["bottom"] < layout["diary"]["top"], layout
        else:
            # Summary and diary share the same fluid desktop frame as the shell.
            # S34 (design sprint slice 2): the rail is 232px (208px in the
            # narrow desktop tier) and the page gutter is the 40px
            # --page-gutter (24px in the narrow tier). Ledger slice 1 had 240/48.
            sidebar = 208 if viewport_width <= 1250 else 232
            gutter = 24 if viewport_width <= 1250 else 40
            assert layout["nav"]["left"] == 0 and layout["nav"]["width"] == sidebar, layout
            assert layout["panel"]["left"] == pytest.approx(sidebar + gutter, abs=1), layout
            # S39: Today's composition -- summary and meals in the left
            # column, Library in the right, outer edges on the title row's.
            assert layout["primary"]["left"] == pytest.approx(layout["hero"]["left"], abs=1), layout
            assert layout["secondary"]["right"] == pytest.approx(layout["hero"]["right"], abs=1), layout
            assert layout["primary"]["right"] < layout["secondary"]["left"], layout
            assert abs(layout["diary"]["left"] - layout["primary"]["left"]) <= 1, layout
            assert abs(layout["diary"]["width"] - layout["primary"]["width"]) <= 2, layout
            assert layout["primary"]["bottom"] < layout["diary"]["top"], layout
            assert abs(layout["secondary"]["top"] - layout["primary"]["top"]) <= 1, layout

    assert layouts["1440x900"]["secondary"]["width"] >= layouts["1280x900"]["secondary"]["width"]
    assert layouts["1920x1080"]["panel"]["width"] > layouts["1440x900"]["panel"]["width"]
    # The 1440px content cap minus the two 40px --page-gutter insets (S34;
    # Ledger slice 1 had 48px gutters and 1344).
    assert layouts["2560x1200"]["panel"]["width"] == layouts["1920x1080"]["panel"]["width"] == 1360
    assert layouts["2560x1200"]["shell"]["width"] == layouts["1920x1080"]["shell"]["width"] == 1440

    page.set_viewport_size({"width": 1440, "height": 900})
    page.add_style_tag(content="html { font-size: 200% !important; }")
    enlarged = geometry(page)
    assert abs(enlarged["secondary"]["width"] / enlarged["diary"]["width"] - 5 / 7) < .01, enlarged
    assert enlarged["scroll"] <= enlarged["viewport"], enlarged
    assert_text_contained(enlarged)

    page.add_style_tag(content="html { font-size: 16px !important; }")
    for label in ("Today", "Workouts", "Trends", "Settings"):
        page.get_by_role("button", name=label, exact=True).click()
        if label == "Today":
            page.wait_for_timeout(1500)
            # Owner-approved Today desktop slice uses fluid common-axis gutters and
            # a task/context grid; Workouts is vertical/fluid, Trends/Settings compact.
            today_layouts = {}
            for today_width in (390, 430, 1024, 1440, 1920, 2560):
                page.set_viewport_size({"width": today_width, "height": 900})
                today = page.evaluate("""() => {
                  const box = selector => {
                    const r = document.querySelector(selector).getBoundingClientRect();
                    return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width};
                  };
                  return {viewport:innerWidth,scroll:document.documentElement.scrollWidth,
                    shell:box('.shell'),hero:box('#app-card > .page-header'),nav:box('#app-card > .tab-nav'),
                    panel:box('#overview-panel'),tasks:box('#day-loop-rail'),
                    context:box('#today-now'),
                    more:box('#overview-panel .today-more-card'),
                    details:box('#overview-panel .today-details')};
                }""")
                today_layouts[today_width] = today
                assert today["scroll"] <= today_width, today
                expect(page.locator("#overview-panel")).to_be_visible()
                # Four Log rows: S18 put Sleep on the rail and S37 moved Food
                # into the Nutrition group as its "Log food" button.
                expect(page.locator("#overview-panel .day-loop-row")).to_have_count(4)
                expect(page.locator("#overview-panel .today-nutrition-card #today-log-food")).to_be_visible()
                if today_width < 1024:
                    assert today["shell"]["width"] <= 760.5, today
                    # Ledger slice 2: the decision leads on the phone and the
                    # Log rail follows it -- the 2026-08-03 review asked for
                    # exactly that, and the DOM order is the reading order, so
                    # this is the reverse of the S9 arrangement it replaces.
                    assert today["context"]["bottom"] <= today["tasks"]["top"], today
                else:
                    common = [today[key] for key in ("hero", "panel")]
                    assert max(b["left"] for b in common) - min(b["left"] for b in common) <= 1.5, today
                    assert max(b["right"] for b in common) - min(b["right"] for b in common) <= 1.5, today
                    assert today["shell"]["width"] <= 1440, today
                    assert today["nav"]["left"] == 0 and today["nav"]["right"] < today["panel"]["left"], today
                    # Ledger slice 2 desktop: Up next top-left and the Log
                    # rail top-right of a 7fr/5fr pair, so they share a top
                    # edge instead of stacking, and "More" is the last card in
                    # the right column.
                    assert today["context"]["left"] == pytest.approx(today["panel"]["left"], abs=1.5), today
                    assert today["tasks"]["left"] > today["context"]["right"], today
                    assert abs(today["context"]["top"] - today["tasks"]["top"]) <= 1.5, today
                    assert today["tasks"]["right"] == pytest.approx(today["panel"]["right"], abs=1.5), today
                    assert today["more"]["right"] == pytest.approx(today["panel"]["right"], abs=1.5), today
                    assert today["more"]["top"] >= today["tasks"]["bottom"], today
            assert today_layouts[1440]["panel"]["width"] > today_layouts[1024]["panel"]["width"]
            assert today_layouts[2560]["shell"]["width"] == today_layouts[1920]["shell"]["width"] == 1440
            layouts["today"] = today_layouts
            page.set_viewport_size({"width": 1440, "height": 900})
        elif label == "Workouts":
            # Approved successor: >=64rem fluid tracker, editor below, history last.
            # Keep pre-desktop compact panel bounds, including the retired 1000px tier.
            workout_layouts = {}
            # Ledger: a panel's cards rise once when it first becomes visible.
            # A running transform puts them in composited layers, where
            # getBoundingClientRect reports sub-pixel offsets, so the column
            # alignment below is measured after that one-time entrance has
            # settled -- the same 1.5s window
            # tests/quality/initial_load_layout_shift_check.py asserts
            # everything settles inside.
            page.wait_for_timeout(1500)
            details = page.locator('.template-editor-card')
            details.locator(':scope > summary').click()
            expect(details).to_have_attribute("open", "")
            expect(page.locator('#template-builder .template-bubble').first).to_be_visible()
            for workout_width in (390, 430, 1000, 1023, 1024, 1280, 1440, 1920, 2560):
                page.set_viewport_size({"width": workout_width, "height": 900})
                workspace = page.evaluate("""() => {
                  const box = selector => {
                    const r = document.querySelector(selector).getBoundingClientRect();
                    return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width};
                  };
                  const panel = document.querySelector('#workouts-panel');
                  return {scroll:document.documentElement.scrollWidth,
                    display:getComputedStyle(panel).display,
                    direction:getComputedStyle(panel).flexDirection,
                    panel:box('#workouts-panel'),shell:box('.shell'),
                    hero:box('#app-card > .page-header'),nav:box('#app-card > .tab-nav'),
                    primary:box('#workouts-panel > .strong-workout-card'),
                    history:box('#workouts-panel > .recent-card'),
                    week:box('#workouts-panel > .workout-week'),
                    setup:box('#workouts-panel > .workout-template-management-card'),
                    editor:box('.template-editor-card'),builder:box('#template-builder'),
                    visible:[...document.querySelectorAll('#app-card > .tab-panel')]
                      .filter(e=>getComputedStyle(e).display!=='none').map(e=>e.id),
                    controls:[...panel.querySelectorAll('button,input,select,textarea,summary')]
                      .filter(e=>e.getClientRects().length).map(e=>{const r=e.getBoundingClientRect();
                        return {left:r.left,right:r.right};})};
                }""")
                workout_layouts[workout_width] = workspace
                assert workspace["visible"] == ["workouts-panel"], workspace
                assert workspace["scroll"] <= workout_width, workspace
                if workout_width < 1024:
                    assert abs(workspace["panel"]["left"] + workspace["panel"]["right"] - workout_width) <= 1, workspace
                    assert abs(workspace["panel"]["width"] - min(760, workspace["shell"]["width"])) <= 1, workspace
                    assert workspace["shell"]["width"] <= 760.5, workspace
                else:
                    # Ledger slice 6 (owner-approved 2026-11-09): idle
                    # Workouts is three columns -- Start and This week, then
                    # History, then Cardio and template management -- inside
                    # the same header-aligned shell capped at 1440px. The
                    # Overhaul-S1 1:2 grid this replaces put the template
                    # editor under Start in the narrow left column; it is in
                    # the right column now, which is why `setup` no longer
                    # shares `primary`'s left edge.
                    assert workspace["display"] == "grid", workspace
                    frame = [workspace[key] for key in ("hero", "panel")]
                    assert max(b["left"] for b in frame) - min(b["left"] for b in frame) <= 1.5, workspace
                    assert max(b["right"] for b in frame) - min(b["right"] for b in frame) <= 1.5, workspace
                    gutter = 24 if workout_width <= 1250 else 40
                    sidebar = 208 if workout_width <= 1250 else 232
                    assert workspace["nav"]["left"] == 0 and workspace["nav"]["width"] == sidebar, workspace
                    assert workspace["panel"]["width"] == pytest.approx(min(workout_width - sidebar, 1440) - 2 * gutter, abs=2), workspace
                    # Column one: Start, then This week under it, both flush
                    # with the panel's left edge.
                    for box in (workspace["primary"], workspace["week"]):
                        assert abs(box["left"] - workspace["panel"]["left"]) <= 1.5, workspace
                        assert abs(box["right"] - workspace["primary"]["right"]) <= 1.5, workspace
                    assert workspace["primary"]["bottom"] <= workspace["week"]["top"], workspace
                    # Column two: History, between the other two and level
                    # with the top of the first column.
                    assert workspace["history"]["left"] > workspace["primary"]["right"], workspace
                    assert workspace["history"]["top"] == pytest.approx(workspace["primary"]["top"], abs=1), workspace
                    # Column three: Cardio and template management, flush with
                    # the panel's right edge.
                    assert workspace["history"]["right"] < workspace["setup"]["left"], workspace
                    assert abs(workspace["setup"]["right"] - workspace["panel"]["right"]) <= 1.5, workspace
                    # S1 removed the setup card's own padding/background; the editor card is flush inside it.
                    assert workspace["setup"]["left"] <= workspace["editor"]["left"] < workspace["editor"]["right"] <= workspace["setup"]["right"], workspace
                    assert workspace["builder"]["width"] >= workspace["setup"]["width"] - 80, workspace
                for control in workspace["controls"]:
                    assert workspace["panel"]["left"] - 1 <= control["left"] <= control["right"] <= workspace["panel"]["right"] + 1, workspace
            # Ledger slice 6: History is the fluid column now (the third column,
            # which holds Cardio and template management, is a fixed 360px), so
            # the "wider viewport buys more room" guarantee is asserted on the
            # column that actually has it.
            assert workout_layouts[1920]["history"]["width"] > workout_layouts[1440]["history"]["width"] > workout_layouts[1024]["history"]["width"]
            assert workout_layouts[2560]["primary"]["width"] == pytest.approx(workout_layouts[1920]["primary"]["width"], abs=1)
            layouts["workouts"] = workout_layouts
            details.locator(':scope > summary').click()
            page.set_viewport_size({"width": 1440, "height": 900})
        else:
            # The approved shared header/nav shell intentionally expands on ALL
            # desktop tabs. Trends/Settings now share that full desktop axis,
            # not the outer shell; also prove hidden panels stay non-rendered.
            panel_id = {"Trends": "trends-panel",
                        "Settings": "settings-panel"}[label]
            if label == "Trends":
                # S2 places the explorer fields inside the approved disclosure.
                # Open it natively before checking their readability and bounds.
                details = page.locator("#trends-panel > .coaching-details")
                expect(details).not_to_have_attribute("open", "")
                details.locator(":scope > summary").click()
                expect(details).to_have_attribute("open", "")
                # S24 / B11 puts the five exploration charts behind one row of
                # their own inside that disclosure.
                page.locator("#trends-exploration > summary").click()
                expect(page.locator("#explore-body-metric")).to_be_visible()
            else:
                # S3 moves forms behind focused Settings children. Exercise
                # the native row before retaining the same field-size checks.
                expect(page.locator('.settings-groups')).to_be_visible()
                # S51 adds the Appearance group (Light / Dark / System).
                expect(page.locator('.settings-group')).to_have_count(5)
                page.locator('[data-settings-open=goals]').first.click()
                expect(page.locator('#goal-calories')).to_be_visible()
            for panel_width in (390, 430, 1000, 1024, 1280, 1440):
                page.set_viewport_size({"width": panel_width, "height": 900})
                expect(page.locator(f"#{panel_id}")).to_be_visible()
                compact = page.evaluate("""panelId => {
                  const box = e => {const r=e.getBoundingClientRect();
                    return {left:r.left,right:r.right,width:r.width};};
                  const panel=document.getElementById(panelId);
                  return {scroll:document.documentElement.scrollWidth,
                    panel:box(panel),shell:box(document.querySelector('.shell')),
                    hero:box(document.querySelector('#app-card > .page-header')),
                    nav:box(document.querySelector('#app-card > .tab-nav')),
                    visible:[...document.querySelectorAll('#app-card > .tab-panel')]
                      .filter(e=>getComputedStyle(e).display!=='none').map(e=>e.id),
                    controls:[...panel.querySelectorAll('button,input,select,textarea,summary')]
                      .filter(e=>e.getClientRects().length).map(box)};
                }""", panel_id)
                layouts[f"{label}-{panel_width}"] = compact
                assert compact["visible"] == [panel_id], compact
                assert compact["scroll"] <= panel_width, compact
                if panel_width < 1024:
                    assert abs(compact["panel"]["width"] - min(760, compact["shell"]["width"])) <= 1, compact
                    assert compact["panel"]["width"] <= 760.5, compact
                else:
                    gutter = 24 if panel_width <= 1250 else 40  # S34: --page-gutter
                    assert compact["panel"]["width"] == pytest.approx(compact["shell"]["width"] - 2 * gutter, abs=1), compact
                    assert compact["panel"]["width"] >= 760, compact
                    fields = page.locator(f"#{panel_id} input:not([type=hidden]), #{panel_id} select, #{panel_id} textarea")
                    readable = [field.bounding_box()["width"] for field in fields.all() if field.is_visible()]
                    assert readable and min(readable) >= 150, readable
                if panel_width < 1024:
                    assert abs(compact["panel"]["left"] + compact["panel"]["right"] - panel_width) <= 1, compact
                for control in compact["controls"]:
                    assert control["left"] >= compact["panel"]["left"] - 1, compact
                    assert control["right"] <= compact["panel"]["right"] + 1, compact
                if panel_width >= 1024:
                    gutter = 24 if panel_width <= 1250 else 40
                    sidebar = 208 if panel_width <= 1250 else 232
                    assert compact["nav"]["left"] == 0 and compact["nav"]["right"] == sidebar, compact
                    for key in ("hero", "panel"):
                        assert compact[key]["left"] == pytest.approx(sidebar + gutter, abs=2), compact
                        assert panel_width - compact[key]["right"] == pytest.approx(gutter, abs=2), compact
                else:
                    assert compact["shell"]["width"] <= 760.5, compact
            page.set_viewport_size({"width": 1440, "height": 900})
    page.locator('[data-settings-view=goals] .settings-back').click()
    page.click('[data-settings-open=myfoods]')
    expect(page.locator("#my-foods-list")).to_be_visible()

    (evidence_dir / "nutrition-desktop-layouts.json").write_text(json.dumps(layouts, indent=2))
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_nutrition_ultrawide_tier_increases_real_type_and_controls_without_drift(fullpage, width):
    page, client, provider_calls, errors = fullpage
    samples = {}
    for viewport_width, viewport_height in (
        (1440, 900), (1919, 1080), (1920, 1080), (2560, 1200)
    ):
        page.set_viewport_size({"width": viewport_width, "height": viewport_height})
        page.reload()
        open_nutrition_with_native_keyboard(page)
        expect(page.locator("#nutrition-diary")).to_contain_text("Known zero mineral water")
        samples[viewport_width] = ultrawide_legibility_geometry(page)

    normal, pre_threshold = samples[1440], samples[1919]
    # Ledger slice 1 replaced the fluid rem scale with six absolute px sizes
    # and an unconditional 13px floor, which is the defect this ultrawide
    # "legibility tier" existed to work around: the 12.48px (.78rem) nutrient
    # label and the 12.48px action are 13px at *every* width now. The tier is
    # kept because it still buys a real step at 1920 for the sizes that have
    # one -- and the two assertions below are stronger than the frozen tables
    # they replace: nothing may be smaller than 13px at any tier, and no size
    # may shrink as the viewport grows.
    expected_normal = {
        "foodName": "16px", "serving": "14px", "nutrientLabel": "13px",
        "nutrientValue": "14px", "mealSummary": "16px", "nutrientSummary": "14.08px",
        "action": "13px", "addFood": "16px", "addFoodLabel": "14.4px",
        "dateLabel": "13px", "dateInput": "16px", "secondarySummary": "16px",
        "nutritionTab": "14px",
    }
    for key, expected in expected_normal.items():
        assert normal[key]["fontSize"] == expected, (key, normal[key])
        assert pre_threshold[key]["fontSize"] == expected, (key, pre_threshold[key])

    expected_wide = {
        "foodName": "16px", "serving": "14px", "nutrientLabel": "14px",
        "nutrientValue": "14px", "mealSummary": "17px", "nutrientSummary": "15px",
        "action": "14px", "addFood": "17px", "addFoodLabel": "16px",
        "dateLabel": "14px", "dateInput": "17px", "secondarySummary": "16px",
        "nutritionTab": "14px",
    }
    for sample in (samples[1920], samples[2560]):
        for key, expected in expected_wide.items():
            assert sample[key]["fontSize"] == expected, (key, sample[key])
            assert float(expected.removesuffix("px")) >= 13, (key, expected)
            assert float(expected.removesuffix("px")) >= float(
                expected_normal[key].removesuffix("px")
            ), (key, expected, expected_normal[key])
        assert sample["action"]["height"] >= 48
        assert sample["addFood"]["height"] >= 48
        assert sample["dateInput"]["height"] >= 48
        assert sample["secondarySummary"]["height"] >= 48
        assert sample["nutritionTab"]["height"] >= 44
        assert sample["scrollWidth"] <= sample["viewport"]
        assert sample["nutrientLeftSpread"] <= 2
        assert sample["actionLeftSpread"] <= 2

    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_wrapped_secondary_cards_preserve_mobile_baseline_and_desktop_grid(
    fullpage, width, evidence_dir
):
    page, client, provider_calls, errors = fullpage
    receipt = {"mobile": {}, "desktop": None}

    for viewport_width in (320, 390, 430):
        page.set_viewport_size({"width": viewport_width, "height": 844})
        cards = secondary_card_geometry(page)
        assert len(cards) == 5, cards
        for card in cards:
            assert card["cardPaddingTop"] == "0px", card
            assert card["cardPaddingBottom"] == "0px", card
            # S39: the Library is one list group of 56px single-line rows (spec §1.4, §2.2);
            # at 320px Pantry's "6 to buy · 0 low" value takes a second line.
            if viewport_width < 375 and card["detailsClass"] == "pantry-shopping-card":
                assert 56 <= card["summaryHeight"] <= 88, card
            else:
                assert card["summaryHeight"] == pytest.approx(56, abs=.1), card
            assert card["summaryPaddingTop"] == "10px", card
            assert card["summaryPaddingBottom"] == "10px", card
            assert card["summaryFontSize"] == "17px", card  # --fs-body on the phone
        receipt["mobile"][str(viewport_width)] = cards

    page.set_viewport_size({"width": 1440, "height": 900})
    workspace = page.locator("#nutrition-panel > .nutrition-workspace")
    diary = page.locator("#nutrition-panel .nutrition-diary-card")
    secondary = page.locator("#nutrition-panel .nutrition-secondary-tools")
    # S39: the workspace wrapper is display: contents; its two groups are
    # placed in the page's 7fr / 5fr grid (meals left, Library right).
    assert workspace.evaluate("node => getComputedStyle(node).display") == "contents"
    assert secondary.bounding_box()["x"] > diary.bounding_box()["x"] + diary.bounding_box()["width"]
    # The tools tail is a plain region now: the cards are the content, so there
    # is no outer summary that could stand alone as a heading.
    expect(secondary.locator(":scope > summary")).to_have_count(0)
    expect(secondary.locator(":scope > section.card > details > summary")).to_have_count(5)
    receipt["desktop"] = {
        "viewport": {"width": 1440, "height": 900},
        "workspaceDisplay": "contents",
        "diary": diary.bounding_box(),
        "libraryCards": 5,
    }

    (evidence_dir / "nutrition-secondary-card-geometry.json").write_text(
        json.dumps(receipt, indent=2)
    )
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_desktop_disclosure_defaults_once_and_preserves_deliberate_closure(fullpage, width):
    page, client, provider_calls, errors = fullpage
    page.set_viewport_size({"width": 1440, "height": 900})
    page.reload()
    open_nutrition_with_native_keyboard(page)
    expect(page.locator("#nutrition-diary")).to_contain_text("Known zero mineral water")

    populated = page.locator("#nutrition-diary .meal-group:has(.food-entry)")
    assert populated.count() == 4
    assert all(not populated.nth(index).evaluate("node => node.open")
               for index in range(populated.count()))

    breakfast = page.locator('[data-disclosure-key="meal:Breakfast"]')
    breakfast.locator(":scope > summary").click()
    assert breakfast.evaluate("node => node.open")
    select_date(page, SEEDED_DATE)
    expect(page.locator("#nutrition-diary")).to_contain_text("Known zero mineral water")
    assert breakfast.evaluate("node => node.open")

    page.set_viewport_size({"width": 390, "height": 844})
    assert breakfast.evaluate("node => node.open")
    page.set_viewport_size({"width": 1440, "height": 900})
    assert breakfast.evaluate("node => node.open")
    breakfast.locator(":scope > summary").click()
    assert not breakfast.evaluate("node => node.open")
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_desktop_entry_columns_align_and_first_viewport_is_useful(fullpage, width):
    page, client, provider_calls, errors = fullpage
    page.set_viewport_size({"width": 1440, "height": 900})
    page.reload()
    open_nutrition_with_native_keyboard(page)
    expect(page.locator("#nutrition-diary")).to_contain_text("Extraordinarily long synthetic")
    populated = page.locator("#nutrition-diary .meal-group:has(.food-entry)")
    for index in range(populated.count()):
        populated.nth(index).locator(":scope > summary").click()
    rows = page.locator("#nutrition-diary .food-entry")
    geometry = [rows.nth(index).evaluate("""row => {
      const nutrient=row.querySelector('.nutrient-compact').getBoundingClientRect();
      const actions=row.querySelector('.mini-actions').getBoundingClientRect();
      return {nutrientLeft:nutrient.left, actionLeft:actions.left, actionRight:actions.right,
        actionBottom:actions.bottom, rowRight:row.getBoundingClientRect().right};
    }""") for index in range(rows.count())]
    assert max(item["nutrientLeft"] for item in geometry) - min(item["nutrientLeft"] for item in geometry) <= 2
    assert max(item["actionLeft"] for item in geometry) - min(item["actionLeft"] for item in geometry) <= 2
    assert all(item["actionRight"] <= item["rowRight"] + 1 for item in geometry)
    assert page.locator("#nutrition-selected-heading").is_visible()
    assert page.locator("#nutrition-day-picker > summary").bounding_box()["y"] < 900
    assert page.locator("#open-food-search").bounding_box()["y"] < 900
    visible_actions = page.locator('#nutrition-diary .mini-actions').evaluate_all(
        "nodes => nodes.filter(node => node.getBoundingClientRect().bottom <= innerHeight).length")
    assert visible_actions >= 2
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_daily_details_desktop_expands_full_width_in_document_flow(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    pin_browser_clock(page, SEEDED_DATE, SEEDED_DATE)
    standard = [(1024, 900), (1120, 900), (1121, 900),
                (1440, 900), (1920, 1080), (2560, 1200)]
    cells = [(desktop_width, height, theme) for desktop_width, height in standard
             for theme in ("light", "dark")]
    cells += [(desktop_width, height, theme) for desktop_width, height in ((1024, 390), (1440, 540))
              for theme in ("light", "dark")]
    receipt = []
    for desktop_width, height, theme in cells:
        page.set_viewport_size({"width": desktop_width, "height": height})
        page.emulate_media(color_scheme=theme)
        page.reload()
        open_nutrition_with_native_keyboard(page)
        expect(page.locator("#nutrition-diary")).to_contain_text("Known zero mineral water")
        details = page.locator(".nutrition-day-details")
        summary = details.locator(":scope > summary")
        expect(summary).to_be_visible()
        summary.scroll_into_view_if_needed()
        if details.evaluate("node => node.open"):
            summary.click()
        page.evaluate("scrollTo(0, 0)")
        before = fluid_flow_geometry(page)
        screenshots = {}
        closed_path = evidence_dir / f"desktop-{desktop_width}x{height}-{theme}-closed.png"
        page.screenshot(path=str(closed_path), full_page=True)
        screenshots["closed"] = {"path": str(closed_path),
            "sha256": hashlib.sha256(closed_path.read_bytes()).hexdigest()}
        summary.click()
        expect(details).to_have_attribute("open", "")
        opened = fluid_flow_geometry(page)
        open_path = evidence_dir / f"desktop-{desktop_width}x{height}-{theme}-open.png"
        page.screenshot(path=str(open_path), full_page=True)
        screenshots["open"] = {"path": str(open_path),
            "sha256": hashlib.sha256(open_path.read_bytes()).hexdigest()}
        summary.click()
        expect(details).not_to_have_attribute("open", "")
        closed = fluid_flow_geometry(page)
        cell = {"width": desktop_width, "height": height, "theme": theme,
                "closed": before, "open": opened, "closedAgain": closed,
                "screenshots": screenshots}
        receipt.append(cell)
        (evidence_dir / "daily-details-fluid-flow.json").write_text(json.dumps(receipt, indent=2))
        assert_fluid_flow(before, opened, closed)
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_daily_details_has_no_nested_scroll_or_extra_tab_stop(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    pin_browser_clock(page, SEEDED_DATE, SEEDED_DATE)
    page.set_viewport_size({"width": 1440, "height": 540})
    page.reload()
    open_nutrition_with_native_keyboard(page)
    details = page.locator(".nutrition-day-details")
    summary = details.locator(":scope > summary")
    expect(summary).to_be_visible()
    closed = fluid_flow_geometry(page)
    assert_native_flow_surface(closed)
    summary.focus()
    page.keyboard.press("Enter")
    expect(details).to_have_attribute("open", "")
    opened = fluid_flow_geometry(page)
    assert_native_flow_surface(opened)
    wrapper = page.locator("#nutrition-dashboard > .dashboard-knowledge")
    for selector in ("li:last-child", ".nutrient-provenance", ".nutrient-coverage-note", ".nutrient-coverage-scope"):
        target = details.locator(selector)
        target.scroll_into_view_if_needed()
        assert target.is_visible(), selector
        assert wrapper.evaluate("node => node.scrollTop") == 0
    page.locator("#nutrition-diary .meal-group").first.scroll_into_view_if_needed()
    assert page.locator("#nutrition-diary .meal-group").first.is_visible()
    assert wrapper.evaluate("node => node.scrollTop") == 0
    summary.focus()
    page.keyboard.press("End")
    assert page.evaluate("document.activeElement === document.querySelector('.nutrition-day-details > summary')")
    (evidence_dir / "daily-details-native-flow.json").write_text(
        json.dumps({"closed": closed, "open": opened}, indent=2)
    )
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_daily_details_native_rapid_toggle_resize_and_reduced_motion(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    pin_browser_clock(page, SEEDED_DATE, SEEDED_DATE)
    receipt = []
    for reduced_motion in (False, True):
        page.emulate_media(reduced_motion="reduce" if reduced_motion else "no-preference")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.reload()
        open_nutrition_with_native_keyboard(page)
        details = page.locator(".nutrition-day-details")
        summary = details.locator(":scope > summary")
        for key in (None, "Enter", "Space", "Enter", "Space"):
            summary.focus()
            if key is None:
                summary.click()
            else:
                page.keyboard.press(key)
            expect(details).to_have_attribute("open", "")
            summary.focus()
            page.keyboard.press(key or "Enter")
            expect(details).not_to_have_attribute("open", "")
            assert page.evaluate("document.activeElement === document.querySelector('.nutrition-day-details > summary')")
        summary.focus()
        page.keyboard.press("Enter")
        for target_width in (1023, 1024, 1120, 1121, 1440):
            page.set_viewport_size({"width": target_width, "height": 900})
            expect(details).to_have_attribute("open", "")
            state = fluid_flow_geometry(page)
            assert state["wrapper"]["scrollTop"] == 0
            assert page.locator("#nutrition-dashboard > .dashboard-knowledge").get_attribute("style") is None
        summary.focus()
        page.keyboard.press("Enter")
        expect(details).not_to_have_attribute("open", "")
        assert not details.locator("li").first.is_visible()
        assert not details.locator(".daily-summary-source").is_visible()
        receipt.append({"reducedMotion": reduced_motion, "final": fluid_flow_geometry(page)})
    page.set_viewport_size({"width": 1440, "height": 900})
    page.reload()
    page.add_style_tag(content="html { font-size: 200% !important; }")
    open_nutrition_with_native_keyboard(page)
    expect(page.locator(".nutrition-day-details > summary")).to_be_visible()
    desktop_media_matched = page.evaluate("matchMedia('(min-width: 64rem)').matches")
    assert desktop_media_matched
    zoom_desktop = fluid_flow_geometry(page)
    assert zoom_desktop["document"]["width"] <= 1440
    page.set_viewport_size({"width": 390, "height": 844})
    mobile_media_matched = page.evaluate("matchMedia('(min-width: 64rem)').matches")
    assert not mobile_media_matched
    zoom_mobile = fluid_flow_geometry(page)
    assert zoom_mobile["document"]["width"] <= 390
    receipt.append({"textSize": "200%", "desktopViewport": zoom_desktop,
                    "mobileViewport": zoom_mobile, "desktopMediaMatched": desktop_media_matched,
                    "mobileMediaMatched": mobile_media_matched})
    (evidence_dir / "daily-details-rapid-toggle-resize.json").write_text(json.dumps(receipt, indent=2))
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_daily_details_preserves_owner_and_focus_in_fluid_flow(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    pin_browser_clock(page, SEEDED_DATE, SEEDED_DATE)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.reload()
    open_nutrition_with_native_keyboard(page)
    details = page.locator(".nutrition-day-details")
    summary = details.locator(":scope > summary")
    summary.focus()
    page.keyboard.press("Enter")
    expect(details).to_have_attribute("open", "")
    page.locator("#nutrition-date").dispatch_event("change")
    expect(page.locator(".nutrition-day-details")).to_have_attribute("open", "")
    expect(page.locator(".nutrition-day-details > summary")).to_be_focused()
    page.locator("#open-food-search").focus()
    page.locator("#nutrition-date").dispatch_event("change")
    expect(page.locator("#open-food-search")).to_be_focused()
    select_date(page, "2026-10-13")
    expect(page.locator(".nutrition-day-details")).not_to_have_attribute("open", "")
    (evidence_dir / "daily-details-owner-focus.json").write_text(json.dumps({
        "sameOwnerOpenRestored": True,
        "sameOwnerSummaryFocusRestored": True,
        "externalFocusPreserved": True,
        "newDateClosed": True,
    }, indent=2))
    assert not provider_calls and not errors


@pytest.mark.parametrize("width", [390])
def test_daily_details_warning_is_unoccluded_on_desktop(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    pin_browser_clock(page, SEEDED_DATE, SEEDED_DATE)
    receipt = []
    states = [
        ("full", "2026-10-13", "Complete nutrient fixture", False, ((1024, 900), (1440, 900))),
        ("partial", SEEDED_DATE, "Unknown nutrient garden bowl", True,
         ((1024, 900), (1024, 390), (1440, 540), (1440, 900), (2560, 900))),
        ("unknown", "2026-10-12", "Unknown nutrient fixture", True, ((1024, 900), (1440, 900))),
        ("known-zero", "2026-10-11", "All-zero nutrient fixture", False, ((1024, 900), (1440, 900))),
        ("empty", "2026-10-10", "No foods yet", False, ((1024, 900), (1440, 900))),
    ]
    for state, date, fixture_text, warning_expected, viewports in states:
        for desktop_width, height in viewports:
            page.set_viewport_size({"width": desktop_width, "height": height})
            page.reload()
            open_nutrition_with_native_keyboard(page)
            select_date(page, date)
            expect(page.locator("#nutrition-diary")).to_contain_text(fixture_text)
            if not warning_expected:
                expect(page.locator(".nutrition-uncertainty")).to_have_count(0)
                if state == "empty":
                    # S39 (spec §2.12): an empty day is one line and "Log food";
                    # there are no daily details of nothing.
                    expect(page.locator("#nutrition-dashboard")).to_have_text("Nothing logged yet")
                    expect(page.locator(".nutrition-day-details")).to_have_count(0)
                    expect(page.locator("#open-food-search")).to_have_text("Log food")
                    receipt.append({"state": state, "width": desktop_width, "height": height,
                                    "warningPresent": False, "nutrientRows": 0})
                    continue
                details = page.locator(".nutrition-day-details")
                details.locator(":scope > summary").click()
                expect(details).to_have_attribute("open", "")
                assert details.locator("li").count() == 8
                if state == "known-zero":
                    assert details.locator(".nutrient-value").all_inner_texts() == [
                        "0 kcal", "0 g", "0 g", "0 g", "0 g", "0 g sugar", "0 g", "0 mg"
                    ]
                receipt.append({"state": state, "width": desktop_width, "height": height,
                                "warningPresent": False, "nutrientRows": 8})
                continue
            closed = assert_warning_painted_and_hittable(page)
            page.locator(".nutrition-day-details > summary").click()
            expect(page.locator(".nutrition-day-details")).to_have_attribute("open", "")
            assert page.locator(".nutrition-day-details li").count() == 8
            opened = assert_warning_painted_and_hittable(page)
            if state == "unknown":
                # Unknown is a dash plus the day's own coverage line, never
                # eight sentences that each say "Unknown".
                assert page.locator(".nutrition-day-details .nutrient-value").all_inner_texts() == ["\u2014"] * 8
                assert page.locator(".nutrition-day-details small").count() == 0
            receipt.append({"state": state, "width": desktop_width, "height": height, "warningPresent": True,
                            "closed": closed, "open": opened})
    (evidence_dir / "daily-details-warning-occlusion.json").write_text(json.dumps(receipt, indent=2))
    assert not provider_calls and not errors
