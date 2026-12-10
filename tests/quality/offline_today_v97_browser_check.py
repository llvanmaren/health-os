"""Focused Chromium acceptance for v97 Today connectivity behavior.

All traffic is intercepted and all data is synthetic. No screenshots are saved.
Run: python tests/quality/offline_today_v97_browser_check.py
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Page, sync_playwright


ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://offline-today.test"
WIDTHS = (320, 390, 430)
THEMES = ("light", "dark")
MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _status_fixture(day: str) -> dict[str, object]:
    return {
        "today": day,
        "nutrition": None,
        "latest_weight": None,
        "latest_workout": None,
        "goals": {
            "calorie_target": 2400,
            "protein_target_g": 180,
            "workouts_per_week": 4,
        },
        "trends": {"workouts_7d": {"count": 1}},
    }


def _json_for(path: str, query: str) -> dict[str, object]:
    day = parse_qs(query).get("date", ["2026-09-13"])[0]
    if path == "/api/auth/status":
        return {"csrf_token": "synthetic-csrf", "user": {"username": "synthetic"}}
    if path == "/api/status":
        return _status_fixture(day)
    if path == "/api/readiness":
        return {"date": day, "readiness": None}
    if path == "/api/coaching/context":
        return {"context": None}
    if path == "/api/today/plan":
        return {"actions": []}
    if path == "/api/coaching/weekly-recommendation":
        return {
            "state": "abstained",
            "abstention_reasons": ["insufficient_history"],
            "recommendation_revision_id": None,
        }
    return {}


class Scenario:
    def __init__(self, browser, width: int, theme: str):
        self.width = width
        self.theme = theme
        self.requests: list[tuple[str, str]] = []
        self.mutation_requests: list[tuple[str, str]] = []
        self.page_errors: list[str] = []
        self.console_errors: list[str] = []
        self.context = browser.new_context(
            viewport={"width": width, "height": 844},
            color_scheme=theme,
            is_mobile=True,
            has_touch=True,
            service_workers="block",
        )
        self.context.route("**/*", self._route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(8_000)
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.page.on(
            "console",
            lambda message: self.console_errors.append(message.text)
            if message.type == "error"
            else None,
        )

    def _route(self, route) -> None:
        request = route.request
        parsed = urlparse(request.url)
        if parsed.hostname != "offline-today.test":
            route.abort()
            return
        if parsed.path.startswith("/api/"):
            observed = (request.method, parsed.path)
            self.requests.append(observed)
            if request.method in MUTATING_METHODS:
                self.mutation_requests.append(observed)
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(_json_for(parsed.path, parsed.query)),
                headers={"Cache-Control": "no-store, private"},
            )
            return
        candidate = ROOT / (
            "app/static/index.html" if parsed.path == "/" else "app" + parsed.path
        )
        static_root = (ROOT / "app/static").resolve()
        if candidate.is_file() and candidate.resolve().is_relative_to(static_root):
            route.fulfill(
                status=200,
                content_type=mimetypes.guess_type(candidate)[0] or "text/plain",
                body=candidate.read_bytes(),
            )
        else:
            route.fulfill(status=404, body="")

    def open(self) -> Page:
        response = self.page.goto(ORIGIN, wait_until="domcontentloaded")
        assert response is not None and response.ok, response
        self.page.locator("#app-card:not(.hidden)").wait_for()
        self.page.locator("#app-hydration-status").wait_for(state="hidden")
        self.page.locator("#overview-panel:not(.hidden)").wait_for()
        self.page.locator("#today-status-error").wait_for(state="hidden")
        return self.page

    def close(self) -> None:
        assert not self.mutation_requests, self.mutation_requests
        assert not self.page_errors, self.page_errors
        assert not self.console_errors, self.console_errors
        self.context.close()


def _set_online(page: Page, online: bool) -> None:
    page.evaluate(
        """online => {
            Object.defineProperty(navigator, 'onLine', {configurable: true, value: online});
            window.dispatchEvent(new Event(online ? 'online' : 'offline'));
        }""",
        online,
    )


def _assert_no_horizontal_overflow(page: Page) -> None:
    overflow = page.evaluate(
        """() => {
            const root = document.documentElement;
            const body = document.body;
            const visibleOverflow = [...document.querySelectorAll('#overview-panel, #overview-panel *')]
                .filter(el => el.getClientRects().length)
                .filter(el => {
                    const rect = el.getBoundingClientRect();
                    return rect.left < -1 || rect.right > innerWidth + 1;
                })
                .map(el => ({
                    id: el.id,
                    className: typeof el.className === 'string' ? el.className : '',
                    left: el.getBoundingClientRect().left,
                    right: el.getBoundingClientRect().right,
                }));
            return {
                viewport: innerWidth,
                rootClient: root.clientWidth,
                rootScroll: root.scrollWidth,
                bodyClient: body.clientWidth,
                bodyScroll: body.scrollWidth,
                visibleOverflow,
            };
        }"""
    )
    assert overflow["rootScroll"] <= overflow["rootClient"] + 1, overflow
    assert overflow["bodyScroll"] <= overflow["bodyClient"] + 1, overflow
    assert not overflow["visibleOverflow"], overflow


def _assert_min_targets(page: Page, selector: str) -> None:
    undersized = page.locator(selector).evaluate_all(
        """controls => controls.filter(control => control.getClientRects().length).map(control => {
            const rect = control.getBoundingClientRect();
            return {
                id: control.id,
                text: (control.getAttribute('aria-label') || control.textContent || '').trim(),
                width: rect.width,
                height: rect.height,
            };
        }).filter(item => item.width < 43.5 || item.height < 43.5)"""
    )
    assert not undersized, undersized


def _assert_today_one_column(page: Page) -> None:
    cards = page.locator("#day-loop-rail .today-log-rows > .day-loop-action-button").evaluate_all(
        """elements => elements.map(element => {
            const rect = element.getBoundingClientRect();
            return {id: element.id, x: rect.x, y: rect.y, width: rect.width, height: rect.height, bottom: rect.bottom};
        })"""
    )
    # Four Log rows: S18 put Sleep on the rail; S37 moved Food into the
    # Nutrition group as its "Log food" button.
    assert len(cards) == 4, cards
    assert max(card["x"] for card in cards) - min(card["x"] for card in cards) <= 1, cards
    assert max(card["width"] for card in cards) - min(card["width"] for card in cards) <= 1, cards
    for previous, current in zip(cards, cards[1:]):
        assert current["y"] >= previous["bottom"] - 0.5, cards


def _assert_enlarged_text_has_no_overlap(page: Page) -> None:
    collisions = page.locator("#day-loop-rail .today-log-rows > .day-loop-action-button").evaluate_all(
        """cards => {
            const intersects = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1
                && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;
            return cards.flatMap(card => {
                // S37: the copy wrapper is display: contents; its title is the copy column.
                const copy = card.querySelector('.day-loop-label').getBoundingClientRect();
                const action = card.querySelector('.day-loop-action').getBoundingClientRect();
                const step = card.querySelector('.list-chevron').getBoundingClientRect();
                return [
                    ['copy/action', copy, action],
                    ['chevron/copy', step, copy],
                    ['chevron/action', step, action],
                ].filter(([, a, b]) => intersects(a, b)).map(([pair]) => ({id: card.id, pair}));
            });
        }"""
    )
    assert not collisions, collisions
    _assert_today_one_column(page)
    _assert_no_horizontal_overflow(page)


def _exercise(browser, width: int, theme: str) -> dict[str, object]:
    scenario = Scenario(browser, width, theme)
    page = scenario.open()

    assert page.locator("#connectivity-banner").count() == 1
    assert page.locator("#connectivity-banner").inner_text() == ""
    assert page.locator("#today-food-status").inner_text() == "No food logged today"
    _assert_today_one_column(page)
    _assert_no_horizontal_overflow(page)
    _assert_min_targets(
        page,
        "#day-loop-rail .today-log-rows > .day-loop-action-button, "
        "#today-now [data-now-primary]",
    )

    # Open a fully valid local check-in draft while online. Its save is the
    # representative server-required control used to prove the offline guard.
    page.locator("#open-readiness").click()
    page.locator("#readiness-sheet:not(.hidden)").wait_for()
    page.locator('[data-readiness-scale="sleep-quality"][data-value="4"]').click()
    _assert_min_targets(page, "#readiness-sheet button:visible")

    _set_online(page, False)
    assert page.locator("body.is-offline").count() == 1
    banner = page.locator("#connectivity-banner")
    assert banner.inner_text() == "Offline. Reconnect to load or save."
    assert len(banner.inner_text()) == 35
    assert banner.get_attribute("role") == "status"
    assert page.locator("#app-card > .connectivity-banner:visible").count() == 1

    save = page.locator("#save-readiness")
    assert save.is_visible()
    assert save.get_attribute("aria-disabled") == "true"
    assert save.evaluate("element => element.classList.contains('offline-action-blocked')")
    requests_before_blocked_click = list(scenario.requests)
    # Playwright correctly treats aria-disabled as non-actionable; dispatch a
    # native click to prove the capture-phase guard blocks even scripted activation.
    save.evaluate("element => element.click()")
    page.wait_for_timeout(100)
    assert scenario.requests == requests_before_blocked_click
    assert not scenario.mutation_requests

    # Generated controls are synchronized by the connectivity owner even when
    # inserted after the offline event (history, weekly, pantry, and reuse
    # actions all use the same declarative marker contract).
    page.evaluate(
        """() => {
            const button = document.createElement('button');
            button.id = 'dynamic-offline-write-check';
            button.type = 'button';
            button.textContent = 'Synthetic server write';
            button.setAttribute('data-server-write', '');
            button.addEventListener('click', () => fetch('/api/synthetic-mutation', {method: 'POST'}));
            document.body.appendChild(button);
        }"""
    )
    dynamic_write = page.locator("#dynamic-offline-write-check")
    page.wait_for_function(
        "document.querySelector('#dynamic-offline-write-check')?.getAttribute('aria-disabled') === 'true'"
    )
    assert dynamic_write.evaluate("element => element.classList.contains('offline-action-blocked')")
    requests_before_dynamic_click = list(scenario.requests)
    dynamic_write.evaluate("element => element.click()")
    page.wait_for_timeout(100)
    assert scenario.requests == requests_before_dynamic_click
    assert not scenario.mutation_requests

    # Close is deliberately local and remains operable while offline.
    close = page.locator("#close-readiness")
    assert close.get_attribute("aria-disabled") is None
    close.click()
    page.locator("#readiness-sheet").wait_for(state="hidden")

    offline_status = page.locator("#today-status-error")
    assert offline_status.is_visible()
    assert offline_status.get_attribute("role") == "status"
    assert offline_status.evaluate("element => element.classList.contains('snapshot-offline')")
    assert page.locator("#today-status-error-message").inner_text() == "Today's summary is unavailable offline."
    assert page.locator("#today-status-retry").is_hidden()
    assert page.locator("#overview-panel").inner_text().count("Today's summary is unavailable offline.") == 1
    assert "Couldn't load today's summary." not in page.locator("#overview-panel").inner_text()
    # S28/B14: the rows keep the day the server last described. Blanking them
    # took away data the owner had been reading a second earlier and told them
    # nothing the banner above had not already said (visual review p87).
    assert page.locator("#today-food-status").inner_text() == "No food logged today"
    assert page.locator("#today-train-status").inner_text() == "1 of 4 in the last 7 days"
    assert page.locator("#today-weigh-status").inner_text() == "No weigh-in today"
    assert page.locator("#overview-panel").inner_text().count("unavailable offline") == 1
    _assert_today_one_column(page)
    _assert_no_horizontal_overflow(page)

    page.evaluate("document.documentElement.style.fontSize = '32px'")
    page.wait_for_timeout(50)
    _assert_enlarged_text_has_no_overlap(page)
    _assert_min_targets(
        page,
        "#day-loop-rail .today-log-rows > .day-loop-action-button, "
        "#today-now [data-now-primary]",
    )
    page.evaluate("document.documentElement.style.fontSize = ''")

    requests_before_reconnect = list(scenario.requests)
    _set_online(page, True)
    page.wait_for_timeout(150)
    assert scenario.requests == requests_before_reconnect, "reconnect initiated a request"
    assert not scenario.mutation_requests
    assert banner.inner_text() == "Back online."
    assert dynamic_write.get_attribute("aria-disabled") is None
    assert not dynamic_write.evaluate("element => element.classList.contains('offline-action-blocked')")
    dynamic_write.evaluate("element => element.remove()")
    retry = page.locator("#today-status-retry")
    assert retry.is_visible()
    assert retry.inner_text() == "Retry"
    assert retry.get_attribute("aria-disabled") is None
    _assert_min_targets(page, "#today-status-retry:visible")
    assert page.locator("#today-status-error-message").inner_text() == "Connection restored. Retry to refresh."

    status_reads_before_retry = scenario.requests.count(("GET", "/api/status"))
    retry.click()
    page.locator("#today-status-error").wait_for(state="hidden")
    page.wait_for_function(
        "document.querySelector('#today-food-status').textContent === 'No food logged today'"
    )
    assert scenario.requests.count(("GET", "/api/status")) == status_reads_before_retry + 1
    assert not scenario.mutation_requests
    assert page.locator("#day-loop-rail").get_attribute("aria-busy") is None
    _assert_today_one_column(page)
    _assert_no_horizontal_overflow(page)

    result = {
        "viewport": f"{width}x844",
        "theme": theme,
        "api_requests": len(scenario.requests),
        "status_reads": scenario.requests.count(("GET", "/api/status")),
        "mutations": len(scenario.mutation_requests),
    }
    scenario.close()
    return result


def main() -> None:
    results: list[dict[str, object]] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, timeout=8_000)
        for width in WIDTHS:
            for theme in THEMES:
                results.append(_exercise(browser, width, theme))
        browser.close()

    print(f"offline Today v97 Chromium acceptance passed: {len(results)}/6 scenarios")
    for result in results:
        print(
            f"  {result['viewport']} {result['theme']}: "
            f"api_requests={result['api_requests']} "
            f"status_reads={result['status_reads']} mutations={result['mutations']}"
        )


if __name__ == "__main__":
    main()
