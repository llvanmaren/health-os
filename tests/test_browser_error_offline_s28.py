"""S28 — one banner, one Retry, and rows that keep what they knew (B14).

Real Chromium against a real uvicorn on a synthetic SQLite database; every
write goes through the public API. Four claims the sources alone cannot make,
each one a screenshot from the 2026-11-04 visual review:

  s04  one failed /api/status read wrote six "Couldn't load…" sentences on
       Today, and the rail forgot the day it had just shown.
  p87  going offline wrote five more, and blanked the same rows.
  p88  Workouts offline left "Loading this week…" on screen for the whole
       outage and captioned real cardio sessions "Couldn't load cardio
       sessions.".
  ...  and Retry still recovers the day.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect, sync_playwright

from app.clock import app_timezone, server_today
from test_browser_weight_explorer import weight_server  # noqa: F401  (fixture)
from tests.browser_bounds import bounded

PHONE = {"width": 430, "height": 932}
OFFLINE_SENTENCE = "Offline. Reconnect to load or save."


def _set_online(page, online: bool) -> None:
    page.evaluate(
        """online => {
            Object.defineProperty(navigator, 'onLine', {configurable: true, value: online});
            window.dispatchEvent(new Event(online ? 'online' : 'offline'));
        }""",
        online,
    )


def _rail(page) -> dict[str, str]:
    return {
        row: page.locator(f"#today-{row}-status").inner_text()
        for row in ("food", "train", "weigh")
    }


@pytest.fixture
def today_page(weight_server):  # noqa: F811
    """A signed-in phone with one logged day: food, a weigh-in and cardio."""
    url, _ = weight_server
    today = server_today().isoformat()
    with sync_playwright() as play:
        browser = play.chromium.launch(headless=True)
        page = browser.new_page(viewport=PHONE, has_touch=True, timezone_id=str(app_timezone()))
        page.goto(url)
        login = page.request.post(
            url + "/api/auth/login",
            data={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status == 200
        csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
        assert page.request.put(
            url + f"/api/nutrition/{today}", headers=csrf,
            data={"date": today, "calories": 2100, "protein_g": 150, "carbs_g": 200, "fat_g": 70},
        ).ok
        assert page.request.post(
            url + "/api/body-metrics", headers=csrf,
            data={"date": today, "weight_kg": 80.4, "idempotency_key": "s28-weigh-in-0001"},
        ).ok
        assert page.request.post(
            url + "/api/cardio-sessions", headers=csrf,
            data={"date": today, "activity": "walk", "duration_min": 35,
                  "distance_km": 3.2, "effort": "easy", "note": ""},
        ).ok
        page.reload()
        page.wait_for_selector("#app-card:not(.hidden)")
        page.wait_for_function(
            "() => document.querySelector('#today-weigh-status')?.textContent.includes('kg')"
        )
        yield page, url
        browser.close()


def test_a_failed_status_read_says_it_once_and_keeps_the_day(today_page):
    """s04: six sentences and three forgotten rows become one sentence."""
    page, _ = today_page
    known = _rail(page)
    assert known["food"] and known["weigh"].endswith(" kg")

    page.route("**/api/status?**", lambda route: route.fulfill(
        status=503, json={"detail": "Synthetic failure"}))
    page.evaluate(bounded("() => loadStatus()"))
    expect(page.locator("#today-status-error")).to_be_visible()

    panel = page.inner_text("#overview-panel")
    assert panel.count("Couldn't load") == 1, panel
    assert page.locator("#today-status-error-message").inner_text() == "Couldn't load today's summary."
    assert page.locator("#overview-panel button:visible", has_text="Retry").count() == 1
    # The rows, the subtitle and the nutrition card still hold the day the
    # server last described -- the failure took nothing away from the screen.
    assert _rail(page) == known
    assert "Couldn't load" not in page.inner_text("#quick-actions-title")
    assert "unavailable" not in page.inner_text(".today-nutrition-visual")
    assert page.locator(".today-nutrition-visual *").count() > 0

    # Retry recovers, and the banner leaves with the failure.
    page.unroute("**/api/status?**")
    page.click("#today-status-retry")
    expect(page.locator("#today-status-error")).to_be_hidden()
    page.wait_for_function(
        "known => document.querySelector('#today-food-status').innerText === known",
        arg=known["food"],
    )
    assert _rail(page) == known
    assert "Couldn't load" not in page.inner_text("#overview-panel")


def test_offline_today_keeps_its_numbers_and_adds_one_sentence(today_page):
    """p87: five offline sentences and a blanked rail become one banner."""
    page, _ = today_page
    known = _rail(page)

    _set_online(page, False)
    expect(page.locator("#connectivity-banner")).to_have_text(OFFLINE_SENTENCE)
    assert _rail(page) == known
    panel = page.inner_text("#overview-panel")
    assert panel.count("unavailable offline") == 1, panel
    assert OFFLINE_SENTENCE not in panel
    assert "Couldn't load" not in panel
    # Reconnecting offers the Retry rather than taking one on its own.
    _set_online(page, True)
    expect(page.locator("#today-status-error-message")).to_have_text("Connection restored. Retry to refresh.")
    page.click("#today-status-retry")
    expect(page.locator("#today-status-error")).to_be_hidden()
    page.wait_for_function(
        "known => document.querySelector('#today-food-status').innerText === known",
        arg=known["food"],
    )
    assert _rail(page) == known


def test_offline_workouts_never_contradicts_what_is_on_screen(today_page):
    """p88: a stuck placeholder and a caption that denied the list below it."""
    page, _ = today_page
    page.click("[data-target=workouts-panel]")
    sessions = page.locator("#cardio-list .timeline-item")
    expect(sessions.first).to_be_visible()
    logged = sessions.count()
    page.wait_for_function(
        "() => document.querySelector('#workout-week-stats').innerText.includes('sessions')"
    )
    week = page.inner_text("#workout-week-stats")

    page.route("**/api/**", lambda route: route.abort())
    _set_online(page, False)
    page.evaluate(bounded("() => loadWorkoutTabData()"))
    page.wait_for_function(
        "() => !document.querySelector('#workout-week-stats').textContent.includes('Loading')"
    )
    panel = page.inner_text("#workouts-panel")
    assert "Loading this week" not in panel, panel
    assert "Couldn't load cardio sessions." not in panel, panel
    # The sessions that did load are still there, uncontradicted...
    expect(sessions).to_have_count(logged)
    assert page.inner_text("#workout-week-stats") == week
    # ...and the offline sentence is the banner's alone, said once.
    assert OFFLINE_SENTENCE not in panel, panel
    expect(page.locator("#connectivity-banner")).to_have_text(OFFLINE_SENTENCE)


def test_an_empty_cardio_list_still_says_a_failed_read_failed(today_page):
    """Quiet is for data that is on screen, never for an empty card."""
    page, url = today_page
    page.click("[data-target=workouts-panel]")
    expect(page.locator("#cardio-list .timeline-item").first).to_be_visible()
    page.evaluate("renderCardioSessions([])")
    page.route("**/api/cardio-sessions", lambda route: route.fulfill(
        status=503, json={"detail": "Synthetic failure"}))
    page.evaluate(bounded("() => loadCardioSessions().catch(() => null)"))
    expect(page.locator("#cardio-message")).to_have_text("Couldn't load cardio sessions.")


def test_up_next_remembers_the_logged_meal_across_a_refresh(today_page):
    """A refresh in flight must not offer the meal the owner already logged.

    `renderNowCardFallback` asked the DOM whether food was logged, reading a
    `data-food-logged` attribute that `clearTodayShowcase()` deletes at the
    start of every Today refresh. So for the length of each refresh Up next
    said "Add a meal to your day" about a day that had one -- the same class
    of contradiction as p88's caption, from the same cause: knowledge that
    lives only in markup a refresh wipes.
    """
    page, _ = today_page
    page.click("#open-readiness")
    page.select_option("#readiness-pain-status", "none")
    page.click("#save-readiness")
    expect(page.locator("#readiness-sheet")).to_be_hidden()
    page.wait_for_function(
        "() => document.querySelector('.today-nutrition-visual')?.dataset?.foodLogged === 'true'"
    )
    # Exactly the state a second refresh leaves behind, in one synchronous
    # turn so nothing can interleave: showcase wiped to its placeholder, the
    # day's food still logged on the server.
    settled = page.evaluate(
        """() => {
            clearTodayShowcase('Loading today…');
            const marked = document.querySelector('.today-nutrition-visual').dataset.foodLogged;
            renderTodayPlan([]);
            return {
                marked: marked ?? null,
                cta: document.querySelector('#today-now-cta').innerText.trim(),
                action: document.querySelector('#today-now-action').innerText.trim(),
            };
        }"""
    )
    # The attribute really is gone: the card answers from what it last knew.
    assert settled["marked"] is None, settled
    assert settled["cta"] == "Start workout", settled
    assert settled["action"] == "Ready to train?", settled
