from __future__ import annotations

import json
import os
from urllib.parse import urlparse

from playwright.sync_api import Page, sync_playwright


BASE_URL = os.environ.get("HEALTH_OS_SMOKE_URL", "http://127.0.0.1:8014")
USERNAME = os.environ.get("HEALTH_OS_SMOKE_USERNAME", "owner")
PASSWORD = os.environ.get("HEALTH_OS_SMOKE_PASSWORD", "quality-test-password")


def _action(action_id: str, action: str, why: str) -> dict:
    return {
        "id": action_id,
        "action": action,
        "why": why,
        "freshness": {"status": "current", "as_of": "2026-08-25", "signal_date": "2026-08-25"},
        "confidence": {"level": "high", "reason": "Deterministic browser fixture."},
        "tradeoff": f"Trade-off for {action_id}.",
        "next_feedback": f"Next feedback for {action_id}.",
    }


PLAN_FIXTURE = {
    "actions": [
        _action("nutrition_gap", "Log the first protein anchor.", "Protein is still below the target window."),
        _action("training_gap", "Choose today's training slot.", "The weekly training count is behind target."),
        _action("weight_data_caution", "Add a current weigh-in.", "The body trend needs a fresh measurement."),
        _action("nutrition_conflict_caution", "Keep dinner simple.", "Food logging is incomplete for today."),
    ]
}


WEEKLY_FIXTURE = {
    "state": "abstained",
    "abstention_reasons": ["evaluation_window_open"],
    "recommendation_revision_id": None,
}


def _assert_no_horizontal_overflow(page: Page) -> None:
    dimensions = page.evaluate(
        """() => ({
            documentClient: document.documentElement.clientWidth,
            documentScroll: document.documentElement.scrollWidth,
            bodyClient: document.body.clientWidth,
            bodyScroll: document.body.scrollWidth,
        })"""
    )
    assert dimensions["documentScroll"] <= dimensions["documentClient"] + 1, dimensions
    assert dimensions["bodyScroll"] <= dimensions["bodyClient"] + 1, dimensions


def _bottom(page: Page, selector: str) -> float:
    box = page.locator(selector).bounding_box()
    assert box is not None, selector
    return box["y"] + box["height"]


def _exercise(page: Page) -> None:
    page.locator("#app-card:not(.hidden)").wait_for()
    page.locator("#overview-panel:not(.hidden)").wait_for()
    page.locator('[data-s3-loaded="today-command-center"]').wait_for()
    page.locator("#today-now").wait_for()
    page.locator("#day-loop-rail [data-loop-row]").nth(3).wait_for()
    page.locator("#today-plan:not(.hidden)").wait_for()
    page.locator("#weekly-today-strip:not(.hidden)").wait_for()

    assert page.evaluate("() => window.scrollY") == 0
    _assert_no_horizontal_overflow(page)

    assert page.locator('#today-now [data-now-primary="true"]:visible').count() == 1
    assert page.locator("#today-now-action").inner_text() == PLAN_FIXTURE["actions"][0]["action"]

    nav_top = page.locator(".tab-nav").bounding_box()["y"]
    for selector in (
        "#today-now",
        "#day-loop-rail [data-loop-row]:nth-child(1)",
        "#day-loop-rail [data-loop-row]:nth-child(2)",
        "#day-loop-rail [data-loop-row]:nth-child(3)",
        "#day-loop-rail [data-loop-row]:nth-child(4)",
        "#today-plan > details > summary",
        "#weekly-today-strip",
    ):
        assert _bottom(page, selector) <= nav_top + 1, selector

    assert page.locator("#today-plan").evaluate("(el) => !el.querySelector('details').open")
    assert page.locator("#today-plan > details > summary").inner_text() == "Also today (3)"
    assert page.locator("#today-plan .today-plan-item:visible").count() == 0

    page.locator("#today-plan > details > summary").click()
    assert page.locator("#today-plan .today-plan-item:visible").count() == 3
    for action in PLAN_FIXTURE["actions"][1:]:
        item = page.locator(".today-plan-item", has_text=action["action"])
        assert item.locator(".today-plan-action").inner_text() == action["action"]
        assert item.locator(".today-plan-why").inner_text() == action["why"]
        assert item.locator(".today-plan-details").count() == 1
        item.locator(".today-plan-details summary").click()
        assert item.locator(".today-plan-meta").is_visible()


def main() -> None:
    parsed = urlparse(BASE_URL)
    assert parsed.hostname in {"127.0.0.1", "localhost"}, "Browser check must target a local server"

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 430, "height": 932},
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
            color_scheme="light",
        )
        page = context.new_page()
        page.route(
            "**/api/today/plan?**",
            lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(PLAN_FIXTURE)),
        )
        page.route(
            "**/api/coaching/weekly-recommendation?**",
            lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(WEEKLY_FIXTURE)),
        )
        response = page.goto(BASE_URL, wait_until="domcontentloaded")
        assert response is not None and response.ok, response
        page.locator("#username").fill(USERNAME)
        page.locator("#password").fill(PASSWORD)
        page.get_by_role("button", name="Sign in", exact=True).click()
        _exercise(page)
        context.close()
        browser.close()

    print("430x932 Today multi-action disclosure browser check passed")


if __name__ == "__main__":
    main()
