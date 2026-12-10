"""S38: gym feedback fixes, as browser checks.

* the exercise ⋯ menu and the target chip's explanation are popovers: opening
  either moves nothing (the set table's top is where it was), they stay on the
  screen and clear of the dock (the menu opens upward near it), an outside tap
  or Escape closes them, focus goes in and comes back, and only one of the two
  is open at a time;
* the dock shows the elapsed time beside the set count and it ticks from the
  header's one interval;
* (the diary half of S38 is ``tests/test_browser_diary_rows_s38.py``: its
  fixture runs its own Playwright, which cannot share a module with this one).

Every number is invented. The shell is served from disk and every /api/* call
is stubbed. No real health data is involved.
"""
import re
from pathlib import Path

import pytest

from tests.test_browser_session_expiry_v70 import browser, shell_server  # noqa: F401
from tests.test_browser_session_strip_s32 import _phone

PHONES = [(430, 932), (375, 812)]
APP_JS = (Path(__file__).resolve().parents[1] / "app/static/app.js").read_text()

RECT = "el => { const b = el.getBoundingClientRect(); return {top: b.top, bottom: b.bottom, left: b.left, right: b.right, width: b.width, height: b.height}; }"
# Where each exercise's table header sits in the page (scroll-independent).
TABLE_TOPS = "() => [...document.querySelectorAll('#sets .exercise-block .strong-table-head')].map(h => Math.round((h.getBoundingClientRect().top + scrollY) * 10) / 10)"
DOCK_TOP = "() => document.querySelector('#workouts-panel .strong-topbar').getBoundingClientRect().top"
ACTIVE = "() => { const a = document.activeElement; return a ? (a.className || a.tagName) : null; }"

TARGETS = """() => {
    suggestedTargets = {
        'incline bench press': {available: true, kind: 'rebuild', target_display: '115 lb × 11',
            rationale: 'Repeat your latest top set of 115 lb × 11 to rebuild toward your best of 135 lb × 9.',
            source: {date: '2026-11-09'}, history_count: 5},
        'incline bench press (dumbbell)': {available: true, kind: 'progress', target_display: '60 lb × 11',
            rationale: 'Aim for 60 lb × 11: the same load as your latest top set, plus exactly one rep.',
            source: {date: '2026-11-09'}, history_count: 5}};
    document.querySelectorAll('#sets .exercise-block').forEach(renderSuggestedTargetInto);
}"""


def _block(page, index):
    return page.locator("#sets .exercise-block").nth(index)


def _inside_screen_and_above_dock(page, box):
    width = page.evaluate("() => document.documentElement.clientWidth")
    assert box["left"] >= 0 and box["right"] <= width + 0.5, box
    assert box["top"] >= 0 and box["bottom"] <= page.evaluate(DOCK_TOP) + 0.5, box
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width,height", PHONES)
def test_the_exercise_menu_floats_over_the_card(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height, "light")
    try:
        page.evaluate("() => { dismissWorkoutKeypad(); scrollTo(0, 0); }")
        page.wait_for_timeout(200)
        block = _block(page, 0)
        toggle = block.locator(".exercise-menu-toggle")
        menu = block.locator(":scope > .exercise-menu")
        before = page.evaluate(TABLE_TOPS)
        toggle.click()
        page.wait_for_timeout(150)
        assert toggle.get_attribute("aria-expanded") == "true" and menu.is_visible()
        # No layout shift: every table is where it was.
        assert page.evaluate(TABLE_TOPS) == before
        assert menu.evaluate("m => getComputedStyle(m).position") == "absolute"
        box = menu.evaluate(RECT)
        _inside_screen_and_above_dock(page, box)
        head = toggle.evaluate(RECT)
        assert box["top"] >= head["bottom"] - 0.5 and abs(box["right"] - head["right"]) <= 1, (box, head)
        # All four actions, unchanged, and focus on the first one.
        labels = [b.inner_text().strip() for b in menu.locator("button").all() if b.is_visible()]
        assert labels == ["Plates", "Edit sets", "Rename", "Remove"], labels
        assert page.evaluate(ACTIVE) == "compact plates-toggle"
        # Outside tap closes it.
        _block(page, 1).locator("h3").click()
        assert not menu.is_visible() and toggle.get_attribute("aria-expanded") == "false"
        assert page.evaluate(TABLE_TOPS) == before
        # Escape closes it and hands focus back to ⋯.
        toggle.click()
        assert menu.is_visible()
        page.keyboard.press("Escape")
        assert not menu.is_visible()
        assert page.evaluate("() => document.activeElement === document.querySelector('#sets .exercise-block .exercise-menu-toggle')")
        # An item closes it, still does its job, and focus is back on ⋯.
        toggle.click()
        block.locator(".edit-sets").click()
        assert not menu.is_visible()
        assert block.evaluate("b => b.classList.contains('is-editing-sets')")
        assert page.evaluate("() => document.activeElement === document.querySelector('#sets .exercise-block .exercise-menu-toggle')")
        block.locator(":scope > .exercise-head > .exercise-edit-done").click()
        # One menu at a time.
        toggle.click()
        _block(page, 1).locator(".exercise-menu-toggle").click()
        assert page.locator("#sets .exercise-menu:not([hidden])").count() == 1
        assert not menu.is_visible()
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_menu_opens_upward_near_the_dock(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height, "light")
    try:
        page.evaluate("() => dismissWorkoutKeypad()")
        page.evaluate("""() => {
            const toggle = document.querySelectorAll('#sets .exercise-menu-toggle')[4];
            const dock = document.querySelector('#workouts-panel .strong-topbar').getBoundingClientRect().top;
            scrollTo(0, toggle.getBoundingClientRect().top + scrollY - (dock - 70));
        }""")
        page.wait_for_timeout(300)
        block = _block(page, 4)
        toggle = block.locator(".exercise-menu-toggle")
        before = page.evaluate(TABLE_TOPS)
        toggle.click()
        page.wait_for_timeout(150)
        menu = block.locator(":scope > .exercise-menu")
        box, head = menu.evaluate(RECT), toggle.evaluate(RECT)
        assert menu.evaluate("m => m.classList.contains('opens-up')")
        assert box["bottom"] <= head["top"] + 0.5, (box, head)
        _inside_screen_and_above_dock(page, box)
        assert page.evaluate(TABLE_TOPS) == before
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_target_chip_explanation_is_a_popover(browser, shell_server, width, height, scheme):  # noqa: F811
    page = _phone(browser, shell_server, width, height, scheme)
    try:
        page.evaluate("() => { dismissWorkoutKeypad(); scrollTo(0, 0); }")
        page.evaluate(TARGETS)
        page.wait_for_timeout(200)
        chip = _block(page, 0).locator(".suggested-pill")
        assert " ".join(chip.inner_text().split()) == "Hold 115 × 11"
        explanation = _block(page, 0).locator(".suggested-explanation")
        before = page.evaluate(TABLE_TOPS)
        chip.click()
        page.wait_for_timeout(150)
        assert explanation.is_visible()
        assert page.evaluate(TABLE_TOPS) == before
        assert explanation.evaluate("e => getComputedStyle(e).position") == "absolute"
        box, pill = explanation.evaluate(RECT), chip.evaluate(RECT)
        _inside_screen_and_above_dock(page, box)
        assert box["top"] >= pill["bottom"] - 0.5 and abs(box["right"] - pill["right"]) <= 1, (box, pill)
        assert "rebuild toward your best" in explanation.inner_text()
        assert page.evaluate(ACTIVE) == "suggested-explanation"
        # A tap inside the popover keeps it; an outside tap closes it.
        explanation.click()
        assert explanation.is_visible()
        _block(page, 1).locator("h3").click()
        assert not explanation.is_visible()
        # Escape closes it and focus returns to the chip.
        chip.click()
        assert explanation.is_visible()
        page.keyboard.press("Escape")
        assert not explanation.is_visible()
        assert page.evaluate("() => document.activeElement === document.querySelector('#sets .suggested-pill')")
        # Opening one closes the other, both ways.
        chip.click()
        _block(page, 0).locator(".exercise-menu-toggle").click()
        assert not explanation.is_visible()
        assert _block(page, 0).locator(":scope > .exercise-menu").is_visible()
        chip.click()
        assert explanation.is_visible()
        assert page.locator("#sets .exercise-menu:not([hidden])").count() == 0
        # The chip again closes it, and nothing was written into a set.
        chip.click()
        assert not explanation.is_visible()
        assert page.evaluate(TABLE_TOPS) == before
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_dock_shows_the_ticking_elapsed_time(browser, shell_server, width, height, scheme):  # noqa: F811
    page = _phone(browser, shell_server, width, height, scheme)
    try:
        page.evaluate("() => { dismissWorkoutKeypad(); workoutStartTime = Date.now() - 276000; updateElapsed(); }")
        dock = page.locator("#workouts-panel .strong-topbar .session-elapsed")
        assert dock.is_visible() and dock.get_attribute("aria-hidden") == "true"
        first = dock.inner_text().strip()
        assert first in {"4:36", "4:37"}, first
        assert first == page.locator("#workout-elapsed").inner_text().strip()
        # "4:36 · 0 of 21 sets": the dot is drawn, the count is the live region.
        assert dock.evaluate("e => getComputedStyle(e, '::after').content") == '"·"'
        assert re.fullmatch(r"\d+ of \d+ sets", page.locator("#workouts-panel .strong-topbar .session-progress").inner_text().strip())
        assert "tabular-nums" in dock.evaluate("e => getComputedStyle(e).fontVariantNumeric")
        # It ticks on its own, from the header's interval.
        page.wait_for_timeout(2100)
        later = dock.inner_text().strip()
        assert later != first and later == page.locator("#workout-elapsed").inner_text().strip(), (first, later)
        # It fits beside Finish on one line, inside the screen.
        stack = page.locator("#workouts-panel .strong-topbar .timer-stack").evaluate(RECT)
        finish = page.locator("#finish-workout").evaluate(RECT)
        assert stack["right"] <= finish["left"] + 0.5 and stack["height"] <= 24, (stack, finish)
        assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
        # Resting, the dock is the rest band again (time and count step aside).
        page.locator(".exercise-block .set-row .done-set").first.click()
        page.wait_for_timeout(500)
        page.evaluate("() => dismissWorkoutKeypad()")
        assert page.locator("#workouts-panel .rest-pill").is_visible() and not dock.is_visible()
    finally:
        page.close()


def test_the_elapsed_time_has_one_interval():
    assert APP_JS.count("setInterval(updateElapsed") == 1
    assert "dockElapsed.textContent = text" in APP_JS.split("function updateElapsed()", 1)[1].split("\n    }\n", 1)[0]
