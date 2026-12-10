"""S42: a workout save that cannot get stuck (synthetic, real form, real API).

Each case fails on the pre-S42 shell, which locked the session behind "may
have been saved" on any lost reply, refused Finish offline, and sent no key.
"""
import json
import sqlite3
import time

from tests.test_browser_workout_edit_v104 import browser, live_app  # noqa: F401
from tests.test_browser_workout_finish_cold_start import DRAFT_KEY, _finish, _start_one_set
from tests.browser_bounds import bounded

PENDING = "Not saved yet. It will retry when you’re back online."


def _count(db):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0]


def _posts(page):
    writes = []
    page.on("request", lambda r: writes.append(r) if r.method == "POST" and r.url.endswith("/api/workouts") else None)
    return writes


def _draft(page):
    raw = page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY)
    return None if raw is None else json.loads(raw)


def _context(browser):
    return browser.new_context(viewport={"width": 430, "height": 932}, service_workers="block")


def _lose_first(page, *, committed):
    state = {"calls": 0}

    def handler(route):
        state["calls"] += 1
        if state["calls"] == 1:
            if committed:
                assert route.fetch().status == 200
            route.abort()
            return
        route.continue_()
    page.route("**/api/workouts", handler)
    return state


def _assert_saved_once_with_review(page, db, count_before, writes):
    page.get_by_text("Finished and saved 1 performed set", exact=False).wait_for(timeout=20_000)
    page.locator("#post-workout-review").wait_for(state="visible", timeout=10_000)
    assert _draft(page) is None
    assert _count(db) == count_before + 1
    bodies = {w.post_data for w in writes}
    assert len(bodies) == 1, "every try must be the identical request"
    assert json.loads(bodies.pop())["idempotency_key"].startswith("workout-create-")
    assert page.locator("#workout-save-retry").is_hidden()
    assert "may have been saved" not in page.locator("#workouts-panel").inner_text()


def test_lost_reply_after_the_server_saved_retries_by_itself_and_stores_once(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    writes = _posts(page)
    try:
        _start_one_set(page, live_app["origin"])
        count_before = _count(live_app["db_path"])
        _lose_first(page, committed=True)
        _finish(page)
        _assert_saved_once_with_review(page, live_app["db_path"], count_before, writes)
        assert len(writes) == 2
    finally:
        context.close()


def test_lost_request_that_never_reached_the_server_retries_and_stores_once(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    writes = _posts(page)
    try:
        _start_one_set(page, live_app["origin"])
        count_before = _count(live_app["db_path"])
        _lose_first(page, committed=False)
        _finish(page)
        _assert_saved_once_with_review(page, live_app["db_path"], count_before, writes)
        assert len(writes) == 2
    finally:
        context.close()


def test_unreachable_for_every_try_keeps_the_draft_offers_retry_and_discard_works(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    writes = _posts(page)
    dialogs = []
    try:
        _start_one_set(page, live_app["origin"])
        count_before = _count(live_app["db_path"])
        page.route("**/api/workouts", lambda route: route.abort())
        _finish(page)
        page.locator("#workout-save-retry").wait_for(state="visible", timeout=10_000)
        assert page.locator("#workout-message").inner_text() == PENDING
        # Three tries with backoff, then it waits for a reason to try again.
        deadline = time.time() + 15
        while len(writes) < 3 and time.time() < deadline:
            page.wait_for_timeout(250)
        page.wait_for_timeout(1_000)
        assert len(writes) == 3
        assert len({w.post_data for w in writes}) == 1
        draft = _draft(page)
        assert draft["pendingSave"]["body"] == writes[0].post_data
        assert page.locator("#workout-save-retry").is_enabled()
        assert page.locator("#cancel-workout").is_enabled()
        # Retry now sends the same request once more.
        page.locator("#workout-save-retry").click()
        deadline = time.time() + 5
        while len(writes) < 4 and time.time() < deadline:
            page.wait_for_timeout(100)
        assert len(writes) == 4 and writes[3].post_data == writes[0].post_data
        page.locator("#workout-save-retry").wait_for(state="visible")
        # Discard works, behind the existing confirm with the added sentence.
        page.once("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        page.locator("#cancel-workout").click()
        page.wait_for_function("key => localStorage.getItem(key) === null", arg=DRAFT_KEY)
        assert "If the save went through, it is already in your history." in dialogs[0]
        assert page.locator("#workout-save-retry").is_hidden()
        assert page.locator("#workout-start-panel").is_visible()
        assert _count(live_app["db_path"]) == count_before
    finally:
        context.close()


def test_a_request_that_never_answers_ends_pending_within_twenty_seconds(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    try:
        _start_one_set(page, live_app["origin"])
        page.route("**/api/workouts", lambda route: None)  # never answered
        started = time.time()
        _finish(page)
        page.get_by_text("Saving workout", exact=False).wait_for()
        page.locator("#workout-save-retry").wait_for(state="visible", timeout=24_000)
        assert time.time() - started < 24
        assert page.locator("#workout-message").inner_text() == PENDING
        assert _draft(page)["pendingSave"]
    finally:
        context.close()


def test_finish_offline_goes_pending_and_saves_once_when_back_online(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    writes = _posts(page)
    try:
        _start_one_set(page, live_app["origin"])
        count_before = _count(live_app["db_path"])
        context.set_offline(True)
        page.wait_for_function("() => navigator.onLine === false")
        _finish(page)
        page.locator("#workout-save-retry").wait_for(state="visible")
        assert page.locator("#workout-message").inner_text() == PENDING
        assert writes == []
        assert _draft(page)["pendingSave"]
        context.set_offline(False)
        _assert_saved_once_with_review(page, live_app["db_path"], count_before, writes)
        assert len(writes) == 1
    finally:
        context.close()


def _legacy_marker_draft(page, body):
    """Turn the live draft into one an older shell locked: a marker, no key."""
    page.evaluate("""([key, body]) => {
        const draft = JSON.parse(localStorage.getItem(key));
        delete draft.createKey;
        delete draft.pendingSave;
        draft.newWorkoutPost = {path: '/api/workouts', method: 'POST', body};
        localStorage.setItem(key, JSON.stringify(draft));
    }""", [DRAFT_KEY, body])


def _old_shell_body(page):
    return page.evaluate("""() => JSON.stringify({
        date: document.querySelector('#workout-date').value,
        title: document.querySelector('#workout-title').value.trim(),
        notes: '',
        sets: [...document.querySelectorAll('.set-row.set-done')].map(row => ({
            exercise: row.querySelector('.set-exercise').value.trim(),
            set_index: Number(row.querySelector('.set-index').value),
            reps: Number(row.querySelector('.set-reps').value || 0),
            weight_kg: canonicalWorkoutWeightForInput(row.querySelector('.set-weight')),
            rpe: null, notes: '',
        })),
    })""")


def test_old_locked_draft_with_a_stored_match_is_cleared_and_says_so(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    writes = _posts(page)
    try:
        _start_one_set(page, live_app["origin"])
        body = _old_shell_body(page)
        # The old shell's unkeyed create did reach the server.
        stored = page.evaluate(bounded("body => api('/api/workouts', {method: 'POST', body})"), body)
        assert stored["ok"] is True
        count_before = _count(live_app["db_path"])
        _legacy_marker_draft(page, body)
        page.reload()
        page.locator("#app-card").wait_for(state="visible")
        page.get_by_text("This workout was already saved", exact=False).wait_for(timeout=20_000)
        assert _draft(page) is None
        assert _count(live_app["db_path"]) == count_before
        assert len(writes) == 1  # only the old shell's own create
        page.locator('[data-target="workouts-panel"]').click()
        assert "may have been saved" not in page.locator("#workouts-panel").inner_text()
        page.locator("#workout-start-panel").wait_for(state="visible")
    finally:
        context.close()


def test_old_locked_draft_without_a_match_gets_a_key_and_saves_once(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    writes = _posts(page)
    try:
        _start_one_set(page, live_app["origin"])
        # Unique to this case: the module shares one database, and an identical
        # workout stored by another case on the same day would be a true match.
        body = json.dumps({**json.loads(_old_shell_body(page)), "title": "Synthetic unmatched session"})
        count_before = _count(live_app["db_path"])
        _legacy_marker_draft(page, body)
        page.reload()
        page.locator("#app-card").wait_for(state="visible")
        page.get_by_text("Finished and saved 1 performed set", exact=False).wait_for(timeout=20_000)
        assert _draft(page) is None
        assert _count(live_app["db_path"]) == count_before + 1
        assert len(writes) == 1
        sent = json.loads(writes[0].post_data)
        assert sent["idempotency_key"].startswith("workout-create-")
        assert {k: v for k, v in sent.items() if k != "idempotency_key"} == json.loads(body)
    finally:
        context.close()


# --- Part B: open to the session without signal -------------------------------

OFFLINE_SESSION = "Offline. Your workout is saved on this phone."


def _reload_without_signal(page, *, hang=False):
    if hang:
        page.route("**/api/auth/status", lambda route: None)  # never answered
        page.route("**/api/**", lambda route: route.abort() if "/api/auth/status" not in route.request.url else route.fallback())
    else:
        page.route("**/api/**", lambda route: route.abort())
    page.reload(wait_until="load")


def _assert_offline_session(page, ticked):
    page.locator("#workout-form").wait_for(state="visible", timeout=12_000)
    assert page.locator("#login-card").is_hidden()
    assert page.locator("#connectivity-banner").inner_text() == OFFLINE_SESSION
    assert "signed-in" not in (page.evaluate("document.body.className") or "")
    assert page.locator(".set-row.set-done").count() == ticked
    row = page.locator(".set-row.set-done").first
    assert row.locator(".set-reps").input_value() == "8"


def test_reload_mid_session_without_signal_shows_the_session_then_signs_in(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    writes = _posts(page)
    try:
        _start_one_set(page, live_app["origin"])
        before = _draft(page)
        _reload_without_signal(page)
        _assert_offline_session(page, ticked=1)
        # Anything that needs the server stays behind the existing offline guard.
        context.set_offline(True)
        page.wait_for_function("() => navigator.onLine === false")
        assert page.locator("#save-workout").get_attribute("aria-disabled") == "true"
        page.locator("#save-workout").dispatch_event("click")
        page.wait_for_timeout(300)
        assert page.locator("#connectivity-banner").inner_text() == "Offline. Reconnect to load or save."
        assert writes == []
        assert _draft(page)["sets"] == before["sets"]
        # The connection returns: the normal sign-in check runs.
        page.unroute("**/api/**")
        context.set_offline(False)
        page.wait_for_function("() => document.body.classList.contains('signed-in')", timeout=15_000)
        assert page.locator("#workout-form").is_visible()
        assert page.locator(".set-row.set-done").count() == 1
        assert page.locator("#connectivity-banner").inner_text() != OFFLINE_SESSION
    finally:
        context.close()


def test_a_sign_in_check_that_never_answers_opens_the_session_after_five_seconds(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    try:
        _start_one_set(page, live_app["origin"])
        started = time.time()
        _reload_without_signal(page, hang=True)
        _assert_offline_session(page, ticked=1)
        assert time.time() - started < 12
    finally:
        context.close()


def test_a_401_after_an_offline_open_shows_login_and_keeps_the_draft(browser, live_app):
    context = _context(browser)
    page = context.new_page()
    try:
        _start_one_set(page, live_app["origin"])
        before = _draft(page)
        _reload_without_signal(page)
        _assert_offline_session(page, ticked=1)
        context.set_offline(True)
        page.wait_for_function("() => navigator.onLine === false")
        page.unroute("**/api/**")
        page.route("**/api/auth/status", lambda route: route.fulfill(
            status=401, content_type="application/json", body=json.dumps({"detail": "Not authenticated"})))
        context.set_offline(False)
        page.locator("#login-card").wait_for(state="visible", timeout=15_000)
        assert page.locator("#app-card").is_hidden()
        assert _draft(page)["sets"] == before["sets"]
    finally:
        context.close()


def test_a_signed_out_device_without_signal_still_shows_the_login_card(browser, live_app):
    """Part B never applies without the signed-in-device flag."""
    context = _context(browser)
    page = context.new_page()
    try:
        _start_one_set(page, live_app["origin"])
        page.evaluate("() => localStorage.removeItem('health-os-signed-in-device')")
        _reload_without_signal(page)
        page.locator("#login-card").wait_for(state="visible", timeout=12_000)
        assert page.locator("#app-card").is_hidden()
        assert _draft(page) is not None
    finally:
        context.close()
