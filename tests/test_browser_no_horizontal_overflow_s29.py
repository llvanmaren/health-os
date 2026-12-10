"""S29: nothing on any tab may cross the right edge of the owner's phone.

The 10 Nov device feedback opens with "some text boxes go off the side".
Three separate things were doing it on v142, and none of them showed up as a
scrollbar, because `body { overflow-x: clip }` eats the scroll and leaves the
clipping:

* a cardio session and a body-history entry are `details.timeline-item`, and
  the `display: flex` they inherited laid summary, note and the Edit/Delete
  pair out on one line, so both buttons sat past the right edge at 430px and
  at 375px;
* the suggested-target explanation is hoisted into the exercise head by
  `display: contents`, where `flex-basis: 100%` with the default shrink
  squeezed it to **zero** width and spilled 720px of text to the right;
* the desktop template editor put six 44px controls on one row inside a
  360px rail.

So the assertion is per element, not per document: every visible box's right
edge has to be inside the viewport, *and* the document must not scroll
sideways. The shell is served from disk and every `/api/*` call is stubbed,
so this holds no database and no real health data; the rows below are drawn
by calling the shipped renderers with invented values.
"""
import pytest

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401

PHONES = [(430, 932), (375, 812)]

# Every box that is painted, with the two legitimate exceptions named.
# `.sr-only` is parked off-screen on purpose, and the explorer's plot declares
# `overflow: visible` so a focus ring can sit outside its own box.
OVERFLOW = r"""() => {
    const out = [];
    for (const el of document.querySelectorAll('body *')) {
        if (el.closest('.sr-only, #weight-explorer-plot svg')) continue;
        const style = getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') continue;
        const box = el.getBoundingClientRect();
        if (box.width === 0 && box.height === 0) continue;
        if (box.right > innerWidth + 0.5 || box.left < -0.5) {
            out.push(`${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}`
                + `.${String(el.className.baseVal ?? el.className).trim().replace(/\s+/g, '.')}`
                + ` [${Math.round(box.left)}, ${Math.round(box.right)}] of ${innerWidth}`);
        }
    }
    return out;
}"""

TABS = ["overview-panel", "nutrition-panel", "workouts-panel", "trends-panel", "settings-panel"]

# Synthetic rows, invented here: three walks and three weigh-ins, each with the
# Edit/Delete pair the owner's screenshots show running off the side.
SEED_ROWS = """() => {
    renderCardioSessions([
        {id: 1, date: '2026-11-09', activity: 'walk', duration_min: 30,
         distance_km: 3.2, effort: 'moderate', note: 'Synthetic evening loop'},
        {id: 2, date: '2026-11-05', activity: 'run', duration_min: 31,
         distance_km: 5.6, effort: 'hard', note: ''},
        {id: 3, date: '2026-11-04', activity: 'bike', duration_min: 55,
         distance_km: 18.2, effort: 'easy', note: ''},
    ]);
    renderBodyMetricHistory([
        {id: 1, date: '2026-11-09', weight_kg: 71.6, body_fat_pct: 14.2, waist_cm: 81},
        {id: 2, date: '2026-11-08', weight_kg: 71.4, body_fat_pct: null, waist_cm: null},
    ]);
}"""

OPEN_ROWS = """selector => document.querySelectorAll(selector)
    .forEach(row => { row.open = true; })"""

# The longest exercise name in the owner's own library, with the suggestion the
# server offers for it: the pair that produced the 720px spill.
SEED_SESSION = """() => {
    document.querySelector('#sets').replaceChildren();
    addExerciseGroup('ISO-Lateral High Row (Plate Loaded)', 3);
    suggestedTargets = {'iso-lateral high row (plate loaded)': {
        available: true, kind: 'hold', target_display: '40.8 kg \\u00d7 10',
        rationale: 'the same load as last time', history_count: 2,
        source: {date: '2026-11-06'}}};
    document.querySelectorAll('.exercise-block').forEach(renderSuggestedTargetInto);
}"""


def _assert_inside(page, scene: str) -> None:
    offenders = page.evaluate(OVERFLOW)
    assert not offenders, f"{scene}: {offenders[:8]}"
    assert page.evaluate("() => document.documentElement.scrollWidth"
                         " <= document.documentElement.clientWidth"), scene


def _phone(browser, shell_server, width, height):  # noqa: F811
    page = browser.new_page(viewport={"width": width, "height": height},
                            has_touch=True, is_mobile=True)
    _route_api(page, {"expired": False})
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=20000)
    return page


def _open_tab(page, target: str) -> bool:
    button = page.locator(f'.tab-button[data-target="{target}"]')
    if button.count() == 0:
        return False
    button.click()
    page.wait_for_selector(f"#{target}:not(.hidden)", timeout=15000)
    # The shell marks the live tab with aria-current; measuring before it
    # lands measures a panel that is still being written.
    page.wait_for_function(
        "target => !!document.querySelector("
        "`.tab-button[data-target='${target}'][aria-current]`)",
        arg=target, timeout=15000)
    page.wait_for_timeout(150)
    return True


@pytest.mark.parametrize("width,height", PHONES)
def test_no_tab_crosses_the_right_edge_of_the_phone(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height)
    try:
        for target in TABS:
            if not _open_tab(page, target):
                continue
            _assert_inside(page, f"{width}px {target}")
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_list_rows_keep_their_edit_and_delete_inside(browser, shell_server, width, height):  # noqa: F811
    """Cardio on Workouts and Recent body metrics on Trends.

    Both are `details.timeline-item`, and both put Edit and Delete past the
    right edge on v142 at either width.
    """
    page = _phone(browser, shell_server, width, height)
    try:
        assert _open_tab(page, "workouts-panel")
        # The tab's own load replaces the list from the stub, which answers
        # with no sessions; seed once it has settled rather than racing it.
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:  # pragma: no cover - timing only
            pass
        page.evaluate(SEED_ROWS)
        page.wait_for_selector("#cardio-list details.timeline-item .mini-actions button",
                               state="attached", timeout=10000)
        # Closed first. `display: flex` on a <details> hoists its children into
        # the row whatever the open state is, so the pair was painted off the
        # right edge even with the row shut -- which is how the owner met it.
        _assert_inside(page, f"{width}px cardio rows, collapsed")
        page.evaluate(OPEN_ROWS, "#cardio-list details.timeline-item")
        page.wait_for_timeout(100)
        _assert_inside(page, f"{width}px cardio rows, expanded")

        assert _open_tab(page, "trends-panel")
        # Recent body metrics live behind the body-metric disclosure.
        page.evaluate("() => { document.querySelector('#body-metric-entry').open = true; }")
        page.evaluate(SEED_ROWS)
        page.wait_for_selector("#body-history details.timeline-item .mini-actions button",
                               state="attached", timeout=10000)
        _assert_inside(page, f"{width}px body history rows, collapsed")
        page.evaluate(OPEN_ROWS, "#body-history details.timeline-item")
        page.wait_for_timeout(100)
        _assert_inside(page, f"{width}px body history rows, expanded")
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_an_active_session_with_a_long_exercise_name_stays_inside(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height)
    try:
        assert _open_tab(page, "workouts-panel")
        page.locator("#start-workout").click()
        page.evaluate(SEED_SESSION)
        page.wait_for_selector(".suggested-pill", timeout=15000)
        page.wait_for_timeout(150)
        _assert_inside(page, f"{width}px active session, suggestion closed")
        # Open it: the explanation is a full-width row of the head, not a
        # zero-width column spilling off the side.
        page.locator(".suggested-pill").first.click()
        page.wait_for_timeout(150)
        assert page.locator(".suggested-explanation").first.is_visible()
        _assert_inside(page, f"{width}px active session, suggestion open")
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_every_nutrition_library_section_opens_inside_the_phone(browser, shell_server, width, height):  # noqa: F811
    """Pantry & shopping, Copy a past day, Saved meals, Recipes, daily totals.

    Each one holds an `input[type=date]`, a select or a form grid, which is
    where the owner's screenshots show the boxes running off the side.
    """
    page = _phone(browser, shell_server, width, height)
    try:
        assert _open_tab(page, "nutrition-panel")
        sections = page.locator("#nutrition-library details")
        count = sections.count()
        assert count >= 4, count
        for index in range(count):
            label = page.evaluate(
                "index => document.querySelectorAll('#nutrition-library details')[index]"
                ".querySelector('summary').textContent.trim().slice(0, 40)", index)
            page.evaluate(
                "index => document.querySelectorAll('#nutrition-library details')"
                ".forEach((node, i) => { node.open = i === index; })", index)
            page.wait_for_timeout(150)
            _assert_inside(page, f"{width}px nutrition library: {label}")
    finally:
        page.close()
