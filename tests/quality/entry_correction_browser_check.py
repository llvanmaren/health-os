"""Six synthetic mobile flows against real correction functions; no network/data access."""

from __future__ import annotations

import mimetypes
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fastapi import HTTPException
from playwright.sync_api import sync_playwright

from app import entry_corrections as edits
from app.db_schema import SCHEMA

ROOT = Path(__file__).resolve().parents[2]


def _open_lunch(page, action_name):
    page.locator("#nutrition-hydration-status").wait_for(state="hidden")
    meal = page.locator('#nutrition-diary .meal-group[data-meal-key="Lunch"]')
    meal.locator(":scope > summary").wait_for()
    if not meal.evaluate("el => el.open"):
        meal.locator(":scope > summary").click()
    assert meal.evaluate("el => el.open")
    # S26/B19: Edit / Duplicate / Delete sit behind one overflow toggle per row.
    toggle = meal.get_by_role("button", name="Actions for Synthetic oats", exact=True)
    assert toggle.is_visible()
    if toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    assert toggle.get_attribute("aria-expanded") == "true"
    assert meal.get_by_role("button", name=action_name, exact=True).is_visible()


def exercise(browser, width, theme):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO nutrition_entries(date,meal,food_name,serving,calories,protein_g,notes) VALUES ('2026-09-08','Lunch','Synthetic oats','stored portion',100,10,'synthetic note')"
    )
    conn.execute("INSERT INTO nutrition_days(date,calories) VALUES ('2026-09-08',900)")
    conn.commit()
    context = browser.new_context(
        viewport={"width": width, "height": 844},
        color_scheme=theme,
        is_mobile=True,
        has_touch=True,
        service_workers="block",
    )
    writes = []
    expired = False
    errors = []

    def fulfill(route):
        url = urlparse(route.request.url)
        path = url.path
        if url.hostname != "correction.test":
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
        try:
            if path == "/api/auth/status":
                result = {"csrf_token": "synthetic", "user": {"username": "synthetic"}}
            elif path == "/api/status":
                day = parse_qs(url.query).get("date", ["2026-09-08"])[0]
                result = {
                    "today": day,
                    "nutrition": edits.date_context(conn, day)["summary"],
                    "goals": {},
                    "trends": {},
                    "workouts": [],
                }
            elif path.endswith("/entries"):
                result = edits.date_context(conn, path.split("/")[3])["diary"]
            elif path.endswith("/edit"):
                result = edits.entry_view(
                    edits.load_state(conn, int(path.split("/")[4]))
                )
            elif path.endswith("/correction-review"):
                result = edits.preview_change(
                    conn,
                    int(path.split("/")[4]),
                    edits.ChangeRequest.model_validate(route.request.post_data_json),
                )
            elif path.endswith("/correction"):
                body = route.request.post_data_json
                with conn:
                    result = edits.commit_change(
                        conn,
                        int(path.split("/")[4]),
                        edits.CommitChange.model_validate(body),
                    )
                writes.append(body)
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

    context.route("**/*", fulfill)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://correction.test/", wait_until="domcontentloaded")
    assert page.title()
    page.locator("#app-card:not(.hidden)").wait_for()
    page.locator("#app-hydration-status").wait_for(state="hidden")
    page.locator('[data-target="nutrition-panel"]').click()
    page.locator("#nutrition-hydration-status").wait_for(state="hidden")
    if not page.locator("#nutrition-day-picker").evaluate("el => el.open"):
        page.locator("#nutrition-day-picker > summary").click()
    page.locator("#nutrition-date").fill("2026-09-08")
    page.locator("#nutrition-date").dispatch_event("change")
    _open_lunch(page, "Edit logged entry Synthetic oats")
    page.get_by_role(
        "button", name="Edit logged entry Synthetic oats", exact=True
    ).click()
    page.locator("#entry-correction-modal:not(.hidden)").wait_for()
    assert page.locator('[role="dialog"]:not(.hidden)').count() == 1
    page.locator('.s6-source > summary').click()
    assert (
        "Only this diary entry changes"
        in page.locator("#entry-correction-modal").inner_text()
    )
    page.locator("#entry-correction-close").click()
    # S48 (declared re-point): choosing Edit closes the row's ⋯ menu, so the
    # sheet hands focus back to the row's "…" (Edit itself is hidden by then).
    assert page.get_by_role(
        "button", name="Actions for Synthetic oats", exact=True
    ).evaluate("(el)=>el===document.activeElement")
    assert writes == []
    _open_lunch(page, "Edit logged entry Synthetic oats")
    page.get_by_role(
        "button", name="Edit logged entry Synthetic oats", exact=True
    ).click()
    page.evaluate("document.documentElement.style.fontSize='20px'")
    page.locator("#entry-method").select_option("replace")
    page.locator("#entry-replacement-calories").fill("-1")
    page.locator("#entry-method").select_option("portion")
    page.locator("#entry-date").fill("2026-09-09")
    page.locator("#entry-quantity").fill("2")
    page.locator("#entry-correction-review").click()
    page.locator("#entry-correction-save:not([disabled])").wait_for()
    assert page.locator("#entry-correction-review").is_hidden()
    assert page.locator("#entry-correction-save").is_visible()
    page.locator("#entry-correction-message").scroll_into_view_if_needed()
    layout = page.evaluate("""() => {
      const sheet = document.querySelector('.entry-correction-sheet').getBoundingClientRect();
      const scroll = document.querySelector('.entry-correction-scroll').getBoundingClientRect();
      const message = document.querySelector('#entry-correction-message').getBoundingClientRect();
      const footer = document.querySelector('.entry-correction-actions').getBoundingClientRect();
      const fieldset = getComputedStyle(document.querySelector('#entry-correction-fields'));
      return {sheet, scroll, message, footer, border: fieldset.borderTopWidth};
    }""")
    assert layout["scroll"]["bottom"] <= layout["footer"]["top"] + 1
    assert layout["message"]["bottom"] <= layout["footer"]["top"] + 1
    assert layout["footer"]["bottom"] <= layout["sheet"]["bottom"] + 1
    assert layout["border"] == "0px"
    assert "200 kcal" in page.locator("#entry-correction-preview").inner_text()
    page.screenshot(path=f"/tmp/entry-correction-dialog-{width}-{theme}.png")
    page.set_viewport_size({"width": width, "height": 480})
    page.locator("#entry-correction-save").scroll_into_view_if_needed()
    box = page.locator("#entry-correction-save").bounding_box()
    assert (
        box
        and box["height"] >= 44
        and box["y"] >= 0
        and box["y"] + box["height"] <= 480
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#entry-correction-save").focus()
    page.keyboard.press("Tab")
    assert page.locator("#entry-correction-close").evaluate(
        "(el)=>el===document.activeElement"
    )
    page.evaluate(
        "Object.defineProperty(navigator,'onLine',{configurable:true,value:false}); window.dispatchEvent(new Event('offline'))"
    )
    save = page.locator("#entry-correction-save")
    assert save.get_attribute("aria-disabled") == "true"
    save.dispatch_event("click")
    assert writes == []
    page.evaluate(
        "Object.defineProperty(navigator,'onLine',{configurable:true,value:true}); window.dispatchEvent(new Event('online'))"
    )
    assert writes == []
    page.locator("#entry-correction-save").click()
    page.locator("#entry-correction-modal").wait_for(state="hidden")
    assert len(writes) == 1
    assert "900" in page.locator("#nutrition-dashboard").inner_text()
    page.set_viewport_size({"width": width, "height": 844})
    if not page.locator("#nutrition-day-picker").evaluate("el => el.open"):
        page.locator("#nutrition-day-picker > summary").click()
    page.locator("#nutrition-date").fill("2026-09-09")
    page.locator("#nutrition-date").dispatch_event("change")
    _open_lunch(page, "Delete Synthetic oats")
    page.get_by_role("button", name="Delete Synthetic oats", exact=True).click()
    # S53 (declared re-point): Delete opens in its confirm state — the client
    # runs the review itself, so there is no "Review changes" step to tap.
    assert page.locator("#entry-correction-review").is_hidden()
    assert page.locator("#entry-date").is_hidden()
    page.locator("#entry-correction-save:not([disabled])").click()
    page.locator("#entry-correction-modal").wait_for(state="hidden")
    diary_undo = page.locator("#nutrition-diary").get_by_role(
        "button", name="Undo deletion of Synthetic oats", exact=True
    )
    assert diary_undo.count() == 0
    recovery_undo = page.locator("#nutrition-entry-recovery").get_by_role(
        "button", name="Undo deletion of Synthetic oats", exact=True
    )
    assert recovery_undo.count() == 1
    # S53 (declared re-point): Undo is one tap; no sheet opens on success.
    recovery_undo.click()
    page.locator("#nutrition-entry-recovery .entry-recovery-action").wait_for(state="detached")
    assert page.locator("#entry-correction-modal").is_hidden()
    assert (
        conn.execute("SELECT calories FROM nutrition_entries WHERE id=1").fetchone()[0]
        == 200
    )
    page.screenshot(path=f"/tmp/entry-correction-{width}-{theme}.png")
    _open_lunch(page, "Edit logged entry Synthetic oats")
    page.get_by_role(
        "button", name="Edit logged entry Synthetic oats", exact=True
    ).click()
    expired = True
    page.locator("#entry-correction-review").click()
    page.locator("#login-card:not(.hidden)").wait_for()
    assert page.locator("#entry-notes").input_value() == ""
    assert page.locator("#entry-correction-preview").inner_text() == ""
    assert not errors, errors
    context.close()
    conn.close()


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        for width in (320, 390, 430):
            for theme in ("light", "dark"):
                exercise(browser, width, theme)
                print(f"PASS {width}px {theme}", flush=True)
        browser.close()
    print("6/6 correction mobile scenarios passed")


if __name__ == "__main__":
    main()
