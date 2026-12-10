"""S30: the Plates chip always works, and opening it does not crowd the screen.

Owner device report on v143, mid-workout: *"the plates button in the workout
tracker does not work sometimes, and when it's open everything gets cramped."*
Two defects, both reproduced here against the shipped shell:

* **The chip could do nothing at all.** ``renderPlatesStrip`` only draws for a
  focused ``.set-weight`` field, so tapping Plates with nothing focused, or
  with the reps field focused, set a flag and painted nothing. Worse, the
  document-level outside-tap handler treated the chip -- which lives in
  ``.mini-actions``, outside ``.workout-keypad`` -- as a tap outside the dock,
  so tapping it *with* a weight field focused tore the whole keypad down.
* **The open strip pushed the keypad to half the screen.** ``.plates-strip``
  had a definite grid column and no row, so auto-placement had to walk it past
  the four rows the -/+/Next column occupies: three empty cells, the strip
  under them, and the twelve digits spilling into a fourth column below that.
  The row the lifter was typing into ended up behind the dock.

Every number below is invented. The shell is served from disk and every
``/api/*`` call is stubbed, so this test holds no database and no real health
data.
"""
import pytest

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401

PHONES = [(430, 932), (375, 812)]

# A barbell lift and a cable movement, with the loads already in the fields:
# the shape of the owner's own session when he filed the report.
SEED_SESSION = """() => {
    document.querySelector('#sets').replaceChildren();
    addExerciseGroup('Squat', 3);
    addExerciseGroup('Triceps Pressdown', 3);
    for (const [exercise, load] of [['Squat', '100'], ['Triceps Pressdown', '20']]) {
        document.querySelectorAll(
            `.exercise-block[data-exercise="${exercise}"] .set-weight`
        ).forEach(input => { input.value = load; });
    }
    document.querySelectorAll('.set-reps').forEach(input => { input.value = '5'; });
}"""

# Every box the lifter has to be able to read while a set is being entered.
# Occlusion is measured the way a thumb meets the glass: elementFromPoint at
# the box's own centre and at two inset corners has to land on it or inside it.
GEOMETRY = r"""() => {
  const rect = el => { const r = el.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left, right: r.right,
            width: r.width, height: r.height}; };
  const shown = el => {
    if (!el) return false;
    const style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (el.hasAttribute('hidden')) return false;
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0;
  };
  const covered = el => {
    const r = el.getBoundingClientRect();
    const points = [[r.left + r.width / 2, r.top + r.height / 2],
                    [r.left + Math.min(12, r.width / 2), r.top + Math.min(10, r.height / 2)],
                    [r.right - Math.min(12, r.width / 2), r.bottom - Math.min(10, r.height / 2)]];
    for (const [x, y] of points) {
      if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return 'outside the viewport';
      const hit = document.elementFromPoint(x, y);
      if (!hit) return 'nothing at that point';
      if (hit === el || el.contains(hit) || hit.contains(el)) continue;
      return `${hit.tagName.toLowerCase()}${hit.id ? '#' + hit.id : ''}`
        + `.${String(hit.className || '').trim().replace(/\s+/g, '.')}`;
    }
    return null;
  };
  // The app's own answer to "which set", not DOM focus: tapping the Plates
  // chip focuses the chip while the keypad still belongs to the field.
  const active = typeof activeWorkoutInput !== 'undefined' && activeWorkoutInput
    ? activeWorkoutInput : document.activeElement;
  const row = active && active.closest ? active.closest('.set-row') : null;
  const block = row ? row.closest('.exercise-block') : null;
  const strip = document.querySelector('#plates-strip');
  const named = {
    'rest band': document.querySelector('#workouts-panel .rest-pill:not(.hidden)'),
    'session bar': document.querySelector('#workouts-panel .strong-topbar:not(.hidden)'),
    'exercise title': block ? block.querySelector('.exercise-head h3') : null,
    'active set row': row,
    'keypad dock': document.querySelector('#workout-keypad:not(.hidden)'),
    'plates strip': strip && !strip.hidden ? strip : null,
  };
  const present = [], missing = [], offscreen = [], obstructed = [], overlaps = [];
  for (const [name, el] of Object.entries(named)) {
    if (!shown(el)) { missing.push(name); continue; }
    const box = rect(el);
    present.push([name, el, box]);
    if (box.top < -0.5 || box.bottom > innerHeight + 0.5
        || box.left < -0.5 || box.right > innerWidth + 0.5) {
      offscreen.push(`${name} [${Math.round(box.top)}, ${Math.round(box.bottom)}]`);
    }
    const by = covered(el);
    if (by) obstructed.push(`${name} covered by ${by}`);
  }
  for (let i = 0; i < present.length; i += 1) {
    for (let j = i + 1; j < present.length; j += 1) {
      const [an, ae, a] = present[i], [bn, be, b] = present[j];
      if (ae.contains(be) || be.contains(ae)) continue;
      const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (x > 0.5 && y > 0.5) {
        overlaps.push(`${an} x ${bn} (${Math.round(x)}x${Math.round(y)}px)`);
      }
    }
  }
  return {missing, offscreen, obstructed, overlaps,
          dockHeight: named['keypad dock'] ? rect(named['keypad dock']).height : 0,
          viewportHeight: innerHeight};
}"""

# The twelve digits must stay a three-column block. When the strip was placed
# by auto-flow they fell into four columns under an empty half-screen.
DIGIT_COLUMNS = """() => {
    const lefts = [...document.querySelectorAll('#workout-keypad .keypad-grid button')]
        .map(button => Math.round(button.getBoundingClientRect().left));
    return {columns: [...new Set(lefts)].length, keys: lefts.length};
}"""


def _phone(browser, shell_server, width=430, height=932):  # noqa: F811
    page = browser.new_page(viewport={"width": width, "height": height},
                            has_touch=True, is_mobile=True)
    _route_api(page, {"expired": False})
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=20000)
    page.locator('.tab-button[data-target="workouts-panel"]').click()
    page.wait_for_selector("#workouts-panel:not(.hidden)", timeout=15000)
    page.locator("#start-workout").click()
    page.evaluate(SEED_SESSION)
    page.wait_for_selector('.exercise-block[data-exercise="Squat"] .set-weight',
                           timeout=15000)
    page.wait_for_timeout(150)
    return page


def _chip(page, exercise="Squat"):
    # S35: Plates lives behind the exercise's ⋯ menu. Opening the menu is the
    # first tap and is not a tap outside the dock either; the chip is the same
    # button with the same handler, so everything below is asserted unchanged.
    block = page.locator(f'.exercise-block[data-exercise="{exercise}"]')
    block.locator('.exercise-menu-toggle').click()
    return block.locator('.plates-toggle')


def _strip_is_open(page) -> bool:
    return page.evaluate("() => { const s = document.querySelector('#plates-strip');"
                         " return !!(s && !s.hidden); }")


def _arrive(page, state: str) -> None:
    """Put the session into one of the four states the chip is tapped from."""
    squat = '.exercise-block[data-exercise="Squat"]'
    if state == "nothing focused":
        page.evaluate("() => document.activeElement && document.activeElement.blur()")
    elif state == "reps focused":
        page.locator(f"{squat} .set-reps").first.click()
    elif state == "weight focused":
        page.locator(f"{squat} .set-weight").first.click()
    elif state == "after completing a set":
        # Completing hands the keypad to the next set and starts the rest band.
        page.locator(f"{squat} .set-row .done-set").first.click()
    else:  # pragma: no cover - guard against a typo in the parameter list
        raise AssertionError(state)
    page.wait_for_timeout(300)


@pytest.mark.parametrize("state", ["nothing focused", "reps focused", "weight focused",
                                   "after completing a set"])
def test_the_plates_chip_opens_the_strip_from_every_state(browser, shell_server, state):  # noqa: F811
    page = _phone(browser, shell_server)
    try:
        _arrive(page, state)
        _chip(page).click()
        page.wait_for_timeout(300)

        assert _strip_is_open(page), f"Plates did nothing visible from: {state}"
        assert page.locator("#workout-keypad:not(.hidden)").count() == 1, (
            f"tapping Plates dismissed the keypad from: {state}")
        # It opened for *this* exercise's own set, with that set's weight.
        assert page.evaluate(
            "() => { const a = activeWorkoutInput;"
            " const b = a && a.closest ? a.closest('.exercise-block') : null;"
            " return !!(b && b.dataset.exercise === 'Squat'"
            "   && a.classList.contains('set-weight')); }"), state
        assert page.locator("#plates-target").inner_text().strip() == "100 kg"
        chips = page.locator("#plates-chips .plate-chip")
        assert [chip.inner_text().strip() for chip in chips.all()] == ["25", "15"]
    finally:
        page.close()


@pytest.mark.parametrize("state", ["nothing focused", "reps focused", "weight focused",
                                   "after completing a set"])
def test_tapping_the_chip_again_closes_the_strip_and_keeps_the_keypad(browser, shell_server, state):  # noqa: F811
    page = _phone(browser, shell_server)
    try:
        _arrive(page, state)
        _chip(page).click()
        page.wait_for_timeout(250)
        assert _strip_is_open(page), state

        _chip(page).click()
        page.wait_for_timeout(250)
        assert not _strip_is_open(page), f"the second tap did not close it: {state}"
        # The chip is a control for the dock, not a tap outside it.
        assert page.locator("#workout-keypad:not(.hidden)").count() == 1, state
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_nothing_is_crowded_with_the_rest_band_the_keypad_and_plates_open(browser, shell_server, width, height):  # noqa: F811
    """The owner's screenshot, asserted as rectangles."""
    page = _phone(browser, shell_server, width, height)
    try:
        page.locator('.exercise-block[data-exercise="Squat"] .set-row .done-set').first.click()
        page.wait_for_timeout(400)
        assert page.locator("#workouts-panel .rest-pill:not(.hidden)").count() == 1, (
            "completing a set must start the rest band")
        _chip(page).click()
        page.wait_for_timeout(400)
        assert _strip_is_open(page)

        report = page.evaluate(GEOMETRY)
        assert not report["missing"], report["missing"]
        assert not report["offscreen"], report["offscreen"]
        assert not report["obstructed"], report["obstructed"]
        assert not report["overlaps"], report["overlaps"]
        # The dock is a keypad, not the screen. Five rows of 50px plus the
        # strip and its padding is the whole of it.
        assert report["dockHeight"] <= report["viewportHeight"] * 0.45, report
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_digits_stay_a_three_column_block_whether_plates_are_open_or_shut(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height)
    try:
        page.locator('.exercise-block[data-exercise="Squat"] .set-weight').first.click()
        page.wait_for_timeout(300)
        shut = page.evaluate(DIGIT_COLUMNS)
        shut_height = page.evaluate(
            "() => document.querySelector('#workout-keypad').getBoundingClientRect().height")
        assert shut == {"columns": 3, "keys": 12}, shut

        _chip(page).click()
        page.wait_for_timeout(300)
        assert _strip_is_open(page)
        assert page.evaluate(DIGIT_COLUMNS) == {"columns": 3, "keys": 12}
        open_height = page.evaluate(
            "() => document.querySelector('#workout-keypad').getBoundingClientRect().height")
        # One row, not four: the strip costs the dock a single line.
        assert open_height - shut_height <= 72, (shut_height, open_height)
    finally:
        page.close()


def test_a_cable_movement_says_there_is_no_plate_math(browser, shell_server):  # noqa: F811
    """P1: a stack has no bar and no side, so "just the bar" was a fiction.

    **Declared change, S32.** The cable movement has no Plates chip on it any
    more -- that is S32's other half, and it is the same rule as this verdict,
    asked of the same function. The verdict itself is unchanged and still
    reachable: the strip belongs to the focused weight field, so moving from a
    bar lift to a cable one with plates open is the path a lifter takes, and
    it still has to say the true thing.
    """
    page = _phone(browser, shell_server)
    try:
        _chip(page, "Squat").click()
        page.wait_for_timeout(300)
        assert _strip_is_open(page)
        page.locator('.exercise-block[data-exercise="Triceps Pressdown"] .set-weight').first.click()
        page.wait_for_timeout(400)
        assert _strip_is_open(page)
        assert page.locator("#plates-chips").inner_text().strip() == (
            "No plate math for this exercise")
        # No per-side reading and no bar cycle either: neither means anything.
        assert not page.locator("#plates-bar").is_visible()
        assert not page.locator("#plates-strip .plates-head").is_visible()
    finally:
        page.close()


def test_a_load_under_the_bar_says_so_rather_than_just_the_bar(browser, shell_server):  # noqa: F811
    page = _phone(browser, shell_server)
    try:
        page.evaluate("""() => document.querySelectorAll(
            '.exercise-block[data-exercise="Squat"] .set-weight'
        ).forEach(input => { input.value = '10'; })""")
        _chip(page).click()
        page.wait_for_timeout(300)
        assert _strip_is_open(page)
        assert page.locator("#plates-chips").inner_text().strip() == "Under the 20 kg bar"
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_exercise_title_arrives_with_the_set_the_keypad_opens_on(browser, shell_server, width, height):  # noqa: F811
    """"Triceps Pressd…" was half under the session bar in the owner's shot.

    **Declared change, S31.** This slice originally answered that by pinning
    the worked exercise's head under the bands. On the owner's device that
    produced the next report -- *"the exercise controls of the exercise I'm in
    also stay and then scroll away"* -- with the chip row coming to rest half
    on top of set 1. A sticky header cannot both stick and never overlap the
    rows that scroll under it, so S31 takes the shelf away and keeps the
    guarantee where it is actually needed: opening the keypad on a set brings
    that exercise's name into the readable band with it, uncovered, and the
    bar it would otherwise slide under is opaque rather than glass. Scrolling
    the list by hand is scrolling: the title leaves the way every other line
    of the page leaves. ``tests/test_browser_keypad_scroll_s31.py`` holds the
    rest of that contract.
    """
    page = _phone(browser, shell_server, width, height)
    try:
        page.locator('.exercise-block[data-exercise="Squat"] .set-row .done-set').first.click()
        page.wait_for_timeout(300)
        # **Declared change, S32.** A cable movement has no Plates chip; the
        # keypad this test is about opens on the field, which is what the chip
        # did internally anyway.
        page.locator('.exercise-block[data-exercise="Triceps Pressdown"] .set-weight').first.click()
        page.wait_for_timeout(900)

        title = page.locator(
            '.exercise-block[data-exercise="Triceps Pressdown"] .exercise-head h3')
        assert title.inner_text().strip() == "Triceps Pressdown"
        readable = page.evaluate("""() => {
            const el = document.querySelector(
                '.exercise-block[data-exercise="Triceps Pressdown"] .exercise-head h3');
            const box = el.getBoundingClientRect();
            if (box.top < 0 || box.bottom > innerHeight) return 'off the screen';
            for (const [x, y] of [[box.left + box.width / 2, box.top + box.height / 2],
                                  [box.left + 6, box.top + 4],
                                  [box.right - 6, box.bottom - 4]]) {
                const hit = document.elementFromPoint(x, y);
                if (hit === el || el.contains(hit)) continue;
                return `${hit.tagName.toLowerCase()}.${String(hit.className || '').trim()}`;
            }
            return null;
        }""")
        assert readable is None, f"the exercise title is {readable}"
        # Nothing in the card is pinned any more, so nothing in it can come to
        # rest on a set row.
        positions = page.evaluate("""() => ['.exercise-head', '.mini-actions'].map(selector =>
            getComputedStyle(document.querySelector(
                `.exercise-block[data-exercise="Triceps Pressdown"] > ${selector}`
            )).position)""")
        # S38 (declared): the ⋯ menu is a popover now (absolute in its block,
        # it scrolls with the card); still nothing in the card is pinned.
        assert positions[0] == "static", positions
        assert not {"sticky", "fixed"} & set(positions), positions
    finally:
        page.close()
