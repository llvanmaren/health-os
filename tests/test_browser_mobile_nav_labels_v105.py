"""Mobile nav retains named destinations without splitting labels at large text."""

import pytest

from tests.test_browser_workout_edit_v104 import PASSWORD, browser, live_app  # noqa: F401


@pytest.mark.parametrize("width,font_px", [(430, 32), (393, 32), (320, 32), (430, 16), (393, 16), (320, 16), (160, 16)])
def test_mobile_nav_has_five_legible_nonoverlapping_destinations(browser, live_app, width, font_px):
    context = browser.new_context(viewport={"width": width, "height": 932}, service_workers="block")
    page = context.new_page()
    try:
        page.goto(live_app["origin"], wait_until="load")
        page.locator("#login-card").wait_for(state="visible")
        page.locator("#username").fill("synthetic-owner")
        page.locator("#password").fill(PASSWORD)
        page.locator("#login-submit").click()
        page.locator("#app-card").wait_for(state="visible", timeout=20_000)
        page.add_style_tag(content=f"html {{ font-size: {font_px}px !important; }}")
        names = ["Today", "Nutrition", "Workouts", "Trends", "Settings"]

        nav = page.locator(".tab-nav")
        nav.wait_for(state="visible", timeout=20_000)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        boxes = []
        for name in names:
            button = nav.get_by_role("button", name=name, exact=True)
            assert button.is_visible()
            assert button.locator(".tab-label").inner_text() == name
            assert button.locator(".tab-label").is_visible()
            assert button.locator(".tab-label-short").count() == 0
            bounds = button.bounding_box()
            label_bounds = button.locator(".tab-label").bounding_box()
            assert bounds["height"] >= 44 and 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= width + 1
            assert label_bounds["x"] >= bounds["x"] and label_bounds["x"] + label_bounds["width"] <= bounds["x"] + bounds["width"] + 1
            assert label_bounds["height"] < font_px * 1.1
            boxes.append(bounds)
        if font_px == 16 and width >= 320:
            assert max(box["y"] for box in boxes) - min(box["y"] for box in boxes) <= 1, boxes
        else:
            assert max(box["y"] for box in boxes) > min(box["y"] for box in boxes), boxes
        for a, b in zip(boxes, boxes[1:]):
            if abs(a["y"] - b["y"]) <= 1:
                assert a["x"] + a["width"] <= b["x"] + 1, boxes
        assert page.locator(".shell").evaluate("el => parseFloat(getComputedStyle(el).paddingBottom)") >= nav.bounding_box()["height"] + 8
        page.evaluate("document.body.classList.add('software-keyboard-open')")
        assert nav.is_hidden()
        page.evaluate("document.body.classList.remove('software-keyboard-open')")
        assert nav.is_visible()
        nav.get_by_role("button", name="Nutrition", exact=True).click()
        assert page.locator("#nutrition-panel").is_visible()
        page.locator("#open-food-search").click()
        assert page.locator("#food-finder-modal").is_visible()
        page.locator("#close-food-finder").click()
        assert nav.is_visible()
    finally:
        context.close()
