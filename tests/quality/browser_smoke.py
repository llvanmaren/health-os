from __future__ import annotations

import os
import sys
from functools import partial
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import ConsoleMessage, Page, Request, Response, expect, sync_playwright

# The app's own definition of the owner's zone, not a second copy of it.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.clock import app_timezone_name, server_today  # noqa: E402

BASE_URL = os.environ.get("HEALTH_OS_SMOKE_URL", "http://127.0.0.1:8014")
USERNAME = os.environ.get("HEALTH_OS_SMOKE_USERNAME", "owner")
PASSWORD = os.environ.get("HEALTH_OS_SMOKE_PASSWORD", "quality-test-password")
VIEWPORT_WIDTH = int(os.environ.get("HEALTH_OS_SMOKE_VIEWPORT_WIDTH", "430"))
VIEWPORT_HEIGHT = int(os.environ.get("HEALTH_OS_SMOKE_VIEWPORT_HEIGHT", "932"))
# Today's reads are keyed on the *browser's* local day, and the server refuses a
# day in the future ("Date cannot be in the future."), so an unpinned browser on
# a UTC host asked for tomorrow every day between 00:00 and 08:00 UTC: the weekly
# strip 400ed, was cleared, and never un-hid. Pin the browser to the zone the
# server reasons in so one clock decides the day, whatever the host clock says.
TIMEZONE_ID = app_timezone_name()


def _record_console_error(message: ConsoleMessage, errors: list[str]) -> None:
    if message.type == "error":
        errors.append(message.text)


def _record_http_error(
    response: Response,
    expected_auth_status: list[str],
    errors: list[str],
) -> None:
    if response.status < 400:
        return
    parsed = urlparse(response.url)
    descriptor = f"{response.request.method} {parsed.path} {response.status}"
    if descriptor == "GET /api/auth/status 401":
        expected_auth_status.append(descriptor)
    else:
        errors.append(descriptor)


def _record_request(
    request: Request,
    *,
    weekly_methods: list[str],
    mutating_requests: list[str],
) -> None:
    if urlparse(request.url).path == "/api/coaching/weekly-recommendation":
        weekly_methods.append(request.method)
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        mutating_requests.append(f"{request.method} {urlparse(request.url).path}")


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


def _assert_min_contrast(page: Page, selector: str, minimum: float = 4.5) -> None:
    results = page.locator(selector).evaluate_all(
        """elements => elements.filter(element => element.getClientRects().length).map(element => {
            const channels = value => (value.match(/[0-9.]+/g) || []).slice(0, 3).map(Number);
            const luminance = value => {
                const rgb = channels(value).map(channel => channel / 255);
                const linear = rgb.map(channel => channel <= 0.04045
                    ? channel / 12.92
                    : Math.pow((channel + 0.055) / 1.055, 2.4));
                return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
            };
            let surface = element;
            let background = 'rgba(0, 0, 0, 0)';
            while (surface && (background === 'transparent' || background.endsWith(', 0)'))) {
                background = getComputedStyle(surface).backgroundColor;
                surface = surface.parentElement;
            }
            const foregroundLuminance = luminance(getComputedStyle(element).color);
            const backgroundLuminance = luminance(background);
            const ratio = (Math.max(foregroundLuminance, backgroundLuminance) + 0.05)
                / (Math.min(foregroundLuminance, backgroundLuminance) + 0.05);
            return {text: element.textContent.trim(), ratio, background};
        })"""
    )
    assert results, selector
    failures = [result for result in results if result["ratio"] < minimum]
    assert not failures, failures


def _assert_visible_button_targets(page: Page, panel_id: str) -> None:
    undersized = page.locator(f"#{panel_id} button:visible, #{panel_id} summary:visible").evaluate_all(
        """elements => elements.map(element => {
            const box = element.getBoundingClientRect();
            return {
                label: (element.getAttribute('aria-label') || element.textContent || '').trim(),
                width: box.width,
                height: box.height,
            };
        }).filter(item => item.width < 43.5 || item.height < 43.5)"""
    )
    assert not undersized, {"panel": panel_id, "undersized": undersized}


def _assert_today_food_card_layout(page: Page) -> None:
    # Nontrivial recorded totals with S4's shared secondary row action.
    old_viewport = page.viewport_size
    assert old_viewport is not None
    old_food = page.evaluate(
        """() => {
            const status = document.querySelector('#today-food-status');
            const action = document.querySelector('#today-food-target');
            window.__smokeFoodOldNodes = [...status.childNodes];
            const old = action.textContent;
            status.replaceChildren(document.createTextNode('2889 kcal known · incomplete · 181.1 g protein'));
            action.textContent = 'Log';
            return old;
        }"""
    )
    # Keep the original nodes on the page: DOM nodes cannot be serialized to Python.
    try:
        for width in (430, 393, 320, 160):
            page.set_viewport_size({"width": width, "height": old_viewport["height"]})
            _assert_no_horizontal_overflow(page)
            action_styles = page.locator(".day-loop-action-button .day-loop-action").evaluate_all(
                """els => els.map(el => ({
                    width: el.closest('button').getBoundingClientRect().width,
                    height: el.closest('button').getBoundingClientRect().height,
                    background: getComputedStyle(el.closest('button')).backgroundColor,
                }))"""
            )
            # Four Log rows: S18 put Sleep on the rail; S37 moved Food into the
            # Nutrition group as its quiet "Log food" button (asserted below).
            assert len(action_styles) == 4, (width, action_styles)
            assert all(item["width"] >= 44 and item["height"] >= 44 for item in action_styles), (width, action_styles)
            assert all(item["background"] in {"rgba(0, 0, 0, 0)", "transparent"} for item in action_styles), (width, action_styles)
            food = page.locator("#today-log-food").bounding_box()
            assert food and food["width"] >= 44 and food["height"] >= 44, (width, food)
            assert food["x"] >= 0 and food["x"] + food["width"] <= width + 1, (width, food)

            card_geometry = page.locator(".day-loop-action-button").evaluate_all(
                """cards => cards.map(card => {
                    const rect = element => element.getBoundingClientRect();
                    const box = rect(card);
                    // S37 (spec §2.2): the row's right side is its verb, or its
                    // value once done; the copy is what sits in the title column
                    // (the wrapper is display: contents, so its parts are unioned).
                    const shown = el => el && getComputedStyle(el).display !== 'none' && el.getClientRects().length;
                    const verb = card.querySelector('.day-loop-action');
                    const right = shown(verb) ? verb : card.querySelector('.day-loop-value');
                    const parts = [...card.querySelectorAll('.day-loop-label, .day-loop-value, .day-loop-note')]
                        .filter(el => el !== right && shown(el)).map(rect);
                    const copy = {top: Math.min(...parts.map(r => r.top)), bottom: Math.max(...parts.map(r => r.bottom)),
                        left: Math.min(...parts.map(r => r.left)), right: Math.max(...parts.map(r => r.right))};
                    copy.height = copy.bottom - copy.top;
                    const action = rect(right);
                    return {
                        row: card.dataset.loopRow, cardTop: box.top, cardBottom: box.bottom,
                        cardLeft: box.left, cardRight: box.right,
                        stepHidden: card.querySelector('.day-loop-step') === null,
                        copyCenter: copy.top + copy.height / 2,
                        copyTop: copy.top, copyBottom: copy.bottom, copyLeft: copy.left, copyRight: copy.right,
                        actionCenter: action.top + action.height / 2,
                        actionLeft: action.left, actionRight: action.right,
                        actionTop: action.top, actionBottom: action.bottom,
                    };
                })"""
            )
            assert len(card_geometry) == 4, (width, card_geometry)
            for geometry in card_geometry:
                assert geometry["stepHidden"], (width, geometry)
                for prefix in ("copy", "action"):
                    assert geometry[f"{prefix}Left"] >= geometry["cardLeft"] - 1.5, (width, geometry)
                    assert geometry[f"{prefix}Right"] <= geometry["cardRight"] + 1.5, (width, geometry)
                    assert geometry[f"{prefix}Top"] >= geometry["cardTop"] - 1.5, (width, geometry)
                    assert geometry[f"{prefix}Bottom"] <= geometry["cardBottom"] + 1.5, (width, geometry)
                assert geometry["actionBottom"] <= geometry["cardBottom"] + 1, (width, geometry)
                # S37: the value or verb drops under the copy at 340px and below
                # (was 240px): a 24px status mark leads every row now.
                if width > 340:
                    assert geometry["copyRight"] - geometry["copyLeft"] >= 150, (width, geometry)
                    assert abs(geometry["actionCenter"] - geometry["copyCenter"]) <= 8, (width, geometry)
                    assert geometry["copyRight"] <= geometry["actionLeft"] + 1.5, (width, geometry)
                else:
                    assert geometry["actionCenter"] > geometry["copyBottom"], (width, geometry)
            visual_rows: list[list[dict[str, float]]] = []
            for geometry in card_geometry:
                row = next(
                    (candidate for candidate in visual_rows if abs(candidate[0]["cardTop"] - geometry["cardTop"]) <= 1.5),
                    None,
                )
                if row is None:
                    visual_rows.append([geometry])
                else:
                    row.append(geometry)
            for row in visual_rows:
                if len(row) > 1:
                    assert max(item["actionBottom"] for item in row) - min(item["actionBottom"] for item in row) <= 1.5, (width, row)
    finally:
        try:
            page.evaluate(
                """old => {
                    document.querySelector('#today-food-status').replaceChildren(...window.__smokeFoodOldNodes);
                    document.querySelector('#today-food-target').textContent = old;
                    delete window.__smokeFoodOldNodes;
                }""",
                old_food,
            )
        finally:
            page.set_viewport_size(old_viewport)


def _assert_inline_script_blocked(page: Page) -> None:
    response = page.goto(BASE_URL, wait_until="domcontentloaded")
    assert response is not None and response.ok, response
    page.evaluate(
        """() => {
            const probe = document.createElement('script');
            probe.textContent = 'window.__healthOsInlineCspProbe = true';
            document.head.appendChild(probe);
        }"""
    )
    assert page.evaluate("() => window.__healthOsInlineCspProbe !== true")


def _exercise_signed_in_today(page: Page, weekly_methods: list[str], mutating_requests: list[str]) -> None:
    page.locator("#app-card:not(.hidden)").wait_for()
    page.locator("#overview-panel:not(.hidden)").wait_for()
    browser_day = page.evaluate(
        "() => new Date().toLocaleDateString('en-CA', {year: 'numeric', month: '2-digit', day: '2-digit'})"
    )
    assert browser_day == server_today().isoformat(), (
        f"browser day {browser_day} is not the server's day {server_today().isoformat()} "
        f"in {TIMEZONE_ID}; Today's dated reads cannot agree"
    )
    page.locator('[data-s3-loaded="today-command-center"]').wait_for()
    page.locator("#today-now").wait_for()
    page.locator("#day-loop-rail [data-loop-row]").nth(3).wait_for()
    strip = page.locator("#weekly-today-strip:not(.hidden)")
    strip.wait_for(state="attached")
    details = page.locator("#today-details")
    assert not details.evaluate("el => el.open")
    expect(strip).to_be_hidden()
    details.locator(":scope > summary").click()
    assert details.evaluate("el => el.open")
    expect(strip).to_be_visible()

    status_error = page.locator("#today-status-error")
    status_error_message = page.locator("#today-status-error-message")
    status_retry = page.locator("#today-status-retry")
    expect(status_error).to_have_count(1)
    expect(status_error_message).to_have_count(1)
    expect(status_retry).to_have_count(1)
    expect(status_error).to_be_hidden()
    expect(status_retry).to_be_hidden()
    expect(status_error_message).to_have_text("")
    assert page.locator("#login-card.hidden").count() == 1
    assert page.locator("body.signed-in").count() == 1
    _assert_no_horizontal_overflow(page)

    assert page.locator('#today-now [data-now-primary="true"]:visible').count() == 1
    assert page.locator("#today-now-freshness").inner_text() != "Clear"
    assert page.locator("#today-now-action").inner_text() != "Day clear"
    assert page.locator("#today-now-action").inner_text() == "How are you feeling today?"
    assert page.locator("#today-now-cta button").is_visible()

    page.evaluate(
        """() => {
            const strip = document.querySelector('#weekly-today-strip').getBoundingClientRect();
            const nav = document.querySelector('.tab-nav').getBoundingClientRect();
            window.scrollBy(0, Math.max(0, strip.bottom - nav.top + 8));
        }"""
    )
    strip_box = page.locator("#weekly-today-strip").bounding_box()
    nav_box = page.locator(".tab-nav").bounding_box()
    assert strip_box is not None and nav_box is not None
    assert strip_box["y"] + strip_box["height"] <= nav_box["y"] + 1

    before_mutations = len(mutating_requests)
    page.locator("#today-now-cta button").click()
    page.locator("#readiness-sheet:not(.hidden)").wait_for()
    assert len(mutating_requests) == before_mutations, mutating_requests[before_mutations:]
    page.locator("#close-readiness").click()
    page.locator("#readiness-sheet.hidden").wait_for(state="attached")
    page.wait_for_function(
        "() => document.activeElement && document.activeElement.textContent.trim() === 'Check in'"
    )

    tab_contracts = (
        ("nutrition-panel", "#nutrition-dashboard"),
        ("workouts-panel", "#workout-start-panel"),
        ("trends-panel", "#weight-explorer"),
        ("settings-panel", ".settings-groups"),
        ("overview-panel", "#today-now"),
    )
    for target, ready_selector in tab_contracts:
        before_mutations = len(mutating_requests)
        page.locator(f'.tab-button[data-target="{target}"]').click()
        page.locator(f"#{target}:not(.hidden)").wait_for()
        page.locator(ready_selector).wait_for()
        assert page.locator(".tab-panel:not(.hidden)").count() == 1
        assert len(mutating_requests) == before_mutations, mutating_requests[before_mutations:]
        _assert_no_horizontal_overflow(page)
        _assert_visible_button_targets(page, target)
        if target == "overview-panel":
            _assert_today_food_card_layout(page)
        if target == "nutrition-panel":
            capture_style = page.locator("#open-food-search").evaluate(
                """el => ({
                    height: el.getBoundingClientRect().height,
                    background: getComputedStyle(el).backgroundColor,
                    cardBackground: getComputedStyle(el.closest('.nutrition-primary-card')).backgroundColor,
                })"""
            )
            assert capture_style["height"] >= 44, capture_style
            assert capture_style["background"] != capture_style["cardBackground"], capture_style
        if target == "trends-panel":
            explorer = page.locator('#weight-explorer[data-state="ready"], #weight-explorer[data-state="empty"]')
            explorer.wait_for()
            assert page.locator("#weight-explorer-summary").inner_text().strip()
            assert not page.locator("#weight-trend-chart").is_visible()
            for days in (365, 90):
                with page.expect_response(lambda response: "/api/weights?" in response.url) as fetched:
                    page.locator(f'#weight-explorer [data-weight-days="{days}"]').click()
                response = fetched.value
                assert response.status == 200
                payload = response.json()
                assert payload["complete"] is True
                explorer.wait_for()
                assert page.locator(f'#weight-explorer [data-weight-days="{days}"]').get_attribute("aria-pressed") == "true"
                assert payload['start'] not in page.locator("#weight-explorer-window").inner_text()
                assert page.locator("#weight-explorer-window").inner_text().strip()
                if payload["measurements"]:
                    expect(page.locator("#weight-explorer .weight-point-hit")).to_have_count(len(payload["measurements"]))
                    point = page.locator("#weight-explorer .weight-point-hit").first
                    point.focus()
                    point.press("Enter")
                    first = payload["measurements"][0]
                    assert f'{first["weight_kg"]} kg' in page.locator("#weight-explorer-selection").inner_text()
                    assert first['date'] not in page.locator("#weight-explorer-selection").inner_text()
                else:
                    assert explorer.get_attribute("data-state") == "empty"
                    assert "Not enough weigh-ins in this period yet." in page.locator("#weight-explorer-summary").inner_text()
            _assert_min_contrast(
                page,
                "#weight-explorer-summary, "
                "#trends-panel .trend-snapshot .trend-caption:visible, "
                "#trends-panel .trend-disclosure-summary .muted:visible",
            )
            disclosure_state = page.locator('#trends-panel [data-trends-disclosure="true"]:visible').evaluate_all(
                """els => els.map(el => ({
                    open: el.open,
                    summaryHeight: el.querySelector('summary').getBoundingClientRect().height,
                }))"""
            )
            assert len(disclosure_state) == 2, disclosure_state
            assert all(not item["open"] for item in disclosure_state), disclosure_state
            assert all(item["summaryHeight"] >= 44 for item in disclosure_state), disclosure_state
            page.locator('.coaching-details > summary').click()
            nested = page.locator('.coaching-details [data-trends-disclosure="true"]').evaluate_all(
                'els => els.map(el => ({open:el.open, height:el.querySelector("summary").getBoundingClientRect().height}))'
            )
            assert len(nested) >= 5 and all(not item['open'] and item['height'] >= 44 for item in nested), nested
            page.locator('.coaching-details > summary').click()

    assert weekly_methods, "weekly recommendation endpoint was not requested"
    assert set(weekly_methods) == {"GET"}, weekly_methods

    before_mutations = len(mutating_requests)
    page.locator('.tab-button[data-target="workouts-panel"]').click()
    page.locator("#workouts-panel:not(.hidden)").wait_for()

    page.get_by_text("Manage templates", exact=True).click()
    page.locator("#template-builder .template-bubble").first.wait_for()
    _assert_visible_button_targets(page, "workouts-panel")
    _assert_no_horizontal_overflow(page)

    page.locator("#open-template-exercise-picker").click()
    page.locator("#exercise-picker-modal:not(.hidden)").wait_for()
    _assert_visible_button_targets(page, "exercise-picker-modal")
    _assert_no_horizontal_overflow(page)
    clipped_picker_names = page.locator("#exercise-picker-list .exercise-info strong").evaluate_all(
        """els => els.filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.textContent.trim())"""
    )
    assert not clipped_picker_names, f"exercise picker names are visually clipped: {clipped_picker_names}"
    page.locator("#close-exercise-picker").click()
    page.locator("#exercise-picker-modal.hidden").wait_for(state="attached")

    page.locator("#start-workout").click()
    page.locator("#workout-form:not(.hidden)").wait_for()
    page.locator(".done-set").first.wait_for()
    _assert_visible_button_targets(page, "workouts-panel")

    first_exercise = page.locator(".exercise-block").first
    # S35 (design slice 3): the exercise actions are one ⋯ per exercise. The
    # four buttons, their order and their handlers are unchanged; the guard
    # is still the exact list a thumb can reach, each a full 44px target, and
    # none overlapping -- now down a menu instead of along a row.
    toggle = first_exercise.locator(":scope > .exercise-head > .exercise-menu-toggle")
    assert toggle.count() == 1
    assert toggle.get_attribute("aria-expanded") == "false"
    menu = first_exercise.locator(":scope > .exercise-menu")
    assert menu.count() == 1 and not menu.is_visible()
    toggle_box = toggle.bounding_box()
    assert toggle_box and toggle_box["width"] >= 44 and toggle_box["height"] >= 44, toggle_box
    toggle.click()
    assert toggle.get_attribute("aria-expanded") == "true"
    action_row = menu.locator("button")
    painted = action_row.evaluate_all(
        """els => els.filter(el => el.getBoundingClientRect().width > 0).map(el => ({
            label: (el.textContent || "").trim(),
            type: el.getAttribute("type"),
            x: el.getBoundingClientRect().x,
            y: el.getBoundingClientRect().y,
            width: el.getBoundingClientRect().width,
            height: el.getBoundingClientRect().height,
        }))"""
    )
    # S32: "Plates" is only on a lift that has plates to load. The chest
    # template opens on "Incline Bench Press (Dumbbell)", which has none, so
    # the menu is three actions there and four on a barbell lift.
    assert action_row.count() == 4, action_row.count()
    labels = [item["label"] for item in painted]
    assert labels[-3:] == ["Edit sets", "Rename", "Remove"], labels
    assert labels[:-3] in ([], ["Plates"]), labels
    assert all(item["type"] == "button" for item in painted), painted
    assert menu.locator("form, [type=submit], a[href]").count() == 0
    action_geometry = painted
    assert all(item["width"] >= 44 and item["height"] >= 44 for item in action_geometry), action_geometry
    for item, following in zip(action_geometry, action_geometry[1:]):
        assert abs(item["x"] - following["x"]) <= 1, action_geometry
        assert abs(item["width"] - following["width"]) <= 1, action_geometry
        assert item["y"] + item["height"] <= following["y"] + 1, action_geometry
    toggle.click()
    assert not menu.is_visible()

    weight_input = page.locator(".set-weight").first
    weight_fit = weight_input.evaluate(
        """el => {
            el.value = '110.2';
            const style = getComputedStyle(el);
            const canvas = document.createElement('canvas');
            const context = canvas.getContext('2d');
            context.font = style.font;
            const textWidth = context.measureText(el.value).width;
            const available = el.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            return { value: el.value, textWidth, available, width: el.getBoundingClientRect().width };
        }"""
    )
    assert weight_fit["value"] == "110.2"
    assert weight_fit["textWidth"] <= weight_fit["available"] + 1, weight_fit
    reps_box = page.locator(".set-reps").first.bounding_box()
    assert reps_box is not None
    assert weight_fit["width"] > reps_box["width"], weight_fit

    page.locator(".done-set").first.click()
    page.locator(".rest-pill:not(.hidden)").wait_for()
    _assert_visible_button_targets(page, "workouts-panel")
    _assert_no_horizontal_overflow(page)
    assert len(mutating_requests) == before_mutations, mutating_requests[before_mutations:]

    page.reload(wait_until="domcontentloaded")
    # The shell resumes the panel this session was on, so a reload mid-session
    # comes back to Workouts rather than to Today. The tab click below is kept
    # so the flow reads the same whichever panel the relaunch landed on.
    page.locator("#workouts-panel:not(.hidden)").wait_for()
    page.locator('.tab-button[data-target="workouts-panel"]').click()
    resume_prompt = page.locator("#workout-resume-prompt:not(.hidden)")
    resume_prompt.wait_for()
    resume_actions = resume_prompt.locator(".button-row button").evaluate_all(
        "els => els.map(el => { const r = el.getBoundingClientRect(); return {y:r.y,width:r.width,height:r.height}; })"
    )
    assert len(resume_actions) == 2, resume_actions
    assert abs(resume_actions[0]["y"] - resume_actions[1]["y"]) <= 1, resume_actions
    assert abs(resume_actions[0]["width"] - resume_actions[1]["width"]) <= 1, resume_actions
    assert abs(resume_actions[0]["height"] - resume_actions[1]["height"]) <= 1, resume_actions
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#discard-workout-draft").click()
    page.locator("#workout-resume-prompt.hidden").wait_for(state="attached")
    assert len(mutating_requests) == before_mutations, mutating_requests[before_mutations:]


def main() -> None:
    parsed = urlparse(BASE_URL)
    assert parsed.hostname in {"127.0.0.1", "localhost"}, "Smoke test must target a local server"

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    expected_auth_status: list[str] = []
    http_errors: list[str] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        for color_scheme in ("light", "dark"):
            weekly_methods: list[str] = []
            mutating_requests: list[str] = []
            context = browser.new_context(
                viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
                device_scale_factor=3,
                is_mobile=True,
                has_touch=True,
                color_scheme=color_scheme,
                timezone_id=TIMEZONE_ID,
            )
            csp_probe_page = context.new_page()
            _assert_inline_script_blocked(csp_probe_page)
            csp_probe_page.close()
            page = context.new_page()
            page.on("console", lambda message: _record_console_error(message, console_errors))
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on("requestfailed", lambda request: failed_requests.append(f"{request.method} {request.url}"))
            page.on(
                "response",
                lambda response: _record_http_error(response, expected_auth_status, http_errors),
            )
            page.on(
                "request",
                partial(
                    _record_request,
                    weekly_methods=weekly_methods,
                    mutating_requests=mutating_requests,
                ),
            )

            # Private API responses are deliberately no-store. Chromium may keep
            # those fetches visible to its network-idle heuristic after their
            # bodies are consumed, so wait for explicit app-ready DOM states.
            response = page.goto(BASE_URL, wait_until="domcontentloaded")
            assert response is not None and response.ok, response
            page.locator("#login-card:not(.hidden)").wait_for()
            assert page.get_by_role("heading", name="Sign in").is_visible()
            _assert_no_horizontal_overflow(page)

            assert expected_auth_status == ["GET /api/auth/status 401"], expected_auth_status
            assert not http_errors, http_errors
            assert len(console_errors) <= 1, console_errors
            assert all("status of 401 (Unauthorized)" in error for error in console_errors), console_errors
            assert not page_errors, page_errors
            assert not failed_requests, failed_requests
            console_errors.clear()
            expected_auth_status.clear()

            page.locator("#username").fill(USERNAME)
            page.locator("#password").fill(PASSWORD)
            page.get_by_role("button", name="Sign in", exact=True).click()
            _exercise_signed_in_today(page, weekly_methods, mutating_requests)

            assert not console_errors, console_errors
            assert not page_errors, page_errors
            assert not failed_requests, failed_requests
            assert not http_errors, http_errors

            context.close()
        browser.close()

    print("Playwright dual-theme Today S3 fallback/weekly smoke passed")


if __name__ == "__main__":
    main()
