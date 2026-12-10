"""Browser acceptance for reviewed/replay-safe saved-meal and recipe logging.

All API data is synthetic and intercepted in-browser. The only local server serves
static files; it is shut down in ``finally`` and no application/database server is
started.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-09-12"
OTHER_DATE = "2026-09-13"
NEWER_DATE = "2026-09-14"
FP_MEAL = "a" * 64
FP_RECIPE = "b" * 64


def nutrient(calories: int, protein: float) -> dict:
    return {
        "calories": calories, "protein_g": protein, "carbs_g": 20,
        "fat_g": 5, "fiber_g": 3, "sugar_g": 2,
        "saturated_fat_g": 1, "sodium_mg": 120,
    }


def diary_context(day: str, meal: str, calories: int, name: str) -> dict:
    totals = nutrient(calories, 25)
    entry = {"id": 901, "food_name": name, "serving": "reviewed serving", **totals}
    meals = {slot: {"entries": [], **nutrient(0, 0)} for slot in ("Breakfast", "Lunch", "Dinner", "Snacks")}
    meals[meal] = {"entries": [entry], **totals}
    return {
        "diary": {"date": day, "entries": [entry], "meals": meals, **totals},
        "summary": {"today": day, "nutrition": totals, "goals": {}},
    }


MEALS = [
    {"id": 11, "name": "Race oats", "item_count": 1, "use_count": 0, "is_archived": False},
    {"id": 12, "name": "Final oats", "item_count": 1, "use_count": 0, "is_archived": False},
]
RECIPES = [
    {"id": 21, "name": "Race bowl", "ingredient_count": 1, "yield_quantity": 2, "yield_unit": "serving", "use_count": 0, "is_archived": False, **nutrient(400, 40)},
    {"id": 22, "name": "Final bowl", "ingredient_count": 1, "yield_quantity": 2, "yield_unit": "serving", "use_count": 0, "is_archived": False, **nutrient(400, 40)},
]


def meal_preview(source_id: int, query: dict) -> dict:
    meal = query.get("target_meal", ["Breakfast"])[0]
    day = query.get("target_date", [DATE])[0]
    name = next(item["name"] for item in MEALS if item["id"] == source_id)
    return {
        "review_fingerprint": FP_MEAL, "template": {"id": source_id, "name": name},
        "target": {"date": day, "meal": meal}, "entry_count": 1,
        "entries": [{"food_name": f"{name} item", "serving": "1 bowl", **nutrient(310, 24)}],
        **nutrient(310, 24),
    }


def recipe_preview(source_id: int, query: dict) -> dict:
    portions = float(query.get("portions", ["1"])[0])
    meal = query.get("target_meal", ["Dinner"])[0]
    day = query.get("target_date", [DATE])[0]
    notes = query.get("notes", [""])[0]
    name = next(item["name"] for item in RECIPES if item["id"] == source_id)
    return {
        "review_fingerprint": FP_RECIPE, "recipe": {"id": source_id, "name": name},
        "target": {"date": day, "meal": meal}, "notes": notes,
        "plan": {
            "portions": portions, "yield_quantity": 2, "yield_unit": "serving",
            "portion_grams": 250 * portions,
            "ingredients": [{"food_name": f"{name} ingredient", "grams": 250 * portions, **nutrient(int(200 * portions), 20 * portions)}],
            **nutrient(int(200 * portions), 20 * portions),
        },
    }


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def launch_static_server():
    handler = lambda *args, **kwargs: QuietHandler(*args, directory=str(ROOT / "app"), **kwargs)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def fulfill(route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def release_refresh_failure(page, route, expected_path: str):
    """Release a held response and wait until the client handled its rejection."""
    with page.expect_request_finished(
        lambda request: urlparse(request.url).path == expected_path
    ):
        fulfill(route, {"detail": "synthetic refresh failure"}, 503)
    # Fetch rejection and its awaiting catch run as microtasks after the network
    # task. A zero-delay browser task proves they drained before the assertion.
    page.evaluate("() => new Promise(resolve => setTimeout(resolve, 0))")


def install_api_routes(page, state):
    def api_route(route):
        request = route.request
        parsed = urlparse(request.url)
        path, query = parsed.path, parse_qs(parsed.query)

        if path == "/api/auth/status":
            return fulfill(route, {"csrf_token": "synthetic-csrf", "user": {"username": "browser"}})
        if path == "/api/auth/login":
            return fulfill(route, {"ok": True, "username": "browser", "csrf_token": "synthetic-csrf"})
        if path == "/api/logout":
            return fulfill(route, {"ok": True})
        if path == "/api/status":
            if state.pop("expire_status", False):
                return fulfill(route, {"detail": "expired"}, 401)
            if state.pop("fail_status", False):
                return fulfill(route, {"detail": "synthetic status refresh failure"}, 503)
            day = query.get("date", [DATE])[0]
            context = state["diaries"].get(day)
            nutrition = context["summary"]["nutrition"] if context else nutrient(0, 0)
            return fulfill(route, {"today": day, "username": "browser", "nutrition": nutrition, "goals": {}, "trends": {}, "workouts": []})
        if path.startswith("/api/nutrition/") and path.endswith("/entries"):
            day = path.split("/")[3]
            context = state["diaries"].get(day)
            return fulfill(route, context["diary"] if context else {"date": day, "entries": [], "meals": {}, **nutrient(0, 0)})
        if path == "/api/meal-templates" and request.method == "GET":
            if state.pop("fail_meal_refresh", False):
                if state.pop("hold_meal_refresh_failure", False):
                    state["held_refresh_failures"].append(route)
                    return
                if state.pop("delay_meal_refresh_failure", False):
                    time.sleep(0.18)
                return fulfill(route, {"detail": "synthetic refresh failure"}, 503)
            return fulfill(route, {"templates": MEALS})
        if path == "/api/recipes" and request.method == "GET":
            if state.pop("fail_recipe_refresh", False):
                if state.pop("hold_recipe_refresh_failure", False):
                    state["held_refresh_failures"].append(route)
                    return
                if state.pop("delay_recipe_refresh_failure", False):
                    time.sleep(0.18)
                return fulfill(route, {"detail": "synthetic refresh failure"}, 503)
            return fulfill(route, {"recipes": RECIPES})
        if request.method == "PATCH" and path.startswith(
            ("/api/meal-templates/", "/api/recipes/")
        ):
            state["patches"].append((path, request.post_data or ""))
            return fulfill(route, {"ok": True})
        if path.startswith("/api/meal-templates/") and path.endswith("/preview"):
            source_id = int(path.split("/")[3])
            if state.pop("expire_meal_preview", False):
                return fulfill(route, {"detail": "expired"}, 401)
            if source_id == 11 and state.pop("delay_meal_11", False):
                time.sleep(0.18)
            return fulfill(route, meal_preview(source_id, query))
        if path.startswith("/api/recipes/") and path.endswith("/preview"):
            source_id = int(path.split("/")[3])
            if source_id == 21 and state.pop("delay_recipe_21", False):
                time.sleep(0.18)
            return fulfill(route, recipe_preview(source_id, query))
        if path.startswith("/api/meal-templates/") and path.endswith("/apply"):
            body = request.post_data or ""
            state["meal_posts"].append(body)
            if state.pop("drop_meal", False):
                # Model a commit whose response never reaches the client. Leaving
                # the intercepted request pending makes the production 15-second
                # owner, rather than an immediate synthetic network error, expose
                # Retry. The retry response below is the server-side replay.
                state["lost_routes"].append(route)
                return
            payload = json.loads(body)
            state["fail_meal_refresh"] = True
            context = diary_context(payload["target_date"], payload["target_meal"], 310, "Saved meal committed")
            state["diaries"][payload["target_date"]] = context
            result = {
                "added": 1, "ids": [901], "original_ids": [901], "duplicate": True,
                "target": {"date": payload["target_date"], "meal": payload["target_meal"]},
                "historical_reviewed_totals": nutrient(310, 24),
                "contexts": {payload["target_date"]: context},
            }
            if state.pop("hold_meal_success", False):
                state["held_meal_success"].append((route, result))
                return
            return fulfill(route, result)
        if path.startswith("/api/recipes/") and path.endswith("/log"):
            body = request.post_data or ""
            state["recipe_posts"].append(body)
            if state.pop("drop_recipe", False):
                state["lost_routes"].append(route)
                return
            payload = json.loads(body)
            context = diary_context(payload["target_date"], payload["meal"], 200, "Recipe committed")
            state["diaries"][payload["target_date"]] = context
            return fulfill(route, {
                "id": 902, "original_ids": [902], "duplicate": True,
                "target": {"date": payload["target_date"], "meal": payload["meal"]},
                "plan": {"totals": nutrient(200, 20)},
                "historical_reviewed_totals": nutrient(200, 20),
                "contexts": {payload["target_date"]: context},
            })
        # Supporting sections are intentionally empty synthetic reads. No request
        # is allowed to reach an application server or an external origin.
        if request.method == "GET":
            return fulfill(route, {})
        return fulfill(route, {"detail": "unexpected synthetic write"}, 418)

    page.route("**/api/**", api_route)


def sign_in(page, base):
    page.goto(base, wait_until="domcontentloaded")
    page.wait_for_selector("body.signed-in")
    page.click('[data-target="nutrition-panel"]')
    page.wait_for_selector('#nutrition-panel:not(.hidden)')
    page.wait_for_function("document.querySelectorAll('#saved-meals-list [data-meal-action=\"add\"]').length === 2")
    page.wait_for_function("document.querySelectorAll('#recipes-list [data-recipe-action=\"log\"]').length === 2")


def assert_layout(page, width, theme, zoom):
    page.evaluate("([theme, zoom]) => { document.documentElement.dataset.theme = theme; document.documentElement.style.zoom = zoom; }", [theme, str(zoom)])
    page.wait_for_timeout(40)
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), f"horizontal overflow at {width}px/{zoom}x"


def wait_for_bounded_uncertainty(page, retry_selector: str, started_at: float):
    """Prove Retry is hidden before, then reachable after, the 15s owner bound."""
    page.wait_for_timeout(14_000)
    assert page.locator(retry_selector).is_hidden(), "Retry appeared before the bounded uncertainty transition"
    page.wait_for_selector(f"{retry_selector}:not(.hidden)", state="visible", timeout=4_000)
    elapsed = time.monotonic() - started_at
    assert 14.5 <= elapsed <= 18.0, f"uncertain transition took {elapsed:.2f}s"


def exercise(page, width, theme, zoom):
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    state = {
        "meal_posts": [], "recipe_posts": [], "drop_meal": True,
        "drop_recipe": True, "delay_meal_11": True, "delay_recipe_21": True,
        "lost_routes": [], "held_meal_success": [], "held_refresh_failures": [],
        "diaries": {}, "patches": [],
    }
    install_api_routes(page, state)
    sign_in(page, f"http://127.0.0.1:{SERVER_PORT}/static/index.html")
    assert_layout(page, width, theme, zoom)

    # Saved-meal source race: meal 11's late preview must not replace meal 12.
    page.locator("details.saved-meals-card > summary").click()
    page.evaluate("""() => {
      document.querySelector('[data-meal-action="add"][data-id="11"]').click();
      setTimeout(() => document.querySelector('[data-meal-action="add"][data-id="12"]').click(), 10);
    }""")
    page.wait_for_function("document.querySelector('#apply-meal-preview').textContent.includes('Final oats')")
    assert "Race oats" not in page.locator("#apply-meal-preview").inner_text()
    assert page.locator("#apply-meal-confirm-btn").is_enabled(), "confirm requires acknowledged exact review"

    # Input invalidation is synchronous, before the replacement preview resolves.
    invalidated = page.evaluate("""() => {
      const input = document.querySelector('#apply-meal-date');
      input.value = '2026-09-13'; input.dispatchEvent(new Event('change', {bubbles:true}));
      return {disabled: document.querySelector('#apply-meal-confirm-btn').disabled,
              preview: document.querySelector('#apply-meal-preview').textContent};
    }""")
    assert invalidated == {"disabled": True, "preview": ""}
    page.wait_for_function("document.querySelector('#apply-meal-preview').textContent.includes('2026-09-13')")

    # Double Confirm owns one request. Submitted and uncertain states both block a
    # PWA replacement; reconnect never posts. Retry reuses exact serialized bytes.
    meal_started_at = time.monotonic()
    page.evaluate("""() => {
      window.__submittedReuseBlockers = null;
      setTimeout(() => { window.__submittedReuseBlockers = collectUpdateBlockers(); }, 15);
      const button = document.querySelector('#apply-meal-confirm-btn'); button.click(); button.click();
    }""")
    page.wait_for_function("window.__submittedReuseBlockers !== null")
    assert "operation:saved-meal-submitted" in page.evaluate("window.__submittedReuseBlockers")
    page.dispatch_event("#apply-meal-cancel-btn", "click")
    assert page.locator("#apply-meal-panel").is_visible()
    assert "Operation unresolved" in page.locator("#apply-meal-operation-status").inner_text()
    wait_for_bounded_uncertainty(page, "#apply-meal-retry-btn", meal_started_at)
    state["lost_routes"].pop(0).abort("connectionreset")
    assert len(state["meal_posts"]) == 1
    assert "operation:saved-meal-uncertain" in page.evaluate("collectUpdateBlockers()")
    page.locator("#apply-meal-cancel-btn").focus()
    page.keyboard.press("Enter")
    assert page.locator("#apply-meal-panel").is_visible()
    assert page.locator("#apply-meal-retry-btn").is_visible()
    page.evaluate("window.dispatchEvent(new Event('offline')); window.dispatchEvent(new Event('online'))")
    page.wait_for_timeout(80)
    assert len(state["meal_posts"]) == 1, "online/reconnect must not auto-send"
    state["hold_meal_success"] = True
    page.click("#apply-meal-retry-btn")
    page.wait_for_timeout(80)
    assert len(state["held_meal_success"]) == 1
    page.evaluate("""day => {
      const input = document.querySelector('#nutrition-date');
      input.value = day; input.dispatchEvent(new Event('change', {bubbles:true}));
    }""", NEWER_DATE)
    page.wait_for_function("day => document.querySelector('#nutrition-selected-heading').textContent === `Nutrition · ${day}`", arg=NEWER_DATE)
    route, result = state["held_meal_success"].pop()
    fulfill(route, result)
    page.wait_for_function("document.querySelector('#saved-meal-message').textContent.includes('refresh failed')")
    assert len(state["meal_posts"]) == 2 and state["meal_posts"][0] == state["meal_posts"][1]
    assert "Already added 1 item on 2026-09-13" in page.locator("#saved-meal-message").inner_text()
    assert "refresh failed" in page.locator("#saved-meal-message").inner_text()
    assert page.locator("#nutrition-date").input_value() == NEWER_DATE
    assert page.locator("#nutrition-selected-heading").inner_text() == f"Nutrition · {NEWER_DATE}"
    assert page.locator("#apply-meal-retry-btn").is_hidden()

    page.evaluate("""day => {
      const input = document.querySelector('#nutrition-date');
      input.value = day; input.dispatchEvent(new Event('change', {bubbles:true}));
    }""", OTHER_DATE)
    page.wait_for_function("document.querySelector('#nutrition-diary').textContent.includes('310 kcal')")
    assert page.locator("#nutrition-selected-heading").inner_text() == f"Nutrition · {OTHER_DATE}"
    assert "Saved meal committed" in page.locator("#nutrition-diary").inner_text()

    page.evaluate("""day => {
      const input = document.querySelector('#nutrition-date');
      input.value = day; input.dispatchEvent(new Event('change', {bubbles:true}));
    }""", DATE)
    page.wait_for_function("day => document.querySelector('#nutrition-selected-heading').textContent === `Nutrition · ${day}`", arg=DATE)

    # Recipe source race plus all-input signature invalidation.
    page.locator("details.recipes-card > summary").click()
    page.evaluate("""() => {
      document.querySelector('[data-recipe-action="log"][data-id="21"]').click();
      setTimeout(() => document.querySelector('[data-recipe-action="log"][data-id="22"]').click(), 10);
    }""")
    page.wait_for_function("document.querySelector('#recipe-log-preview').textContent.includes('Final bowl')")
    assert "Race bowl" not in page.locator("#recipe-log-preview").inner_text()
    for selector, value, event in [
        ("#recipe-log-portions", "1.5", "input"),
        ("#recipe-log-notes", "post workout", "input"),
        ("#recipe-log-meal", "Dinner", "change"),
        ("#recipe-log-date", OTHER_DATE, "change"),
    ]:
        result = page.evaluate("""([selector, value, event]) => {
          const input = document.querySelector(selector); input.value = value;
          input.dispatchEvent(new Event(event, {bubbles:true}));
          return [document.querySelector('#recipe-log-confirm-btn').disabled,
                  document.querySelector('#recipe-log-preview').textContent];
        }""", [selector, value, event])
        assert result == [True, ""]
        page.wait_for_function("document.querySelector('#recipe-log-confirm-btn').disabled === false")
    assert "300 kcal" in page.locator("#recipe-log-preview").inner_text()

    recipe_started_at = time.monotonic()
    page.evaluate("""() => {
      window.__submittedRecipeBlockers = null;
      setTimeout(() => { window.__submittedRecipeBlockers = collectUpdateBlockers(); }, 15);
      const button = document.querySelector('#recipe-log-confirm-btn'); button.click(); button.click();
    }""")
    page.wait_for_function("window.__submittedRecipeBlockers !== null")
    assert "operation:recipe-log-submitted" in page.evaluate("window.__submittedRecipeBlockers")
    page.locator("#recipe-log-cancel-btn").focus()
    page.keyboard.press("Enter")
    assert page.locator("#recipe-log-panel").is_visible()
    assert "Operation unresolved" in page.locator("#recipe-log-operation-status").inner_text()
    wait_for_bounded_uncertainty(page, "#recipe-log-retry-btn", recipe_started_at)
    state["lost_routes"].pop(0).abort("connectionreset")
    assert len(state["recipe_posts"]) == 1
    assert "operation:recipe-log-uncertain" in page.evaluate("collectUpdateBlockers()")
    page.dispatch_event("#recipe-log-cancel-btn", "click")
    assert page.locator("#recipe-log-panel").is_visible()
    assert page.locator("#recipe-log-retry-btn").is_visible()
    page.evaluate("window.dispatchEvent(new Event('online'))")
    page.wait_for_timeout(80)
    assert len(state["recipe_posts"]) == 1
    state["fail_status"] = True
    page.click("#recipe-log-retry-btn")
    page.wait_for_function("document.querySelector('#recipe-message').textContent.includes('refresh failed')")
    assert len(state["recipe_posts"]) == 2 and state["recipe_posts"][0] == state["recipe_posts"][1]
    recipe_payload = json.loads(state["recipe_posts"][1])
    assert recipe_payload["target_date"] == OTHER_DATE and recipe_payload["meal"] == "Dinner"
    assert recipe_payload["portions"] == 1.5 and recipe_payload["notes"] == "post workout"
    assert OTHER_DATE in page.locator("#recipe-message").inner_text()
    assert "refresh failed" in page.locator("#recipe-message").inner_text()
    assert page.locator("#nutrition-selected-heading").inner_text() == "Nutrition · 2026-09-12"
    page.evaluate("""day => {
      const input = document.querySelector('#nutrition-date');
      input.value = day; input.dispatchEvent(new Event('change', {bubbles:true}));
    }""", OTHER_DATE)
    page.wait_for_function("document.querySelector('#nutrition-diary').textContent.includes('200 kcal')")
    assert "Recipe committed" in page.locator("#nutrition-diary").inner_text()

    # Selected-date ownership is monotonic for eventless application setters:
    # A→B→A must supersede a delayed refresh failure even though the input's final
    # value matches its original value and no DOM change event is dispatched.
    page.click('[data-meal-action="add"][data-id="12"]')
    page.wait_for_function("document.querySelector('#apply-meal-confirm-btn').disabled === false")
    state["hold_meal_refresh_failure"] = True
    page.click("#apply-meal-confirm-btn")
    page.wait_for_function("document.querySelector('#saved-meal-message').textContent.includes('Already added')")
    page.wait_for_timeout(20)
    assert len(state["held_refresh_failures"]) == 1
    page.evaluate(
        "([b, a]) => { setSelectedDiaryDate(b); setSelectedDiaryDate(a); }",
        [DATE, OTHER_DATE],
    )
    release_refresh_failure(
        page, state["held_refresh_failures"].pop(), "/api/meal-templates"
    )
    assert "Already added" in page.locator("#saved-meal-message").inner_text()
    assert "refresh failed" not in page.locator("#saved-meal-message").inner_text()

    page.click('[data-recipe-action="log"][data-id="22"]')
    page.wait_for_function("document.querySelector('#recipe-log-confirm-btn').disabled === false")
    state["fail_recipe_refresh"] = True
    state["hold_recipe_refresh_failure"] = True
    page.click("#recipe-log-confirm-btn")
    page.wait_for_function("document.querySelector('#recipe-message').textContent.includes('Already logged')")
    page.wait_for_timeout(20)
    assert len(state["held_refresh_failures"]) == 1
    page.evaluate(
        "([b, a]) => { setSelectedDiaryDate(b); setSelectedDiaryDate(a); }",
        [DATE, OTHER_DATE],
    )
    release_refresh_failure(
        page, state["held_refresh_failures"].pop(), "/api/recipes"
    )
    assert "Already logged" in page.locator("#recipe-message").inner_text()
    assert "refresh failed" not in page.locator("#recipe-message").inner_text()

    # New non-reuse saved-meal and recipe actions own their status surfaces and
    # suppress an older post-commit refresh failure on that same surface.
    page.click('[data-meal-action="add"][data-id="11"]')
    page.wait_for_function("document.querySelector('#apply-meal-confirm-btn').disabled === false")
    state["hold_meal_refresh_failure"] = True
    page.click("#apply-meal-confirm-btn")
    page.wait_for_function("document.querySelector('#saved-meal-message').textContent.includes('Already added')")
    page.wait_for_timeout(20)
    assert len(state["held_refresh_failures"]) == 1
    page.click('[data-meal-action="archive"][data-id="12"]')
    page.wait_for_function("document.querySelector('#saved-meal-message').textContent.includes('Archived saved meal.')")
    release_refresh_failure(
        page, state["held_refresh_failures"].pop(), "/api/meal-templates"
    )
    assert "Archived saved meal." in page.locator("#saved-meal-message").inner_text()
    assert "refresh failed" not in page.locator("#saved-meal-message").inner_text()

    page.click('[data-recipe-action="log"][data-id="22"]')
    page.wait_for_function("document.querySelector('#recipe-log-confirm-btn').disabled === false")
    state["fail_recipe_refresh"] = True
    state["hold_recipe_refresh_failure"] = True
    page.click("#recipe-log-confirm-btn")
    page.wait_for_function("document.querySelector('#recipe-message').textContent.includes('Already logged')")
    page.wait_for_timeout(20)
    assert len(state["held_refresh_failures"]) == 1
    page.click('[data-recipe-action="archive"][data-id="21"]')
    page.wait_for_function("document.querySelector('#recipe-message').textContent.includes('Archived recipe.')")
    release_refresh_failure(
        page, state["held_refresh_failures"].pop(), "/api/recipes"
    )
    assert "Archived recipe." in page.locator("#recipe-message").inner_text()
    assert "refresh failed" not in page.locator("#recipe-message").inner_text()
    assert len(state["patches"]) == 2

    # A 401 during post-commit status refresh changes the auth generation and
    # invalidates both the operation UI and any later refresh-failure feedback.
    page.click('[data-meal-action="add"][data-id="12"]')
    page.wait_for_function("document.querySelector('#apply-meal-confirm-btn').disabled === false")
    state["delay_meal_refresh_failure"] = True
    state["expire_status"] = True
    page.click("#apply-meal-confirm-btn")
    page.wait_for_selector("#login-card:not(.hidden)")
    page.wait_for_timeout(250)
    assert page.locator("#apply-meal-panel").is_hidden()
    assert "refresh failed" not in page.locator("#saved-meal-message").inner_text()
    assert page.locator("#app-card").is_hidden()

    # A 401 preview expires the session; teardown clears review, operation, panel,
    # and rejects rendering after authentication generation changes.
    sign_in(page, f"http://127.0.0.1:{SERVER_PORT}/static/index.html")
    page.locator("details.saved-meals-card > summary").click()
    state["expire_meal_preview"] = True
    page.click('[data-meal-action="add"][data-id="12"]')
    page.wait_for_selector("#login-card:not(.hidden)")
    assert page.locator("#apply-meal-panel").is_hidden()
    assert page.locator("#apply-meal-preview").inner_text() == ""
    assert page.locator("#app-card").is_hidden()

    assert page_errors == [], f"uncaught browser errors: {page_errors}"

    return {
        "width": width, "theme": theme, "zoom": zoom,
        "meal_posts": len(state["meal_posts"]), "recipe_posts": len(state["recipe_posts"]),
    }


def main():
    global SERVER_PORT
    server, thread = launch_static_server()
    SERVER_PORT = server.server_port
    results = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                for width, theme, zoom in ((320, "dark", 2), (1024, "light", 1)):
                    context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=theme)
                    page = context.new_page()
                    page.set_default_timeout(8_000)
                    results.append(exercise(page, width, theme, zoom))
                    context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    print(json.dumps({"ok": True, "layouts": results}, sort_keys=True))


if __name__ == "__main__":
    main()
