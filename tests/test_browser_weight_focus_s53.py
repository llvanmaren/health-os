"""S53 item 5: the Log weight sheet opens with the weight field focused.

The focus happens synchronously in the tap handler (iOS raises the number pad
only for a focus inside the user gesture), not in requestAnimationFrame. Tab
still reaches Save and the close button; Escape and the close button behave as
before. Synthetic fixtures only. Luka's phone check confirms the number pad.
"""
import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
)


def active_id(page):
    return page.evaluate("document.activeElement && document.activeElement.id")


@pytest.mark.parametrize("width", [430])
def test_log_weight_focuses_the_weight_field_in_the_tap(fullpage, width):  # noqa: F811
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932})
    page.click("[data-target=overview-panel]")
    opener = page.locator("#today-log-weigh")
    expect(opener).to_be_visible()
    # Read focus in the same task as the click: a rAF focus would not be there yet.
    focused = opener.evaluate("node => { node.click(); return document.activeElement && document.activeElement.id; }")
    assert focused == "weight-sheet-kg", focused
    expect(page.locator("#weight-sheet")).to_be_visible()
    page.wait_for_timeout(100)
    assert active_id(page) == "weight-sheet-kg"

    # Tab order still reaches Save, then wraps to the close button.
    page.keyboard.press("Tab")
    assert active_id(page) == "save-weight-sheet"
    page.keyboard.press("Tab")
    assert active_id(page) == "close-weight-sheet"

    # Escape closes and hands focus back to the opener; the close button still closes.
    page.keyboard.press("Escape")
    expect(page.locator("#weight-sheet")).to_be_hidden()
    expect(opener).to_be_focused()
    opener.click()
    expect(page.locator("#weight-sheet")).to_be_visible()
    assert active_id(page) == "weight-sheet-kg"
    page.click("#close-weight-sheet")
    expect(page.locator("#weight-sheet")).to_be_hidden()
    assert not errors, errors
