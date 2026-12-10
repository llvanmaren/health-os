"""S52: a lift's history, one tap from its name in the session.

The shipped shell in a real Chromium at the owner's phone width with every
``/api/*`` call stubbed (no server, no database, no real health data). The
history route answers with a synthetic payload shaped like
``GET /api/exercises/history``; the server side of that contract (auth,
ordering, paging, the one e1RM helper) is held by
``tests/test_exercise_history_s52.py``.
"""
import json
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401

PHONE = {"width": 430, "height": 932}


def _session(workout_id, day, sets, e1rm):
    loaded = [s for s in sets if s[0]]
    best = max(loaded, key=lambda s: s[0] * (1 + s[1] / 30)) if loaded else None
    return {
        "workout_id": workout_id, "date": day, "title": "Synthetic upper",
        "sets": [{"set_index": i, "weight_kg": w, "reps": r, "rpe": None} for i, (w, r) in enumerate(sets, start=1)],
        "best_set": {"weight_kg": best[0], "reps": best[1], "e1rm_kg": e1rm} if best else None,
        "e1rm_kg": e1rm,
    }


HISTORY = {
    "exercise": "Synthetic press",
    "sessions": [
        _session(9, "2026-02-10", [(82.5, 5), (82.5, 5), (75, 8)], 96.3),
        _session(8, "2026-02-06", [(80, 5), (80, 5)], 93.3),
        _session(7, "2026-02-03", [(80, 4), (77.5, 5)], 90.7),
        _session(6, "2026-01-30", [(77.5, 5)], 90.4),
        _session(5, "2026-01-27", [(75, 6)], 90.0),
    ],
    "limit": 5, "offset": 0, "total_sessions": 9, "has_more": True,
    "best_set": {"weight_kg": 82.5, "reps": 5, "e1rm_kg": 96.3, "date": "2026-02-10", "workout_id": 9},
    "estimated_1rm_kg": 96.3,
}
EMPTY = {**HISTORY, "sessions": [], "total_sessions": 0, "has_more": False, "best_set": None, "estimated_1rm_kg": None}


def _page(browser, shell_server, payload=HISTORY, viewport=PHONE, color_scheme="light", unit=None):
    page = browser.new_page(viewport=dict(viewport), has_touch=True, is_mobile=viewport["width"] < 600,
                            color_scheme=color_scheme)
    errors: list[str] = []
    requests: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("dialog", lambda dialog: dialog.accept())
    if unit:
        page.add_init_script(f"localStorage.setItem('health-os-workout-weight-unit-v1', '{unit}')")
    _route_api(page, {"expired": False})

    def history(route, request):
        requests.append(request.url)
        route.fulfill(status=200, json=payload, headers={"Cache-Control": "no-store, private"})

    page.route("**/api/exercises/history**", history)

    def contain(route, request):
        if urlparse(request.url).hostname not in ("127.0.0.1", "localhost"):
            route.abort()
        else:
            route.fallback()

    page.route("**/*", contain)
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)")
    return page, errors, requests


def _start(page, exercises=("Synthetic press", "Synthetic row")):
    page.locator('[data-target="workouts-panel"]').click()
    page.locator("#start-workout").click()
    page.evaluate(
        """exercises => {
            document.querySelector('#sets').replaceChildren();
            exercises.forEach(name => addExerciseGroup(name, 3));
            window.scrollTo(0, 0);
        }""",
        list(exercises),
    )


def test_tapping_the_name_opens_its_last_five_sessions(browser, shell_server):
    page, errors, requests = _page(browser, shell_server)
    try:
        _start(page)
        name = page.locator(".exercise-block").first.locator(".exercise-head h3 > .exercise-history-open")
        expect(name).to_have_text("Synthetic press")
        assert name.bounding_box()["height"] >= 44
        name.click()
        sheet = page.locator("#exercise-history-sheet")
        expect(sheet).to_be_visible()
        expect(sheet).to_have_attribute("data-state", "ready")
        assert sheet.get_attribute("aria-modal") == "true"
        assert len(requests) == 1
        query = parse_qs(urlparse(requests[0]).query)
        assert query == {"exercise": ["Synthetic press"], "limit": ["5"]}
        expect(page.locator("#exercise-history-lift")).to_have_text("Synthetic press")
        rows = page.locator("#exercise-history-list > li")
        expect(rows).to_have_count(5)
        assert rows.nth(0).locator(".exercise-history-sets").inner_text() == "82.5 kg × 5 · 82.5 kg × 5 · 75 kg × 8"
        assert rows.nth(0).locator(".exercise-history-e1rm").inner_text() == "e1RM 96.3 kg"
        assert rows.nth(4).locator(".exercise-history-sets").inner_text() == "75 kg × 6"
        summary = page.locator("#exercise-history-summary").inner_text()
        # The best set and the estimate are the server's numbers, as sent.
        assert "Best set" in summary and "82.5 kg × 5" in summary
        assert "Est. 1RM" in summary and "96.3 kg" in summary
        expect(page.locator("#close-exercise-history")).to_be_focused()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert errors == []
    finally:
        page.close()


def test_escape_and_close_return_focus_and_drop_the_private_rows(browser, shell_server):
    page, errors, requests = _page(browser, shell_server)
    try:
        _start(page)
        name = page.locator(".exercise-block").nth(1).locator(".exercise-history-open")
        name.click()
        expect(page.locator("#exercise-history-sheet")).to_have_attribute("data-state", "ready")
        assert parse_qs(urlparse(requests[-1]).query)["exercise"] == ["Synthetic row"]
        page.keyboard.press("Tab")
        expect(page.locator("#close-exercise-history")).to_be_focused()
        page.keyboard.press("Escape")
        expect(page.locator("#exercise-history-sheet")).to_be_hidden()
        expect(name).to_be_focused()
        assert page.locator("#exercise-history-list > li").count() == 0
        assert page.locator("#exercise-history-summary").inner_text() == ""
        name.click()
        expect(page.locator("#exercise-history-sheet")).to_have_attribute("data-state", "ready")
        page.locator("#close-exercise-history").click()
        expect(page.locator("#exercise-history-sheet")).to_be_hidden()
        # The session underneath is untouched: same exercises, same sets.
        assert page.locator(".exercise-block").count() == 2
        assert page.locator(".exercise-block").first.locator(".set-row").count() == 3
        assert errors == []
    finally:
        page.close()


def test_a_tap_that_dismisses_the_menu_does_not_also_open_the_sheet(browser, shell_server):
    page, errors, requests = _page(browser, shell_server)
    try:
        _start(page)
        page.locator(".exercise-block").first.locator(".exercise-menu-toggle").click()
        expect(page.locator(".exercise-block").first.locator(".exercise-menu")).to_be_visible()
        name = page.locator(".exercise-block").nth(1).locator(".exercise-history-open")
        name.click()
        expect(page.locator(".exercise-block").first.locator(".exercise-menu")).to_be_hidden()
        expect(page.locator("#exercise-history-sheet")).to_be_hidden()
        assert requests == []
        name.click()
        expect(page.locator("#exercise-history-sheet")).to_have_attribute("data-state", "ready")
        assert errors == []
    finally:
        page.close()


def test_a_lift_never_saved_says_so(browser, shell_server):
    page, errors, _ = _page(browser, shell_server, payload=EMPTY)
    try:
        _start(page)
        page.locator(".exercise-history-open").first.click()
        sheet = page.locator("#exercise-history-sheet")
        expect(sheet).to_have_attribute("data-state", "empty")
        expect(page.locator("#exercise-history-status")).to_contain_text("No saved sessions of this lift yet")
        assert page.locator("#exercise-history-list > li").count() == 0
        expect(page.locator("#exercise-history-heading")).to_be_hidden()
        assert errors == []
    finally:
        page.close()


def test_the_sheet_reads_in_the_session_unit(browser, shell_server):
    page, errors, _ = _page(browser, shell_server, unit="lb")
    try:
        _start(page)
        page.locator(".exercise-history-open").first.click()
        expect(page.locator("#exercise-history-sheet")).to_have_attribute("data-state", "ready")
        first = page.locator("#exercise-history-list > li").first
        # workoutWeightFromKg: 82.5 kg -> 181.9 lb, 96.3 kg -> 212.3 lb.
        expected = page.evaluate("[workoutWeightFromKg(82.5), workoutWeightFromKg(96.3), workoutWeightUnit]")
        assert expected[2] == "lb"
        assert first.locator(".exercise-history-sets").inner_text().startswith(f"{expected[0]} lb × 5")
        assert first.locator(".exercise-history-e1rm").inner_text() == f"e1RM {expected[1]} lb"
        assert errors == []
    finally:
        page.close()


def test_rename_keeps_the_name_a_history_button(browser, shell_server):
    page, errors, requests = _page(browser, shell_server)
    try:
        _start(page)
        page.evaluate("updateExerciseNameInDom('Synthetic press', 'Synthetic incline press')")
        name = page.locator(".exercise-block").first.locator(".exercise-head h3 > .exercise-history-open")
        expect(name).to_have_text("Synthetic incline press")
        name.click()
        expect(page.locator("#exercise-history-sheet")).to_have_attribute("data-state", "ready")
        assert parse_qs(urlparse(requests[-1]).query)["exercise"] == ["Synthetic incline press"]
        assert errors == []
    finally:
        page.close()


def test_no_horizontal_overflow_at_any_owner_width(browser, shell_server):
    for viewport, scheme in (({"width": 430, "height": 932}, "dark"), ({"width": 375, "height": 812}, "light"),
                             ({"width": 1440, "height": 900}, "light")):
        page, errors, _ = _page(browser, shell_server, viewport=viewport, color_scheme=scheme)
        try:
            _start(page)
            page.locator(".exercise-history-open").first.click()
            expect(page.locator("#exercise-history-sheet")).to_have_attribute("data-state", "ready")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), viewport
            panel = page.locator("#exercise-history-sheet .exercise-history-panel").bounding_box()
            assert panel["x"] >= 0 and panel["x"] + panel["width"] <= viewport["width"] + 0.5, (viewport, panel)
            for row in page.locator("#exercise-history-list > li").all():
                box = row.bounding_box()
                assert box["x"] + box["width"] <= panel["x"] + panel["width"] + 0.5, (viewport, box)
            assert errors == []
        finally:
            page.close()


def test_payload_is_rendered_as_text_never_markup(browser, shell_server):
    hostile = json.loads(json.dumps(HISTORY))
    hostile["exercise"] = "<img src=x onerror=alert(1)>"
    hostile["sessions"][0]["title"] = "<b>bold</b>"
    page, errors, _ = _page(browser, shell_server, payload=hostile)
    try:
        _start(page)
        page.locator(".exercise-history-open").first.click()
        expect(page.locator("#exercise-history-sheet")).to_have_attribute("data-state", "ready")
        expect(page.locator("#exercise-history-lift")).to_have_text("<img src=x onerror=alert(1)>")
        assert page.locator("#exercise-history-sheet img").count() == 0
        assert errors == []
    finally:
        page.close()
