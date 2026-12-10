"""S44: sheets part 2 on the S43 shell (synthetic fixtures only).

Weight is a half sheet on the phone; sleep, weight and check-in fields put the
label above a 48px box; check-in's Save is in a pinned footer; the exercise
picker and the three delete reviews are `.s6-sheet`s (so the S43B keyboard fit
applies to them unchanged); the picker shows Add food's loading rows while the
library is on its way; and a delete review reads title, sentence, record,
Cancel | Delete. Every API is answered in memory (see the S18B helpers).
"""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import browser, shell_server  # noqa: F401
from tests.test_browser_today_sheets_s18b import _today_page

PHONES = [{"width": 430, "height": 932}, {"width": 375, "height": 667}]

KEYBOARD = """([height, top]) => { const vv = window.visualViewport;
  Object.defineProperty(vv, 'height', {configurable: true, get: () => height});
  Object.defineProperty(vv, 'offsetTop', {configurable: true, get: () => top});
  vv.dispatchEvent(new Event('resize')); }"""

BOX = "n => { const r = n.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width, height: r.height}; }"

FIELDS = """sel => [...document.querySelectorAll(sel + ' .sheet-field-group > label')].filter(l => l.checkVisibility()).map(label => {
  const box = label.querySelector(':scope > :is(input, select, textarea, .s6-date-value, .sheet-unit)');
  const input = label.querySelector('input:not([type=hidden]), select, textarea');
  const r = box.getBoundingClientRect(), l = label.getBoundingClientRect();
  return {id: input.id, labelTop: l.top, boxTop: r.top, boxHeight: r.height, left: r.left, labelLeft: l.left,
          font: parseFloat(getComputedStyle(input).fontSize)}; })"""


def _panel(page, sheet):
    return page.locator(sheet).evaluate(f"n => ({BOX})(n.firstElementChild)")


def _radius(page, sheet):
    return page.locator(sheet).evaluate("n => parseFloat(getComputedStyle(n.firstElementChild).borderTopLeftRadius)")


@pytest.mark.parametrize("viewport", PHONES)
def test_weight_is_a_half_sheet_with_label_above_fields(browser, shell_server, viewport):  # noqa: F811
    page, errors, _ = _today_page(browser, shell_server, viewport, latest_weight={"date": "2026-11-01", "weight_kg": 80.4})
    try:
        page.click("#today-log-weigh"); expect(page.locator("#weight-sheet")).to_be_visible(); page.wait_for_timeout(150)
        panel, height = _panel(page, "#weight-sheet"), viewport["height"]
        # Content-sized, at most ~60% of the visual viewport, on the bottom edge, round top corners.
        assert panel["height"] <= height * 0.6 + 1, panel
        assert abs(panel["bottom"] - height) <= 1 and panel["left"] <= 1 and panel["right"] >= viewport["width"] - 1, panel
        assert _radius(page, "#weight-sheet") >= 16
        fields = page.evaluate(FIELDS, "#weight-sheet")
        assert {f["id"] for f in fields} == {"weight-sheet-date", "weight-sheet-kg"}, fields
        for field in fields:
            assert field["boxHeight"] >= 47.5 and field["font"] >= 16, field
            assert field["boxTop"] >= field["labelTop"] + 12 and abs(field["left"] - field["labelLeft"]) <= 1, field
        save = page.locator("#save-weight-sheet").evaluate(BOX)
        assert save["bottom"] <= height and save["height"] >= 44, save

        # Simulated keyboard (S43B method): the half sheet sits on it, still content-sized.
        page.locator("#weight-sheet-kg").focus()
        visible = height - (336 if height > 800 else 260)
        page.evaluate(KEYBOARD, [visible, 0])
        expect(page.locator("body")).to_have_class(__import__("re").compile("software-keyboard-open"))
        page.wait_for_timeout(100)
        panel = _panel(page, "#weight-sheet")
        assert abs(panel["bottom"] - visible) <= 1 and panel["height"] < visible - 40, (panel, visible)
        for sel in ("#weight-sheet-kg", "#save-weight-sheet"):
            box = page.locator(sel).evaluate(BOX)
            assert box["top"] >= panel["top"] and box["bottom"] <= visible + 1, (sel, box, visible)
        assert errors == []
    finally:
        page.close()


def test_sleep_and_check_in_bodies_and_footers(browser, shell_server):  # noqa: F811
    viewport = {"width": 430, "height": 932}
    page, errors, _ = _today_page(browser, shell_server, viewport)
    try:
        page.click("#today-log-sleep"); expect(page.locator("#sleep-sheet")).to_be_visible(); page.wait_for_timeout(150)
        fields = {f["id"]: f for f in page.evaluate(FIELDS, "#sleep-sheet")}
        assert set(fields) == {"sleep-wake-date", "sleep-bed-time", "sleep-wake-time", "sleep-quality", "sleep-note"}, fields
        for field in fields.values():
            assert field["boxHeight"] >= 47.5 and field["font"] >= 16, field
            assert field["boxTop"] >= field["labelTop"] + 12, field
        # Bedtime | Wake time share one row.
        assert abs(fields["sleep-bed-time"]["boxTop"] - fields["sleep-wake-time"]["boxTop"]) <= 1, fields
        assert fields["sleep-wake-time"]["left"] > fields["sleep-bed-time"]["left"] + 100, fields
        # Footer as Review food: with Delete shown, Save is last and takes the rest of the row.
        page.evaluate("document.querySelector('#delete-sleep').classList.remove('hidden')")
        save, delete = page.locator("#save-sleep").evaluate(BOX), page.locator("#delete-sleep").evaluate(BOX)
        assert abs(save["top"] - delete["top"]) <= 1 and save["left"] > delete["right"] and save["width"] > delete["width"], (save, delete)
        page.evaluate("document.querySelector('#delete-sleep').classList.add('hidden')")
        page.click("#close-sleep")

        page.click("#open-readiness"); expect(page.locator("#readiness-sheet")).to_be_visible(); page.wait_for_timeout(150)
        # Save sits in a footer pinned to the sheet's bottom edge, on screen before any scrolling.
        panel = _panel(page, "#readiness-sheet")
        save = page.locator("#save-readiness").evaluate(BOX)
        assert save["bottom"] <= viewport["height"] and panel["bottom"] - save["bottom"] <= 48, (save, panel)
        assert page.locator("#readiness-form").evaluate("n => n.scrollTop") == 0
        for field in page.evaluate(FIELDS, "#readiness-sheet"):
            assert field["boxHeight"] >= 47.5 and field["font"] >= 16 and field["boxTop"] >= field["labelTop"] + 12, field
        # Scale buttons keep a visible --surface-2 fill on the --surface sheet.
        fills = page.evaluate("""() => { const b = document.querySelector('#readiness-energy [data-value="2"]');
          return [getComputedStyle(b).backgroundColor, getComputedStyle(document.querySelector('#readiness-sheet > .readiness-sheet')).backgroundColor]; }""")
        assert fills[0] != fills[1], fills
        # A changed answer shows Discard beside Save; Save keeps the wider part of the row.
        page.click('#readiness-energy [data-value="4"]')
        expect(page.locator("#discard-readiness-draft")).to_be_visible()
        save, discard = page.locator("#save-readiness").evaluate(BOX), page.locator("#discard-readiness-draft").evaluate(BOX)
        assert abs(save["top"] - discard["top"]) <= 1 and save["left"] > discard["right"] and save["bottom"] <= viewport["height"], (save, discard)
        assert errors == []
    finally:
        page.close()


EXERCISES = [{"name": n, "default_sets": 3} for n in ("Bench Press", "Barbell Row", "Back Squat", "Cable Curl", "Deadlift")]


def test_exercise_picker_is_on_the_shell_with_loading_and_plain_rows(browser, shell_server):  # noqa: F811
    viewport = {"width": 430, "height": 932}
    page, errors, _ = _today_page(browser, shell_server, viewport)
    held = []
    try:
        page.route("**/api/exercises", lambda route: held.append(route))
        page.evaluate("() => { exerciseLibrary = []; exerciseLibraryReady = false; templateBuilderExercises = []; loadExerciseLibrary().catch(() => null); openExercisePicker('template'); }")
        modal = page.locator("#exercise-picker-modal")
        expect(modal).to_be_visible()
        assert "s6-sheet" in modal.get_attribute("class")
        # Loading: Add food's skeleton rows, not "No matching exercise".
        expect(modal.locator(".picker-loading .skeleton-row")).to_have_count(3)
        expect(modal.locator(".picker-empty")).to_have_count(0)
        for _ in range(50):
            if held: break
            page.wait_for_timeout(50)
        held[0].fulfill(json={"exercises": EXERCISES})
        expect(modal.locator(".exercise-picker-row")).to_have_count(5)
        page.wait_for_timeout(150)
        panel = _panel(page, "#exercise-picker-modal")
        assert abs(panel["bottom"] - viewport["height"]) <= 1 and panel["left"] <= 1 and panel["right"] >= viewport["width"] - 1, panel
        assert _radius(page, "#exercise-picker-modal") >= 16
        # SVG close, no text glyph; 48px search field with its SVG icon.
        close = page.locator("#close-exercise-picker")
        assert close.inner_text().strip() == "" and close.locator("svg").count() == 1
        search = page.locator(".exercise-search-wrap").evaluate(BOX)
        assert search["height"] >= 47.5 and page.locator(".exercise-search-wrap svg").count() == 1, search
        assert page.locator("#exercise-picker-search").evaluate("n => parseFloat(getComputedStyle(n).fontSize)") >= 16
        # Plain rows with 44px targets and an SVG accessory; section headers outside the rows.
        rows = page.evaluate("""() => [...document.querySelectorAll('#exercise-picker-list .exercise-picker-row')].map(r => ({
          h: r.getBoundingClientRect().height, text: r.innerText, svg: r.querySelectorAll('svg').length,
          letterInside: !!r.querySelector('.picker-letter'), thumb: getComputedStyle(r.querySelector('.exercise-thumb')).display}))""")
        for row in rows:
            assert row["h"] >= 44 and row["svg"] == 1 and not row["letterInside"] and row["thumb"] == "none", row
            assert "+" not in row["text"] and "✓" not in row["text"], row
        assert page.locator("#exercise-picker-list > .picker-letter").count() >= 3
        page.locator(".exercise-picker-row[data-exercise='Deadlift']").click()
        expect(page.locator(".exercise-picker-row[data-exercise='Deadlift']")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#confirm-exercise-picker")).to_be_enabled()
        # Empty: one line and the existing Create action, Add food's look.
        page.fill("#exercise-picker-search", "zzqx")
        expect(modal.locator(".picker-empty p")).to_have_text("No matching exercise.")
        create = modal.locator(".picker-empty button").evaluate(BOX)
        assert create["height"] >= 44 and create["width"] < viewport["width"] - 64, create
        # The S43B keyboard fit applies: the picker fills the visual viewport, the list scrolls inside.
        page.fill("#exercise-picker-search", "")
        page.locator("#exercise-picker-search").focus()
        page.evaluate(KEYBOARD, [596, 0])
        page.wait_for_timeout(100)
        panel = _panel(page, "#exercise-picker-modal")
        assert panel["top"] >= -1 and abs(panel["bottom"] - 596) <= 1, panel
        assert page.locator("#exercise-picker-search").evaluate(BOX)["bottom"] <= 596
        assert errors == []
    finally:
        page.close()


@pytest.mark.parametrize("dialog,confirm,sentence", [
    ("#body-delete-review", "#body-delete-confirm", "Only this body measurement will be deleted. Trends may change."),
    ("#workout-delete-review", "#workout-delete-confirm", "Only this workout session and its sets will be deleted. Undo is available for 10 minutes."),
    ("#nutrition-summary-delete-review", "#nutrition-summary-delete-confirm",
     "Only this manually entered summary will be deleted. No diary entries will be deleted. Undo is available for 10 minutes."),
])
def test_delete_reviews_share_one_confirm_pattern_on_the_shell(browser, shell_server, dialog, confirm, sentence):  # noqa: F811
    viewport = {"width": 430, "height": 932}
    page, errors, _ = _today_page(browser, shell_server, viewport)
    try:
        # The body review lives inside the Trends panel; open the tab that holds it.
        panel_id = page.locator(dialog).evaluate("n => n.closest('.tab-panel')?.id || ''")
        if panel_id:
            page.locator(f'.tab-button[data-target="{panel_id}"]').first.click()
            page.wait_for_timeout(300)
        page.evaluate("sel => document.querySelector(sel).classList.remove('hidden')", dialog)
        root = page.locator(dialog)
        expect(root).to_be_visible()
        assert "s6-sheet" in root.get_attribute("class")
        page.wait_for_timeout(150)
        panel = _panel(page, dialog)
        assert abs(panel["bottom"] - viewport["height"]) <= 1 and panel["left"] <= 1 and _radius(page, dialog) >= 16, panel
        # Title, then the one sentence (unchanged words), then the record.
        order = root.evaluate("""n => { const h = n.querySelector('h2'); return [h.nextElementSibling.textContent.trim(),
          !!n.querySelector('.eyebrow'), getComputedStyle(n.querySelector('.body-delete-review-scroll')).overflowY]; }""")
        assert order[0] == sentence and not order[1] and order[2] in ("auto", "scroll"), order
        # Cancel, then the destructive action in the danger style taking the rest of the row.
        cancel, delete = root.locator("[id$=-delete-cancel]").evaluate(BOX), page.locator(confirm).evaluate(BOX)
        assert abs(cancel["top"] - delete["top"]) <= 1 and delete["left"] > cancel["right"] and delete["width"] > 2 * cancel["width"], (cancel, delete)
        assert cancel["height"] >= 44 and delete["bottom"] <= viewport["height"], delete
        colours = page.evaluate("""sel => { const b = document.querySelector(sel), probe = document.createElement('span');
          probe.style.color = 'var(--danger-bg)'; document.body.append(probe);
          const want = getComputedStyle(probe).color; probe.remove(); return [getComputedStyle(b).backgroundColor, want]; }""", confirm)
        assert colours[0] == colours[1], colours
        # The empty status line stays rendered: app.js focuses it as soon as Delete is pressed.
        message = root.locator(".body-delete-review-scroll > .message")
        assert message.evaluate("n => n.textContent === '' && getComputedStyle(n).display !== 'none'")
        message.evaluate("n => n.focus()")
        assert message.evaluate("n => n === document.activeElement")
        assert errors == []
    finally:
        page.close()
