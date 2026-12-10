"""S52: one lift's estimated 1RM per session, on the S40 Trends chart.

A real synthetic server (its own temporary database, ``weight_server``) and a
real Chromium. Workouts are written through ``POST /api/workouts``; the chart
reads ``/api/trends`` for which lifts were trained and
``/api/exercises/history`` for the estimates, so every e1RM it draws is the
server's one Epley helper.
"""
import re
from datetime import timedelta

import pytest
from playwright.sync_api import expect, sync_playwright

from app.clock import app_timezone, server_today
from app.workout_review import estimated_one_rep_max
from test_browser_weight_explorer import weight_server  # noqa: F401

# (days ago, exercise, [(kg, reps), ...])
SEED = [
    (60, "S52 Squat", [(100, 5), (100, 5)]),
    (40, "S52 Squat", [(105, 5)]),
    (30, "S52 Bench", [(60, 8)]),
    (20, "S52 Squat", [(110, 3), (100, 5)]),
    (10, "S52 Bench", [(62.5, 8)]),
    (5, "S52 Squat", [(112.5, 3)]),
    (4, "S52 Dip", [(None, 10)]),
    (3, "S52 Curl", [(20, 10)]),
]


@pytest.fixture(scope="module")
def lift_browser(weight_server):  # noqa: F811
    url, _ = weight_server
    with sync_playwright() as p:
        api = p.request.new_context(base_url=url)
        login = api.post("/api/auth/login", data={"username": "owner", "password": "correct horse battery staple"})
        assert login.status == 200
        csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
        today = server_today()
        for days, exercise, sets in SEED:
            body = {
                "date": (today - timedelta(days=days)).isoformat(), "title": f"S52 synthetic {days}",
                "sets": [{"exercise": exercise, "set_index": i, "weight_kg": w, "reps": r}
                         for i, (w, r) in enumerate(sets, start=1)],
            }
            assert api.post("/api/workouts", data=body, headers=csrf).status == 200
        api.dispose()
        browser = p.chromium.launch(headless=True)
        yield browser, url
        browser.close()


def _open(lift_browser, width=430, height=932, color_scheme="light"):
    browser, url = lift_browser
    page = browser.new_page(viewport={"width": width, "height": height}, has_touch=True,
                            color_scheme=color_scheme, timezone_id=str(app_timezone()))
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    assert page.request.post(url + "/api/auth/login",
                             data={"username": "owner", "password": "correct horse battery staple"}).status == 200
    page.reload()
    page.wait_for_selector("#app-card:not(.hidden)")
    page.click('[data-target="trends-panel"]')
    page.wait_for_function("() => document.querySelector('#trends-exploration').dataset.state === 'ready'")
    page.locator("[data-trends-metric=strength]").click()
    return page, errors


def _ticks(page):
    return [float(t) for t in page.eval_on_selector_all("#weight-explorer-plot svg > text", "nodes => nodes.map(n => n.textContent)")]


def test_strength_defaults_to_the_most_trained_lift_and_fits_its_domain(lift_browser):
    page, errors = _open(lift_browser)
    try:
        expect(page.locator("#weight-explorer")).to_have_attribute("data-state", "ready")
        expect(page.locator("[data-trends-metric=strength]")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#weight-explorer-heading")).to_have_text("Estimated 1RM")
        picker = page.locator("#weight-explorer-lift")
        expect(picker).to_be_visible()
        # Most-trained first (four sessions), bodyweight-only lifts not offered.
        assert picker.input_value() == "S52 Squat"
        assert picker.locator("option").all_inner_texts() == ["S52 Squat", "S52 Bench", "S52 Curl"]
        assert picker.bounding_box()["height"] >= 44
        expect(page.locator("#weight-explorer .weight-point-hit")).to_have_count(4)
        estimates = [estimated_one_rep_max(100, 5), estimated_one_rep_max(105, 5),
                     estimated_one_rep_max(110, 3), estimated_one_rep_max(112.5, 3)]
        latest = estimates[-1]
        assert page.locator("#weight-explorer-value .num").inner_text() == f"{latest:.1f}"
        assert "4 sessions" in page.locator("#weight-explorer-window").inner_text()
        change = round(latest - estimates[0], 1)
        assert page.locator("#weight-explorer-summary").inner_text().startswith(f"Up {change} kg since")
        # Fitted to the drawn estimates, not a zero baseline: every hairline is
        # near the data and the lowest one sits above zero.
        ticks = _ticks(page)
        assert 3 <= len(ticks) <= 6
        assert min(ticks) > 0
        assert min(ticks) <= min(estimates) and max(ticks) >= max(estimates)
        assert min(ticks) >= min(estimates) - (max(estimates) - min(estimates))
        # Every point inside the plot.
        svg = page.locator("#weight-explorer-plot svg").bounding_box()
        for marker in page.locator("#weight-explorer .weight-point-marker").all():
            box = marker.bounding_box()
            cy = box["y"] + box["height"] / 2
            assert svg["y"] <= cy <= svg["y"] + svg["height"]
        assert errors == []
    finally:
        page.close()


def test_a_point_names_its_estimate_and_best_set(lift_browser):
    page, errors = _open(lift_browser)
    try:
        expect(page.locator("#weight-explorer")).to_have_attribute("data-state", "ready")
        page.locator("#weight-explorer .weight-point-hit").nth(2).focus()
        page.keyboard.press("Enter")
        text = page.locator("#weight-explorer-selection").inner_text()
        assert f"{estimated_one_rep_max(110, 3):g} kg" in text
        assert "best set 110 kg × 3" in text
        assert errors == []
    finally:
        page.close()


def test_fewer_than_two_sessions_is_an_empty_state_not_a_chart(lift_browser):
    page, errors = _open(lift_browser)
    try:
        expect(page.locator("#weight-explorer")).to_have_attribute("data-state", "ready")
        page.locator("#weight-explorer-lift").select_option("S52 Curl")
        expect(page.locator("#weight-explorer")).to_have_attribute("data-state", "empty")
        expect(page.locator("#weight-explorer-summary")).to_have_text(
            "One session of S52 Curl in this period. Log it again to see a trend.")
        assert page.locator("#weight-explorer .weight-point-hit").count() == 0
        assert page.locator("#weight-explorer-value").inner_text() == ""
        # Two sessions is enough for a line.
        page.locator("#weight-explorer-lift").select_option("S52 Bench")
        expect(page.locator("#weight-explorer")).to_have_attribute("data-state", "ready")
        expect(page.locator("#weight-explorer .weight-point-hit")).to_have_count(2)
        # Leaving Strength hides the picker; coming back keeps the choice.
        page.locator("[data-trends-metric=weight]").click()
        expect(page.locator("#weight-explorer-lift")).to_be_hidden()
        page.locator("[data-trends-metric=strength]").click()
        assert page.locator("#weight-explorer-lift").input_value() == "S52 Bench"
        assert errors == []
    finally:
        page.close()


def test_a_shorter_range_drops_older_sessions(lift_browser):
    page, errors = _open(lift_browser)
    try:
        expect(page.locator("#weight-explorer")).to_have_attribute("data-state", "ready")
        page.locator('[data-weight-days="30"]').click()
        # Squat inside 30 days: day 20 and day 5.
        expect(page.locator("#weight-explorer .weight-point-hit")).to_have_count(2)
        assert page.locator("#weight-explorer-lift").input_value() == "S52 Squat"
        assert errors == []
    finally:
        page.close()


@pytest.mark.parametrize("width,height,scheme", [(430, 932, "light"), (430, 932, "dark"), (375, 812, "light"), (1440, 900, "light")])
def test_no_horizontal_overflow_with_four_metrics(lift_browser, width, height, scheme):
    page, errors = _open(lift_browser, width, height, scheme)
    try:
        expect(page.locator("#weight-explorer")).to_have_attribute("data-state", "ready")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for button in page.locator("[data-trends-metric]").all():
            box = button.bounding_box()
            assert box["height"] >= 44 and box["x"] >= 0 and box["x"] + box["width"] <= width
        assert re.fullmatch(r"\d+\.\d", page.locator("#weight-explorer-value .num").inner_text())
        assert errors == []
    finally:
        page.close()
