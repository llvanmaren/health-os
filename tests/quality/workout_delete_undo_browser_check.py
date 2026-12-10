"""Real-Chromium mobile checks for reviewed workout-session deletion and Undo.

Six light/dark cells at 320/390/430px, plus two real held-transport scenarios
that keep the correction request pending past the 15-second presentation
deadline and prove late completion is guarded.
"""
from __future__ import annotations

import mimetypes
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.db_schema import SCHEMA  # noqa: E402
from app.workout_corrections import (  # noqa: E402
    CommitWorkoutCorrection,
    commit_correction,
    preview_correction,
)

HELD_MS = 15500
COLUMNS = {
    "workouts": ("id", "id", "date", "title", "notes", "created_at"),
    "workout_sets": ("workout_id", "id", "workout_id", "exercise", "set_index", "reps", "weight_kg", "rpe", "notes"),
}
VISIBLE = "el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.top >= 0 && r.bottom <= innerHeight; }"
FOCUSED = "el => el === document.activeElement"


def seeded() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO workouts(id,date,title,notes,created_at) "
        "VALUES (51,'2026-09-12','Upper <A>','synthetic session','2026-09-12 06:07:08')"
    )
    conn.executemany(
        "INSERT INTO workout_sets(id,workout_id,exercise,set_index,reps,weight_kg,rpe,notes) VALUES (?,?,?,?,?,?,?,?)",
        [
            (903, 51, "Bench Press", 1, 5, 72.5, 8.0, ""),
            (904, 51, "Bench Press", 2, 0, 0.0, None, "failed rep"),
            (905, 51, "Pull-up", 1, 8, None, 0.0, ""),
        ],
    )
    conn.execute(
        "INSERT INTO workouts(id,date,title,notes,created_at) VALUES (52,'2026-09-10','Legs','','2026-09-10 06:00:00')"
    )
    conn.commit()
    return conn


def exact(conn: sqlite3.Connection) -> list[list[tuple]]:
    rows = []
    for table, (key, *columns) in COLUMNS.items():
        select = ", ".join(f"typeof({column}), {column}" for column in columns)
        rows.append([tuple(row) for row in conn.execute(
            f"SELECT {select} FROM {table} WHERE {key}=51 ORDER BY id"  # nosec B608 - fixed test columns
        )])
    return rows


def receipts(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM workout_correction_operations").fetchone()[0]


class Shell:
    def __init__(self, browser, width: int = 390, theme: str = "light") -> None:
        self.conn = seeded()
        self.original = exact(self.conn)
        self.writes: list[str] = []
        self.held: list = []
        self.hold = 0
        self.errors: list[str] = []
        self.failed: list[str] = []
        self.context = browser.new_context(
            viewport={"width": width, "height": 844}, color_scheme=theme,
            is_mobile=True, has_touch=True, service_workers="block",
        )
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("requestfailed", lambda request: self.failed.append(request.url) if "/correction" in request.url else None)
        self.page.goto("https://workout-delete.test/", wait_until="domcontentloaded")
        self.page.locator("#app-card:not(.hidden)").wait_for()
        self.page.locator("#app-hydration-status").wait_for(state="hidden")

    def commit(self, route) -> None:
        workout_id = int(urlparse(route.request.url).path.split("/")[3])
        try:
            payload = CommitWorkoutCorrection.model_validate_json(route.request.post_data or "")
            route.fulfill(json=commit_correction(self.conn, workout_id, payload), headers={"Cache-Control": "no-store, private"})
        except HTTPException as error:
            route.fulfill(status=error.status_code, json={"detail": error.detail})

    def wait_held(self, count: int) -> None:
        for _ in range(250):
            if len(self.held) >= count:
                return
            self.page.wait_for_timeout(20)
        raise AssertionError(f"expected {count} held correction requests, saw {len(self.held)}")

    def route(self, route) -> None:
        url = urlparse(route.request.url)
        path = url.path
        if url.hostname != "workout-delete.test":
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
                result = {"today": "2026-09-12", "nutrition": {}, "goals": {}, "trends": {}, "workouts": []}
            elif path == "/api/history":
                workouts = [dict(row) for row in self.conn.execute(
                    "SELECT w.id, w.date, w.title, w.notes, w.created_at, COUNT(s.id) AS set_count "
                    "FROM workouts w LEFT JOIN workout_sets s ON s.workout_id=w.id "
                    "GROUP BY w.id ORDER BY w.date DESC, w.id DESC"
                )]
                result = {"nutrition_days": [], "body_metrics": [], "workouts": workouts}
            elif path == "/api/workout-templates":
                result = {"templates": []}
            elif path == "/api/exercises":
                result = {"exercises": []}
            elif path.endswith("/delete-review"):
                result = preview_correction(self.conn, int(path.split("/")[3]), "delete")
            elif path.endswith("/restore-review"):
                result = preview_correction(self.conn, int(path.split("/")[3]), "restore")
            elif path.endswith("/correction"):
                self.writes.append(route.request.post_data or "")
                if self.hold:
                    self.hold -= 1
                    self.held.append(route)
                else:
                    self.commit(route)
                return
            else:
                route.fulfill(status=503, json={"detail": "synthetic supporting section unavailable"})
                return
            route.fulfill(json=result, headers={"Cache-Control": "no-store, private"})
        except HTTPException as error:
            route.fulfill(status=error.status_code, json={"detail": error.detail})
        except Exception as error:  # noqa: BLE001 - preserve callback failures for assertion
            self.errors.append(f"{path}: {error!r}")
            route.fulfill(status=500, json={"detail": "synthetic route failure"})

    def close(self) -> None:
        assert not self.errors, self.errors
        self.context.close()
        self.conn.close()


def cell(browser, width: int, theme: str) -> None:
    shell = Shell(browser, width, theme)
    page = shell.page
    page.locator('[data-target="workouts-panel"]').click()
    opener = page.locator('#workout-history [data-action="delete-workout"][data-id="51"]')
    page.locator('#workout-history details[data-id="51"] summary').click()
    opener.wait_for()
    review = page.locator("#workout-delete-review")

    opener.click()
    page.locator("#workout-delete-review:not(.hidden)").wait_for()
    text = review.inner_text()
    for expected in (
        "Sat 12 Sept", "Upper <A>", "synthetic session",
        "Bench Press · set 1 · 5 reps · 72.5 kg · RPE 8",
        "Bench Press · set 2 · 0 reps · 0 kg · failed rep",
        "Pull-up · set 1 · 8 reps · no weight · RPE 0",
        "Only this workout session and its sets will be deleted.",
    ):
        assert expected in text, (expected, text)
    assert page.locator("#workout-delete-cancel").evaluate(FOCUSED)
    page.keyboard.press("Escape")
    review.wait_for(state="hidden")
    assert opener.evaluate(FOCUSED)
    opener.click()
    page.locator("#workout-delete-review:not(.hidden)").wait_for()
    page.locator("#workout-delete-cancel").click()
    review.wait_for(state="hidden")
    assert shell.writes == [], "Cancel and Escape create no hidden writes"

    opener.click()
    page.locator("#workout-delete-review:not(.hidden)").wait_for()
    page.keyboard.press("Shift+Tab")
    assert page.locator("#workout-delete-confirm").evaluate(FOCUSED)
    page.keyboard.press("Tab")
    assert page.locator("#workout-delete-cancel").evaluate(FOCUSED), "focus stays inside the review"
    page.evaluate("Object.defineProperty(navigator,'onLine',{configurable:true,value:false}); dispatchEvent(new Event('offline'))")
    page.locator("#workout-delete-confirm").dispatch_event("click")
    page.evaluate("Object.defineProperty(navigator,'onLine',{configurable:true,value:true}); dispatchEvent(new Event('online'))")
    assert shell.writes == [], "offline and reconnect create no hidden writes"

    shell.hold = 1
    page.locator("#workout-delete-confirm").click()
    page.wait_for_function("() => document.activeElement?.id === 'workout-delete-review-message'")
    shell.wait_held(1)
    shell.held.pop().fulfill(status=503, json={"detail": "synthetic dropped result"})
    page.wait_for_function("() => document.activeElement?.id === 'workout-delete-retry'")
    assert exact(shell.conn) == shell.original, "an uncertain response wrote nothing locally"
    page.locator("#workout-delete-retry").click()
    review.wait_for(state="hidden")
    assert len(shell.writes) == 2 and shell.writes[0] == shell.writes[1], "retry reuses the exact frozen body"
    page.locator("#workout-undo-region:not(.hidden)").wait_for()
    undo = page.locator("#workout-undo")
    assert undo.evaluate(FOCUSED) and undo.evaluate(VISIBLE)
    assert "10 minutes" in page.locator("#workout-correction-status").inner_text()
    assert exact(shell.conn) == [[], []]

    undo.click()
    page.locator("#workout-undo-region").wait_for(state="hidden")
    assert page.locator("#workout-history").evaluate(FOCUSED)
    assert exact(shell.conn) == shell.original, "Undo restores exact parent and ordered set rows"
    assert receipts(shell.conn) == 2
    page.locator('#workout-history details[data-id="51"] summary').wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    shell.close()


def held_transport(browser, *, retry_before_late_result: bool) -> None:
    shell = Shell(browser)
    page = shell.page
    page.locator('[data-target="trends-panel"]').click()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    opener = page.locator('#history-lists [data-action="delete-workout"][data-id="51"]')
    opener.wait_for()
    opener.click()
    page.locator("#workout-delete-review:not(.hidden)").wait_for()
    shell.hold = 2
    page.locator("#workout-delete-confirm").click()
    shell.wait_held(1)
    page.wait_for_timeout(HELD_MS)
    assert shell.failed == [], "the 15-second deadline must not abort the real request"
    page.locator("#workout-delete-retry:not([hidden])").wait_for()
    assert "not confirmed" in page.locator("#workout-delete-review-message").inner_text()
    original = shell.held.pop(0)

    if retry_before_late_result:
        page.locator("#workout-delete-retry").click()
        shell.wait_held(1)
        shell.commit(original)
        page.wait_for_timeout(300)
        assert page.locator("#workout-delete-review:not(.hidden)").count() == 1, "replaced late result is inert"
        assert page.locator("#workout-undo-region.hidden").count() == 1
        assert exact(shell.conn) == [[], []] and receipts(shell.conn) == 1
        shell.commit(shell.held.pop(0))
    else:
        shell.commit(original)

    page.locator("#workout-delete-review").wait_for(state="hidden")
    page.locator("#workout-undo-region:not(.hidden)").wait_for()
    undo = page.locator("#workout-undo")
    assert undo.evaluate(FOCUSED) and undo.evaluate(VISIBLE)
    assert page.evaluate("document.querySelector('#workout-undo-region').nextElementSibling?.id") == "history-lists"
    assert receipts(shell.conn) == 1 and len(set(shell.writes)) == 1
    assert shell.failed == []
    shell.close()


def expiry_during_restore(browser) -> None:
    shell = Shell(browser)
    page = shell.page
    now = datetime.now(timezone.utc)
    page.clock.install(time=now)
    page.clock.pause_at(now + timedelta(seconds=1))
    page.locator('[data-target="trends-panel"]').click()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    page.locator('#history-lists [data-action="delete-workout"][data-id="51"]').click()
    page.locator("#workout-delete-confirm").click()
    page.locator("#workout-undo-region:not(.hidden)").wait_for()
    # Another deletion must not replace the sole active Undo capability.
    page.locator('#history-lists [data-action="delete-workout"][data-id="52"]').click()
    assert page.locator("#workout-delete-review").is_hidden()
    assert len(shell.writes) == 1
    # Hold page-side restore delivery, not just the transport response. History
    # refresh is separately gated so it cannot supply the completion/focus proof.
    page.evaluate("""() => {
        const fetch = window.fetch.bind(window);
        const gate = window.workoutRestoreGate = { arrived: false, holdHistory: false, historyArrived: 0 };
        const restored = new Promise(resolve => { gate.release = resolve; });
        window.fetch = async (...args) => {
            const response = await fetch(...args);
            const path = new URL(typeof args[0] === 'string' ? args[0] : args[0].url, location.href).pathname;
            if (path === '/api/workouts/51/correction' && JSON.parse(args[1]?.body || '{}').action === 'restore') {
                gate.arrived = true;
                document.documentElement.dataset.workoutRestoreArrived = '';
                await restored;
            } else if (gate.holdHistory && path === '/api/history') {
                gate.historyArrived += 1;
                document.documentElement.dataset.workoutHistoryHeld = '';
                await new Promise(() => {});
            }
            return response;
        };
    }""")
    shell.hold = 1
    page.locator("#workout-undo").click()
    shell.wait_held(1)
    route = shell.held.pop()
    result = commit_correction(shell.conn, 51, CommitWorkoutCorrection.model_validate_json(route.request.post_data))
    page.clock.run_for(14999)
    assert page.locator("#workout-undo-retry").is_hidden()
    page.clock.run_for(1)
    assert page.locator("#workout-undo-retry").is_visible()
    page.clock.run_for(600000)
    assert "remains deleted" not in page.locator("#workout-correction-status").inner_text()
    assert page.locator("#workout-undo-retry").is_visible()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    page.locator('[data-target="overview-panel"]').click()
    assert not page.locator("#workout-undo-region").evaluate("el => el.classList.contains('hidden')")
    page.evaluate("workoutRestoreGate.holdHistory = true")
    route.fulfill(json=result)
    page.locator("html[data-workout-restore-arrived]").wait_for(state="attached")
    # The old visual wait succeeds while application of restore is still gated.
    page.locator("#workout-undo-region").wait_for(state="hidden")
    assert not page.locator("#workout-undo-region").evaluate("el => el.classList.contains('hidden')")
    assert not page.locator("#history-lists").evaluate(FOCUSED)
    assert exact(shell.conn) == shell.original, "server commit alone is not client completion"
    page.evaluate("workoutRestoreGate.release()")
    page.locator("#workout-undo-region.hidden").wait_for(state="attached", timeout=5000)
    assert page.locator("#history-lists").evaluate(FOCUSED)
    assert page.locator("#history-lists").is_visible()
    assert page.locator("#trends-panel").is_visible()
    assert page.locator(".trend-disclosure:has(#history-lists)").evaluate("el => el.open")
    assert exact(shell.conn) == shell.original
    page.locator("html[data-workout-history-held]").wait_for(state="attached")
    assert page.locator("#history-lists").evaluate(FOCUSED), "history refresh remains pending"
    shell.close()


def teardown_late_result(browser, event: str) -> None:
    shell = Shell(browser)
    page = shell.page
    page.locator('[data-target="workouts-panel"]').click()
    page.locator('#workout-history details[data-id="51"] summary').click()
    page.locator('#workout-history [data-action="delete-workout"][data-id="51"]').click()
    shell.hold = 1
    page.locator("#workout-delete-confirm").click()
    shell.wait_held(1)
    if event == "pagehide":
        page.evaluate("dispatchEvent(new Event('pagehide'))")
    else:
        page.evaluate("showLogin('Synthetic auth transition')")
    shell.commit(shell.held.pop())
    page.wait_for_timeout(100)
    assert len(shell.writes) == 1
    assert page.locator("#workout-delete-review-fields").inner_text() == ""
    assert page.locator("#workout-delete-review-sets").inner_text() == ""
    assert page.locator("#workout-undo-region").is_hidden()
    assert page.locator("#workout-delete-review").is_hidden()
    shell.close()


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        for width in (320, 390, 430):
            for theme in ("light", "dark"):
                cell(browser, width, theme)
                print(f"PASS {width}px {theme}", flush=True)
        held_transport(browser, retry_before_late_result=False)
        print("PASS held transport: late result from owning attempt applied once", flush=True)
        held_transport(browser, retry_before_late_result=True)
        print("PASS held transport: replaced late result inert; retry replays receipt", flush=True)
        expiry_during_restore(browser)
        print("PASS exact 14999/15000 ms; pending Undo survives expiry; synchronous visible focus", flush=True)
        for event in ("pagehide", "auth"):
            teardown_late_result(browser, event)
            print(f"PASS {event}: late result inert; no hidden writes", flush=True)
        browser.close()
    print("6/6 workout mobile, 2/2 held-transport, and 3/3 expiry/lifecycle scenarios passed")


if __name__ == "__main__":
    main()
