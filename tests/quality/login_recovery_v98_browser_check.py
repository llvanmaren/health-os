"""Synthetic Chromium acceptance for v98 login recovery.

All traffic is intercepted, all data is synthetic, and no screenshots are saved.
Run: python tests/quality/login_recovery_v98_browser_check.py
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://login-recovery.test"
MESSAGES = {
    401: "Username or password wasn’t accepted.",
    429: "Too many sign-in attempts. Wait a few minutes, then try again.",
    422: "Check your username and password, then try again.",
    503: "Health OS can’t complete sign-in right now. Try again.",
    "transport": "Couldn’t confirm sign-in. Check your connection, then try again.",
    "offline": "You’re offline. Sign-in wasn’t sent. Reconnect, then try again.",
}


def _status_fixture(day: str) -> dict[str, object]:
    return {
        "today": day,
        "nutrition": None,
        "latest_weight": None,
        "latest_workout": None,
        "goals": {"calorie_target": 2400, "protein_target_g": 180, "workouts_per_week": 4},
        "trends": {"workouts_7d": {"count": 0}},
    }


def _json_for(path: str, query: str) -> dict[str, object]:
    day = parse_qs(query).get("date", ["2026-09-14"])[0]
    if path == "/api/status":
        return _status_fixture(day)
    if path == "/api/readiness":
        return {"date": day, "readiness": None}
    if path == "/api/coaching/context":
        return {"context": None}
    if path == "/api/today/plan":
        return {"actions": []}
    if path == "/api/coaching/weekly-recommendation":
        return {"state": "abstained", "abstention_reasons": ["insufficient_history"], "recommendation_revision_id": None}
    return {}


class Scenario:
    def __init__(self, browser, *, width: int = 390, post_outcome: int | str = 401):
        self.post_outcome = post_outcome
        self.auth_statuses: list[int | str] = [401]
        self.requests: list[tuple[str, str]] = []
        self.errors: list[str] = []
        self.context = browser.new_context(
            viewport={"width": width, "height": 844},
            is_mobile=True,
            has_touch=True,
            service_workers="block",
        )
        self.context.route("**/*", self._route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(8_000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on(
            "console",
            lambda message: self.errors.append(message.text)
            if message.type == "error" and "Failed to load resource" not in message.text
            else None,
        )

    def _json(self, route: Route, status: int, body: dict[str, object]) -> None:
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps(body),
            headers={"Cache-Control": "no-store, private"},
        )

    def _route(self, route: Route) -> None:
        request = route.request
        parsed = urlparse(request.url)
        if parsed.hostname != "login-recovery.test":
            route.abort()
            return
        if parsed.path.startswith("/api/"):
            self.requests.append((request.method, parsed.path))
            if parsed.path == "/api/auth/status":
                status = self.auth_statuses.pop(0) if self.auth_statuses else 401
                if status == "transport":
                    route.abort("failed")
                    return
                if status == 200:
                    self._json(route, 200, {"authenticated": True, "user": {"username": "owner"}, "csrf_token": "status-csrf"})
                else:
                    self._json(route, int(status), {"detail": "synthetic"})
                return
            if parsed.path == "/api/auth/login":
                if self.post_outcome == "transport":
                    route.abort("failed")
                else:
                    status = int(self.post_outcome)
                    body: dict[str, object] = (
                        {"ok": True, "user": {"username": "owner"}, "csrf_token": "post-csrf"}
                        if status == 200
                        else {"detail": "private synthetic detail"}
                    )
                    self._json(route, status, body)
                return
            self._json(route, 200, _json_for(parsed.path, parsed.query))
            return
        candidate = ROOT / ("app/static/index.html" if parsed.path == "/" else "app" + parsed.path)
        static_root = (ROOT / "app/static").resolve()
        if candidate.is_file() and candidate.resolve().is_relative_to(static_root):
            route.fulfill(
                status=200,
                content_type=mimetypes.guess_type(candidate)[0] or "text/plain",
                body=candidate.read_bytes(),
            )
        else:
            route.fulfill(status=404, body="")

    def open_login(self) -> Page:
        response = self.page.goto(ORIGIN, wait_until="domcontentloaded")
        assert response is not None and response.ok
        self.page.locator("#login-card:not(.hidden)").wait_for()
        self.page.evaluate("""() => {
          window.__showLoginCalls = 0;
          const originalShowLogin = showLogin;
          showLogin = (...args) => { window.__showLoginCalls += 1; return originalShowLogin(...args); };
          localStorage.setItem('health-os-workout-draft-v1', '{"sets":[{"reps":8}]}');
          localStorage.setItem('health-os-readiness-draft-v1', '{"sleep_quality":4}');
        }""")
        return self.page

    def submit(self) -> None:
        self.page.fill("#username", "retained-user")
        self.page.fill("#password", "secret-password")
        self.page.click("#login-submit")

    def close(self) -> None:
        assert not self.errors, self.errors
        self.context.close()


def _assert_login_concealment(page: Page) -> None:
    assert page.locator("#login-card:not(.hidden)").count() == 1
    assert page.locator("#app-card.hidden").count() == 1
    assert page.evaluate("window.__showLoginCalls") == 0
    assert page.evaluate("localStorage.getItem('health-os-workout-draft-v1')") == '{"sets":[{"reps":8}]}'
    assert page.evaluate("localStorage.getItem('health-os-readiness-draft-v1')") == '{"sleep_quality":4}'


def main() -> None:
    cells = 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        scenario = Scenario(browser)
        scenario.auth_statuses = ["transport"]
        page = scenario.page
        response = page.goto(ORIGIN, wait_until="domcontentloaded")
        assert response is not None and response.ok
        page.locator("#login-card:not(.hidden)").wait_for()
        assert page.locator("#app-card.hidden").count() == 1
        assert page.locator("#login-error").inner_text() == "Couldn’t check sign-in. Check your connection, then try again."
        scenario.close()
        cells += 1

        for outcome in (401, 429, 422, 503, "transport"):
            scenario = Scenario(browser, post_outcome=outcome)
            page = scenario.open_login()
            scenario.submit()
            page.locator("#login-error").wait_for()
            assert page.locator("#login-error").inner_text() == MESSAGES[outcome]
            assert page.input_value("#username") == "retained-user"
            assert page.input_value("#password") == ("" if outcome == 401 else "secret-password")
            expected_focus = "#password" if outcome == 401 else "#username" if outcome == 422 else "#login-submit"
            assert page.evaluate("document.activeElement.id") == expected_focus.removeprefix("#")
            _assert_login_concealment(page)
            assert [(method, path) for method, path in scenario.requests if method != "GET"] == [("POST", "/api/auth/login")]
            scenario.close()
            cells += 1

        scenario = Scenario(browser)
        page = scenario.open_login()
        page.evaluate("Object.defineProperty(navigator, 'onLine', {configurable: true, value: false})")
        scenario.submit()
        assert page.locator("#login-error").inner_text() == MESSAGES["offline"]
        assert not [item for item in scenario.requests if item == ("POST", "/api/auth/login")]
        assert page.input_value("#password") == "secret-password"
        _assert_login_concealment(page)
        scenario.close()
        cells += 1

        scenario = Scenario(browser)
        page = scenario.open_login()
        page.evaluate("""() => {
          const realFetch = window.fetch;
          window.__loginFetches = 0;
          window.fetch = (input, options = {}) => {
            if (String(input) === '/api/auth/login') {
              window.__loginFetches += 1;
              return new Promise(resolve => {
                window.__releaseLogin = () => resolve(new Response(
                  JSON.stringify({detail: 'synthetic'}),
                  {status: 503, headers: {'Content-Type': 'application/json'}}
                ));
              });
            }
            return realFetch(input, options);
          };
        }""")
        page.fill("#username", "retained-user")
        page.fill("#password", "secret-password")
        page.evaluate("""() => {
          const form = document.querySelector('#login-form');
          form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
          form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
        }""")
        assert page.evaluate("window.__loginFetches") == 1
        assert page.locator("#username").is_disabled() and page.locator("#password").is_disabled() and page.locator("#login-submit").is_disabled()
        assert page.locator("#login-form").get_attribute("aria-busy") == "true"
        page.evaluate("window.__releaseLogin()")
        page.locator("#login-error").wait_for()
        assert page.locator("#login-error").inner_text() == MESSAGES[503]
        scenario.close()
        cells += 1

        scenario = Scenario(browser, post_outcome="transport")
        page = scenario.open_login()
        scenario.submit()
        page.locator("#login-error").wait_for()
        scenario.auth_statuses = [200, 200]
        scenario.post_outcome = 500
        before_posts = scenario.requests.count(("POST", "/api/auth/login"))
        page.click("#login-submit")
        page.locator("#app-card:not(.hidden)").wait_for()
        assert scenario.requests.count(("POST", "/api/auth/login")) == before_posts
        assert scenario.requests.count(("GET", "/api/auth/status")) >= 3
        assert page.input_value("#password") == ""
        assert page.locator("body.signed-in").count() == 1
        scenario.close()
        cells += 1

        for width in (320, 390, 430):
            scenario = Scenario(browser, width=width)
            page = scenario.open_login()
            page.evaluate("document.documentElement.style.fontSize = '200%'")
            layout = page.evaluate("""() => {
              const card = document.querySelector('#login-card').getBoundingClientRect();
              const controls = [...document.querySelectorAll('#login-card input, #login-card button')]
                .map(el => ({id: el.id, width: el.getBoundingClientRect().width, height: el.getBoundingClientRect().height}));
              return {scroll: document.documentElement.scrollWidth, viewport: innerWidth, cardLeft: card.left, cardRight: card.right, controls};
            }""")
            assert layout["scroll"] <= layout["viewport"] + 1, layout
            assert layout["cardLeft"] >= -1 and layout["cardRight"] <= layout["viewport"] + 1, layout
            assert all(control["height"] >= 44 and control["width"] >= 44 for control in layout["controls"]), layout
            login = page.locator("#login-card")
            assert login.locator("label", has_text="Username").count() == 1
            assert login.locator("label", has_text="Password").count() == 1
            assert page.locator("#login-error[role=alert]").count() == 1
            assert page.locator("#login-progress[role=status][aria-live=polite]").count() == 1
            scenario.close()
            cells += 1

        browser.close()
    print(f"login recovery synthetic browser: {cells}/12 cells passed")


if __name__ == "__main__":
    main()
