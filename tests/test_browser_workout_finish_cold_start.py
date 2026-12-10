"""Cold authenticated workout Finish through the real form and synthetic API."""
import json
import sqlite3
from datetime import datetime, timezone

import pytest

from tests.test_browser_workout_edit_v104 import PASSWORD, browser, live_app  # noqa: F401
from tests.browser_bounds import bounded

DRAFT_KEY = "personal-health-os-active-workout-v2"


def _start_one_set(page, origin):
    page.goto(origin, wait_until="load")
    page.locator("#login-card").wait_for(state="visible")
    page.locator("#username").fill("synthetic-owner")
    page.locator("#password").fill(PASSWORD)
    page.locator("#login-submit").click()
    page.locator("#app-card").wait_for(state="visible", timeout=20_000)
    page.locator('[data-target="workouts-panel"]').click()
    # Ledger slice 6: a template is a row, not a chip.
    page.locator(".template-row").first.wait_for(state="visible")
    page.locator(".template-row").first.click()
    page.locator("#start-workout").click()
    page.locator(".set-row").first.wait_for(state="visible")
    page.evaluate("""() => {
        const row = document.querySelector('.set-row');
        row.querySelector('.set-weight').value = '5';
        row.querySelector('.set-reps').value = '8';
        row.querySelector('.set-weight').dispatchEvent(new Event('input', {bubbles:true}));
        row.querySelector('.set-reps').dispatchEvent(new Event('input', {bubbles:true}));
    }""")
    page.locator(".set-row .done-set").first.click()


def _finish(page):
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#finish-workout").click()


def test_cold_login_finish_persists_one_dated_workout_and_clears_draft(browser, live_app):
    context = browser.new_context(viewport={"width": 430, "height": 844}, service_workers="block")
    page = context.new_page()
    writes = []
    page.on("response", lambda response: writes.append(response) if response.request.method == "POST" and response.url.endswith("/api/workouts") else None)
    try:
        _start_one_set(page, live_app["origin"])
        expected_date = page.evaluate("localDateYmd()")
        assert page.locator("#workout-date").input_value() == expected_date
        _finish(page)
        page.get_by_text("Finished and saved 1 performed set", exact=False).wait_for()
        assert len(writes) == 1
        assert writes[0].status == 200
        payload = writes[0].request.post_data_json
        created = writes[0].json()
        assert payload["date"] == created["workout"]["date"] == expected_date
        assert len(payload["sets"]) == 1
        assert page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY) is None
        history = page.evaluate(bounded("() => api('/api/history')"))
        assert [(row["id"], row["date"]) for row in history["workouts"]] == [(created["id"], expected_date)]
        with sqlite3.connect(live_app["db_path"]) as conn:
            assert conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM workout_sets").fetchone()[0] == 1
    finally:
        context.close()


def test_validation_422_is_readable_and_keeps_draft_without_duplicate(browser, live_app):
    context = browser.new_context(viewport={"width": 430, "height": 844}, service_workers="block")
    page = context.new_page()
    writes = []
    page.on("request", lambda request: writes.append(request) if request.method == "POST" and request.url.endswith("/api/workouts") else None)
    try:
        _start_one_set(page, live_app["origin"])
        draft = page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY)
        with sqlite3.connect(live_app["db_path"]) as conn:
            count_before = conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0]
        def reject(route):
            route.fulfill(status=422, content_type="application/json", body=json.dumps({"detail": [{"loc": ["body", "date"], "msg": "Input should be a valid date", "type": "date_parsing"}]}))
        page.route("**/api/workouts", reject)
        _finish(page)
        page.get_by_text("Input should be a valid date", exact=False).wait_for()
        assert "[object Object]" not in page.locator("#workout-message").inner_text()
        assert len(writes) == 1
        assert page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY) == draft
        assert page.locator("#workout-form").is_visible()
        with sqlite3.connect(live_app["db_path"]) as conn:
            assert conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0] == count_before
    finally:
        context.close()


def test_idle_midnight_start_uses_new_day_but_resume_keeps_saved_day(browser, live_app):
    context = browser.new_context(viewport={"width": 430, "height": 844}, service_workers="block", timezone_id="UTC")
    page = context.new_page()
    try:
        page.clock.install(time=datetime(2026, 9, 24, 23, 59, 50, tzinfo=timezone.utc))
        page.goto(live_app["origin"], wait_until="load")
        page.locator("#login-card").wait_for(state="visible")
        page.locator("#username").fill("synthetic-owner")
        page.locator("#password").fill(PASSWORD)
        page.locator("#login-submit").click()
        page.locator("#app-card").wait_for(state="visible", timeout=20_000)
        page.locator('[data-target="workouts-panel"]').click()
        page.locator(".template-row").first.wait_for(state="visible")
        page.locator(".template-row").first.click()
        assert page.locator("#workout-date").input_value() == "2026-09-24"
        page.clock.fast_forward(20_000)
        page.locator("#start-workout").click()
        assert page.locator("#workout-date").input_value() == "2026-09-25"
        assert json.loads(page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY))["date"] == "2026-09-25"
        # Resume retains the earlier session date after another day rollover.
        page.clock.fast_forward(86_400_000)
        page.reload(wait_until="load")
        page.locator("#app-card").wait_for(state="visible", timeout=20_000)
        page.locator('[data-target="workouts-panel"]').click()
        page.locator("#resume-workout").click()
        assert page.locator("#workout-date").input_value() == "2026-09-25"
        assert json.loads(page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY))["date"] == "2026-09-25"
    finally:
        context.close()


@pytest.mark.parametrize("legacy_date", ["", "2026-02-30", "not-a-date"])
def test_cross_day_unknown_resume_requires_explicit_date_without_losing_sets(browser, live_app, legacy_date):
    context = browser.new_context(viewport={"width": 430, "height": 844}, service_workers="block", timezone_id="UTC")
    page = context.new_page()
    writes = []
    page.on("request", lambda request: writes.append(request) if request.method == "POST" and request.url.endswith("/api/workouts") else None)
    try:
        _start_one_set(page, live_app["origin"])
        page.clock.install(time=datetime(2026, 9, 24, 23, 59, 50, tzinfo=timezone.utc))
        saved = page.evaluate("key => JSON.parse(localStorage.getItem(key))", DRAFT_KEY)
        assert saved["sets"][0]["done"] is True
        page.evaluate("""([key, date]) => {
            const draft = JSON.parse(localStorage.getItem(key));
            draft.date = date;
            localStorage.setItem(key, JSON.stringify(draft));
        }""", [DRAFT_KEY, legacy_date])
        page.clock.fast_forward(86_420_000)
        page.reload(wait_until="load")
        page.locator("#app-card").wait_for(state="visible", timeout=20_000)
        page.locator('[data-target="workouts-panel"]').click()
        assert page.locator("#workout-resume-date").inner_text() == "Workout date unknown — review and select a date before saving."
        page.locator("#resume-workout").click()
        assert page.locator("#workout-date").input_value() == ""
        assert page.locator("#workout-date-label").inner_text() == "Workout date unknown"
        assert page.locator("#workout-date-review").is_visible()
        assert "set-done" in (page.locator(".set-row").first.get_attribute("class") or "")
        before = page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY)
        assert json.loads(before)["date"] == legacy_date
        assert json.loads(before)["sets"] == saved["sets"]
        with sqlite3.connect(live_app["db_path"]) as conn:
            count_before = conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0]
        _finish(page)
        page.get_by_text("Select the workout date", exact=False).wait_for()
        assert page.locator("#workout-date-review").is_visible()
        assert len(writes) == 0
        assert page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY) == before
        with sqlite3.connect(live_app["db_path"]) as conn:
            assert conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0] == count_before
        page.locator("#save-workout").click()
        assert "Select the workout date" in page.locator("#workout-message").inner_text()
        assert page.evaluate("document.activeElement.id") == "workout-date-choice"
        assert len(writes) == 0
        page.locator("#workout-date-choice").fill("2026-09-24")
        page.locator("#workout-date-choice").dispatch_event("change")
        assert page.locator("#workout-date").input_value() == "2026-09-24"
        assert page.locator("#workout-date-choice").is_visible()
        page.locator("#workout-date-choice").fill("2026-09-23")
        page.locator("#workout-date-choice").dispatch_event("change")
        assert page.locator("#workout-date").input_value() == "2026-09-23"
        page.locator("#workout-date-choice").fill("2026-09-24")
        page.locator("#workout-date-choice").dispatch_event("change")
        assert json.loads(page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY))["sets"] == saved["sets"]
        _finish(page)
        page.get_by_text("Finished and saved 1 performed set", exact=False).wait_for()
        assert len(writes) == 1
        assert writes[0].post_data_json["date"] == "2026-09-24"
        assert writes[0].post_data_json["sets"][0]["reps"] == saved["sets"][0]["reps"]
        assert writes[0].post_data_json["sets"][0]["weight_kg"] == saved["sets"][0]["weight_kg"]
        assert page.evaluate("key => localStorage.getItem(key)", DRAFT_KEY) is None
        history = page.evaluate(bounded("() => api('/api/history')"))
        assert any((row["id"], row["date"]) == (writes[0].response().json()["id"], "2026-09-24") for row in history["workouts"])
    finally:
        context.close()
