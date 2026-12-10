"""Native coarse-pointer fallback; persisted native touch reorder has external evidence."""

import hashlib
import json
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from test_browser_nutrition_desktop_composition import evidence_dir, fullpage, lane  # noqa: F401


@pytest.mark.parametrize("width", [390])
def test_coarse_pointer_hides_handle_and_preserves_touch_sized_arrows(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    origin = "{uri.scheme}://{uri.netloc}".format(uri=urlsplit(page.url))
    mobile = page.context.browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
        service_workers="block", storage_state=page.context.storage_state(),
    )
    mobile_errors = []
    mobile_failures = []
    mobile.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
    try:
        touch = mobile.new_page()
        touch.on("pageerror", lambda error: mobile_errors.append(str(error)))
        touch.on("requestfailed", lambda request: mobile_failures.append(request.url))
        touch.goto(origin)
        expect(touch.locator("#app-card")).to_be_visible()
        touch.get_by_role("button", name="Workouts", exact=True).click()
        # Ledger: a panel's cards rise once when it first becomes visible. A
        # running transform puts the card in a composited layer, where
        # getBoundingClientRect reports fractional sizes (43.99994 for a 44px
        # button), so the tap-target floor below is measured once that
        # one-time entrance has settled. The same 1.5s window is what
        # tests/quality/initial_load_layout_shift_check.py asserts everything
        # settles inside; the 44px floor itself is unchanged.
        touch.wait_for_timeout(1500)
        touch.locator(".template-editor-card > summary").click()
        rows = touch.locator("#template-builder .template-bubble")
        expect(rows.first).to_be_visible()
        href = touch.locator('link[rel="stylesheet"]').first.get_attribute("href")
        asset = mobile.request.get(origin + href)
        assert asset.status == 200 and "text/css" in asset.headers["content-type"]
        assert hashlib.sha256(asset.body()).hexdigest() in href
        assert touch.evaluate("matchMedia('(pointer:coarse)').matches")
        expect(touch.locator(".template-editor-card > .muted")).to_contain_text("up and down arrows to reorder")
        receipt = []
        for phone_width in (320, 390, 430, 768, 1024):
            touch.set_viewport_size({"width": phone_width, "height": 844})
            handles = rows.locator(".drag-handle")
            assert handles.count() == rows.count() > 0
            assert all(not handles.nth(i).is_visible() for i in range(handles.count()))
            arrows = rows.locator('.template-reorder-controls button')
            assert arrows.count() == rows.count() * 2
            targets = arrows.evaluate_all("""nodes => nodes.map(node => {
              const r=node.getBoundingClientRect(); return {label:node.getAttribute('aria-label'),
                width:r.width,height:r.height,display:getComputedStyle(node).display};
            })""")
            assert all(t["width"] >= 44 and t["height"] >= 44 and t["display"] != "none" for t in targets), targets
            assert touch.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if phone_width <= 430:
                assert rows.first.locator('.template-bubble-text').evaluate(
                    "node => getComputedStyle(node).gridColumn") == "1 / 3"
            receipt.append({"width": phone_width, "targets": targets, "hiddenHandleCount": handles.count()})
        (evidence_dir / "workout-coarse-affordance.json").write_text(json.dumps(receipt, indent=2))
        assert not mobile_errors and not mobile_failures
    finally:
        mobile.close()
    # The same source retains the supported fine-pointer handle.
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("button", name="Workouts", exact=True).click()
    page.locator(".template-editor-card > summary").click()
    assert page.evaluate("matchMedia('(pointer:fine)').matches")
    expect(page.locator("#template-builder .drag-handle").first).to_be_visible()
    assert not provider_calls and not errors
