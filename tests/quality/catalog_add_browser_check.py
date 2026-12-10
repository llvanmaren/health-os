"""Ordinary catalog Add, shipped UI plus real domain writes on synthetic SQLite.

All browser traffic is intercepted. No live server, credentials or health data.
Run: python tests/quality/catalog_add_browser_check.py
"""

from __future__ import annotations

import json
import mimetypes
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fastapi import HTTPException
from playwright.sync_api import sync_playwright

from app import foods, meal_batch
from app.db import _FOOD_ADDITIONS, _NUTRITION_ENTRY_ADDITIONS, _ensure_columns
from app.db_schema import SCHEMA
from app.nutrition_math import resolve_grams
from app.routers.nutrition_history import nutrition_entries_payload

ROOT = Path(__file__).resolve().parents[2]


class Scenario:
    def __init__(self, browser, width=430, theme="light"):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.execute("PRAGMA foreign_keys = ON")
        _ensure_columns(self.conn, "foods", _FOOD_ADDITIONS)
        _ensure_columns(self.conn, "nutrition_entries", _NUTRITION_ENTRY_ADDITIONS)
        with self.conn:
            self.food = foods.insert_food(
                self.conn,
                {
                    "name": "Synthetic catalog oats",
                    "source": "user",
                    "calories_kcal": 123,
                    "protein_g": 12,
                    "carbs_g": 23,
                    "fat_g": 4,
                    "fiber_g": 3,
                    "sugar_g": 2,
                    "saturated_fat_g": 1,
                    "sodium_mg": 45,
                    "serving_quantity_g": 40,
                    "serving_label": "test scoop",
                },
            )
        self.writes = []
        self.reads = []
        self.held = []
        self.hold_review = False
        self.hold_commit = False
        self.hold_before_commit = False
        self.held_before_commit = []
        self.drop_commit = False
        self.expired = False
        self.fail_legacy_once = False
        self.usda_cache_calls = 0
        self.errors = []
        self.context = browser.new_context(
            viewport={"width": width, "height": 932},
            color_scheme=theme,
            is_mobile=True,
            has_touch=True,
            service_workers="block",
        )
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto("http://catalog.test/", wait_until="domcontentloaded")
        self.page.locator("#app-card:not(.hidden)").wait_for()
        self.page.locator("#app-hydration-status").wait_for(state="hidden")
        self.page.locator('[data-target="nutrition-panel"]').click()
        self.page.locator("#nutrition-hydration-status").wait_for(state="hidden")

    def route(self, route):
        url = urlparse(route.request.url)
        path = url.path
        if url.hostname != "catalog.test":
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
        if self.expired:
            route.fulfill(status=401, json={"detail": "Synthetic expiry"})
            return
        try:
            if path == "/api/auth/status":
                result = {"csrf_token": "synthetic", "user": {"username": "synthetic"}}
            elif path == "/api/status":
                day = parse_qs(url.query).get("date", ["2026-01-15"])[0]
                self.reads.append(("summary", day))
                diary = nutrition_entries_payload(self.conn, day)
                result = {
                    "today": day,
                    "nutrition": diary["totals"],
                    "goals": {},
                    "trends": {},
                    "workouts": [],
                }
            elif path.endswith("/entries"):
                self.reads.append(("diary", path.split("/")[3]))
                result = nutrition_entries_payload(self.conn, path.split("/")[3])
            elif path == "/api/foods/search":
                result = {"foods": [foods.get_food(self.conn, self.food["id"])]}
            elif path == "/api/foods/usda/cache":
                self.usda_cache_calls += 1
                result = {"food": foods.get_food(self.conn, self.food["id"])}
            elif path.endswith("/batch-review"):
                result = meal_batch.review_batch(
                    self.conn,
                    path.split("/")[3],
                    meal_batch.BatchReview.model_validate(route.request.post_data_json),
                )
                if self.hold_review:
                    self.held.append((route, result))
                    return
            elif path.endswith(("/batch", "/log-food")):
                body = route.request.post_data_json
                self.writes.append((path, route.request.post_data))
                if path.endswith("/log-food") and self.fail_legacy_once:
                    self.fail_legacy_once = False
                    route.fulfill(
                        status=503, json={"detail": "Synthetic log unavailable"}
                    )
                    return
                if path.endswith("/batch") and self.hold_before_commit:
                    self.held_before_commit.append((route, path, body))
                    return
                with self.conn:
                    if path.endswith("/batch"):
                        result = meal_batch.commit_batch(
                            self.conn,
                            path.split("/")[3],
                            meal_batch.BatchCommit.model_validate(body),
                        )
                    else:
                        from app.main import serving_description

                        food = foods.get_food(self.conn, body["food_id"])
                        grams = resolve_grams(
                            body["quantity"],
                            body["unit"],
                            food.get("serving_quantity_g"),
                        )
                        entry = foods.log_food_entry(
                            self.conn,
                            entry_date=path.split("/")[3],
                            meal=body["meal"],
                            food=food,
                            grams=grams,
                            serving_desc=serving_description(
                                body["quantity"], body["unit"], grams, food
                            ),
                            notes=body["notes"],
                            quantity=body["quantity"],
                            unit=body["unit"],
                        )
                        result = {
                            "ok": True,
                            "id": entry,
                            "food": food,
                            "diary": nutrition_entries_payload(
                                self.conn, path.split("/")[3]
                            ),
                        }
                if self.drop_commit:
                    route.abort("failed")
                    return
                if self.hold_commit:
                    self.held.append((route, result))
                    return
            elif path == "/api/history":
                result = {"nutrition_days": [], "body_metrics": [], "workouts": []}
            else:
                route.fulfill(
                    status=503,
                    json={"detail": "Synthetic supporting section unavailable"},
                )
                return
            route.fulfill(json=result, headers={"Cache-Control": "no-store, private"})
        except HTTPException as error:
            route.fulfill(status=error.status_code, json={"detail": error.detail})

    def open(self):
        self.page.locator("#open-food-search").click()
        expected = foods.get_food(self.conn, self.food["id"])["review_fingerprint"]
        self.page.wait_for_function(
            "fingerprint => document.querySelector('#food-search-results').__foods?.[0]?.review_fingerprint === fingerprint",
            arg=expected,
        )
        self.page.locator("#food-search-results .food-result").first.click()
        self.page.locator("#review-add-button:not([disabled])").wait_for()
        # S46: Add is live before the server review returns; wait for its quote.
        self.page.locator("#review-totals", has_text="Reviewed portion").wait_for()

    def state(self):
        return {
            table: self.conn.execute("SELECT count(*) FROM " + table).fetchone()[0]
            for table in (
                "nutrition_entries",
                "nutrition_entry_portions",
                "nutrition_batch_operations",
            )
        } | {"usage": self.conn.execute("SELECT use_count FROM foods").fetchone()[0]}

    def release_before_commit(self):
        route, path, body = self.held_before_commit.pop()
        with self.conn:
            result = meal_batch.commit_batch(
                self.conn,
                path.split("/")[3],
                meal_batch.BatchCommit.model_validate(body),
            )
        route.fulfill(json=result)

    def close(self):
        assert not self.errors, self.errors
        self.context.close()
        self.conn.close()


def double_activation(browser):
    s = Scenario(browser)
    s.open()
    box = s.page.locator("#review-totals").bounding_box()
    assert box and box["y"] >= 0 and box["y"] + box["height"] <= 932, (
        "Default Add enabled before the authoritative preview is visible"
    )
    # S26/B10: Amount, Unit, Meal and Add all land above the fold at 430x932.
    for selector in ("#review-portion-controls", "#review-destination-controls",
                     "#review-commit-action"):
        box = s.page.locator(selector).bounding_box()
        assert box and box["y"] >= 0 and box["y"] + box["height"] <= 932, (selector, box)
    assert s.page.evaluate("document.activeElement.id") == "food-review-title"
    s.hold_commit = True
    s.page.evaluate(
        "document.querySelector('#confirm-food-review').click(); document.querySelector('#review-add-button').click()"
    )
    s.page.wait_for_timeout(200)
    observed = {"intents": len(s.writes), **s.state()}
    print("double activation persisted state:", json.dumps(observed), flush=True)
    assert s.page.locator("#review-message").evaluate(
        "e => !e.closest('[aria-busy=true]')"
    ), "Busy live status must not be deferred by a busy ancestor"
    assert observed == {
        "intents": 1,
        "nutrition_entries": 1,
        "nutrition_entry_portions": 1,
        "nutrition_batch_operations": 1,
        "usage": 1,
    }, observed
    assert s.writes[0][0].endswith("/batch")
    payload = json.loads(s.writes[0][1])
    entry = dict(s.conn.execute("SELECT * FROM nutrition_entries").fetchone())
    assert entry["meal"] == payload["meal"]
    assert entry["notes"] == payload["items"][0]["notes"]
    assert entry["food_id"] == payload["items"][0]["food_id"]
    assert entry["source"] == "user"
    assert str(entry["calories"]) in s.page.locator("#review-totals").inner_text()
    for route, result in s.held:
        route.fulfill(json=result)
    s.reads.clear()
    s.page.locator("#food-review-modal").wait_for(state="hidden")
    s.page.wait_for_timeout(200)
    selected_date = s.page.locator("#nutrition-date").input_value()
    from datetime import date, timedelta
    previous_date = str(date.fromisoformat(selected_date) - timedelta(days=1))
    diary_reads = [day for kind, day in s.reads if kind == "diary"]
    assert diary_reads.count(selected_date) == 1, s.reads
    assert diary_reads.count(previous_date) <= 1, s.reads
    assert set(diary_reads) <= {selected_date, previous_date}, s.reads
    # A queued late activation on the old control must not fall into legacy Add.
    s.page.evaluate("document.querySelector('#review-add-button').click()")
    s.page.wait_for_timeout(100)
    assert len(s.writes) == 1, "Dismissed catalog review accepted a late Add"
    s.close()


def retry_and_queue(browser):
    s = Scenario(browser)
    p = s.page
    # Build a separate two-item draft, then perform an ordinary Add.
    s.open()
    p.locator("#review-queue-button").click()
    p.locator("#food-search-results .food-result").first.click()
    p.locator("#review-queue-button").click()
    queue = p.evaluate("JSON.stringify(mealDraft)")
    p.locator("#food-search-results .food-result").first.click()
    p.locator("#review-add-button:not([disabled])").wait_for()
    p.locator("#review-date").fill("2026-01-17")
    p.locator("#review-meal").select_option("Dinner")
    assert p.locator("#review-notes-input").input_value() == ""
    assert p.locator("#review-notes-details").get_attribute("open") is None
    p.locator("#review-notes-details > summary").click()
    p.locator("#review-notes-input").wait_for(state="visible")
    p.locator("#review-notes-input").fill("Synthetic reviewed note")
    p.locator("#review-add-button:not([disabled])").wait_for()
    s.drop_commit = True
    p.locator("#review-add-button").click()
    p.wait_for_function(
        "document.querySelector('#review-message').textContent.includes('not confirmed')"
    )
    frozen = s.writes[0]
    assert "Reload" in p.locator("#review-message").inner_text()
    for selector in (
        "#review-quantity",
        "#review-unit",
        "#review-date",
        "#review-meal",
        "#review-notes-input",
        "#review-edit-food",
        "#review-queue-button",
    ):
        assert p.locator(selector).is_disabled(), selector
    with s.conn:
        s.conn.execute("DELETE FROM nutrition_entries")
        s.conn.execute("UPDATE foods SET calories_kcal=999")
    # Reconnect never submits; only an explicit Retry may resolve the operation.
    for online in (False, True):
        p.evaluate(
            "online => { Object.defineProperty(navigator, 'onLine', {configurable:true, value:online}); window.dispatchEvent(new Event(online ? 'online' : 'offline')); }",
            online,
        )
        p.wait_for_timeout(60)
        assert len(s.writes) == 1
    s.drop_commit = False
    p.locator("#review-add-button").press("Enter")
    p.locator("#food-review-modal").wait_for(state="hidden")
    assert s.writes[1] == frozen
    assert s.state()["nutrition_entries"] == 0, (
        "Replay must not resurrect deleted result"
    )
    assert s.state()["nutrition_batch_operations"] == 1
    assert p.evaluate("JSON.stringify(mealDraft)") == queue
    assert p.locator("#nutrition-date").input_value() == "2026-01-17"
    p.wait_for_function(
        "document.querySelector('#nutrition-diary-heading').textContent.includes('2026-01-17')"
    )
    assert ("summary", "2026-01-17") in s.reads and ("diary", "2026-01-17") in s.reads
    assert p.evaluate("document.activeElement.id") == "open-food-search"
    s.open()
    p.locator("#review-add-button").press("Space")
    p.locator("#food-review-modal").wait_for(state="hidden")
    assert (
        json.loads(s.writes[-1][1])["idempotency_key"]
        != json.loads(frozen[1])["idempotency_key"]
    )
    assert s.state()["nutrition_entries"] == 1
    assert s.state()["nutrition_batch_operations"] == 2
    assert p.evaluate("JSON.stringify(mealDraft)") == queue
    s.close()


def bounded_uncertainty(browser, commit_before_timeout):
    s = Scenario(browser)
    p = s.page
    p.clock.install(time="2026-09-14T12:00:00Z")
    p.clock.pause_at("2026-09-14T12:00:00Z")
    s.open()
    s.hold_commit = commit_before_timeout
    s.hold_before_commit = not commit_before_timeout
    p.locator("#review-add-button").click()
    p.wait_for_timeout(100)
    held = s.held if commit_before_timeout else s.held_before_commit
    assert len(held) == 1 and len(s.writes) == 1
    frozen = s.writes[0]

    p.clock.fast_forward(14_999)
    assert p.locator("#review-add-button").is_disabled()
    assert p.locator("#review-add-button").inner_text() == "Adding…"
    p.clock.fast_forward(1)
    p.wait_for_function(
        "document.querySelector('#review-message').textContent.toLowerCase().includes('not confirmed')"
    )
    assert not p.locator("#review-add-button").is_disabled()
    assert "Retry" in p.locator("#review-add-button").inner_text()

    p.evaluate(
        "Object.defineProperty(navigator, 'onLine', {configurable:true, value:false}); window.dispatchEvent(new Event('offline'))"
    )
    assert p.locator("#review-add-button").is_disabled()
    p.evaluate(
        "Object.defineProperty(navigator, 'onLine', {configurable:true, value:true}); window.dispatchEvent(new Event('online'))"
    )
    assert not p.locator("#review-add-button").is_disabled()
    assert len(s.writes) == 1, "Reconnect must not retry automatically"

    s.hold_commit = False
    s.hold_before_commit = False
    p.locator("#review-add-button").click()
    p.locator("#food-review-modal").wait_for(state="hidden")
    assert s.writes[1] == frozen
    assert s.state() == {
        "nutrition_entries": 1,
        "nutrition_entry_portions": 1,
        "nutrition_batch_operations": 1,
        "usage": 1,
    }

    if commit_before_timeout:
        route, result = s.held.pop()
        route.fulfill(json=result)
    else:
        s.release_before_commit()
    p.wait_for_timeout(100)
    assert p.locator("#food-review-modal").is_hidden()
    assert s.state()["nutrition_entries"] == 1
    s.close()


def preview_ownership(browser):
    s = Scenario(browser)
    s.open()
    p = s.page
    s.hold_review = True
    # S46: the review follows typing after a 350 ms pause, so each amount gets
    # its own review only once typing stops; Add stays live meanwhile.
    p.locator("#review-quantity").fill("2")
    p.wait_for_timeout(500)
    p.locator("#review-quantity").fill("3")
    p.wait_for_timeout(500)
    assert len(s.held) == 2
    assert p.locator("#review-add-button").is_enabled()
    route, latest = s.held.pop()
    route.fulfill(json=latest)
    p.locator("#review-totals", has_text="Reviewed portion").wait_for()
    shown = p.locator("#review-totals").inner_text()
    route, stale = s.held.pop()
    route.fulfill(json=stale)
    p.wait_for_timeout(80)
    assert p.locator("#review-totals").inner_text() == shown
    assert str(latest["entries"][0]["calories"]) in shown
    assert latest["entries"][0]["serving"] in shown
    # Closing owns invalidation; a response for a dismissed review cannot reopen it.
    p.locator("#review-quantity").fill("4")
    p.wait_for_timeout(500)
    p.locator("#close-food-review").click()
    route, stale = s.held.pop()
    route.fulfill(json=stale)
    p.wait_for_timeout(80)
    assert p.locator("#food-review-modal").is_hidden()
    assert not s.writes
    s.hold_review = False
    s.open()
    with s.conn:
        s.conn.execute("UPDATE foods SET serving_quantity_g=99")
    p.locator("#review-add-button").click()
    p.wait_for_function(
        "document.querySelector('#review-message').textContent.includes('changed')"
    )
    assert s.state()["nutrition_entries"] == 0
    assert p.locator("#review-add-button").is_disabled()
    s.close()


def responsive(browser, width, theme):
    s = Scenario(browser, width, theme)
    s.open()
    p = s.page
    for selector in ("#review-add-button",):
        p.locator(selector).scroll_into_view_if_needed()
        box = p.locator(selector).bounding_box()
        assert box and box["height"] >= 44 and box["x"] >= 0
    s.drop_commit = True
    p.locator("#review-add-button").click()
    p.wait_for_function(
        "document.querySelector('#review-message').textContent.includes('not confirmed')"
    )
    p.evaluate("document.documentElement.style.fontSize = '32px'")
    p.set_viewport_size({"width": width, "height": 480})
    assert p.locator('[role="dialog"]:visible').count() == 1
    assert p.locator("#review-message").get_attribute("role") == "status"
    for selector in ("#review-add-button",):
        p.locator(selector).scroll_into_view_if_needed()
        box = p.locator(selector).bounding_box()
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= width + 1, box
        assert box["height"] >= 44
    overflow = p.evaluate(
        """() => [...document.querySelectorAll('#food-review-modal input, #food-review-modal select, #food-review-modal button, #review-totals, #review-message')].filter(e=>e.getClientRects().length).filter(e=>{const r=e.getBoundingClientRect();return r.left<0 || r.right>innerWidth+1 || e.scrollWidth>e.clientWidth+1 || e.scrollHeight>e.clientHeight+1}).map(e=>({id:e.id, width:e.clientWidth, content:e.scrollWidth, height:e.clientHeight, contentHeight:e.scrollHeight, rect:e.getBoundingClientRect().toJSON()}))"""
    )
    assert not overflow, overflow
    # The shared modal focus trap wraps around the only enabled Retry controls.
    assert p.locator("#confirm-food-review").is_hidden()
    p.locator("#review-add-button").focus()
    p.keyboard.press("Tab")
    assert p.evaluate("document.activeElement.closest('#food-review-modal') !== null")
    p.locator("#review-add-button").scroll_into_view_if_needed()
    box = p.locator("#review-add-button").bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 481, box
    p.screenshot(path=f"/tmp/catalog-add-{width}-{theme}.png")
    s.drop_commit = False
    p.locator("#review-add-button").press("Enter")
    p.locator("#food-review-modal").wait_for(state="hidden")
    assert s.state()["nutrition_entries"] == 1
    s.close()


def serving_reopen(browser):
    s = Scenario(browser)
    with s.conn:
        s.conn.execute("UPDATE foods SET serving_quantity_g=NULL")
    s.open()
    # Playwright 1.62 is_disabled() reports False for OPTION despite its native
    # disabled property; assert the actual option state and exercise selection.
    assert s.page.locator('#review-unit option[value="serving"]').evaluate(
        "e => e.disabled"
    )
    s.page.locator("#close-food-review").click()
    with s.conn:
        s.conn.execute("UPDATE foods SET serving_quantity_g=40")
    s.open()
    assert not s.page.locator('#review-unit option[value="serving"]').evaluate(
        "e => e.disabled"
    )
    s.page.locator("#review-unit").select_option("g")
    s.page.locator("#review-unit").select_option("serving")
    s.page.locator("#review-add-button:not([disabled])").wait_for()
    s.close()


def auth_ownership(browser, phase):
    s = Scenario(browser)
    s.open()
    p = s.page
    p.locator("#review-queue-button").click()
    p.locator("#food-search-results .food-result").first.click()
    p.locator("#review-add-button:not([disabled])").wait_for()
    p.locator("#review-totals", has_text="Reviewed portion").wait_for()
    if phase == "review":
        s.hold_review = True
        p.locator("#review-quantity").fill("2")
    else:
        s.hold_commit = True
        p.locator("#review-add-button").click()
    p.wait_for_timeout(500)
    assert len(s.held) == 1
    s.expired = True
    p.evaluate("api('/api/status').catch(() => {})")
    p.locator("#login-card:not(.hidden)").wait_for()
    assert p.evaluate("catalogAdd === null && mealDraft.items.length === 0")
    cleared_diary = p.locator("#nutrition-diary").inner_text()
    for route, result in s.held:
        route.fulfill(json=result)
    p.wait_for_timeout(80)
    assert p.locator("#food-review-modal").is_hidden()
    assert p.locator("#review-totals").inner_text() == ""
    assert p.locator("#review-message").inner_text() == ""
    assert p.locator("#review-food-name").inner_text() == ""
    assert p.locator("#review-per100").inner_text() == ""
    assert p.locator("#nutrition-diary").inner_text() == cleared_diary
    assert p.locator("#nutrition-diary .food-entry").count() == 0
    assert "Synthetic" not in cleared_diary
    assert s.state()["nutrition_entries"] == (1 if phase == "commit" else 0)
    s.close()


def unsent_offline_and_validation(browser):
    s = Scenario(browser)
    s.open()
    p = s.page
    p.locator("#review-quantity").fill("0")
    assert p.locator("#review-add-button").is_disabled()
    assert not s.writes
    p.evaluate(
        "Object.defineProperty(navigator, 'onLine', {configurable:true, value:false}); window.dispatchEvent(new Event('offline'))"
    )
    p.locator("#review-quantity").fill("2")
    assert p.locator("#review-add-button").is_disabled()
    # S46: the review follows typing after a pause; offline it ends unsent,
    # on "Review again".
    p.locator("#review-refresh-catalog:not(.hidden)").wait_for()
    assert not s.writes
    p.evaluate(
        "Object.defineProperty(navigator, 'onLine', {configurable:true, value:true}); window.dispatchEvent(new Event('online'))"
    )
    # S46: back online a valid portion is addable at once (a tap reviews first).
    assert p.locator("#review-add-button").is_enabled()
    p.locator("#review-refresh-catalog").click()
    p.locator("#review-add-button:not([disabled])").wait_for()
    assert not s.writes
    p.locator("#close-food-review").click()
    assert s.state()["nutrition_entries"] == 0
    s.close()


def remote_retry_unchanged(browser):
    s = Scenario(browser)
    s.open()
    # S26/B10: Amount/Unit, then Meal/date, then the totals the Add quotes.
    assert s.page.locator("#review-totals").evaluate(
        "e => e.previousElementSibling.id === 'review-destination-controls'"
        " && e.previousElementSibling.previousElementSibling.id === 'review-portion-controls'"
        " && e.nextElementSibling.id === 'review-notes-details'"
    )
    s.page.locator("#close-food-review").click()
    candidate = {**s.food, "id": None, "source": "usda", "source_id": "123"}
    s.page.evaluate("food => openReview(food)", candidate)
    assert (
        s.page.locator("#review-totals").evaluate("e => e.nextElementSibling.id")
        == "review-message"
    )
    s.fail_legacy_once = True
    s.page.locator("#review-add-button").click()
    s.page.wait_for_function(
        "document.querySelector('#review-message').textContent.includes('not confirmed')"
    )
    assert s.usda_cache_calls == 1 and len(s.writes) == 1
    s.page.locator("#review-add-button").click()
    assert len(s.writes) == 1
    s.page.locator("#legacy-diary-new-intent").click()
    s.page.evaluate("food => openReview(food)", candidate)
    s.page.locator("#review-add-button").click()
    s.page.locator("#food-review-modal").wait_for(state="hidden")
    assert s.usda_cache_calls == 2 and len(s.writes) == 2
    assert all(path.endswith("/log-food") for path, _ in s.writes)
    assert s.state()["nutrition_entries"] == 1
    assert s.state()["nutrition_batch_operations"] == 0
    s.close()


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, timeout=5000)
        remote_retry_unchanged(browser)
        bounded_uncertainty(browser, commit_before_timeout=False)
        bounded_uncertainty(browser, commit_before_timeout=True)
        serving_reopen(browser)
        double_activation(browser)
        retry_and_queue(browser)
        preview_ownership(browser)
        unsent_offline_and_validation(browser)
        for phase in ("review", "commit"):
            auth_ownership(browser, phase)
        for width in (320, 390, 430):
            for theme in ("light", "dark"):
                responsive(browser, width, theme)
        browser.close()
    print("catalog Add browser regressions passed")


if __name__ == "__main__":
    main()
