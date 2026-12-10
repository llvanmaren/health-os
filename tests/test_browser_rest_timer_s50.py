"""S50: a rest timer you can set and notice.

The shipped shell in a real Chromium at the owner's phone width, every
``/api/*`` call stubbed (no server, no database, no real health data).
``AudioContext`` and ``navigator.wakeLock`` are replaced by counting stubs so
the tests can see the tone and the screen lock without a speaker or a screen.
"""
import re
from urllib.parse import urlparse

from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401

PHONE = {"width": 430, "height": 932}


def has_class(name):
    return re.compile(rf"(^|\s){re.escape(name)}(\s|$)")

STUBS = """
(() => {
  const counts = { contexts: 0, oscillators: 0, wakeRequests: 0, wakeReleases: 0 };
  window.__s50 = counts;
  const param = () => ({ setValueAtTime() {}, exponentialRampToValueAtTime() {}, linearRampToValueAtTime() {} });
  class FakeAudioContext {
    constructor() { counts.contexts += 1; this.state = 'running'; this.currentTime = 0; this.destination = {}; }
    resume() { return Promise.resolve(); }
    createBuffer() { return {}; }
    createBufferSource() { return { buffer: null, connect() {}, start() {} }; }
    createOscillator() {
      counts.oscillators += 1;
      return { type: '', frequency: param(), connect() {}, start() {}, stop() {} };
    }
    createGain() { return { gain: param(), connect() {} }; }
  }
  window.AudioContext = FakeAudioContext;
  window.webkitAudioContext = FakeAudioContext;
  Object.defineProperty(navigator, 'wakeLock', { configurable: true, value: {
    request(type) {
      counts.wakeRequests += 1;
      return Promise.resolve({ type, released: false, release() {
        if (!this.released) { this.released = true; counts.wakeReleases += 1; }
        return Promise.resolve();
      } });
    },
  } });
})();
"""

UNSUPPORTED = """
(() => {
  window.AudioContext = undefined;
  window.webkitAudioContext = undefined;
  Object.defineProperty(navigator, 'wakeLock', { configurable: true, value: undefined });
  Object.defineProperty(navigator, 'vibrate', { configurable: true, value: undefined });
})();
"""


def _page(browser, shell_server, init_script=STUBS):
    page = browser.new_page(viewport=dict(PHONE), has_touch=True, is_mobile=True)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("dialog", lambda dialog: dialog.accept())
    page.add_init_script(init_script)
    _route_api(page, {"expired": False})

    def contain(route, request):
        if urlparse(request.url).hostname not in ("127.0.0.1", "localhost"):
            route.abort()
        else:
            route.fallback()

    page.route("**/*", contain)
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)")
    return page, errors


def _start(page, exercises=("Synthetic press",), sets=3):
    page.locator('[data-target="workouts-panel"]').click()
    page.locator("#start-workout").click()
    page.evaluate(
        """({ exercises, sets }) => {
            document.querySelector('#sets').replaceChildren();
            exercises.forEach(name => addExerciseGroup(name, sets));
            window.scrollTo(0, 0);
        }""",
        {"exercises": list(exercises), "sets": sets},
    )


def _done(page, exercise_index, set_index):
    page.locator(".exercise-block").nth(exercise_index).locator(".done-set").nth(set_index).click()


def _end_rest_now(page):
    page.evaluate("() => { restEndTime = Date.now() - 1000; resumeRestTimer(); }")


def _counts(page):
    return page.evaluate("() => ({ ...window.__s50 })")


def test_the_settings_default_sets_the_first_rest(browser, shell_server):
    page, errors = _page(browser, shell_server)
    try:
        page.locator('[data-target="settings-panel"]').click()
        never_set = page.locator('[data-rest-default="120"]')
        expect(never_set).to_have_attribute("aria-pressed", "true")
        choice = page.locator('[data-rest-default="90"]')
        expect(choice).to_be_visible()
        assert choice.bounding_box()["height"] >= 44
        choice.click()
        expect(choice).to_have_attribute("aria-pressed", "true")
        expect(never_set).to_have_attribute("aria-pressed", "false")
        assert page.evaluate("localStorage.getItem('personal-health-os-rest-default')") == "90"

        _start(page)
        _done(page, 0, 0)
        expect(page.locator("#rest-time")).to_have_text("1:30")
        assert not errors
    finally:
        page.close()


def test_a_changed_rest_is_remembered_for_that_exercise_only(browser, shell_server):
    page, errors = _page(browser, shell_server)
    try:
        _start(page, exercises=("Synthetic press", "Synthetic row"))
        _done(page, 0, 0)
        expect(page.locator("#rest-time")).to_have_text("2:00")
        page.locator("#rest-plus").click()
        page.locator("#rest-skip").click()
        expect(page.locator(".rest-pill")).to_be_hidden()

        # The next rest after the same exercise starts from the changed length.
        _done(page, 0, 1)
        expect(page.locator("#rest-time")).to_have_text("2:30")
        page.locator("#rest-skip").click()

        # Another exercise still uses the default.
        _done(page, 1, 0)
        expect(page.locator("#rest-time")).to_have_text("2:00")
        page.locator("#rest-minus").click()
        page.locator("#rest-minus").click()
        page.locator("#rest-skip").click()
        _done(page, 1, 1)
        expect(page.locator("#rest-time")).to_have_text("1:00")

        stored = page.evaluate("JSON.parse(localStorage.getItem('personal-health-os-rest-by-exercise'))")
        assert stored == {"synthetic press": 150, "synthetic row": 60}
        assert not errors
    finally:
        page.close()


def test_the_end_of_rest_plays_one_tone_and_flashes_the_dock(browser, shell_server):
    page, errors = _page(browser, shell_server)
    try:
        _start(page)
        _done(page, 0, 0)
        # The set-complete tap is the gesture that opens the audio context.
        assert _counts(page)["contexts"] == 1
        assert _counts(page)["oscillators"] == 0

        _end_rest_now(page)
        pill = page.locator(".rest-pill")
        expect(page.locator("#rest-time")).to_have_text("Go")
        expect(pill).to_have_class(has_class("rest-flash"))
        assert _counts(page)["oscillators"] == 1

        # Nothing repeats it: further ticks and redraws stay silent.
        page.evaluate("() => { resumeRestTimer(); updateRestDisplay(); }")
        page.wait_for_timeout(1200)
        assert _counts(page)["oscillators"] == 1
        # The flash settles into the "Rest done / Go" state by itself.
        expect(pill).not_to_have_class(has_class("rest-flash"), timeout=4000)
        expect(pill).to_have_class(has_class("rest-ready"))
        assert not errors
    finally:
        page.close()


def test_sound_off_keeps_the_end_of_rest_silent(browser, shell_server):
    page, errors = _page(browser, shell_server)
    try:
        page.locator('[data-target="settings-panel"]').click()
        off = page.locator('[data-rest-sound="off"]')
        expect(page.locator('[data-rest-sound="on"]')).to_have_attribute("aria-pressed", "true")
        off.click()
        expect(off).to_have_attribute("aria-pressed", "true")

        _start(page)
        _done(page, 0, 0)
        _end_rest_now(page)
        expect(page.locator("#rest-time")).to_have_text("Go")
        assert _counts(page)["oscillators"] == 0
        assert not errors
    finally:
        page.close()


def test_the_screen_stays_awake_for_the_session_and_sleeps_after(browser, shell_server):
    page, errors = _page(browser, shell_server)
    try:
        assert _counts(page)["wakeRequests"] == 0
        _start(page)
        page.wait_for_function("() => window.__s50.wakeRequests === 1 && workoutWakeLock !== null")

        # The browser drops the lock while the page is hidden; coming back
        # asks again.
        page.evaluate("() => { workoutWakeLock.released = true; document.dispatchEvent(new Event('visibilitychange')); }")
        page.wait_for_function("() => window.__s50.wakeRequests === 2")

        page.locator("#cancel-workout").click()
        page.wait_for_function("() => window.__s50.wakeReleases === 1")
        assert page.evaluate("workoutWakeLock") is None
        # A visibility change with no session asks for nothing.
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(200)
        assert _counts(page)["wakeRequests"] == 2
        assert not errors
    finally:
        page.close()


def test_missing_audio_and_wake_lock_never_throw(browser, shell_server):
    page, errors = _page(browser, shell_server, init_script=UNSUPPORTED)
    try:
        _start(page)
        _done(page, 0, 0)
        expect(page.locator("#rest-time")).to_have_text("2:00")
        page.locator("#rest-plus").click()
        _end_rest_now(page)
        expect(page.locator("#rest-time")).to_have_text("Go")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.locator("#cancel-workout").click()
        expect(page.locator("#start-workout")).to_be_visible()
        assert not errors
    finally:
        page.close()

