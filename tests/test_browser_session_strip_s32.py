"""S32: Finish & save is reachable at every scroll position, and the Plates
chip is only on the lifts that have plates.

Two open items from the owner's review of v145, both on his 15 Pro Max:

* **The session bar leaves with the card that holds it.** A sticky box is
  clamped by its own box, and the box here is one card in a long tab, so on a
  21-set session Finish & save is somewhere up the page. S31 proved both ways
  out of that card: back into the flow spends the <=205px the first exercise
  block has at 390px, and a reservation that arrives with the keypad moves
  every set row (pinned to 0.5px). S32 takes it out of the flow entirely -- a
  strip docked to the bottom of the screen, above the tab bar and above the
  keypad dock, with one reserve at the end of the panel that does not change
  when a keypad opens.
* **"Plates" was offered on cables, machines and dumbbells.** The chip now
  asks the same function the strip's own `no-bar` verdict asks.

Every number below is invented. The shell is served from disk and every
``/api/*`` call is stubbed, so this test holds no database and no real health
data.
"""
import pytest

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401

PHONES = [(430, 932), (375, 812)]
STEPS = ["top", "mid-card", "past-card", "bottom"]

# The shape of the owner's own session: seven lifts, 21 sets, in pounds. Three
# of the seven have no bar, one of those says so only in brackets, and one
# ("Lateral Raise") is in neither list and therefore keeps the chip.
SEED_SESSION = """() => {
    document.querySelector('#sets').replaceChildren();
    for (const [name, sets] of [['Incline Bench Press', 3],
                                ['Incline Bench Press (Dumbbell)', 3],
                                ['Chest Press (Machine)', 3], ['Cable Fly', 3],
                                ['Triceps Pressdown', 3], ['Overhead Press', 3],
                                ['Lateral Raise', 3]]) addExerciseGroup(name, sets);
    document.querySelectorAll('.set-weight').forEach(input => { input.value = '115'; });
    document.querySelectorAll('.set-reps').forEach(input => { input.value = '10'; });
}"""

# Which exercises offer plate maths, and which lifts the chip would be a lie
# on. The brief names the first eight; the last three are the owner's own
# session, where the implement is in brackets.
CHIP_CASES = [
    ("Bench Press (Barbell)", True), ("Squat", True), ("Deadlift", True),
    ("Cable Fly", False), ("Lat Pulldown", False), ("Dumbbell Curl", False),
    ("Leg Press Machine", False), ("Push Ups", False),
    ("Incline Bench Press (Dumbbell)", False), ("Chest Press (Machine)", False),
    # Neither list: a custom name keeps the chip rather than having plate
    # maths guessed away from it.
    ("Zercher Carry", True),
]

# Finish & save, as rectangles. "Reachable" is three separate claims: the pill
# is wholly on the screen, a thumb at its centre lands on it rather than on
# something painted over it, and the strip it sits in is not on top of another
# band or of the row being typed into.
REACH = r"""() => {
  const r = el => { const b = el.getBoundingClientRect();
    return {top: b.top, bottom: b.bottom, left: b.left, right: b.right,
            width: b.width, height: b.height}; };
  const shown = el => {
    if (!el) return false;
    if (el.hasAttribute('hidden') || el.classList.contains('hidden')) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    const b = el.getBoundingClientRect();
    return b.width > 0.5 && b.height > 0.5;
  };
  const onScreen = el => {
    const b = el.getBoundingClientRect();
    return b.bottom > 0.5 && b.top < innerHeight - 0.5;
  };
  const overlap = (a, b) => (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5)
    && (Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5);
  const ink = el => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const box = range.getBoundingClientRect();
    return box.width > 0.5 && box.height > 0.5 ? box : r(el);
  };

  const finish = document.querySelector('#finish-workout');
  const strip = document.querySelector('#workouts-panel .strong-topbar');
  const findings = [];
  if (!shown(finish) || !shown(strip)) return {findings: ['Finish & save is not on the screen']};

  const pill = r(finish);
  if (pill.top < -0.5 || pill.bottom > innerHeight + 0.5
      || pill.left < -0.5 || pill.right > innerWidth + 0.5) {
    findings.push(`Finish & save [${Math.round(pill.top)}, ${Math.round(pill.bottom)}]`
      + ` is not wholly inside ${innerWidth}x${innerHeight}`);
  }
  if (Math.min(pill.width, pill.height) < 44) {
    findings.push(`Finish & save is ${Math.round(pill.width)}x${Math.round(pill.height)}`);
  }
  // Well inside the box: the pill's own border-radius takes its corners out
  // of the hit test, which is not an obstruction.
  const y = pill.top + pill.height / 2;
  for (const x of [pill.left + pill.width / 2, pill.left + pill.width * 0.25,
                   pill.right - pill.width * 0.25]) {
    const hit = document.elementFromPoint(x, y);
    if (hit === finish || finish.contains(hit)) continue;
    findings.push(`Finish & save is behind ${hit ? hit.tagName.toLowerCase() : 'nothing'}`);
    break;
  }

  for (const [label, selector] of [['the tab bar', '#app-card > .tab-nav'],
                                   ['the keypad dock', '#workout-keypad'],
                                   ['the rest band', '#workouts-panel .rest-pill'],
                                   ['the page header', '#app-card > .page-header']]) {
    const band = document.querySelector(selector);
    if (!shown(band) || !onScreen(band) || band.contains(strip) || strip.contains(band)) continue;
    if (overlap(r(strip), r(band))) findings.push(`the session strip is on top of ${label}`);
  }
  // It sits *on* whatever is under it. A fixed box left with both a top and
  // a bottom anchor comes to rest halfway up the screen instead, with a
  // window of set list showing between it and the dock.
  let below = innerHeight;
  for (const selector of ['#workout-keypad', '#app-card > .tab-nav']) {
    const band = document.querySelector(selector);
    if (shown(band) && onScreen(band)) below = Math.min(below, r(band).top);
  }
  const seam = below - r(strip).bottom;
  if (seam > 2 || seam < -0.5) {
    findings.push(`the session strip is ${Math.round(seam)}px off the band below it`);
  }

  // The row being typed into, the session title and the Session options row
  // are the lines that may never come to rest under the strip.
  const active = (typeof activeWorkoutInput !== 'undefined' && activeWorkoutInput)
    ? activeWorkoutInput : null;
  for (const [label, el] of [
      ['the row being typed into', active && active.closest ? active.closest('.set-row') : null],
      ['the session title', document.querySelector('#active-workout-title')],
      ['the Session options row', document.querySelector('#workouts-panel .workout-options > summary')]]) {
    if (!el || !shown(el) || !onScreen(el) || strip.contains(el)) continue;
    if (overlap(ink(el), r(strip))) findings.push(`${label} is under the session strip`);
  }

  // No field of black: not under the header, and not between the end of the
  // content and the bands at the foot of the screen.
  const containers = new Set(['HTML', 'BODY', 'MAIN']);
  const isBackground = el => !el || containers.has(el.tagName)
    || el.id === 'app-card' || el.id === 'workouts-panel'
    || el.classList.contains('shell') || el.classList.contains('app-stack')
    || el.classList.contains('tab-panel');
  let floor = innerHeight - 1;
  for (const selector of ['#workouts-panel .strong-topbar', '#workout-keypad',
                          '#app-card > .tab-nav']) {
    const band = document.querySelector(selector);
    if (shown(band) && onScreen(band)) floor = Math.min(floor, r(band).top - 1);
  }
  const header = document.querySelector('#app-card > .page-header');
  const headerBottom = shown(header) ? r(header).bottom : 0;
  const middle = Math.round(innerWidth / 2);
  for (const [label, from, step] of [['under the header', Math.ceil(headerBottom) + 1, 4],
                                     ['above the bottom bands', Math.floor(floor), -4]]) {
    let band = 0;
    for (let probe = from; probe > Math.ceil(headerBottom) && probe < floor; probe += step) {
      if (!isBackground(document.elementFromPoint(middle, probe))) break;
      band += 4;
    }
    if (band > 48 && Math.ceil(headerBottom) + band < floor) {
      findings.push(`${band}px of empty background ${label}`);
    }
  }

  return {findings, strip: r(strip),
          reserve: parseFloat(getComputedStyle(
            document.querySelector('#workouts-panel')).paddingBottom)};
}"""

SCROLL = {
    "top": "() => scrollTo(0, 0)",
    "mid-card": """() => {
        const head = document.querySelector('.exercise-block .exercise-head');
        scrollTo(0, Math.max(0, scrollY + head.getBoundingClientRect().top - 40));
    }""",
    "past-card": """() => {
        const blocks = [...document.querySelectorAll('.exercise-block')];
        const last = blocks[blocks.length - 1];
        scrollTo(0, Math.max(0, scrollY + last.getBoundingClientRect().top - 120));
    }""",
    "bottom": "() => scrollTo(0, document.body.scrollHeight)",
}


def _phone(browser, shell_server, width=430, height=932, scheme="dark", seed=True):  # noqa: F811
    page = browser.new_page(viewport={"width": width, "height": height},
                            has_touch=True, is_mobile=True, color_scheme=scheme)
    page.add_init_script(
        "try { localStorage.setItem('health-os-workout-weight-unit-v1', 'lb');"
        " localStorage.setItem('personal-health-os-bar-weight',"
        " JSON.stringify({lb: 45, kg: 20})); } catch (error) {}")
    _route_api(page, {"expired": False})
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=20000)
    page.locator('.tab-button[data-target="workouts-panel"]').click()
    page.wait_for_selector("#workouts-panel:not(.hidden)", timeout=15000)
    page.locator("#start-workout").click()
    if seed:
        page.evaluate(SEED_SESSION)
        page.wait_for_selector(".exercise-block .set-weight", timeout=15000)
    page.wait_for_timeout(200)
    return page


# --------------------------------------------------------------------------
# P0: Finish & save is reachable at every scroll position
# --------------------------------------------------------------------------

@pytest.mark.parametrize("width,height", PHONES)
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_finish_and_save_is_on_the_screen_at_every_scroll_position(
        browser, shell_server, width, height, scheme):  # noqa: F811
    """The owner's report: "as I scroll the Finish workout disappears"."""
    page = _phone(browser, shell_server, width, height, scheme)
    try:
        for step in STEPS:
            page.evaluate(SCROLL[step])
            page.wait_for_timeout(400)
            report = page.evaluate(REACH)
            assert not report["findings"], (step, report["findings"])
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_finish_and_save_is_on_the_screen_with_a_set_open(
        browser, shell_server, width, height, scheme):  # noqa: F811
    """The same page with the keypad docked: the strip rides on the dock."""
    page = _phone(browser, shell_server, width, height, scheme)
    try:
        page.locator('.exercise-block[data-exercise="Overhead Press"] .set-weight').first.click()
        page.wait_for_timeout(700)
        report = page.evaluate(REACH)
        assert not report["findings"], report["findings"]
        # It is above the dock, not behind it and not floating above it.
        dock = page.evaluate(
            "() => document.querySelector('#workout-keypad').getBoundingClientRect().top")
        assert abs(report["strip"]["bottom"] - dock) <= 2, (report["strip"], dock)
        # A small scroll keeps the set and the dock, and the strip does not move.
        page.evaluate("() => scrollBy(0, 120)")
        page.wait_for_timeout(500)
        after = page.evaluate(REACH)
        assert not after["findings"], after["findings"]
        assert abs(after["strip"]["top"] - report["strip"]["top"]) <= 0.5, (report, after)
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_opening_the_keypad_still_moves_no_set_row(browser, shell_server, width, height):  # noqa: F811
    """The strip costs the same reserve open or shut, so no row can move.

    ``test_session_focus_pill_and_navigation`` pins this to 0.5px for the
    first exercise; it is re-measured here with the strip docked, which is the
    reservation S31 could not make work from a fixed bar at the top.
    """
    page = _phone(browser, shell_server, width, height)
    try:
        page.evaluate(SCROLL["mid-card"])
        page.wait_for_timeout(400)
        boxes = """() => [...document.querySelectorAll('.set-row')].map(n => {
            const r = n.getBoundingClientRect(); return [r.x, r.y + scrollY, r.width, r.height];
        })"""
        before = page.evaluate(boxes)
        page.locator('.exercise-block[data-exercise="Incline Bench Press"] .set-weight').first.click()
        page.wait_for_timeout(700)
        after = page.evaluate(boxes)
        assert all(abs(a - b) <= 0.5 for old, new in zip(before, after)
                   for a, b in zip(old, new)), (before[:3], after[:3])
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_last_set_and_add_exercise_can_be_scrolled_clear_of_the_strip(
        browser, shell_server, width, height):  # noqa: F811
    """A docked band is only honest if the content can get out from under it."""
    page = _phone(browser, shell_server, width, height)
    try:
        page.evaluate(SCROLL["bottom"])
        page.wait_for_timeout(500)
        clear = page.evaluate("""() => {
            const strip = document.querySelector('#workouts-panel .strong-topbar')
                .getBoundingClientRect();
            const rows = [...document.querySelectorAll('.set-row')];
            const add = document.querySelector('#open-workout-exercise-picker');
            return {row: rows[rows.length - 1].getBoundingClientRect().bottom,
                    add: add.getBoundingClientRect().bottom, top: strip.top};
        }""")
        assert clear["row"] <= clear["top"] + 0.5, clear
        assert clear["add"] <= clear["top"] + 0.5, clear
    finally:
        page.close()


def test_the_strip_is_gone_when_no_workout_is_running(browser, shell_server):  # noqa: F811
    page = _phone(browser, shell_server, seed=False)
    try:
        assert page.locator("#workouts-panel .strong-topbar").is_visible()
        page.evaluate("() => setWorkoutActive(false)")
        page.wait_for_timeout(300)
        assert not page.locator("#workouts-panel .strong-topbar").is_visible()
        assert not page.locator("#finish-workout").is_visible()
        # ...and the panel stops reserving a strip's worth of page for it.
        assert page.evaluate("() => parseFloat(getComputedStyle("
                             "document.querySelector('#workouts-panel')).paddingBottom)"
                             " < 148") is True
    finally:
        page.close()


def test_a_historical_edit_keeps_save_changes_as_the_one_accent_action(browser, shell_server):  # noqa: F811
    """S29's rule, unchanged by the move: one accent action on the screen."""
    from tests.test_browser_workout_edit_state_v104 import WORKOUT
    page = _phone(browser, shell_server, seed=False)
    try:
        page.evaluate("w => applyWorkoutToForm(w)", WORKOUT)
        page.wait_for_timeout(300)
        assert not page.locator("#workouts-panel .strong-topbar").is_visible()
        assert page.locator("#finish-workout").is_hidden()
        save = page.locator("#save-workout")
        assert save.inner_text().strip() == "Save changes"
        accent = page.evaluate("""() => {
            const value = name => getComputedStyle(document.documentElement)
                .getPropertyValue(name).trim();
            return {accent: value('--accent'),
                    save: getComputedStyle(document.querySelector('#save-workout')).backgroundColor};
        }""")
        assert accent["save"] != "rgba(0, 0, 0, 0)", accent
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_only_one_accent_action_is_on_the_screen_at_a_time(browser, shell_server, width, height):  # noqa: F811
    """P1: the strip brings the session's one accent action down to the thumb."""
    page = _phone(browser, shell_server, width, height)
    try:
        page.evaluate(SCROLL["top"])
        page.wait_for_timeout(300)
        accents = page.evaluate("""() => {
            const accent = getComputedStyle(document.documentElement)
                .getPropertyValue('--accent').trim();
            const rgb = (() => {
                const probe = document.createElement('span');
                probe.style.color = accent;
                document.body.appendChild(probe);
                const value = getComputedStyle(probe).color;
                probe.remove();
                return value;
            })();
            return [...document.querySelectorAll('#workouts-panel button')]
                .filter(el => {
                    const box = el.getBoundingClientRect();
                    if (box.width < 1 || box.height < 1) return false;
                    if (box.bottom < 0 || box.top > innerHeight) return false;
                    // A closed <details> still lays its children out, and the
                    // selected segment of a toggle (the lb/kg pair) wears the
                    // accent as state rather than as an action to take.
                    if (el.closest('details:not([open])')) return false;
                    if (el.hasAttribute('aria-pressed')) return false;
                    return getComputedStyle(el).backgroundColor === rgb;
                })
                .map(el => el.id || el.className);
        }""")
        assert accents == ["finish-workout"], accents
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_strip_still_rides_the_dock_while_the_rest_band_is_running(
        browser, shell_server, width, height):  # noqa: F811
    """Four bands at once: header, rest, strip, dock -- the owner's screen.

    S30 §4 parks the bar under the rest band at the top of the screen, from a
    selector with two ids in it. Left in force it gives the docked strip a top
    anchor *and* a bottom one, and an over-constrained fixed box comes to rest
    halfway between them: a session strip floating in the middle of the set
    list with a window of page under it.
    """
    page = _phone(browser, shell_server, width, height)
    try:
        page.locator('.exercise-block[data-exercise="Incline Bench Press"]'
                     ' .set-row .done-set').first.click()
        page.wait_for_timeout(900)
        assert page.locator("#workouts-panel .rest-pill:not(.hidden)").count() == 1
        assert page.locator("#workout-keypad:not(.hidden)").count() == 1
        report = page.evaluate(REACH)
        assert not report["findings"], report["findings"]
    finally:
        page.close()


# --------------------------------------------------------------------------
# P0: the Plates chip is only on the lifts that have plates
# --------------------------------------------------------------------------

@pytest.mark.parametrize("exercise,chip", CHIP_CASES)
def test_the_plates_chip_is_only_on_a_bar_lift(browser, shell_server, exercise, chip):  # noqa: F811
    page = _phone(browser, shell_server, seed=False)
    try:
        page.evaluate("name => { document.querySelector('#sets').replaceChildren();"
                      " addExerciseGroup(name, 3); }", exercise)
        page.wait_for_timeout(200)
        # S35: the chip is a row of the exercise's ⋯ menu; open it to look.
        page.locator(".exercise-block .exercise-menu-toggle").click()
        toggle = page.locator(".exercise-block .plates-toggle")
        assert toggle.count() == 1, exercise
        assert toggle.is_visible() is chip, exercise
        # The chip and the strip's own verdict are one function, not two rules.
        assert page.evaluate("name => platesVerdict(name, 100, 20) !== 'no-bar'",
                             exercise) is chip, exercise
    finally:
        page.close()


def test_renaming_an_exercise_moves_the_chip_with_it(browser, shell_server):  # noqa: F811
    """The chip is hidden, not deleted: a rename is the same card, re-judged."""
    page = _phone(browser, shell_server, seed=False)
    try:
        page.evaluate("() => { document.querySelector('#sets').replaceChildren();"
                      " addExerciseGroup('Squat', 3); }")
        page.wait_for_timeout(200)
        page.locator(".exercise-block .exercise-menu-toggle").click()  # S35: behind ⋯
        assert page.locator(".exercise-block .plates-toggle").is_visible()
        page.evaluate("() => updateExerciseNameInDom('Squat', 'Cable Fly')")
        page.wait_for_timeout(200)
        assert not page.locator(".exercise-block .plates-toggle").is_visible()
        page.evaluate("() => updateExerciseNameInDom('Cable Fly', 'Front Squat')")
        page.wait_for_timeout(200)
        assert page.locator(".exercise-block .plates-toggle").is_visible()
    finally:
        page.close()


def test_a_cable_lift_still_says_there_is_no_plate_math(browser, shell_server):  # noqa: F811
    """S30's verdict is intact; it is simply no longer reached from a chip.

    The strip belongs to the focused weight field, so moving from a bar lift
    to a cable one with plates open is the path that remains -- and it has to
    keep saying the true thing.
    """
    page = _phone(browser, shell_server)
    try:
        page.locator('.exercise-block[data-exercise="Overhead Press"] .set-weight').first.click()
        page.wait_for_timeout(300)
        page.locator('.exercise-block[data-exercise="Overhead Press"] .exercise-menu-toggle').click()
        page.locator('.exercise-block[data-exercise="Overhead Press"] .plates-toggle').click()
        page.wait_for_timeout(400)
        assert page.evaluate("() => !document.querySelector('#plates-strip').hidden")
        page.locator('.exercise-block[data-exercise="Cable Fly"] .set-weight').first.click()
        page.wait_for_timeout(500)
        assert page.locator("#plates-chips").inner_text().strip() == (
            "No plate math for this exercise")
        assert not page.locator("#plates-bar").is_visible()
    finally:
        page.close()


# --------------------------------------------------------------------------
# P2: it arrives, it does not animate on first paint
# --------------------------------------------------------------------------

def test_the_strip_rises_into_a_session_and_not_into_a_cold_start(browser, shell_server):  # noqa: F811
    page = _phone(browser, shell_server, seed=False)
    try:
        strip = page.locator("#workouts-panel .strong-topbar")
        assert "is-arriving" in (strip.get_attribute("class") or "")
        page.evaluate("() => setWorkoutActive(false)")
        page.wait_for_timeout(200)
        assert "is-arriving" not in (strip.get_attribute("class") or "")
        # A session restored while the tab is behind another one paints in place.
        page.locator('.tab-button[data-target="overview-panel"]').click()
        page.wait_for_timeout(300)
        page.evaluate("() => setWorkoutActive(true)")
        page.wait_for_timeout(200)
        assert "is-arriving" not in (strip.get_attribute("class") or "")
    finally:
        page.close()


def test_the_entrance_is_one_transform_and_nothing_that_moves_a_row(browser, shell_server):  # noqa: F811
    """Whatever it animates, it may not be geometry the page is laid out on."""
    page = _phone(browser, shell_server, seed=False)
    try:
        names = page.evaluate("""() => document.getAnimations()
            .filter(a => a.effect && a.effect.target
                && a.effect.target.closest('#workouts-panel .strong-topbar'))
            .flatMap(a => a.effect.getKeyframes())
            .flatMap(frame => Object.keys(frame))
            .filter(key => !['offset', 'composite', 'computedOffset', 'easing'].includes(key))""")
        assert set(names) <= {"transform", "opacity"}, names
    finally:
        page.close()
