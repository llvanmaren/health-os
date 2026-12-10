"""Executable initial-load layout stability gate for iPhone geometry."""
from __future__ import annotations

import os
import time
from urllib.parse import urlparse

from playwright.sync_api import Route, sync_playwright

BASE_URL = os.environ.get("HEALTH_OS_SMOKE_URL", "http://127.0.0.1:8014")
USERNAME = os.environ.get("HEALTH_OS_SMOKE_USERNAME", "owner")
PASSWORD = os.environ.get("HEALTH_OS_SMOKE_PASSWORD", "quality-test-password")
MAX_CLS = 0.01


def _delay_private_reads(route: Route) -> None:
    path = urlparse(route.request.url).path
    if route.request.method == "GET" and path.startswith("/api/") and path != "/api/auth/status":
        # Move the response beyond the 500 ms recent-input exclusion so a real
        # unstable loading transition cannot hide behind the login/tab click.
        time.sleep(0.9)
    route.continue_()


def _assert_motion_settled(page, flow: str) -> None:
    """The Ledger entrance contract, measured rather than asserted in prose.

    Every entrance, fill, count-up and chart draw is scoped under
    .is-entering, which the renderer removes once. 1.5s after hydration
    finishes there must therefore be nothing running anywhere in the
    document and no .is-entering left: a looping animation, one scoped to a
    class nobody removes, or one that re-runs on each data refresh all fail
    here. Together with the CLS budget below this is what proves the motion
    costs no layout shift and does not re-animate on refresh.
    """
    page.wait_for_timeout(1_500)
    running = page.evaluate("() => document.getAnimations().length")
    assert running == 0, f"{flow}: {running} animations still running 1.5s after hydration"
    entering = page.evaluate("() => document.querySelectorAll('.is-entering').length")
    assert entering == 0, f"{flow}: {entering} elements still carry .is-entering"


def _reduced_motion_flow(playwright) -> None:
    """prefers-reduced-motion: reduce starts nothing and still shows the number.

    The count-up paints a running integer into a pseudo element laid over a
    transparent copy of the real value. Under reduced motion the pseudo
    element is suppressed, so the real value must be opaque again -- without
    the paired rule the owner would read a blank where the kcal total goes.
    """
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(
        viewport={"width": 430, "height": 932},
        device_scale_factor=3,
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
    )
    page = context.new_page()
    page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60_000)
    page.locator("#login-card:not(.hidden)").wait_for()
    page.fill("#username", USERNAME)
    page.fill("#password", PASSWORD)
    page.locator("#login-form button[type=submit]").click()
    page.locator("#app-card:not(.hidden)").wait_for(timeout=30_000)
    status = page.locator("#app-hydration-status")
    if status.count():
        status.wait_for(state="hidden", timeout=30_000)
    running = page.evaluate("() => document.getAnimations().length")
    assert running == 0, f"reduced motion still started {running} animations"
    transparent = page.evaluate(
        """() => [...document.querySelectorAll('.count > b')]
             .filter(node => getComputedStyle(node).color === 'rgba(0, 0, 0, 0)').length"""
    )
    assert transparent == 0, (
        f"{transparent} count-up values are still transparent under reduced motion"
    )
    browser.close()
    print("Reduced-motion flow passed: nothing animates and every number is opaque")


def _no_input_cls(page) -> float:
    return float(page.evaluate("() => window.__healthOsLayoutShifts.filter(entry => !entry.hadRecentInput).reduce((total, entry) => total + entry.value, 0)"))


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 430, "height": 932},
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
        )
        context.add_init_script(
            """
              window.__healthOsLayoutShifts = [];
              new PerformanceObserver(list => {
                for (const entry of list.getEntries()) {
                  window.__healthOsLayoutShifts.push({
                    value: entry.value,
                    hadRecentInput: entry.hadRecentInput,
                    sources: (entry.sources || []).map(source => ({
                      id: source.node?.id || '',
                      className: source.node?.className || '',
                      previousRect: source.previousRect,
                      currentRect: source.currentRect,
                    })),
                  });
                }
              }).observe({type: 'layout-shift', buffered: true});
            """
        )
        page = context.new_page()
        page.route("**/*", _delay_private_reads)
        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60_000)
        page.locator("#login-card:not(.hidden)").wait_for()
        page.fill("#username", USERNAME)
        page.fill("#password", PASSWORD)
        page.evaluate("() => { window.__healthOsLayoutShifts = []; }")
        page.locator("#login-form button[type=submit]").click()
        page.locator("#app-card:not(.hidden)").wait_for(timeout=30_000)
        app_hydration_status = page.locator("#app-hydration-status")
        if app_hydration_status.count():
            app_hydration_status.wait_for(state="hidden", timeout=30_000)
        else:
            page.wait_for_timeout(6_000)  # keeps the gate usable for pre-v83 sabotage
        assert page.locator("#app-card:not(.is-initial-hydrating) .tab-nav").is_visible()
        assert page.locator("#overview-panel:not(.hidden)").is_visible()
        page.wait_for_timeout(500)
        initial_cls = _no_input_cls(page)
        _assert_motion_settled(page, "authenticated initial load")

        page.evaluate("() => { window.__healthOsLayoutShifts = []; }")
        page.locator('.tab-button[data-target="nutrition-panel"]').click()
        page.locator("#nutrition-panel:not(.hidden)").wait_for()
        hydration_status = page.locator("#nutrition-hydration-status")
        if hydration_status.count():
            hydration_status.wait_for(state="hidden", timeout=30_000)
        else:
            page.wait_for_timeout(6_000)  # keeps the gate usable for pre-v83 sabotage
        assert page.locator("#nutrition-panel:not(.is-initial-hydrating) .nutrition-primary-card").is_visible()
        page.wait_for_timeout(500)
        nutrition_cls = _no_input_cls(page)
        _assert_motion_settled(page, "first Nutrition load")
        nutrition_shifts = page.evaluate("() => window.__healthOsLayoutShifts.filter(entry => !entry.hadRecentInput)")

        # Retry must move focus off the control before hiding it, then restore
        # focus to deterministic navigation after the refreshed view settles.
        # Two overlapping app retries also prove that the older fulfilled request
        # cannot finish or conceal the newer request.
        if app_hydration_status.count():
            page.evaluate("""() => {
              window.__retryRaceOriginalFetch = window.fetch;
              window.__retryRaceResolvers = [];
              window.fetch = (...args) => {
                const path = String(args[0]);
                if (!path.includes('/api/auth/status')) return window.__retryRaceOriginalFetch(...args);
                return new Promise((resolve, reject) => {
                  window.__retryRaceResolvers.push(() => window.__retryRaceOriginalFetch(...args).then(resolve, reject));
                });
              };
              document.querySelector('#app-hydration-status').hidden = false;
              document.querySelector('#app-hydration-retry').hidden = false;
            }""")
            page.locator("#app-hydration-retry").click()
            assert page.locator("#app-hydration-message").evaluate("element => document.activeElement === element")
            page.evaluate("() => { document.querySelector('#app-hydration-retry').hidden = false; }")
            page.locator("#app-hydration-retry").click()
            page.evaluate("() => window.__retryRaceResolvers[0]()")
            page.wait_for_timeout(250)
            assert app_hydration_status.is_visible(), "superseded Retry concealed the latest request"
            page.evaluate("() => window.__retryRaceResolvers[1]()")
            app_hydration_status.wait_for(state="hidden", timeout=30_000)
            page.evaluate("""() => {
              window.fetch = window.__retryRaceOriginalFetch;
              delete window.__retryRaceOriginalFetch;
              delete window.__retryRaceResolvers;
            }""")
            page.wait_for_function("""() =>
              document.activeElement === document.querySelector('.tab-button[data-target="nutrition-panel"]')
            """, timeout=30_000)

            page.evaluate("""() => {
              document.querySelector('#nutrition-hydration-status').hidden = false;
              document.querySelector('#nutrition-hydration-retry').hidden = false;
            }""")
            focused_id = page.evaluate("""() => {
              document.querySelector('#nutrition-hydration-retry').click();
              return document.activeElement?.id || '';
            }""")
            assert focused_id == "nutrition-hydration-message"
            hydration_status.wait_for(state="hidden", timeout=30_000)
            page.wait_for_function("""() =>
              document.activeElement === document.querySelector('.tab-button[data-target="nutrition-panel"]')
            """, timeout=30_000)
        browser.close()
        _reduced_motion_flow(playwright)

    assert initial_cls <= MAX_CLS, {"flow": "authenticated initial load", "cls": initial_cls, "limit": MAX_CLS}
    assert nutrition_cls <= MAX_CLS, {
        "flow": "first Nutrition load",
        "cls": nutrition_cls,
        "limit": MAX_CLS,
        "shifts": nutrition_shifts,
    }
    print(f"Initial-load layout stability passed: auth={initial_cls:.6f}, nutrition={nutrition_cls:.6f}")


if __name__ == "__main__":
    main()
