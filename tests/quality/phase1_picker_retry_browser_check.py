"""Browser acceptance for Astra Slice 2 picker and Today retry recovery.

All traffic is intercepted with synthetic read-only fixtures. No live server,
credentials, health data, or mutation endpoint is used.
"""
from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def _route(route) -> None:
    parsed = urlparse(route.request.url)
    if parsed.hostname != "slice2.test":
        route.abort()
        return
    if not parsed.path.startswith("/api/"):
        file = ROOT / ("app/static/index.html" if parsed.path == "/" else "app" + parsed.path)
        if file.is_file() and file.resolve().is_relative_to(ROOT / "app/static"):
            route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file)[0] or "text/plain")
        else:
            route.fulfill(status=404, body="")
        return
    fixtures = {
        "/api/auth/status": {"csrf_token": "synthetic", "user": {"username": "synthetic"}},
        "/api/status": {"today": "2026-09-12", "nutrition": None, "latest_weight": None, "latest_workout": None, "goals": {}, "trends": {"workouts_7d": {"count": 0}}},
        "/api/readiness/2026-09-12": {"entry": None},
        "/api/workout-templates": {"templates": []},
        "/api/exercises": {"exercises": []},
    }
    payload = fixtures.get(parsed.path, {})
    route.fulfill(status=200, body=json.dumps(payload), content_type="application/json")


def _open_picker(page: Page, mode: str) -> None:
    selector = "#open-workout-exercise-picker" if mode == "workout" else "#open-template-exercise-picker"
    page.evaluate(
        """selector => {
          switchTab('workouts-panel');
          const button = document.querySelector(selector);
          button.closest('.hidden')?.classList.remove('hidden');
          button.focus();
          button.click();
        }""",
        selector,
    )
    page.locator("#exercise-picker-modal:not(.hidden)").wait_for()
    page.wait_for_function("document.activeElement === document.querySelector('#exercise-picker-search')")


def _exercise_picker(page: Page) -> None:
    _open_picker(page, "workout")
    assert page.locator("#app-card > [inert]").count() > 0
    assert page.locator(".tab-nav[inert]").count() == 1
    page.keyboard.press("Escape")
    assert page.locator("#exercise-picker-modal.hidden").count() == 1
    assert page.evaluate("document.activeElement?.id") == "open-workout-exercise-picker"
    assert page.locator("#app-card > [inert]").count() == 0

    _open_picker(page, "workout")
    page.locator("#show-new-exercise").click()
    page.locator("#new-exercise-name").fill("Paused row")
    label = page.locator('label[for="new-exercise-name"]')
    assert label.is_visible() and label.inner_text() == "Exercise name"
    page.locator("#close-exercise-picker").focus()
    page.keyboard.press("Shift+Tab")
    assert page.evaluate("document.activeElement !== document.body")
    assert page.evaluate("document.querySelector('#exercise-picker-modal').contains(document.activeElement)")
    page.locator("#close-exercise-picker").click()

    _open_picker(page, "workout")
    assert page.locator("#new-exercise-name").input_value() == "Paused row"
    page.locator("#exercise-picker-modal").click(position={"x": 2, "y": 2})
    assert page.locator("#exercise-picker-modal.hidden").count() == 1
    _open_picker(page, "template")
    assert page.locator("#new-exercise-name").input_value() == ""
    page.locator("#close-exercise-picker").click()

    page.evaluate(
        """() => {
          const opener = document.querySelector('#open-workout-exercise-picker');
          opener.focus(); opener.click();
          opener.replaceWith(opener.cloneNode(true));
        }"""
    )
    page.locator("#close-exercise-picker").click()
    assert page.evaluate("document.activeElement !== document.body")
    assert not page.evaluate("document.activeElement?.closest('[inert]')")

    page.evaluate(
        """() => {
          const opener = document.querySelector('#open-template-exercise-picker');
          opener.focus(); opener.click();
          closeExercisePicker({restoreFocus: false, clearDraft: true});
          document.querySelector('.tab-button[data-target="workouts-panel"]').focus();
        }"""
    )
    page.wait_for_timeout(120)
    assert page.evaluate("document.activeElement?.dataset.target") == "workouts-panel"
    assert page.locator("#app-card > [inert]").count() == 0


def _today_retry(page: Page) -> None:
    page.evaluate(
        """() => {
          switchTab('overview-panel');
          window.__slice2Requests = [];
          api = path => {
            if (!path.startsWith('/api/status?')) return Promise.resolve({});
            return new Promise((resolve, reject) => window.__slice2Requests.push({resolve, reject}));
          };
          renderTodayStatusError();
        }"""
    )
    retry = page.locator("#today-status-retry")
    retry.focus()
    retry.click()
    page.wait_for_function("window.__slice2Requests.length === 1")
    assert page.evaluate("document.activeElement?.id") == "day-loop-rail"
    page.evaluate(
        """() => {
          switchTab('nutrition-panel');
          document.querySelector('.tab-button[data-target="nutrition-panel"]').focus();
        }"""
    )
    page.evaluate(
        """() => window.__slice2Requests[0].resolve({
          today: localDateYmd(), nutrition: null, latest_weight: null,
          latest_workout: null, goals: {}, trends: {workouts_7d: {count: 0}}
        })"""
    )
    page.wait_for_function("document.querySelector('#today-status-error').classList.contains('hidden')")
    assert page.locator("#today-status-error-message").inner_text() == ""
    active_target = page.evaluate("document.activeElement?.dataset.target")
    assert active_target == "nutrition-panel", active_target


def main() -> None:
    variants = [
        ({"width": 320, "height": 720}, "dark", "200%"),
        ({"width": 1024, "height": 900}, "light", "100%"),
    ]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        for viewport, theme, text_scale in variants:
            context = browser.new_context(viewport=viewport, color_scheme=theme, service_workers="block")
            context.route("**/*", _route)
            page = context.new_page()
            page.set_default_timeout(10_000)
            if text_scale == "200%":
                page.add_init_script("document.addEventListener('DOMContentLoaded', () => { document.documentElement.style.fontSize = '200%'; })")
            page.goto("http://slice2.test/", wait_until="domcontentloaded")
            page.locator("#app-card:not(.hidden)").wait_for()
            page.locator("#app-hydration-status").wait_for(state="hidden")
            _exercise_picker(page)
            _today_retry(page)
            context.close()
        browser.close()
    print("Astra Slice 2 picker/Today browser acceptance passed (320 dark 200%, 1024 light)")


if __name__ == "__main__":
    main()
