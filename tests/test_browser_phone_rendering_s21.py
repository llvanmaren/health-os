"""S21 — the phone rendering fixes, rendered, at 430x932.

Everything here is a real Chromium against a real uvicorn on a synthetic
SQLite database; every write goes through the public API. Three claims the
stylesheet alone cannot make:

  B2  an exploration plot is as wide as its card and its touch targets are
      invisible, at the phone width where they rendered as 44px black discs
      (visual review p70, p71, p72).
  B12 a food-add receipt names the day in words, and a dead network writes
      the app's offline sentence rather than Chromium's "Failed to fetch"
      (p22, p86).

The B12 formatter itself is unit-covered in tests/assets/friendly_copy_s21_check.mjs;
this is the proof that the shipped writers are wired to it.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from app.clock import app_timezone, server_today
from test_browser_weight_explorer import weight_server  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
PHONE = {"width": 430, "height": 932}


@pytest.fixture
def phone_page(weight_server):  # noqa: F811
    """A signed-in phone viewport with a fortnight of synthetic observations."""
    url, _ = weight_server
    with sync_playwright() as play:
        browser = play.chromium.launch(headless=True)
        page = browser.new_page(viewport=PHONE, has_touch=True, timezone_id=str(app_timezone()))
        page.goto(url)
        login = page.request.post(url + "/api/auth/login",
                                  data={"username": "owner", "password": "correct horse battery staple"})
        assert login.status == 200
        csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
        today = server_today()
        for offset in range(14):
            day = (today - timedelta(days=offset)).isoformat()
            assert page.request.put(
                url + f"/api/nutrition/{day}",
                headers=csrf,
                data={"date": day, "calories": 2100 + offset, "protein_g": 150 + offset,
                      "carbs_g": 200, "fat_g": 70},
            ).ok
        page.reload()
        page.wait_for_selector("#app-card:not(.hidden)")
        yield page, url
        browser.close()


def _open_exploration(page):
    page.click('[data-target="trends-panel"]')
    page.locator(".coaching-details > summary").click()
    # S24 / B11: the charts are behind one row of their own now.
    page.locator("#trends-exploration > summary").click()
    page.wait_for_function(
        "() => document.querySelector('#trends-exploration').dataset.state === 'ready'"
    )


# --------------------------------------------------------------------------
# B2
# --------------------------------------------------------------------------


def test_the_exploration_plot_fills_its_card_on_the_phone(phone_page):
    page, _ = phone_page
    _open_exploration(page)
    svg = page.locator("#explore-nutrition-plot svg")
    assert svg.count() == 1
    plot = page.locator("#explore-nutrition-plot").bounding_box()
    box = svg.bounding_box()
    # The defect was the replaced-element default: a 300px SVG inside a card
    # roughly 400px wide, with the chart drawn past its right edge.
    assert box["width"] > 300, box
    assert abs(box["width"] - plot["width"]) < 1, (box, plot)
    assert box["width"] <= PHONE["width"], box
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_hit_circles_are_invisible_touch_targets_not_black_discs(phone_page):
    page, _ = phone_page
    _open_exploration(page)
    hits = page.locator("#explore-nutrition-plot .explore-hit")
    assert hits.count() == 14, hits.count()
    fills = page.eval_on_selector_all(
        "#explore-nutrition-plot .explore-hit",
        "nodes => nodes.map(node => getComputedStyle(node).fill)",
    )
    assert set(fills) == {"rgba(0, 0, 0, 0)"}, fills
    # Still a 44px target: the fix removes the paint, not the reachability.
    assert 44 <= round(hits.first.bounding_box()["width"]) <= 46
    markers = page.eval_on_selector_all(
        "#explore-nutrition-plot .explore-marker",
        "nodes => nodes.map(node => node.getBoundingClientRect().width)",
    )
    assert markers and max(markers) < 10, markers


def test_a_plot_point_still_reports_its_record_on_the_phone(phone_page):
    page, _ = phone_page
    _open_exploration(page)
    page.locator("#explore-nutrition-plot .explore-hit").first.focus()
    page.keyboard.press("Enter")
    selection = page.locator("#explore-nutrition-selection").inner_text()
    assert " g" in selection, selection
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", selection), selection


# --------------------------------------------------------------------------
# B12
# --------------------------------------------------------------------------


def test_a_food_add_receipt_names_the_day_in_words(phone_page):
    page, url = phone_page
    today = server_today()
    login = page.request.post(url + "/api/auth/login",
                              data={"username": "owner", "password": "correct horse battery staple"})
    csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
    assert page.request.post(url + "/api/foods", headers=csrf, data={
        "name": "Synthetic receipt oats", "calories_kcal": 123, "protein_g": 12,
        "carbs_g": 23, "fat_g": 4, "serving_quantity_g": 40, "serving_label": "scoop",
    }).ok
    page.click('[data-target="nutrition-panel"]')
    page.locator("#open-food-search").click()
    page.locator("#food-search-results .food-result").first.wait_for()
    page.locator("#food-search-results .food-result").first.click()
    page.locator("#review-add-button:not([disabled])").wait_for()
    page.locator("#review-add-button").click()
    page.wait_for_function("() => document.querySelector('#shell-status').textContent.includes('Added')")
    receipt = page.locator("#shell-status").inner_text()
    # p22: "Added Oats, rolled · Lunch on 2026-11-04." The day is still named —
    # dropping it would be a different bug — just not in storage spelling. The
    # exact wording the formatter produces is pinned in the Node harness; here
    # the claim is only that nothing ISO survives to the screen.
    assert today.isoformat() not in receipt, receipt
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", receipt), receipt
    assert "Synthetic receipt oats" in receipt, receipt
    assert str(today.day) in receipt, receipt


def test_an_unreachable_server_writes_the_offline_sentence_not_failed_to_fetch(phone_page):
    page, _ = phone_page
    # A dead transport with the browser still believing it is online: the p86
    # state, where `fetch` rejects with a TypeError whose message is Chromium's
    # own "Failed to fetch" and `#nutrition-message` printed it verbatim.
    # Record every value the region ever holds, because the tab writes it more
    # than once while the four parallel loads fail.
    page.evaluate(
        """() => {
             window.__messages = [];
             const el = document.querySelector('#nutrition-message');
             new MutationObserver(() => window.__messages.push(el.textContent))
               .observe(el, { childList: true, characterData: true, subtree: true });
           }"""
    )
    page.route("**/api/nutrition/**", lambda route: route.abort())
    page.route("**/api/status*", lambda route: route.abort())
    page.click('[data-target="nutrition-panel"]')
    page.wait_for_function(
        "expected => window.__messages.includes(expected)",
        arg="Offline. Reconnect to load or save.",
    )
    seen = page.evaluate("() => window.__messages")
    assert not any("Failed to fetch" in text for text in seen), seen
    assert not any(re.search(r"\b\d{4}-\d{2}-\d{2}\b", text) for text in seen), seen
    # ...and the tab state beside it names the day in words, not in storage
    # spelling ("Could not load Nutrition for 2026-11-04.").
    page.wait_for_selector("#nutrition-diary-state p")
    state = page.locator("#nutrition-diary-state").inner_text()
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", state), state
    assert "Could not load Nutrition for" in state, state


# --------------------------------------------------------------------------
# The formatter's own unit harness, inside `pytest` as well as the CI loop.
# --------------------------------------------------------------------------


def test_friendly_copy_harness_passes():
    node = shutil.which("node")
    if not node:  # pragma: no cover - environment without node
        pytest.skip("node runtime not available")
    proc = subprocess.run(
        [node, str(ROOT / "tests" / "assets" / "friendly_copy_s21_check.mjs")],
        cwd=ROOT, capture_output=True, check=False, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "friendly copy (S21/B12, S28/B14)" in proc.stdout
