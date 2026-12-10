"""Real-Chromium mobile checks for reviewed manual nutrition-summary deletion and Undo.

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
from app.nutrition_day_corrections import (  # noqa: E402
    CommitNutritionDayCorrection,
    commit_correction,
    preview_correction,
)

HELD_MS = 15500
DAY = "2026-09-12"
COLUMNS = (
    "date",
    "calories",
    "protein_g",
    "carbs_g",
    "fat_g",
    "fiber_g",
    "notes",
    "updated_at",
)
VISIBLE = "el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.top >= 0 && r.bottom <= innerHeight; }"
FOCUSED = "el => el === document.activeElement"


def seeded() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO nutrition_days VALUES (?,?,?,?,?,?,?,?)",
        (
            DAY,
            0,
            72.30000000000001,
            0.0,
            23.5,
            0.0,
            "synthetic <summary> ü",
            "2026-09-12 06:07:08",
        ),
    )
    from app import nutrition_knowledge as nk
    import json

    raw = json.dumps(
        {
            "version": 1,
            "nutrients": nk.from_explicit_values(
                {"calories": 0, "protein_g": 72.30000000000001}
            ),
        },
        indent=2,
    )
    conn.execute(
        "INSERT INTO nutrition_knowledge VALUES ('day_summary',?,?)", (DAY, raw)
    )
    conn.execute("INSERT INTO nutrition_days(date,calories) VALUES ('2026-09-10',9)")
    conn.commit()
    return conn


def exact(conn: sqlite3.Connection) -> list[list[tuple]]:
    select = ",".join(f"typeof({c}),{c}" for c in COLUMNS)
    return [
        [
            tuple(r)
            for r in conn.execute(
                f"SELECT {select} FROM nutrition_days WHERE date=?", (DAY,)
            )
        ],
        [
            tuple(r)
            for r in conn.execute(
                "SELECT typeof(knowledge_json),CAST(knowledge_json AS BLOB) FROM nutrition_knowledge WHERE entity_kind='day_summary' AND entity_key=?",
                (DAY,),
            )
        ],
    ]


def receipts(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM nutrition_day_correction_operations"
    ).fetchone()[0]


class Shell:
    def __init__(self, browser, width: int = 390, theme: str = "light") -> None:
        self.conn = seeded()
        self.original = exact(self.conn)
        self.writes: list[str] = []
        self.held: list = []
        self.hold = 0
        self.fail_refresh = False
        self.errors: list[str] = []
        self.failed: list[str] = []
        self.context = browser.new_context(
            viewport={"width": width, "height": 844},
            color_scheme=theme,
            is_mobile=True,
            has_touch=True,
            service_workers="block",
        )
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on(
            "requestfailed",
            lambda request: (
                self.failed.append(request.url)
                if "/correction" in request.url
                else None
            ),
        )
        self.page.goto(
            "https://nutrition-summary-delete.test/", wait_until="domcontentloaded"
        )
        self.page.locator("#app-card:not(.hidden)").wait_for()
        self.page.locator("#app-hydration-status").wait_for(state="hidden")

    def commit(self, route) -> None:
        entry_date = urlparse(route.request.url).path.split("/")[3]
        try:
            payload = CommitNutritionDayCorrection.model_validate_json(
                route.request.post_data or ""
            )
            route.fulfill(
                json=commit_correction(self.conn, entry_date, payload),
                headers={"Cache-Control": "no-store, private"},
            )
        except HTTPException as error:
            route.fulfill(status=error.status_code, json={"detail": error.detail})

    def wait_held(self, count: int) -> None:
        for _ in range(250):
            if len(self.held) >= count:
                return
            self.page.wait_for_timeout(20)
        raise AssertionError(
            f"expected {count} held correction requests, saw {len(self.held)}"
        )

    def route(self, route) -> None:
        url = urlparse(route.request.url)
        path = url.path
        if url.hostname != "nutrition-summary-delete.test":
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
        if self.fail_refresh and path in ("/api/history", "/api/status"):
            route.fulfill(status=503, json={"detail": "synthetic refresh failure"})
            return
        try:
            if path == "/api/auth/status":
                result = {"csrf_token": "synthetic", "user": {"username": "synthetic"}}
            elif path == "/api/status":
                result = {
                    "today": "2026-09-12",
                    "nutrition": {},
                    "goals": {},
                    "trends": {},
                    "workouts": [],
                }
            elif path == "/api/history":
                days = [
                    dict(row) | {"source": "summary"}
                    for row in self.conn.execute(
                        "SELECT * FROM nutrition_days ORDER BY date DESC"
                    )
                ]
                # Entry-derived history has no summary deletion affordance.
                days.append(
                    {
                        "date": "2026-09-09",
                        "calories": 90,
                        "protein_g": 0,
                        "source": "entries",
                    }
                )
                result = {"nutrition_days": days, "body_metrics": [], "workouts": []}
            elif path == "/api/workout-templates":
                result = {"templates": []}
            elif path == "/api/exercises":
                result = {"exercises": []}
            elif path.endswith("/delete-review"):
                result = preview_correction(self.conn, path.split("/")[3], "delete")
            elif path.endswith("/restore-review"):
                result = preview_correction(self.conn, path.split("/")[3], "restore")
            elif path.endswith("/correction"):
                self.writes.append(route.request.post_data or "")
                if self.hold:
                    self.hold -= 1
                    self.held.append(route)
                else:
                    self.commit(route)
                return
            else:
                route.fulfill(
                    status=503,
                    json={"detail": "synthetic supporting section unavailable"},
                )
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
    page.locator('[data-target="trends-panel"]').click()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    opener = page.locator(
        '#history-lists [data-action="delete-nutrition"][data-date="2026-09-12"]'
    )
    opener.wait_for()
    assert (
        page.locator(
            '[data-action="open-nutrition-diary"][data-date="2026-09-09"]'
        ).count()
        == 1
    )
    assert (
        page.locator('[data-action="delete-nutrition"][data-date="2026-09-09"]').count()
        == 0
    )
    review = page.locator("#nutrition-summary-delete-review")

    opener.click()
    page.locator("#nutrition-summary-delete-review:not(.hidden)").wait_for()
    text = review.inner_text()
    for expected in (
        "2026-09-12",
        "synthetic <summary> ü",
        "72.30000000000001",
        "Only this manually entered summary will be deleted. No diary entries will be deleted.",
        "Complete: 0",
        "Unknown",
    ):
        assert expected in text, (expected, text)
    assert page.locator("#nutrition-summary-delete-review-fields dd").first.evaluate(
        "el => el.getBoundingClientRect().width >= 200"
    ), "exact values need a readable full-width column"
    if width == 320 and theme == "dark":
        page.screenshot(path="/tmp/v103-summary-review-320-dark.png")
    assert page.locator("#nutrition-summary-delete-cancel").evaluate(FOCUSED)
    page.keyboard.press("Escape")
    review.wait_for(state="hidden")
    assert opener.evaluate(FOCUSED)
    opener.click()
    page.locator("#nutrition-summary-delete-review:not(.hidden)").wait_for()
    page.locator("#nutrition-summary-delete-cancel").click()
    review.wait_for(state="hidden")
    assert shell.writes == [], "Cancel and Escape create no hidden writes"

    opener.click()
    page.locator("#nutrition-summary-delete-review:not(.hidden)").wait_for()
    page.keyboard.press("Shift+Tab")
    assert page.locator("#nutrition-summary-delete-confirm").evaluate(FOCUSED)
    page.keyboard.press("Tab")
    assert page.locator("#nutrition-summary-delete-cancel").evaluate(FOCUSED), (
        "focus stays inside the review"
    )
    page.evaluate(
        "Object.defineProperty(navigator,'onLine',{configurable:true,value:false}); dispatchEvent(new Event('offline'))"
    )
    page.locator("#nutrition-summary-delete-confirm").dispatch_event("click")
    page.evaluate(
        "Object.defineProperty(navigator,'onLine',{configurable:true,value:true}); dispatchEvent(new Event('online'))"
    )
    assert shell.writes == [], "offline and reconnect create no hidden writes"

    shell.hold = 1
    page.locator("#nutrition-summary-delete-confirm").click()
    page.wait_for_function(
        "() => document.activeElement?.id === 'nutrition-summary-delete-review-message'"
    )
    shell.wait_held(1)
    shell.held.pop().fulfill(status=503, json={"detail": "synthetic dropped result"})
    page.wait_for_function(
        "() => document.activeElement?.id === 'nutrition-summary-delete-retry'"
    )
    assert exact(shell.conn) == shell.original, (
        "an uncertain response wrote nothing locally"
    )
    page.locator("#nutrition-summary-delete-retry").click()
    review.wait_for(state="hidden")
    assert len(shell.writes) == 2 and shell.writes[0] == shell.writes[1], (
        "retry reuses the exact frozen body"
    )
    page.locator("#nutrition-summary-undo-region:not(.hidden)").wait_for()
    undo = page.locator("#nutrition-summary-undo")
    assert undo.evaluate(FOCUSED) and undo.evaluate(VISIBLE)
    assert (
        "10 minutes"
        in page.locator("#nutrition-summary-correction-status").inner_text()
    )
    assert exact(shell.conn) == [[], []]

    undo.click()
    page.locator("#nutrition-summary-undo-region").wait_for(state="hidden")
    assert page.locator("#history-lists").evaluate(FOCUSED)
    assert exact(shell.conn) == shell.original, (
        "Undo restores exact summary and raw sidecar"
    )
    assert receipts(shell.conn) == 2
    page.locator(
        '#history-lists [data-action="delete-nutrition"][data-date="2026-09-12"]'
    ).wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    shell.close()


def held_transport(browser, *, retry_before_late_result: bool) -> None:
    shell = Shell(browser)
    page = shell.page
    page.locator('[data-target="trends-panel"]').click()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    opener = page.locator(
        '#history-lists [data-action="delete-nutrition"][data-date="2026-09-12"]'
    )
    opener.wait_for()
    opener.click()
    page.locator("#nutrition-summary-delete-review:not(.hidden)").wait_for()
    shell.hold = 2
    page.locator("#nutrition-summary-delete-confirm").click()
    shell.wait_held(1)
    page.wait_for_timeout(HELD_MS)
    assert shell.failed == [], "the 15-second deadline must not abort the real request"
    page.locator("#nutrition-summary-delete-retry:not([hidden])").wait_for()
    assert (
        "not confirmed"
        in page.locator("#nutrition-summary-delete-review-message").inner_text()
    )
    original = shell.held.pop(0)

    if retry_before_late_result:
        page.locator("#nutrition-summary-delete-retry").click()
        shell.wait_held(1)
        shell.commit(original)
        page.wait_for_timeout(300)
        assert (
            page.locator("#nutrition-summary-delete-review:not(.hidden)").count() == 1
        ), "replaced late result is inert"
        assert page.locator("#nutrition-summary-undo-region.hidden").count() == 1
        assert exact(shell.conn) == [[], []] and receipts(shell.conn) == 1
        shell.commit(shell.held.pop(0))
    else:
        shell.commit(original)

    page.locator("#nutrition-summary-delete-review").wait_for(state="hidden")
    page.locator("#nutrition-summary-undo-region:not(.hidden)").wait_for()
    undo = page.locator("#nutrition-summary-undo")
    assert undo.evaluate(FOCUSED) and undo.evaluate(VISIBLE)
    assert (
        page.evaluate(
            "document.querySelector('#nutrition-summary-undo-region').nextElementSibling?.id"
        )
        == "history-lists"
    )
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
    page.locator(
        '#history-lists [data-action="delete-nutrition"][data-date="2026-09-12"]'
    ).click()
    page.locator("#nutrition-summary-delete-confirm").click()
    page.locator("#nutrition-summary-undo-region:not(.hidden)").wait_for()
    # Another deletion must not replace the sole active Undo capability.
    page.locator(
        '#history-lists [data-action="delete-nutrition"][data-date="2026-09-10"]'
    ).click()
    assert page.locator("#nutrition-summary-delete-review").is_hidden()
    assert len(shell.writes) == 1
    shell.hold = 1
    page.locator("#nutrition-summary-undo").click()
    shell.wait_held(1)
    route = shell.held.pop()
    result = commit_correction(
        shell.conn,
        DAY,
        CommitNutritionDayCorrection.model_validate_json(route.request.post_data),
    )
    page.clock.run_for(14999)
    assert page.locator("#nutrition-summary-undo-retry").is_hidden()
    page.clock.run_for(1)
    assert page.locator("#nutrition-summary-undo-retry").is_visible()
    page.clock.run_for(600000)
    assert (
        "remains deleted"
        not in page.locator("#nutrition-summary-correction-status").inner_text()
    )
    assert page.locator("#nutrition-summary-undo-retry").is_visible()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    page.locator('[data-target="overview-panel"]').click()
    page.evaluate("""() => {
      const target = document.querySelector('#history-lists');
      const nativeFocus = target.focus.bind(target);
      window.__historyFocusAttempts = 0;
      target.focus = options => {
        window.__historyFocusAttempts += 1;
        if (window.__historyFocusAttempts > 1) nativeFocus(options);
      };
    }""")
    page.locator('[data-target="overview-panel"]').focus()
    assert not page.locator("#history-lists").evaluate(FOCUSED)
    route.fulfill(json=result)
    page.locator("#nutrition-summary-undo-region").wait_for(state="hidden")
    assert page.evaluate("window.__historyFocusAttempts") >= 2
    assert page.locator("#history-lists").evaluate(FOCUSED)
    assert page.locator("#history-lists").is_visible()
    assert exact(shell.conn) == shell.original
    shell.close()


def teardown_late_result(browser, event: str) -> None:
    shell = Shell(browser)
    page = shell.page
    page.locator('[data-target="trends-panel"]').click()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    page.locator(
        '#history-lists [data-action="delete-nutrition"][data-date="2026-09-12"]'
    ).click()
    shell.hold = 1
    page.locator("#nutrition-summary-delete-confirm").click()
    shell.wait_held(1)
    if event == "pagehide":
        page.evaluate("dispatchEvent(new Event('pagehide'))")
    else:
        page.evaluate("showLogin('Synthetic auth transition')")
    shell.commit(shell.held.pop())
    page.wait_for_timeout(100)
    assert len(shell.writes) == 1
    assert page.locator("#nutrition-summary-delete-review-fields").inner_text() == ""
    assert page.locator("#nutrition-summary-delete-review-knowledge").inner_text() == ""
    assert page.locator("#nutrition-summary-undo-region").is_hidden()
    assert page.locator("#nutrition-summary-delete-review").is_hidden()
    shell.close()


def refresh_failure_after_acknowledgement(browser) -> None:
    shell = Shell(browser)
    page = shell.page
    page.locator('[data-target="trends-panel"]').click()
    page.locator(".coaching-details").evaluate("el => el.open = true")
    page.locator(".trend-disclosure:has(#history-lists) > summary").click()
    page.locator(
        '#history-lists [data-action="delete-nutrition"][data-date="2026-09-12"]'
    ).click()
    shell.fail_refresh = True
    page.locator("#nutrition-summary-delete-confirm").click()
    page.locator("#nutrition-summary-undo-region:not(.hidden)").wait_for()
    page.wait_for_timeout(100)
    assert exact(shell.conn) == [[], []]
    assert page.locator("#nutrition-summary-undo").evaluate(FOCUSED)
    assert (
        "Summary deleted"
        in page.locator("#nutrition-summary-correction-status").inner_text()
    )
    assert receipts(shell.conn) == 1
    page.locator("#nutrition-summary-undo").click()
    page.locator("#nutrition-summary-undo-region").wait_for(state="hidden")
    page.wait_for_timeout(100)
    assert exact(shell.conn) == shell.original and receipts(shell.conn) == 2
    assert page.locator("#history-lists").evaluate(FOCUSED)
    assert len(shell.writes) == 2
    shell.close()


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        for width in (320, 390, 430):
            for theme in ("light", "dark"):
                cell(browser, width, theme)
                print(f"PASS {width}px {theme}", flush=True)
        held_transport(browser, retry_before_late_result=False)
        print(
            "PASS held transport: late result from owning attempt applied once",
            flush=True,
        )
        held_transport(browser, retry_before_late_result=True)
        print(
            "PASS held transport: replaced late result inert; retry replays receipt",
            flush=True,
        )
        expiry_during_restore(browser)
        print(
            "PASS exact 14999/15000 ms; pending Undo survives expiry; synchronous visible focus",
            flush=True,
        )
        refresh_failure_after_acknowledgement(browser)
        print(
            "PASS supporting refresh failures preserve acknowledged delete/restore and focus",
            flush=True,
        )
        for event in ("pagehide", "auth"):
            teardown_late_result(browser, event)
            print(f"PASS {event}: late result inert; no hidden writes", flush=True)
        browser.close()
    print(
        "6/6 summary mobile, 2/2 held-transport, and 3/3 expiry/lifecycle scenarios passed"
    )


if __name__ == "__main__":
    main()
