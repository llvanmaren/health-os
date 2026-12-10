"""Synthetic, network-intercepted mobile acceptance. No server or private data.

Run with the project Python. All HTTP requests are fulfilled from this worktree
or synthetic fixtures; the browser never contacts a real Health OS deployment.
This does not establish VoiceOver, native keyboard, or installed-iPhone acceptance.
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
FOOD = {
    "id": 1,
    "name": "Synthetic oats",
    "brand": "",
    "source": "user",
    "calories_kcal": 100,
    "protein_g": 10,
    "carbs_g": 20,
    "fat_g": 3,
    "fiber_g": 2,
    "sugar_g": 1,
    "saturated_fat_g": 0.5,
    "sodium_mg": 5,
    "serving_quantity_g": 40,
    "serving_label": "test scoop",
    "review_fingerprint": "a" * 64,
}


def exercise(browser, width, theme):
    context = browser.new_context(
        viewport={"width": width, "height": 844},
        color_scheme=theme,
        is_mobile=True,
        has_touch=True,
        service_workers="block",
    )
    writes = []
    expired = False

    def fulfill(route):
        nonlocal expired
        url = urlparse(route.request.url)
        path = url.path
        if url.hostname != "meal.test":
            route.abort()
            return
        if not path.startswith("/api/"):
            file = ROOT / ("app/static/index.html" if path == "/" else "app" + path)
            if file.is_file() and file.resolve().is_relative_to(ROOT / "app/static"):
                route.fulfill(
                    body=file.read_bytes(),
                    content_type=mimetypes.guess_type(file)[0] or "text/plain",
                )
            else:
                route.fulfill(status=404, body="")
            return
        if expired:
            route.fulfill(status=401, json={"detail": "Sign in again"})
            return
        params = parse_qs(url.query)
        date = params.get("date", ["2026-01-15"])[0]
        result = {}
        if path == "/api/auth/status":
            result = {"csrf_token": "synthetic", "user": {"username": "synthetic"}}
        elif path == "/api/status":
            result = {
                "today": date,
                "nutrition": {"calories": 111 if date == "2026-01-15" else 222},
                "goals": {},
                "trends": {},
                "workouts": [],
            }
        elif path.endswith("/entries"):
            result = {
                "date": path.split("/")[3],
                "entries": [],
                "meals": {},
                "totals": {},
            }
        elif path == "/api/foods/search":
            result = {"foods": [FOOD]}
        elif path.endswith("/batch-review"):
            payload = route.request.post_data_json
            entries = [
                {
                    "food_name": FOOD["name"],
                    "source": "user",
                    "serving": f"{item['quantity']} {item['unit']}",
                    "notes": item["notes"],
                    "calories": round(item["quantity"]),
                }
                for item in payload["items"]
            ]
            result = {
                "date": path.split("/")[3],
                "meal": payload["meal"],
                "entries": entries,
                "review_fingerprint": "b" * 64,
                "totals": {"calories": sum(e["calories"] for e in entries)},
            }
        elif path.endswith("/batch"):
            writes.append(route.request.post_data_json)
            result = {
                "ids": list(range(1, len(writes[-1]["items"]) + 1)),
                "diary": {"date": path.split("/")[3]},
            }
        elif path == "/api/history":
            result = {"nutrition_days": [], "body_metrics": [], "workouts": []}
        elif path == "/api/foods/cnf/search":
            result = {"available": False, "reason": "not_imported", "foods": []}
        else:
            route.fulfill(
                status=503, json={"detail": "Synthetic supporting section unavailable"}
            )
            return
        route.fulfill(json=result, headers={"Cache-Control": "no-store, private"})

    context.route("**/*", fulfill)
    page = context.new_page()
    page.goto("http://meal.test/", wait_until="domcontentloaded")
    page.locator("#app-card:not(.hidden)").wait_for()
    page.locator("#app-hydration-status").wait_for(state="hidden")
    page.locator('[data-target="nutrition-panel"]').click()
    page.locator("#nutrition-hydration-status").wait_for(state="hidden")
    assert page.locator("#nutrition-date").input_value()
    if not page.locator("#nutrition-day-picker").evaluate("el => el.open"):
        page.locator("#nutrition-day-picker > summary").click()
    page.locator("#nutrition-date").fill("2026-01-15")
    page.locator("#nutrition-date").dispatch_event("change")
    page.wait_for_function(
        "document.querySelector('#nutrition-dashboard').textContent.includes('111')"
    )
    if not page.locator("#nutrition-day-picker").evaluate("el => el.open"):
        page.locator("#nutrition-day-picker > summary").click()
    page.locator("#nutrition-date").fill("2026-01-16")
    page.locator("#nutrition-date").dispatch_event("change")
    page.wait_for_function(
        "document.querySelector('#nutrition-dashboard').textContent.includes('222')"
    )
    assert "2026-01-16" in page.locator("#nutrition-diary-heading").inner_text()
    page.locator("#open-food-search").click()
    # Verify actual resolved roles in both themes, including sheet placeholders.
    assert page.evaluate("""() => {
      const expected = document.createElement('span');
      expected.style.color = 'var(--ink-2)'; document.body.append(expected);
      const ink = getComputedStyle(expected).color;
      const now = document.querySelector('.today-now');
      const probe = document.createElement('p'); now.append(probe);
      const supporting = getComputedStyle(probe).color;
      const placeholder = getComputedStyle(document.querySelector('#food-search-input'), '::placeholder').color;
      expected.remove(); probe.remove();
      return supporting === ink && placeholder === ink;
    }""")
    page.evaluate("document.documentElement.style.fontSize = '20px'")
    page.locator("#food-search-input").fill("oats")
    page.locator("#food-search-results .food-result").first.click()
    page.locator("#review-quantity").fill("100")
    page.locator("#review-unit").select_option("g")
    page.locator("#review-queue-button").click()
    assert page.locator("#food-search-input").input_value() == "oats"
    assert page.locator("#food-finder-modal:not(.hidden)").count() == 1
    assert writes == []
    page.locator("#review-meal-draft").click()
    page.locator("#meal-draft-submit:not([disabled])").wait_for()
    page.locator("#meal-draft-items .s6-item-options > summary").click()
    assert (
        page.locator("#meal-draft-items")
        .get_by_role("button", name="Change portion for Synthetic oats")
        .count()
        == 1
    )
    page.get_by_role("button", name="Change portion for Synthetic oats", exact=True).click()
    page.locator("#review-quantity").fill("200")
    page.locator("#review-queue-button").click()
    page.locator("#review-meal-draft").click()
    page.locator("#meal-draft-submit:not([disabled])").wait_for()
    assert "200 kcal" in page.locator("#meal-draft-totals").inner_text()
    # Approximate a reduced visual viewport; native iOS keyboard remains a device gate.
    page.set_viewport_size({"width": width, "height": 480})
    page.locator("#meal-draft-submit").scroll_into_view_if_needed()
    box = page.locator("#meal-draft-submit").bounding_box()
    assert box and box["y"] >= 0 and box["y"] + box["height"] <= 480
    assert box["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#meal-draft-discard").focus()
    page.keyboard.press("Tab")
    assert page.locator("#close-food-finder").evaluate(
        "(el) => el === document.activeElement"
    ), page.evaluate("({tag: document.activeElement.tagName, id: document.activeElement.id})")
    # Offline queues do not send a write on reconnect.
    page.evaluate(
        "Object.defineProperty(navigator, 'onLine', {configurable:true, value:false}); window.dispatchEvent(new Event('offline'))"
    )
    assert page.locator("#meal-draft-submit").is_disabled()
    page.evaluate(
        "Object.defineProperty(navigator, 'onLine', {configurable:true, value:true}); window.dispatchEvent(new Event('online'))"
    )
    assert writes == []
    page.locator("#meal-draft-submit").click()
    page.locator("#food-finder-modal").wait_for(state="hidden")
    assert len(writes) == 1 and len(writes[0]["items"]) == 1
    assert writes[0]["items"][0]["quantity"] == 200
    # Expiry clears a second private draft and leaves no hidden queued food.
    page.set_viewport_size({"width": width, "height": 844})
    page.locator("#open-food-search").click()
    page.locator("#food-search-results .food-result").first.click()
    page.locator("#review-queue-button").click()
    expired = True
    page.locator("#review-meal-draft").click()
    page.locator("#login-card:not(.hidden)").wait_for()
    assert page.locator("#meal-draft-items").inner_text() == ""
    assert page.evaluate("mealDraft.items.length") == 0
    context.close()


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, timeout=5000)
        results = []
        for width in (320, 390, 430):
            for theme in ("light", "dark"):
                exercise(browser, width, theme)
                results.append({"width": width, "theme": theme, "passed": True})
        browser.close()
        print(json.dumps({"scenarios": results, "count": len(results)}))


if __name__ == "__main__":
    main()
