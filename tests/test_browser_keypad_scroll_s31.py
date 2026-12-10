"""S31: the keypad-open screen scrolls, and the plates row fits.

Owner device report on v144, mid-workout: *"Due to the 2.5 lb increments, it
doesn't always fit on the screen and cuts off, e.g. bar plus 5 and 1.3. As I
scroll with the keypad open a black area appears at the bottom, and as I
scroll the Finish workout disappears at a certain point. The exercise controls
of the exercise I'm in also stay and then scroll away. Only with the keypad
open."* Five screenshots, five geometry faults, none of them arithmetic:

* **The plates row cut itself off.** One 44px line had to hold a label, a
  total, the chips, a shortfall and the bar button, so ``.plates-chips`` was a
  41px window onto 60px of chips: "35" then half a "5".
* **The shortfall was honest but useless.** The lb rack has no 1.25, so a
  2.5 lb step keeps asking for half a plate; "+1.3 lb short" named the problem
  without naming either total the rack can actually make.
* **The dock's reserve was in the middle of the page.** It was applied to the
  end of the *form*, with the status line and four more cards below it -- a
  dock's worth of empty page nowhere near the dock.
* **The session bar was clamped onto the status line.** A sticky box is
  clamped by the box that holds it, and the card's last row is
  ``#workout-message``, so at the end of the page the bar came to rest on
  "Workout started. Draft sa..." *and* above its own anchor, half under the
  page header.
* **The sticky exercise shelf came to rest on set 1.** S30 pinned the worked
  exercise's title and chip row under the bands; half-covering the first row
  is what that looks like on a real phone.

Every number below is invented. The shell is served from disk and every
``/api/*`` call is stubbed, so this test holds no database and no real health
data.
"""
import pytest

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401

PHONES = [(430, 932), (375, 812)]
STEPS = ["top", "mid-card", "past-card", "bottom"]

# Seven exercises and 21 sets: the shape of the owner's own session, in the
# pounds he lifts in. A cable movement is in there because its verdict hides
# half the strip and the row has to survive that too.
SEED_SESSION = """(load) => {
    document.querySelector('#sets').replaceChildren();
    for (const [name, sets] of [['Incline Bench Press', 3],
                                ['Incline Bench Press (Dumbbell)', 3],
                                ['Chest Press (Machine)', 3], ['Cable Fly', 3],
                                ['Triceps Pressdown', 3], ['Overhead Press', 3],
                                ['Lateral Raise', 3]]) addExerciseGroup(name, sets);
    document.querySelectorAll('.set-weight').forEach(input => { input.value = '115'; });
    document.querySelectorAll('.set-reps').forEach(input => { input.value = '10'; });
    const first = document.querySelector('.exercise-block .set-weight');
    if (first) first.value = String(load);
}"""

# The plates row, measured rather than eyeballed: every painted descendant has
# to sit inside the strip and inside the screen, and no scroller inside it may
# be hiding anything. The sweep runs the whole working range in one page.
PLATES_SWEEP = """(spec) => {
    const strip = document.querySelector('#plates-strip');
    const field = activeWorkoutInput;
    const findings = [];
    let tallest = 0;
    const shown = el => {
        const s = getComputedStyle(el);
        if (s.display === 'none' || s.visibility === 'hidden') return false;
        const b = el.getBoundingClientRect();
        return b.width > 0.5 && b.height > 0.5;
    };
    for (let total = spec.from; total <= spec.to + 1e-9; total += spec.step) {
        const value = Math.round(total * 100) / 100;
        setWorkoutInputValue(field, String(value));
        renderPlatesStrip();
        const box = strip.getBoundingClientRect();
        tallest = Math.max(tallest, box.height);
        if (box.left < -0.5 || box.right > innerWidth + 0.5
            || box.top < -0.5 || box.bottom > innerHeight + 0.5) {
            findings.push(`${value}: the strip itself is off the screen`);
        }
        for (const kid of strip.querySelectorAll('*')) {
            if (!shown(kid)) continue;
            const k = kid.getBoundingClientRect();
            if (k.left < box.left - 0.5 || k.right > box.right + 0.5
                || k.top < box.top - 0.5 || k.bottom > box.bottom + 0.5) {
                findings.push(`${value}: "${(kid.textContent || '').trim().slice(0, 16)}"`
                    + ` is outside the strip`);
            }
            if (k.right > innerWidth + 0.5 || k.left < -0.5) {
                findings.push(`${value}: "${(kid.textContent || '').trim().slice(0, 16)}"`
                    + ` is off the screen edge`);
            }
            const scroller = kid.parentElement;
            if (scroller && scroller.closest('#plates-strip')
                && scroller.scrollWidth > scroller.clientWidth + 1) {
                findings.push(`${value}: ${scroller.id || scroller.className} hides`
                    + ` ${Math.round(scroller.scrollWidth - scroller.clientWidth)}px`);
            }
        }
    }
    return {findings: findings.slice(0, 12), tallest: Math.round(tallest)};
}"""

# The scroll contract, as rectangles. Documented in full in hos_s31_geometry.js
# alongside the owner evidence; this is the same contract, in the repo.
GEOMETRY = r"""() => {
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
    if (!el.firstChild) return r(el);
    const range = document.createRange();
    range.selectNodeContents(el);
    const box = range.getBoundingClientRect();
    return box.width > 0.5 && box.height > 0.5 ? box : r(el);
  };

  const active = (typeof activeWorkoutInput !== 'undefined' && activeWorkoutInput)
    ? activeWorkoutInput : null;
  const block = active && active.closest ? active.closest('.exercise-block') : null;
  const activeRow = active && active.closest ? active.closest('.set-row') : null;
  const header = document.querySelector('#app-card > .page-header');
  const bar = document.querySelector('#workouts-panel .strong-topbar');
  const rest = document.querySelector('#workouts-panel .rest-pill');
  const dock = document.querySelector('#workout-keypad');
  const card = document.querySelector('#workouts-panel .strong-workout-card');

  const bands = [['page header', header], ['rest band', rest], ['session bar', bar],
                 ['keypad dock', dock]]
    .filter(([, el]) => shown(el) && onScreen(el))
    .map(([label, el]) => [label, el, r(el)]);
  const band = label => bands.find(entry => entry[0] === label);

  // A sticky band that is at its own anchor is doing its job: content scrolled
  // under it is scrolled content. One that is somewhere else was pushed there
  // by the box that holds it, and that is the fault this slice is about.
  // **Declared change, S32.** The session bar is a strip docked to the bottom
  // of the screen now, not a sticky box inside the card: content scrolls
  // under it the way it scrolls under the tab bar and under the keypad dock,
  // and the guarantee that the lifter can still read any of it is the
  // reserve at the end of the panel (asserted below) rather than an empty
  // band. So "at its own anchor" covers both anchors: a sticky band at its
  // `top`, and a fixed one at its `bottom`.
  const parked = el => {
    const s = getComputedStyle(el);
    if (s.position === 'fixed') {
      const anchor = parseFloat(s.bottom);
      return Number.isFinite(anchor)
        && Math.abs((innerHeight - r(el).bottom) - anchor) <= 0.5;
    }
    if (s.position !== 'sticky') return false;
    const anchor = parseFloat(s.top);
    return Number.isFinite(anchor) && Math.abs(r(el).top - anchor) <= 0.5;
  };
  // Once the session card has nearly left the screen the bar has no anchor
  // left to sit at and is on its way out with the card. That is a normal
  // exit, as long as it slides behind an opaque header rather than painting
  // half of itself through one.
  let barExiting = false, headerOpaque = true;
  if (bar && shown(bar) && card) {
    const anchor = parseFloat(getComputedStyle(bar).top);
    const pad = parseFloat(getComputedStyle(card).paddingBottom || 0);
    barExiting = Number.isFinite(anchor)
      && r(card).bottom - pad < anchor + r(bar).height - 0.5;
  }
  if (header) {
    const parts = /rgba?\(([^)]+)\)/.exec(getComputedStyle(header).backgroundColor);
    headerOpaque = !parts || Number((parts[1].split(/[,/]/)[3] ?? '1').trim()) >= 0.99;
  }

  const findings = [];
  for (const label of ['session bar', 'rest band', 'keypad dock']) {
    const entry = band(label);
    if (!entry || (label === 'session bar' && barExiting)) continue;
    const b = entry[2];
    if (b.top < -0.5 || b.bottom > innerHeight + 0.5 || b.left < -0.5 || b.right > innerWidth + 0.5) {
      findings.push(`${label} is not wholly on the screen`
        + ` [${Math.round(b.top)}, ${Math.round(b.bottom)}] in ${innerWidth}x${innerHeight}`);
    }
  }
  for (let i = 0; i < bands.length; i += 1) {
    for (let j = i + 1; j < bands.length; j += 1) {
      const [an, ae, a] = bands[i], [bn, be, b] = bands[j];
      if (ae.contains(be) || be.contains(ae) || !overlap(a, b)) continue;
      if (barExiting && headerOpaque
          && [an, bn].includes('session bar') && [an, bn].includes('page header')) continue;
      findings.push(`${an} is on top of ${bn}`);
    }
  }
  if (barExiting && !headerOpaque) findings.push('the session bar exits through a glass header');

  const covering = bands.filter(([label, el]) =>
    (label === 'session bar' || label === 'rest band') && !parked(el));
  const CONTENT = '#workouts-panel :is(h2, h3, p, label, .previous-value, .set-weight,'
    + ' .set-reps, .list-meta, .ledger-eyebrow, summary, .message, .plate-chip)';
  for (const el of document.querySelectorAll(CONTENT)) {
    if (!shown(el) || !onScreen(el)) continue;
    if (bands.some(([, be]) => be.contains(el))) continue;
    // A closed <details> still lays its children out; they are simply not
    // painted, so elementFromPoint lands on whatever is above them.
    if (el.closest('details:not([open])') && el.tagName !== 'SUMMARY') continue;
    const text = (el.textContent || el.value || '').trim();
    if (!text) continue;
    const b = ink(el);
    const points = [[b.left + b.width / 2, b.top + b.height / 2],
                    [b.left + Math.min(10, b.width / 2), b.top + Math.min(8, b.height / 2)],
                    [b.right - Math.min(10, b.width / 2), b.bottom - Math.min(8, b.height / 2)]];
    for (const [x, y] of points) {
      if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) continue;
      const over = document.elementFromPoint(x, y);
      if (!over || over === el || el.contains(over) || over.contains(el)) continue;
      const by = covering.find(([, be]) => be === over || be.contains(over));
      if (!by) continue;
      findings.push(`"${text.slice(0, 24)}" is under the ${by[0]}`);
      break;
    }
  }
  // The title and the "Session options" row share the card row the bar sits
  // in; a rectangle is a better witness than three points for a sliver of a
  // letter painted over.
  for (const [label, selector] of [['the session title', '#active-workout-title'],
                                   ['the Session options row',
                                    '#workouts-panel .workout-options > summary']]) {
    const el = document.querySelector(selector);
    const entry = covering.find(item => item[0] === 'session bar');
    if (!el || !shown(el) || !onScreen(el) || !entry) continue;
    if (overlap(r(el), entry[2])) findings.push(`${label} is under the session bar`);
  }

  // Nothing inside an exercise card is pinned: the title and the chip row
  // travel with the rows they name.
  for (const [label, el] of [['the exercise title', block && block.querySelector(':scope > .exercise-head')],
                             ['the exercise chips', block && block.querySelector(':scope > .mini-actions')]]) {
    if (!el) continue;
    const position = getComputedStyle(el).position;
    if (position === 'sticky' || position === 'fixed') findings.push(`${label} is ${position}`);
  }

  // The row being typed into is in front of the dock, not behind it.
  const dockBand = band('keypad dock');
  if (activeRow && shown(activeRow) && dockBand
      && r(activeRow).bottom > dockBand[2].top + 0.5) {
    findings.push('the row being typed into runs under the keypad dock');
  }

  // No dead band of background between the header and the first thing under
  // it. The dock's reserve belongs at the end of the page; a dock's worth of
  // empty page in the middle of the tab is the owner's "black area".
  const containers = new Set(['HTML', 'BODY']);
  const isBackground = el => !el || containers.has(el.tagName)
    || el.id === 'app-card' || el.id === 'workouts-panel'
    || el.classList.contains('app-stack') || el.classList.contains('tab-panel');
  const headerBottom = band('page header') ? band('page header')[2].bottom : 0;
  const floor = Math.min(innerHeight - 1, dockBand ? dockBand[2].top - 1 : innerHeight - 1);
  let lead = 0;
  for (let y = Math.max(0, Math.ceil(headerBottom) + 1); y < floor; y += 4) {
    if (!isBackground(document.elementFromPoint(Math.round(innerWidth / 2), y))) break;
    lead += 4;
  }
  if (lead > 48 && Math.ceil(headerBottom) + 1 + lead < floor) {
    findings.push(`${lead}px of empty background under the header`);
  }

  return {findings, scrollY: Math.round(scrollY),
          dockHeight: dockBand ? Math.round(dockBand[2].height) : 0};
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


def _phone(browser, shell_server, width=430, height=932, unit="lb", load="127.5",  # noqa: F811
           scheme="dark"):
    page = browser.new_page(viewport={"width": width, "height": height},
                            has_touch=True, is_mobile=True, color_scheme=scheme)
    page.add_init_script(
        "try { localStorage.setItem('health-os-workout-weight-unit-v1', %r);"
        " localStorage.setItem('personal-health-os-bar-weight',"
        " JSON.stringify({lb: 45, kg: 20})); } catch (error) {}" % unit)
    _route_api(page, {"expired": False})
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=20000)
    page.locator('.tab-button[data-target="workouts-panel"]').click()
    page.wait_for_selector("#workouts-panel:not(.hidden)", timeout=15000)
    page.locator("#start-workout").click()
    page.evaluate(SEED_SESSION, load)
    page.wait_for_selector(".exercise-block .set-weight", timeout=15000)
    page.wait_for_timeout(150)
    return page


def _open_plates(page, exercise="Incline Bench Press"):
    page.locator(f'.exercise-block[data-exercise="{exercise}"] .set-weight').first.click()
    page.wait_for_timeout(250)
    # S35: Plates is behind the exercise's ⋯ menu.
    page.locator(f'.exercise-block[data-exercise="{exercise}"] .exercise-menu-toggle').click()
    page.locator(f'.exercise-block[data-exercise="{exercise}"] .plates-toggle').click()
    page.wait_for_timeout(400)


# --------------------------------------------------------------------------
# P0: the plates row never clips
# --------------------------------------------------------------------------

@pytest.mark.parametrize("width,height", PHONES)
@pytest.mark.parametrize("unit,low,high,step", [("lb", 45, 405, 2.5), ("kg", 20, 185, 2.5)])
def test_the_plates_row_fits_at_every_total_the_keypad_can_reach(
        browser, shell_server, width, height, unit, low, high, step):  # noqa: F811
    """The owner's "it cuts off", swept rather than sampled."""
    page = _phone(browser, shell_server, width, height, unit=unit, load=str(low))
    try:
        _open_plates(page)
        report = page.evaluate(PLATES_SWEEP, {"from": low, "to": high, "step": step})
        assert not report["findings"], report["findings"]
        # Two text lines beside a 44px button still cost the dock one row --
        # the 72px the slice-4 strip has always declared as its ceiling.
        assert report["tallest"] <= 72, report["tallest"]
    finally:
        page.close()


def test_an_unloadable_total_names_the_totals_the_rack_can_make(browser, shell_server):  # noqa: F811
    """"+1.3 lb short" said what was wrong; it never said what to load."""
    page = _phone(browser, shell_server, load="127.5")
    try:
        _open_plates(page)
        assert page.locator("#plates-target").inner_text().strip() == "127.5 lb"
        assert page.locator("#plates-short").inner_text().strip() == "Load 125 or 130 lb"
        # The chips are the fill for the lower of the two, so the row agrees
        # with itself: these plates make 125, one more pair makes 130.
        assert [chip.inner_text().strip()
                for chip in page.locator("#plates-chips .plate-chip").all()] == ["35", "5"]

        # A total the rack can make says nothing at all.
        page.evaluate("() => { setWorkoutInputValue(activeWorkoutInput, '125');"
                      " renderPlatesStrip(); }")
        assert page.locator("#plates-short").inner_text().strip() == ""
    finally:
        page.close()


def test_the_kg_rack_has_its_own_step_and_says_so(browser, shell_server):  # noqa: F811
    """The kg set carries 1.25, so 2.5 kg is always loadable; 1 kg is not."""
    page = _phone(browser, shell_server, unit="kg", load="61")
    try:
        _open_plates(page)
        assert page.locator("#plates-short").inner_text().strip() == "Load 60 or 62.5 kg"
        page.evaluate("() => { setWorkoutInputValue(activeWorkoutInput, '62.5');"
                      " renderPlatesStrip(); }")
        assert page.locator("#plates-short").inner_text().strip() == ""
    finally:
        page.close()


# --------------------------------------------------------------------------
# P0: scrolling with the keypad open
# --------------------------------------------------------------------------

@pytest.mark.parametrize("width,height", PHONES)
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_scrolling_with_the_keypad_open_never_crowds_anything(
        browser, shell_server, width, height, scheme):  # noqa: F811
    """Every step of the owner's scroll, asserted as rectangles."""
    page = _phone(browser, shell_server, width, height, scheme=scheme)
    try:
        _open_plates(page)
        for step in STEPS:
            page.evaluate(SCROLL[step])
            page.wait_for_timeout(900)
            report = page.evaluate(GEOMETRY)
            assert not report["findings"], (step, report["findings"])
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_docks_reserve_is_at_the_end_of_the_page_not_the_middle(
        browser, shell_server, width, height):  # noqa: F811
    """The owner's "black area": a dock's height reserved mid-tab."""
    page = _phone(browser, shell_server, width, height)
    try:
        _open_plates(page)
        measured = page.evaluate("""() => {
            const form = document.querySelector('#workout-form');
            const panel = document.querySelector('#workouts-panel');
            const dock = document.querySelector('#workout-keypad');
            const strip = document.querySelector('#workouts-panel .strong-topbar');
            return {form: parseFloat(getComputedStyle(form).paddingBottom),
                    panel: parseFloat(getComputedStyle(panel).paddingBottom),
                    dock: dock.getBoundingClientRect().height,
                    strip: strip.getBoundingClientRect().height};
        }""")
        # Nothing is reserved in the middle of the tab...
        assert measured["form"] == 0, measured
        # ...and what is reserved at its end is the bands, not a guess.
        # **Declared change, S32.** The bands at the foot of the screen are
        # the dock *and* the session strip riding on it; the slack either
        # side of them is the same 48px this has always allowed.
        bands = measured["dock"] + measured["strip"]
        assert bands <= measured["panel"] <= bands + 48, measured
    finally:
        page.close()


@pytest.mark.parametrize("width,height", PHONES)
def test_the_session_bar_never_lands_on_the_status_line(browser, shell_server, width, height):  # noqa: F811
    """A sticky box is clamped by the box that holds it -- onto text, before."""
    page = _phone(browser, shell_server, width, height)
    try:
        _open_plates(page)
        page.evaluate(SCROLL["bottom"])
        page.wait_for_timeout(900)
        landed = page.evaluate("""() => {
            const bar = document.querySelector('#workouts-panel .strong-topbar');
            const message = document.querySelector('#workout-message');
            const range = document.createRange();
            range.selectNodeContents(message);
            const ink = range.getBoundingClientRect();
            const box = bar.getBoundingClientRect();
            return {text: message.textContent.trim(),
                    hit: Math.min(box.right, ink.right) - Math.max(box.left, ink.left) > 0.5
                      && Math.min(box.bottom, ink.bottom) - Math.max(box.top, ink.top) > 0.5};
        }""")
        assert landed["text"], "the scenario needs a status line to land on"
        assert not landed["hit"], landed
    finally:
        page.close()


def test_the_worked_exercise_is_not_pinned_inside_its_own_card(browser, shell_server):  # noqa: F811
    """S31 retires the S30 shelf: the owner asked for exactly that."""
    page = _phone(browser, shell_server)
    try:
        _open_plates(page)
        positions = page.evaluate("""() => {
            const block = activeWorkoutInput.closest('.exercise-block');
            return [':scope > .exercise-head', ':scope > .mini-actions'].map(
                selector => getComputedStyle(block.querySelector(selector)).position);
        }""")
        # S38 (declared): the ⋯ menu is now a popover, `position: absolute` in
        # its own exercise block, so it scrolls with the card. The guard is
        # unchanged: neither the title nor the menu is pinned.
        assert positions[0] == "static", positions
        assert not {"sticky", "fixed"} & set(positions), positions
        # The class is still published: it is the app's own answer to "which
        # exercise", and other code may read it.
        assert page.locator("#sets .exercise-block.is-entering-set").count() == 1
    finally:
        page.close()


# --------------------------------------------------------------------------
# P1, declared: the dock closes with the set it belongs to
# --------------------------------------------------------------------------

def test_the_keypad_closes_when_its_set_scrolls_off_the_screen(browser, shell_server):  # noqa: F811
    page = _phone(browser, shell_server)
    try:
        # **Declared change, S32.** A cable movement has no Plates chip -- the
        # dock this test is about is opened by the field itself, which is what
        # the chip did internally anyway.
        page.locator('.exercise-block[data-exercise="Cable Fly"] .set-weight').first.click()
        page.wait_for_timeout(400)
        assert page.locator("#workout-keypad:not(.hidden)").count() == 1
        page.evaluate(SCROLL["top"])
        page.wait_for_timeout(900)

        assert page.locator("#workout-keypad.hidden").count() == 1, (
            "the dock outlived the set it was describing")
        assert page.evaluate("() => activeWorkoutInput === null")
        assert not page.evaluate("() => document.body.classList.contains('keypad-open')")
        # Closing takes the reserve with it: no band of empty page left behind.
        assert page.evaluate(
            "() => parseFloat(getComputedStyle"
            "(document.querySelector('#workout-form')).paddingBottom)") == 0
    finally:
        page.close()


def test_a_small_scroll_that_keeps_the_set_on_screen_keeps_the_keypad(browser, shell_server):  # noqa: F811
    """The rule is "gone", not "moved": nudging the page must not close it."""
    page = _phone(browser, shell_server)
    try:
        _open_plates(page)
        page.evaluate("() => scrollBy(0, 24)")
        page.wait_for_timeout(900)
        assert page.locator("#workout-keypad:not(.hidden)").count() == 1
        assert page.evaluate("() => !!activeWorkoutInput")
    finally:
        page.close()
