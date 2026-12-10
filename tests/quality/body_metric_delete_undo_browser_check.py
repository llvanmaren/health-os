"""Six real-Chromium mobile checks for reviewed body deletion and Undo."""
from __future__ import annotations

import mimetypes
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.body_metric_corrections import (
    CommitCorrection,
    commit_correction,
    preview_correction,
)
from app.db_schema import SCHEMA


def body_rows(conn: sqlite3.Connection) -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT b.*, COALESCE(r.revision,0) revision FROM body_metrics b "
        "LEFT JOIN body_metric_revisions r ON r.metric_id=b.id ORDER BY date DESC,id DESC"
    )]


def exercise(browser, width: int, theme: str) -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO body_metrics(id,date,weight_kg,body_fat_pct,waist_cm,notes,created_at) "
        "VALUES(41,'2026-09-11',81.2,14.1,NULL,'','2026-09-11 08:09:10')"
    )
    conn.commit()
    context = browser.new_context(
        viewport={"width": width, "height": 844}, color_scheme=theme,
        is_mobile=True, has_touch=True, service_workers="block",
    )
    writes: list[str] = []
    requests: list[str] = []
    fail_next_correction = [True]
    held_corrections = []
    errors: list[str] = []

    def route_request(route):
        url = urlparse(route.request.url)
        path = url.path
        if path.startswith("/api/"):
            requests.append(path)
        if url.hostname != "body-delete.test":
            route.abort()
            return
        if not path.startswith("/api/"):
            file = ROOT / ("app/static/index.html" if path == "/" else "app" + path)
            if file.is_file() and file.resolve().is_relative_to(ROOT / "app/static"):
                route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file)[0] or "text/plain")
            else:
                route.fulfill(status=404, body="")
            return
        try:
            if path == "/api/auth/status":
                result = {"csrf_token": "synthetic", "user": {"username": "synthetic"}}
            elif path == "/api/status":
                result = {"today": "2026-09-11", "nutrition": {}, "goals": {}, "trends": {}, "workouts": []}
            elif path == "/api/history":
                result = {"nutrition_days": [], "body_metrics": body_rows(conn), "workouts": []}
            elif path.endswith("/delete-review"):
                result = preview_correction(conn, int(path.split("/")[3]), "delete")
            elif path.endswith("/restore-review"):
                result = preview_correction(conn, int(path.split("/")[3]), "restore")
            elif path.endswith("/correction"):
                frozen = route.request.post_data or ""
                writes.append(frozen)
                if fail_next_correction[0]:
                    fail_next_correction[0] = False
                    held_corrections.append(route)
                    return
                result = commit_correction(conn, int(path.split("/")[3]), CommitCorrection.model_validate_json(frozen))
            else:
                route.fulfill(status=503, json={"detail": "synthetic supporting section unavailable"})
                return
            route.fulfill(json=result, headers={"Cache-Control": "no-store, private"})
        except HTTPException as error:
            route.fulfill(status=error.status_code, json={"detail": error.detail})
        except Exception as error:  # noqa: BLE001 - preserve callback failures for assertion
            errors.append(f"{path}: {error!r}")
            route.fulfill(status=500, json={"detail": "synthetic route failure"})

    context.route("**/*", route_request)
    page = context.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("https://body-delete.test/", wait_until="domcontentloaded")
    page.locator("#app-card:not(.hidden)").wait_for()
    page.locator("#app-hydration-status").wait_for(state="hidden")
    page.locator('[data-target="trends-panel"]').click()
    page.wait_for_timeout(500)
    assert "/api/history" in requests, requests
    assert not errors, errors
    body_entry = page.locator("#body-metric-entry")
    assert not body_entry.evaluate("el => el.open")
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    assert not body_entry.evaluate("el => el.open")
    opener = page.locator('#history-lists [data-action="delete-body"][data-id="41"]')
    opener.locator('xpath=ancestor::details[1]/summary').click()
    assert opener.count() == 1, {
        "requests": requests,
        "errors": errors,
        "history": page.locator("#body-history").inner_text(),
        "html": page.locator("#body-history").inner_html(),
    }
    opener.wait_for()

    page.evaluate("scrollTo(0, document.body.scrollHeight)")
    original_scroll = page.evaluate("scrollY")
    opener.click()
    page.locator("#body-delete-review:not(.hidden)").wait_for()
    text = page.locator("#body-delete-review").inner_text()
    for expected in ("Fri 11 Sept", "81.2 kg", "14.1%", "Waist", "Notes", "Not recorded", "Only this body measurement will be deleted. Trends may change."):
        assert expected in text
    assert writes == []
    page.keyboard.press("Escape")
    assert opener.evaluate("el => el === document.activeElement")
    assert page.evaluate("scrollY") == original_scroll
    assert writes == []

    opener.click()
    page.locator("#body-delete-review:not(.hidden)").wait_for()
    page.locator("#body-delete-cancel").focus()
    page.keyboard.press("Shift+Tab")
    assert page.locator("#body-delete-confirm").evaluate("el => el === document.activeElement"), page.evaluate(
        "({id: document.activeElement?.id, tag: document.activeElement?.tagName})"
    )
    page.evaluate("Object.defineProperty(navigator,'onLine',{configurable:true,value:false}); dispatchEvent(new Event('offline'))")
    assert page.locator("#body-delete-confirm").get_attribute("aria-disabled") == "true"
    page.locator("#body-delete-confirm").dispatch_event("click")
    assert writes == []
    page.evaluate("Object.defineProperty(navigator,'onLine',{configurable:true,value:true}); dispatchEvent(new Event('online'))")
    assert writes == []

    page.locator("#body-delete-confirm").click()
    page.wait_for_function("() => document.activeElement?.id === 'body-delete-review-message'")
    page.keyboard.press("Tab")
    assert page.locator("#body-delete-review-message").evaluate("el => el === document.activeElement")
    assert len(held_corrections) == 1
    held_corrections.pop().fulfill(status=503, json={"detail": "synthetic dropped result"})
    assert len(writes) == 1, {
        "requests": requests,
        "errors": errors,
        "message": page.locator("#body-delete-review-message").inner_text(),
        "retry_hidden": page.locator("#body-delete-retry").get_attribute("hidden"),
        "confirm_disabled": page.locator("#body-delete-confirm").is_disabled(),
    }
    page.locator("#body-delete-retry:not([hidden])").wait_for()
    first_body = writes[0]
    page.locator("#body-delete-retry").click()
    page.locator("#body-delete-review").wait_for(state="hidden")
    assert writes == [first_body, first_body]
    page.locator("#body-undo-region:not(.hidden)").wait_for()
    assert body_entry.evaluate("el => el.open")
    assert page.locator("#body-undo").evaluate("el => el === document.activeElement")
    assert "10 minutes" in page.locator("#body-correction-status").inner_text()
    assert conn.execute("SELECT 1 FROM body_metrics WHERE id=41").fetchone() is None

    page.locator("#body-undo").click()
    page.locator("#body-undo-region").wait_for(state="hidden")
    assert page.locator("#body-history-heading").evaluate("el => el === document.activeElement")
    restored = conn.execute(
        "SELECT date,weight_kg,body_fat_pct,waist_cm,notes,created_at FROM body_metrics WHERE id=41"
    ).fetchone()
    assert restored is not None
    assert tuple(restored) == (
        "2026-09-11", 81.2, 14.1, None, "", "2026-09-11 08:09:10"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    context.close()
    conn.close()


def held_transport(browser) -> None:
    """v102 prerequisite repair: the 15-second deadline never aborts the request."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO body_metrics(id,date,weight_kg,body_fat_pct,waist_cm,notes,created_at) "
        "VALUES(41,'2026-09-11',81.2,14.1,NULL,'','2026-09-11 08:09:10')"
    )
    conn.commit()
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, service_workers="block",
    )
    writes: list[str] = []
    held = []
    errors: list[str] = []
    failed: list[str] = []

    def commit(route) -> None:
        try:
            frozen = CommitCorrection.model_validate_json(route.request.post_data or "")
            route.fulfill(json=commit_correction(conn, 41, frozen), headers={"Cache-Control": "no-store, private"})
        except HTTPException as error:
            route.fulfill(status=error.status_code, json={"detail": error.detail})

    def route_request(route):
        url = urlparse(route.request.url)
        path = url.path
        if url.hostname != "body-delete.test":
            route.abort()
            return
        if not path.startswith("/api/"):
            file = ROOT / ("app/static/index.html" if path == "/" else "app" + path)
            if file.is_file() and file.resolve().is_relative_to(ROOT / "app/static"):
                route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file)[0] or "text/plain")
            else:
                route.fulfill(status=404, body="")
            return
        if path == "/api/auth/status":
            result = {"csrf_token": "synthetic", "user": {"username": "synthetic"}}
        elif path == "/api/status":
            result = {"today": "2026-09-11", "nutrition": {}, "goals": {}, "trends": {}, "workouts": []}
        elif path == "/api/history":
            result = {"nutrition_days": [], "body_metrics": body_rows(conn), "workouts": []}
        elif path.endswith("/delete-review"):
            result = preview_correction(conn, 41, "delete")
        elif path.endswith("/correction"):
            writes.append(route.request.post_data or "")
            held.append(route)
            return
        else:
            route.fulfill(status=503, json={"detail": "synthetic supporting section unavailable"})
            return
        route.fulfill(json=result, headers={"Cache-Control": "no-store, private"})

    def wait_held(page, count: int) -> None:
        for _ in range(250):
            if len(held) >= count:
                return
            page.wait_for_timeout(20)
        raise AssertionError(f"expected {count} held body corrections, saw {len(held)}")

    context.route("**/*", route_request)
    page = context.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("requestfailed", lambda request: failed.append(request.url) if "/correction" in request.url else None)
    page.goto("https://body-delete.test/", wait_until="domcontentloaded")
    page.locator("#app-card:not(.hidden)").wait_for()
    page.locator("#app-hydration-status").wait_for(state="hidden")
    page.locator('[data-target="trends-panel"]').click()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    page.locator('#history-lists [data-action="delete-body"][data-id="41"]').locator('xpath=ancestor::details[1]/summary').click()
    page.locator('#history-lists [data-action="delete-body"][data-id="41"]').click()
    page.locator("#body-delete-review:not(.hidden)").wait_for()
    page.locator("#body-delete-confirm").click()
    wait_held(page, 1)
    page.wait_for_timeout(15500)
    assert failed == [], "the body deadline must not abort the real request"
    page.locator("#body-delete-retry:not([hidden])").wait_for()
    commit(held.pop())
    page.wait_for_timeout(300)
    assert page.locator("#body-delete-review:not(.hidden)").count() == 1, "late completion is inert"
    assert conn.execute("SELECT 1 FROM body_metrics WHERE id=41").fetchone() is None
    page.locator("#body-delete-retry").click()
    wait_held(page, 1)
    commit(held.pop())
    page.locator("#body-delete-review").wait_for(state="hidden")
    page.locator("#body-undo-region:not(.hidden)").wait_for()
    assert conn.execute("SELECT COUNT(*) FROM body_metric_correction_operations").fetchone()[0] == 1
    assert len(writes) == 2 and writes[0] == writes[1]
    assert failed == [] and not errors, (failed, errors)
    context.close()
    conn.close()


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        for width in (320, 390, 430):
            for theme in ("light", "dark"):
                exercise(browser, width, theme)
                print(f"PASS {width}px {theme}", flush=True)
        held_transport(browser)
        print("PASS held transport: pending past 15 seconds; late completion inert", flush=True)
        browser.close()
    print("6/6 body delete/Undo mobile scenarios and 1/1 held-transport scenario passed")


if __name__ == "__main__":
    main()
