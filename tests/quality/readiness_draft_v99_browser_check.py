"""Synthetic Chromium mobile acceptance for the v99 readiness draft lifecycle.

All requests and records are synthetic. Service workers are blocked and no screenshots
are retained. Run directly from the repository root.
"""

from __future__ import annotations

import json
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://readiness-v99.test"
WIDTHS = (320, 390, 430)
THEMES = ("light", "dark")
DAY = datetime.now(timezone.utc).date().isoformat()


def readiness_payload(day: str, record: dict | None) -> dict:
    return {
        "date": day,
        "readiness": record,
        "known": [],
        "unknown": [],
        "freshness": {"status": "current" if record else "unknown"},
        "provenance": {"revision_id": record.get("revision_id") if record else None},
    }


class Scenario:
    def __init__(self, browser, width: int, theme: str):
        self.put_bodies: list[dict] = []
        self.readiness_gets = 0
        self.page_errors: list[str] = []
        self.console_errors: list[str] = []
        self.record: dict | None = {
            "revision_id": 7,
            "date": DAY,
            "sleep_quality": 4,
            "energy": None,
            "soreness": 2,
            "hunger": None,
            "stress": 3,
            "pain_status": "present",
            "pain_note": "server-private",
            "available_time_minutes": 30,
            "intent": "normal",
        }
        self.drop_first_put = False
        self.hold_next_put = False
        self.held_put = None
        self.conflict_next_put = False
        self.expire_next_put = False
        self.append_count = 0
        self.context = browser.new_context(
            viewport={"width": width, "height": 844},
            color_scheme=theme,
            is_mobile=True,
            has_touch=True,
            timezone_id="UTC",
            service_workers="block",
        )
        self.context.route("**/*", self._route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(10_000)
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
        if parsed.hostname != "readiness-v99.test":
            route.abort()
            return
        if parsed.path.startswith("/api/"):
            day = parse_qs(parsed.query).get("date", [DAY])[0]
            if parsed.path == "/api/readiness" and request.method == "PUT":
                body = json.loads(request.post_data or "{}")
                self.put_bodies.append(body)
                if self.expire_next_put:
                    self.expire_next_put = False
                    route.fulfill(
                        status=401,
                        content_type="application/json",
                        body=json.dumps({"detail": "Session expired"}),
                    )
                    return
                if self.record and body["request_id"] == self.record.get("request_id"):
                    stored_body = {key: value for key, value in self.record.items() if key != "revision_id"}
                    if stored_body != body:
                        route.fulfill(
                            status=409,
                            content_type="application/json",
                            body=json.dumps({"detail": "request key conflict"}),
                        )
                        return
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(readiness_payload(body["date"], self.record)))
                    return
                current_revision = (
                    self.record.get("revision_id")
                    if self.record and self.record.get("date") == body.get("date")
                    else None
                )
                if body.get("expected_revision_id") != current_revision:
                    route.fulfill(
                        status=409,
                        content_type="application/json",
                        body=json.dumps({"detail": "Readiness changed for this date; reload before saving"}),
                    )
                    return
                next_revision = (current_revision or 0) + 1
                if self.conflict_next_put:
                    self.conflict_next_put = False
                    self.record = {
                        **body,
                        "revision_id": next_revision,
                        "energy": 5,
                        "pain_note": "remote-new-head",
                        "request_id": "remote-request",
                    }
                    route.fulfill(
                        status=409,
                        content_type="application/json",
                        body=json.dumps({"detail": "Readiness changed elsewhere"}),
                    )
                    return
                if self.hold_next_put:
                    self.hold_next_put = False
                    self.held_put = (route, body)
                    return
                if self.drop_first_put:
                    self.drop_first_put = False
                    self.append_count += 1
                    self.record = {**body, "revision_id": next_revision}
                    route.abort("connectionreset")
                    return
                self.append_count += 1
                self.record = {**body, "revision_id": next_revision}
                route.fulfill(status=200, content_type="application/json", body=json.dumps(readiness_payload(body["date"], self.record)))
                return
            payload: dict = {}
            if parsed.path == "/api/auth/status":
                payload = {"csrf_token": "synthetic-csrf", "user": {"username": "synthetic"}}
            elif parsed.path == "/api/status":
                payload = {
                    "today": day,
                    "nutrition": None,
                    "latest_weight": None,
                    "latest_workout": None,
                    "goals": {"calorie_target": 2400, "protein_target_g": 180, "workouts_per_week": 4},
                    "trends": {"workouts_7d": {"count": 0}},
                }
            elif parsed.path == "/api/readiness":
                self.readiness_gets += 1
                payload = readiness_payload(day, self.record if self.record and self.record.get("date") == day else None)
            elif parsed.path == "/api/today/plan":
                payload = {"actions": []}
            elif parsed.path == "/api/coaching/context":
                payload = {"context": None}
            elif parsed.path == "/api/coaching/weekly-recommendation":
                payload = {"state": "abstained", "abstention_reasons": ["insufficient_history"], "recommendation_revision_id": None}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload), headers={"Cache-Control": "no-store, private"})
            return
        candidate = ROOT / ("app/static/index.html" if parsed.path == "/" else "app" + parsed.path)
        static_root = (ROOT / "app/static").resolve()
        if candidate.is_file() and candidate.resolve().is_relative_to(static_root):
            route.fulfill(status=200, content_type=mimetypes.guess_type(candidate)[0] or "text/plain", body=candidate.read_bytes())
        else:
            route.fulfill(status=404, body="")

    def release_held_put(self) -> None:
        assert self.held_put is not None
        route, body = self.held_put
        self.held_put = None
        self.append_count += 1
        self.record = {**body, "revision_id": (self.record or {}).get("revision_id", 0) + 1}
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(readiness_payload(body["date"], self.record)),
        )

    def open(self):
        response = self.page.goto(ORIGIN, wait_until="domcontentloaded")
        assert response is not None and response.ok
        self.page.locator("#app-card:not(.hidden)").wait_for()
        self.page.locator("#app-hydration-status").wait_for(state="hidden")
        return self.page

    def close(self):
        assert not self.page_errors, self.page_errors
        expected_console_errors = {
            "Failed to load resource: net::ERR_CONNECTION_RESET",
            "Failed to load resource: the server responded with a status of 409 (Conflict)",
            "Failed to load resource: the server responded with a status of 401 (Unauthorized)",
        }
        unexpected_console_errors = [
            error for error in self.console_errors if error not in expected_console_errors
        ]
        assert not unexpected_console_errors, unexpected_console_errors
        self.context.close()


def exercise(browser, width: int, theme: str) -> dict:
    scenario = Scenario(browser, width, theme)
    page = scenario.open()
    page.locator("#open-readiness").click()
    page.locator("#readiness-sheet:not(.hidden)").wait_for()
    page.wait_for_function("document.activeElement?.id === 'close-readiness'")
    page.locator('[data-readiness-scale="energy"][data-value="1"]').click()
    page.locator("#readiness-sleep-quality").evaluate("element => { element.value = ''; element.dispatchEvent(new Event('input', {bubbles: true})); }")
    page.locator("#readiness-available-time").fill("0")
    page.locator("#readiness-pain-status").select_option("present")
    private_note = f"private exact 0/null {width} {theme}"
    page.locator("#readiness-pain-note").fill(private_note)
    assert page.locator("#close-readiness").get_attribute("aria-label") == "Close and keep unsaved check-in"
    page.locator("#close-readiness").click()
    assert not scenario.put_bodies
    page.locator("#open-readiness").click()
    assert page.locator("#readiness-energy").evaluate("element => element.value") == "1"
    assert page.locator("#readiness-sleep-quality").evaluate("element => element.value") == ""
    assert page.locator("#readiness-available-time").input_value() == "0"
    assert page.locator("#readiness-pain-note").input_value() == private_note
    restored = page.locator("#readiness-message").inner_text()
    assert "Unsaved check-in restored. It has not been saved." in restored
    assert "Unsaved changes are kept while this app remains open." in restored

    # Dirty readiness is a controlled update blocker, never an implicit reload.
    # Exercise the recovery from the realistic closed-sheet state: applying the
    # update must reveal the retained page-memory draft, perform no network work,
    # and put keyboard/screen-reader focus on the explicit discard decision.
    page.locator("#close-readiness").click()
    page.locator("#readiness-sheet").wait_for(state="hidden")
    gets_before_update = scenario.readiness_gets
    writes_before_update = len(scenario.put_bodies)
    page.evaluate("pwaUpdate.hadControllerAtLoad = true; handleServiceWorkerUpdate()")
    page.locator("#update-ready-apply").click()
    assert "Save your unsaved readiness check-in before updating" in page.locator("#update-ready-detail").inner_text()
    page.locator("#readiness-sheet:not(.hidden)").wait_for()
    page.wait_for_function("document.activeElement?.id === 'discard-readiness-draft'")
    assert scenario.readiness_gets == gets_before_update
    assert len(scenario.put_bodies) == writes_before_update
    page.locator("#update-ready-later").click()
    page.wait_for_function("document.activeElement?.id === 'discard-readiness-draft'")
    assert page.locator("#readiness-sheet").evaluate("element => element.contains(document.activeElement)")
    page.keyboard.press("Escape")
    page.locator("#readiness-sheet").wait_for(state="hidden")
    page.wait_for_function("document.activeElement?.id === 'open-readiness'")
    page.locator("#open-readiness").click()
    page.locator("#readiness-sheet:not(.hidden)").wait_for()

    # Blocking must not trap the user: an explicit in-sheet discard restores
    # the last server snapshot without writing and makes updating eligible.
    discard = page.locator("#discard-readiness-draft")
    assert discard.is_visible()
    writes_before_discard = len(scenario.put_bodies)
    discard.click()
    assert len(scenario.put_bodies) == writes_before_discard
    restored_server_values = (
        page.locator("#readiness-energy").evaluate("element => element.value"),
        page.locator("#readiness-available-time").input_value(),
        page.locator("#readiness-pain-note").input_value(),
    )
    assert restored_server_values == ("", "30", "server-private"), restored_server_values
    assert not discard.is_visible()
    assert page.evaluate("readinessDirty") is False

    # Recreate the exact unsaved draft used by the uncertain-retry scenario.
    page.locator('[data-readiness-scale="energy"][data-value="1"]').click()
    page.locator("#readiness-sleep-quality").evaluate("element => { element.value = ''; element.dispatchEvent(new Event('input', {bubbles: true})); }")
    page.locator("#readiness-available-time").fill("0")
    page.locator("#readiness-pain-status").select_option("present")
    page.locator("#readiness-pain-note").fill(private_note)

    # Browser reconnect signals are read-only. They must neither submit nor
    # disturb the exact page-memory draft.
    writes_before_reconnect = len(scenario.put_bodies)
    page.evaluate("window.dispatchEvent(new Event('offline')); window.dispatchEvent(new Event('online'))")
    page.wait_for_timeout(50)
    assert len(scenario.put_bodies) == writes_before_reconnect
    assert page.locator("#readiness-pain-note").input_value() == private_note
    assert page.locator("#readiness-available-time").input_value() == "0"

    # A real 409 response refreshes the server head but restores the exact
    # unsaved form and operation identity until explicit Reload and review.
    conflict_start = len(scenario.put_bodies)
    conflict_gets = scenario.readiness_gets
    conflict_key = page.evaluate("readinessFormRequestKey")
    scenario.conflict_next_put = True
    page.locator("#save-readiness").click()
    page.locator("#save-readiness:not([disabled])").wait_for()
    page.locator("#reload-readiness:not(.hidden)").wait_for()
    assert len(scenario.put_bodies) == conflict_start + 1
    assert scenario.readiness_gets == conflict_gets + 1
    assert scenario.append_count == 0
    assert page.locator("#readiness-pain-note").input_value() == private_note
    assert page.locator("#readiness-available-time").input_value() == "0"
    assert page.evaluate("readinessFormRequestKey") == conflict_key
    page.locator("#reload-readiness").click()
    assert page.locator("#readiness-energy").evaluate("element => element.value") == "5"
    assert page.locator("#readiness-pain-note").input_value() == "remote-new-head"
    assert page.evaluate("readinessDirty") is False
    assert not page.locator("#discard-readiness-draft").is_visible()

    # Recreate the exact unsaved draft used by the uncertain-retry scenario.
    page.locator('[data-readiness-scale="energy"][data-value="1"]').click()
    page.locator("#readiness-sleep-quality").evaluate("element => { element.value = ''; element.dispatchEvent(new Event('input', {bubbles: true})); }")
    page.locator("#readiness-available-time").fill("0")
    page.locator("#readiness-pain-status").select_option("present")
    page.locator("#readiness-pain-note").fill(private_note)

    # The first response is dropped after the synthetic server appends. Reopening
    # and retrying sends the byte-identical operation and creates only one append.
    uncertain_start = len(scenario.put_bodies)
    scenario.drop_first_put = True
    page.locator("#save-readiness").click()
    page.locator("#save-readiness:not([disabled])").wait_for()
    assert "kept while this app remains open" in page.locator("#readiness-message").inner_text()
    assert scenario.console_errors.count("Failed to load resource: net::ERR_CONNECTION_RESET") == 1
    page.locator("#close-readiness").click()
    page.locator("#open-readiness").click()
    page.locator("#save-readiness").click()
    page.locator("#readiness-sheet").wait_for(state="hidden")
    page.wait_for_function("!document.querySelector('#save-readiness').disabled")
    uncertain_puts = scenario.put_bodies[uncertain_start:]
    assert len(uncertain_puts) == 2
    assert uncertain_puts[0] == uncertain_puts[1]
    sent = uncertain_puts[0]
    assert sent["sleep_quality"] is None
    assert sent["available_time_minutes"] == 0
    assert sent["pain_note"] == private_note
    assert scenario.append_count == 1

    # Editing after an uncertain outcome creates a new operation identity. It
    # must not send changed bytes under the frozen key and be mistaken for the
    # server's first accepted operation.
    page.locator("#open-readiness").click()
    page.locator('[data-readiness-scale="energy"][data-value="2"]').click()
    page.locator("#readiness-pain-note").fill("uncertain original")
    changed_uncertain_start = len(scenario.put_bodies)
    changed_uncertain_appends = scenario.append_count
    scenario.drop_first_put = True
    page.locator("#save-readiness").click()
    page.locator("#save-readiness:not([disabled])").wait_for()
    frozen_changed = scenario.put_bodies[-1]
    page.locator('[data-readiness-scale="energy"][data-value="3"]').click()
    assert page.evaluate("readinessFormRequestKey") != frozen_changed["request_id"]
    page.locator("#save-readiness").click()
    page.locator("#reload-readiness:not(.hidden)").wait_for()
    assert page.locator("#readiness-sheet").is_visible()
    changed_uncertain_puts = scenario.put_bodies[changed_uncertain_start:]
    assert len(changed_uncertain_puts) == 2
    assert changed_uncertain_puts[0]["request_id"] != changed_uncertain_puts[1]["request_id"]
    assert changed_uncertain_puts[0]["energy"] == 2
    assert changed_uncertain_puts[1]["energy"] == 3
    assert scenario.record is not None and scenario.record["energy"] == 2
    assert scenario.append_count == changed_uncertain_appends + 1
    assert page.locator('[data-readiness-scale="energy"][data-value="3"]').get_attribute("aria-pressed") == "true"
    page.locator("#reload-readiness").click()
    page.locator("#close-readiness").click()

    # Readiness drafts and private notes never enter web storage.
    storage = page.evaluate("({local: Object.values(localStorage), session: Object.values(sessionStorage)})")
    assert private_note not in json.dumps(storage)
    assert "readiness-" not in json.dumps(storage).lower()

    # Focus return remains deterministic on Escape while the authenticated
    # page session still owns the opener.
    page.locator("#open-readiness").click()
    page.wait_for_function("document.activeElement?.id === 'close-readiness'")
    page.keyboard.press("Escape")
    page.locator("#readiness-sheet").wait_for(state="hidden")
    page.wait_for_function("document.activeElement?.id === 'open-readiness'")

    # A delayed successful PUT crossing pagehide/BFCache teardown cannot
    # repopulate the erased private state or expose a stale completion. Controls
    # are usable after pageshow rather than remaining stuck in submitting state.
    page.locator("#open-readiness").click()
    page.locator("#readiness-pain-status").select_option("present")
    page.locator("#readiness-pain-note").fill("late pagehide secret")
    scenario.hold_next_put = True
    page.locator("#save-readiness").click()
    page.locator("#save-readiness[disabled]").wait_for()
    page.wait_for_function("() => true")
    assert scenario.held_put is not None

    # Update recovery remains focus-safe while the retained save is still pending:
    # discard is disabled, so the modal's enabled Close control owns focus.
    page.locator("#close-readiness").click()
    page.locator("#readiness-sheet").wait_for(state="hidden")
    pending_puts = len(scenario.put_bodies)
    page.evaluate("pwaUpdate.status = 'pending'; pwaUpdate.dismissed = false; updateReadyReturnFocus = document.activeElement; renderUpdateReady()")
    page.locator("#update-ready-apply").click()
    page.locator("#readiness-sheet:not(.hidden)").wait_for()
    page.wait_for_function("document.activeElement?.id === 'close-readiness'")
    assert len(scenario.put_bodies) == pending_puts
    page.locator("#update-ready-later").click()
    page.wait_for_function("document.activeElement?.id === 'close-readiness'")
    assert page.locator("#readiness-sheet").evaluate("element => element.contains(document.activeElement)")

    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
    assert page.locator("#readiness-pain-note").input_value() == ""
    assert page.locator("#readiness-sheet").evaluate("element => element.classList.contains('hidden')")
    assert page.locator("#readiness-completion").evaluate("element => element.classList.contains('hidden')")
    assert not page.locator("#save-readiness").is_disabled()
    scenario.release_held_put()
    page.wait_for_timeout(100)
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
    assert page.locator("#readiness-pain-note").input_value() == ""
    assert page.locator("#readiness-sheet").evaluate("element => element.classList.contains('hidden')")
    assert page.locator("#readiness-completion").evaluate("element => element.classList.contains('hidden')")
    assert not page.locator("#save-readiness").is_disabled()

    # A midnight boundary during an in-flight PUT erases prior-day private
    # state, releases the stale operation's busy UI, and performs only the new-day
    # GET; settling the stale request cannot retarget or re-disable the new form.
    page.evaluate("localDateYmd = () => '2060-01-11'")
    page.locator("#open-readiness").click()
    page.locator("#readiness-sheet:not(.hidden)").wait_for()
    page.locator("#readiness-pain-status").select_option("present")
    page.locator("#readiness-pain-note").fill("prior-day private")
    scenario.hold_next_put = True
    page.locator("#save-readiness").click()
    page.locator("#save-readiness[disabled]").wait_for()
    page.wait_for_function("() => true")
    assert scenario.held_put is not None
    rollover_puts = len(scenario.put_bodies)
    rollover_gets = scenario.readiness_gets
    page.evaluate("(() => { localDateYmd = () => '2060-01-12'; return loadReadiness(authViewGeneration, localDateYmd()); })()")
    assert len(scenario.put_bodies) == rollover_puts
    assert scenario.readiness_gets == rollover_gets + 1
    assert page.locator("#readiness-pain-note").input_value() == ""
    assert page.evaluate("readinessDraft") is None
    assert not page.locator("#save-readiness").is_disabled()
    scenario.release_held_put()
    page.wait_for_timeout(100)
    assert page.locator("#readiness-pain-note").input_value() == ""
    assert page.evaluate("readinessDraft") is None
    assert not page.locator("#save-readiness").is_disabled()
    page.locator("#open-readiness").click()
    page.locator("#readiness-sheet:not(.hidden)").wait_for()
    assert page.locator("#readiness-date").input_value() == "2060-01-12"

    # A 401 is an auth ownership boundary: the private draft and rendered DOM
    # are erased before the login surface is shown.
    page.locator("#readiness-pain-status").select_option("present")
    page.locator("#readiness-pain-note").fill("auth-expiry private")
    scenario.expire_next_put = True
    page.locator("#save-readiness").click()
    page.locator("#login-card:not(.hidden)").wait_for()
    assert page.evaluate("readinessDraft") is None
    assert page.locator("#readiness-pain-note").input_value() == ""
    assert page.locator("#readiness-sheet").evaluate("element => element.classList.contains('hidden')")

    root = page.evaluate("({client: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth})")
    assert root["scroll"] <= root["client"] + 1, root
    scenario.close()
    return {"width": width, "theme": theme, "puts": len(scenario.put_bodies), "appends": scenario.append_count}


def main() -> None:
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for width in WIDTHS:
                for theme in THEMES:
                    results.append(exercise(browser, width, theme))
        finally:
            browser.close()
    print(json.dumps({"status": "pass", "scenarios": len(results), "results": results}, sort_keys=True))


if __name__ == "__main__":
    main()
