"""S36 (Design 4/5): the session header, one dock and the keypad.

DESIGN-SPEC §3.3 / §3.4 / §8 Slice 4, as browser checks:

* the header is the session name, "m:ss elapsed · n of N sets" and ⋯ --
  the page title and date step aside while a session runs;
* the rest timer is in the same bar as Finish (−30, +30, Skip and a 2px
  line along the top edge), not a band floating over the sets;
* the keypad is attached under that bar, its side keys print the step the
  focused field moves by (−2.5/+2.5 on weight, −1/+1 on reps), and Next
  moves on;
* the last set of the last exercise scrolls clear of the dock, keypad open
  and shut;
* on the desktop rest and Finish are the rail's first group and never cover
  "Save as template".

Every number is invented; the shell is served from disk and every /api/*
call is stubbed, so no database and no real health data are involved.
"""
import re

import pytest

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401
from tests.test_browser_session_strip_s32 import SEED_SESSION, _phone

PHONES = [(430, 932), (375, 812)]

RECT = "el => { const b = el.getBoundingClientRect(); return {top: b.top, bottom: b.bottom, left: b.left, right: b.right, width: b.width, height: b.height}; }"


def _rect(page, selector):
    return page.locator(selector).first.evaluate(RECT)


def _tick_first_set_and_close_keypad(page):
    page.locator(".exercise-block .set-row .done-set").first.click()
    page.wait_for_timeout(600)
    page.evaluate("() => dismissWorkoutKeypad()")
    page.wait_for_timeout(300)


@pytest.mark.parametrize("width,height", PHONES)
def test_the_session_header_is_name_time_count_and_options(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height, "light")
    try:
        page.evaluate("() => scrollTo(0, 0)")
        page.wait_for_timeout(300)
        assert not page.locator("#app-card > .page-header").is_visible()
        assert page.locator("#active-workout-title").is_visible()
        meta = page.locator("#workout-session-meta")
        assert meta.is_visible()
        assert re.fullmatch(r"\d+:\d\d elapsed · \d+ of \d+ sets", meta.inner_text().strip()), meta.inner_text()
        options = page.locator("#workouts-panel .workout-options > summary")
        assert options.get_attribute("aria-label") == "Session options"
        box = options.bounding_box()
        assert box["width"] >= 44 and box["height"] >= 44
        head = _rect(page, "#workouts-panel .strong-workout-head")
        # One row: ⋯ is level with the name, at the right edge, and the title
        # does not run under it.
        assert box["y"] < head["bottom"] and box["y"] + box["height"] > head["top"], (box, head)
        title = _rect(page, "#active-workout-title")
        assert title["right"] <= box["x"] + 0.5, (title, box)
        assert box["x"] + box["width"] <= width + 0.5
        # The first exercise group starts right under the header.
        first = _rect(page, ".exercise-block")
        assert first["top"] - head["bottom"] <= 24, (head, first)
        # Opening ⋯ still lays out the session options.
        options.click()
        page.wait_for_timeout(200)
        assert page.locator("#workout-rpe-enabled").is_visible()
        options.click()
        # Idle: the page header is back and the session line is gone.
        page.evaluate("() => setWorkoutActive(false)")
        page.wait_for_timeout(200)
        assert page.locator("#app-card > .page-header").is_visible()
        assert not meta.is_visible()
        assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_rest_timer_is_in_the_same_bar_as_finish(browser, shell_server, width, height, scheme):  # noqa: F811
    page = _phone(browser, shell_server, width, height, scheme)
    try:
        strip_before = _rect(page, "#workouts-panel .strong-topbar")
        assert page.locator("#workouts-panel .strong-topbar .session-progress").is_visible()
        _tick_first_set_and_close_keypad(page)
        pill = page.locator("#workouts-panel .rest-pill")
        assert pill.is_visible()
        state = page.evaluate("""() => {
            const strip = document.querySelector('#workouts-panel .strong-topbar');
            const pill = strip.querySelector('.rest-pill');
            const style = getComputedStyle(pill);
            const line = getComputedStyle(pill, '::before');
            const probe = document.createElement('span');
            probe.style.color = 'var(--ink)';
            document.body.appendChild(probe);
            const ink = getComputedStyle(probe).color;
            probe.remove();
            return {inside: !!pill && strip.contains(document.querySelector('#finish-workout')),
                    position: style.position,
                    borders: [style.borderTopWidth, style.borderRightWidth, style.borderBottomWidth, style.borderLeftWidth],
                    background: style.backgroundColor,
                    lineHeight: line.height, lineColor: line.backgroundColor, ink,
                    progressShown: getComputedStyle(strip.querySelector('.timer-stack')).display !== 'none'};
        }""")
        assert state["inside"], state
        assert state["position"] == "static", state
        assert state["borders"] == ["0px"] * 4, state
        assert state["background"] == "rgba(0, 0, 0, 0)", state
        assert state["lineHeight"] == "2px" and state["lineColor"] == state["ink"], state
        assert not state["progressShown"], state
        strip = _rect(page, "#workouts-panel .strong-topbar")
        rest = _rect(page, "#workouts-panel .rest-pill")
        finish = _rect(page, "#finish-workout")
        # Same bar, same row, and the bar did not change height for it.
        for box in (rest, finish):
            assert box["top"] >= strip["top"] - 0.5 and box["bottom"] <= strip["bottom"] + 0.5, (box, strip)
        assert min(rest["bottom"], finish["bottom"]) - max(rest["top"], finish["top"]) > 20, (rest, finish)
        assert rest["right"] <= finish["left"], (rest, finish)
        assert abs(strip["height"] - strip_before["height"]) <= 0.5, (strip_before, strip)
        assert abs(strip["height"] - 64) <= 1, strip
        for selector, label in (("#rest-minus", "−30"), ("#rest-plus", "+30"), ("#rest-skip", "Skip")):
            assert page.locator(selector).inner_text().strip() == label
            box = page.locator(selector).bounding_box()
            assert min(box["width"], box["height"]) >= 44, (selector, box)
        assert page.locator("#finish-workout").inner_text().strip() == "Finish"
        # Nothing on the screen is positioned over the sets except the bands
        # at the foot: the strip and the tab bar.
        floating = page.evaluate("""() => [...document.querySelectorAll('#workouts-panel *')]
            .filter(el => getComputedStyle(el).position === 'fixed' && el.getBoundingClientRect().height > 0)
            .map(el => el.className)""")
        assert floating == [page.locator("#workouts-panel .strong-topbar").get_attribute("class")], floating
        assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_keypad_is_attached_and_its_side_keys_name_their_step(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height, "light")
    try:
        _tick_first_set_and_close_keypad(page)
        row = page.locator('.exercise-block[data-exercise="Incline Bench Press"] .set-row').nth(1)
        weight, reps = row.locator(".set-weight"), row.locator(".set-reps")
        minus = page.locator('#workout-keypad [data-key="minus"]')
        plus = page.locator('#workout-keypad [data-key="plus"]')

        weight.click()
        page.wait_for_timeout(600)
        assert minus.inner_text().strip() == "−2.5" and plus.inner_text().strip() == "+2.5"
        assert plus.get_attribute("aria-label") == "Add 2.5"
        strip = _rect(page, "#workouts-panel .strong-topbar")
        keypad = _rect(page, "#workout-keypad")
        assert abs(strip["bottom"] - keypad["top"]) <= 1, (strip, keypad)
        assert page.locator("#workouts-panel .rest-pill").is_visible()
        before = float(weight.input_value())
        plus.click()
        assert float(weight.input_value()) == before + 2.5
        minus.click()
        minus.click()
        assert float(weight.input_value()) == before - 2.5

        reps.click()
        page.wait_for_timeout(400)
        assert minus.inner_text().strip() == "−1" and plus.inner_text().strip() == "+1"
        assert minus.get_attribute("aria-label") == "Subtract 1"
        before = int(reps.input_value())
        minus.click()
        assert int(reps.input_value()) == before - 1

        # Next moves on: reps of set 2 hands the keypad to set 3's weight.
        page.locator('#workout-keypad [data-key="next"]').click()
        page.wait_for_timeout(400)
        assert page.evaluate("""() => {
            const rows = [...document.querySelectorAll('.exercise-block[data-exercise="Incline Bench Press"] .set-row')];
            return activeWorkoutInput === rows[2].querySelector('.set-weight');
        }""")
        assert minus.inner_text().strip() == "−2.5"
        # Delete is a drawn icon with a name, not a glyph.
        delete = page.locator('#workout-keypad [data-key="backspace"]')
        assert delete.get_attribute("aria-label") == "Delete"
        assert delete.locator("svg").count() == 1 and delete.inner_text().strip() == ""
        keys = page.evaluate("""() => [...document.querySelectorAll('#workout-keypad .keypad-grid button')]
            .map(b => Math.round(b.getBoundingClientRect().height))""")
        assert set(keys) == {54}, keys
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_last_set_scrolls_clear_of_the_dock_keypad_open_and_shut(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height, "light")
    try:
        _tick_first_set_and_close_keypad(page)
        page.evaluate("""() => { const rows = [...document.querySelectorAll('.set-row')];
            const r = rows[rows.length - 1]; scrollTo(0, r.getBoundingClientRect().top + scrollY - innerHeight / 2); }""")
        page.wait_for_timeout(300)
        page.locator(".set-row").last.locator(".set-weight").click()
        page.wait_for_timeout(1200)
        assert page.locator("#workout-keypad:not(.hidden)").count() == 1
        row = page.locator(".set-row").last.evaluate(RECT)
        strip = _rect(page, "#workouts-panel .strong-topbar")
        assert row["top"] >= 0 and row["bottom"] <= strip["top"] + 0.5, (row, strip)
        # As high as the row can go while it stays the set being typed into.
        page.evaluate("""() => { const rows = [...document.querySelectorAll('.set-row')];
            const r = rows[rows.length - 1]; scrollTo(0, r.getBoundingClientRect().top + scrollY - 40); }""")
        page.wait_for_timeout(600)
        assert page.locator("#workout-keypad:not(.hidden)").count() == 1
        row = page.locator(".set-row").last.evaluate(RECT)
        assert row["top"] >= 0 and row["bottom"] <= _rect(page, "#workouts-panel .strong-topbar")["top"]
        # Shut: scrolled to the end, the last set and Add Exercises are clear.
        page.evaluate("() => dismissWorkoutKeypad()")
        page.evaluate("() => scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(500)
        strip = _rect(page, "#workouts-panel .strong-topbar")
        assert page.locator(".set-row").last.evaluate(RECT)["bottom"] <= strip["top"] + 0.5
        assert _rect(page, "#open-workout-exercise-picker")["bottom"] <= strip["top"] + 0.5
    finally:
        page.close()


def test_finish_still_asks_before_it_saves(browser, shell_server):  # noqa: F811
    """Finish keeps its existing confirm and save path; only its place changed."""
    page = _phone(browser, shell_server, 430, 932, "light")
    try:
        _tick_first_set_and_close_keypad(page)
        asked = []
        page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
        page.locator("#finish-workout").click()
        page.wait_for_timeout(300)
        assert asked and asked[0].startswith("Finish workout and save 1 performed set"), asked
        assert page.evaluate("() => workoutActive") is True
    finally:
        page.close()


@pytest.mark.parametrize("scroll", ["top", "last-exercise"])
def test_on_the_desktop_rest_and_finish_are_the_rails_first_group(browser, shell_server, scroll):  # noqa: F811
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    _route_api(page, {"expired": False})
    try:
        page.goto(shell_server, wait_until="load")
        page.wait_for_selector("#app-card:not(.hidden)", timeout=20000)
        page.locator('.tab-button[data-target="workouts-panel"]').first.click()
        page.wait_for_selector("#workouts-panel:not(.hidden)", timeout=15000)
        page.locator("#start-workout").click()
        page.evaluate(SEED_SESSION)
        page.wait_for_selector(".exercise-block .set-weight", timeout=15000)
        page.locator(".exercise-block .set-row .done-set").first.click()
        page.wait_for_timeout(500)
        if scroll == "last-exercise":
            page.locator(".exercise-block").last.scroll_into_view_if_needed()
            page.wait_for_timeout(400)
        assert page.locator("#workouts-panel .rest-pill").is_visible()
        assert page.evaluate("""() => {
            const rail = document.querySelector('#workout-session-sheet');
            return rail.firstElementChild === document.querySelector('#workouts-panel .strong-topbar');
        }""")
        rest = _rect(page, "#workouts-panel .rest-pill")
        finish = _rect(page, "#finish-workout")
        save = _rect(page, "#save-workout-template")
        rail = _rect(page, "#workout-session-sheet")
        for box in (rest, finish):
            assert box["left"] >= rail["left"] - 0.5 and box["right"] <= rail["right"] + 0.5, (box, rail)
            overlap_x = min(box["right"], save["right"]) - max(box["left"], save["left"])
            overlap_y = min(box["bottom"], save["bottom"]) - max(box["top"], save["top"])
            assert not (overlap_x > 0.5 and overlap_y > 0.5), (box, save)
        assert finish["top"] >= rest["bottom"] - 0.5
        assert save["top"] >= 0 and save["bottom"] <= 900, save
        hit = page.evaluate("""([x, y]) => document.elementFromPoint(x, y)?.id""",
                            [save["left"] + save["width"] / 2, save["top"] + save["height"] / 2])
        assert hit == "save-workout-template", hit
        assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.close()


# --------------------------------------------------------------------------
# S36 fix pass (DESIGN-REVIEW-S35-S36 items 1 and 3)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("width,height", PHONES)
def test_the_plates_bar_button_is_not_drawn_as_a_keypad_key(browser, shell_server, width, height):  # noqa: F811
    """The keypad key rule once reached #plates-bar: 24px/500, 54px tall,
    text touching both edges and 3px from the screen edge at 375."""
    page = _phone(browser, shell_server, width, height, "light")
    try:
        block = '.exercise-block[data-exercise="Incline Bench Press"]'
        page.locator(f"{block} .set-weight").first.click()
        page.wait_for_timeout(250)
        page.locator(f"{block} .exercise-menu-toggle").click()
        page.locator(f"{block} .plates-toggle").click()
        page.wait_for_timeout(400)
        assert page.locator("#plates-bar").is_visible()
        state = page.evaluate("""() => {
            const bar = document.querySelector('#plates-bar');
            const key = document.querySelector('#workout-keypad .keypad-grid [data-key="1"]');
            const s = getComputedStyle(bar), k = getComputedStyle(key);
            const b = bar.getBoundingClientRect();
            return {font: parseFloat(s.fontSize), weight: s.fontWeight, height: b.height,
                    padLeft: parseFloat(s.paddingLeft), padRight: parseFloat(s.paddingRight),
                    left: b.left, right: b.right, vw: innerWidth,
                    overflow: bar.scrollWidth - bar.clientWidth,
                    keyFont: parseFloat(k.fontSize), keyHeight: key.getBoundingClientRect().height};
        }""")
        assert state["font"] <= 14 and state["weight"] == "600", state
        assert 44 <= state["height"] < 54, state
        assert state["padLeft"] >= 8 and state["padRight"] >= 8 and state["overflow"] <= 0, state
        assert state["left"] >= 12 and state["right"] <= state["vw"] - 12, state
        # The keys themselves are unchanged.
        assert state["keyFont"] >= 22 and abs(state["keyHeight"] - 54) < 0.5, state
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_edit_sets_has_a_done_button_in_the_exercise_header(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height, "light")
    try:
        block = page.locator(".exercise-block").first
        done = block.locator(":scope > .exercise-head > .exercise-edit-done")
        assert not done.is_visible()
        block.locator(".exercise-menu-toggle").click()
        block.locator(".edit-sets").click()
        assert done.is_visible() and done.inner_text().strip() == "Done"
        remove = block.locator(".remove-set").first
        assert remove.is_visible() and remove.get_attribute("aria-label") == "Remove set"
        assert remove.locator("svg").count() == 1
        box = done.evaluate(RECT)
        head = block.locator(":scope > .exercise-head").evaluate(RECT)
        toggle = block.locator(".exercise-menu-toggle").evaluate(RECT)
        assert box["height"] >= 44 and box["right"] <= toggle["left"] + 0.5, (box, toggle)
        assert head["top"] - 0.5 <= box["top"] and box["bottom"] <= head["bottom"] + 0.5, (box, head)
        assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
        done.click()
        assert not block.evaluate("b => b.classList.contains('is-editing-sets')")
        assert block.locator(".edit-sets").get_attribute("aria-pressed") == "false"
        assert not done.is_visible() and not remove.is_visible()
    finally:
        page.close()


def test_the_focused_well_has_no_selection_box_and_keeps_its_ink(browser, shell_server):  # noqa: F811
    """DESIGN-REVIEW-S35-S36 item 4: ring only. `color: inherit` here would
    inherit the global ::selection accent-ink and blank the number."""
    page = _phone(browser, shell_server, 430, 932, "light")
    try:
        page.locator(".exercise-block .set-row .set-weight").first.click()
        page.wait_for_timeout(400)
        state = page.evaluate("""() => {
            const well = document.querySelector('.exercise-block .set-row .set-weight');
            const sel = getComputedStyle(well, '::selection');
            const probe = document.createElement('span');
            probe.style.color = 'var(--ink)';
            document.body.appendChild(probe);
            const ink = getComputedStyle(probe).color;
            probe.remove();
            return {bg: sel.backgroundColor, color: sel.color, ink};
        }""")
        assert state["bg"] == "rgba(0, 0, 0, 0)" and state["color"] == state["ink"], state
    finally:
        page.close()
