"""Real loopback browser/API/SQLite acceptance for Phase 1 body operations.

The harness creates an owner-only external evidence directory, a synthetic database,
and a loopback-only authenticated runtime. It never reads production configuration or
data. Service workers and every off-origin browser request are blocked.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Sanitize before importing any application module. These explicit values are fixture
# credentials and a unique synthetic database, never production configuration.
for inherited in tuple(os.environ):
    if inherited.startswith("HEALTH_OS_") or inherited in {
        "OPENAI_API_KEY",
        "USDA_API_KEY",
        "PYTHONHOME",
        "PYTHONPATH",
    }:
        os.environ.pop(inherited, None)
os.umask(0o077)
ROOT = Path(__file__).resolve().parents[2]
# PYTHONPATH is deliberately sanitized above, so pin this checkout explicitly.
# Without it `import app` needs an editable install and silently resolves to
# whatever other tree one is pointing at.
sys.path.insert(0, str(ROOT))
EVIDENCE_ROOT = Path(
    os.environ.get(
        "PHASE1_EVIDENCE_ROOT",
        "/tmp/health-os-beta-phase1-evidence",
    )
)
EVIDENCE_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
os.chmod(EVIDENCE_ROOT, 0o700)
RUN_DIR = Path(tempfile.mkdtemp(prefix="body-v94-", dir=EVIDENCE_ROOT))
for name in ("screenshots", "logs", "profiles", "tmp", "traces"):
    (RUN_DIR / name).mkdir(mode=0o700)
DB_PATH = RUN_DIR / "synthetic.db"
os.environ.update(
    {
        "HEALTH_OS_DB": str(DB_PATH),
        "HEALTH_OS_ADMIN_USERNAME": "owner",
        "HEALTH_OS_ADMIN_PASSWORD_HASH": (
            "pbkdf2_sha256$120000$testsalt$"
            "c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7"
        ),
        "HEALTH_OS_COOKIE_SECURE": "false",
        "TMPDIR": str(RUN_DIR / "tmp"),
        # Chromium reads TZ and the app reads HEALTH_OS_TIMEZONE, so both are
        # pinned to one zone. Unpinned, the app defaulted to America/Vancouver
        # while the browser said UTC, and every assertion comparing the form's
        # prefilled day to server_today() was wrong between 00:00 and 08:00 UTC.
        "TZ": "UTC",
        "HEALTH_OS_TIMEZONE": "UTC",
    }
)

import uvicorn  # noqa: E402
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright  # noqa: E402

from app.db import connect, init_db  # noqa: E402
from app.main import app as candidate_app  # noqa: E402
from app.clock import server_today

PASSWORD = "correct horse battery staple"
TODAY = server_today().isoformat()


class RuntimeControl:
    """Arm exactly one response fault while retaining the real backend write."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.next_mutation: tuple[str, float] | None = None
        self.fail_next_status = False
        self.mutations: list[dict[str, Any]] = []

    def arm_mutation(self, mode: str, seconds: float) -> None:
        with self.lock:
            assert self.next_mutation is None
            self.next_mutation = (mode, seconds)

    def arm_status_failure(self) -> None:
        with self.lock:
            assert not self.fail_next_status
            self.fail_next_status = True

    def take_status_failure(self) -> bool:
        with self.lock:
            if not self.fail_next_status:
                return False
            self.fail_next_status = False
            return True

    def observe_mutation(self, path: str, method: str, body: bytes) -> tuple[str, float] | None:
        try:
            payload = json.loads(body or b"{}")
        except json.JSONDecodeError:
            payload = {"unparsed": True}
        with self.lock:
            self.mutations.append(
                {
                    "path": path,
                    "method": method,
                    "body_sha256": hashlib.sha256(body).hexdigest(),
                    "key": payload.get("idempotency_key"),
                    "expected_revision": payload.get("expected_revision"),
                }
            )
            mode = self.next_mutation
            self.next_mutation = None
            return mode


CONTROL = RuntimeControl()


async def _read_body(receive) -> tuple[bytes, list[dict[str, Any]]]:
    body = bytearray()
    messages: list[dict[str, Any]] = []
    while True:
        message = await receive()
        messages.append(message)
        if message["type"] != "http.request":
            break
        body.extend(message.get("body", b""))
        if not message.get("more_body", False):
            break
    return bytes(body), messages


class ControlledApplication:
    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await candidate_app(scope, receive, send)
            return
        path = scope["path"]
        method = scope["method"]
        if path == "/api/status" and method == "GET" and CONTROL.take_status_failure():
            body = b'{"detail":"synthetic supporting refresh failure"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"cache-control", b"no-store, private"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        is_body_mutation = path == "/api/body-metrics" or (
            path.startswith("/api/body-metrics/") and method == "PUT"
        )
        if not is_body_mutation:
            await candidate_app(scope, receive, send)
            return

        body, messages = await _read_body(receive)
        queue = list(messages)

        async def replay_receive():
            if queue:
                return queue.pop(0)
            return await receive()

        fault = CONTROL.observe_mutation(path, method, body)
        if fault is None:
            await candidate_app(scope, replay_receive, send)
            return

        buffered: list[dict[str, Any]] = []

        async def capture(message):
            buffered.append(message)

        # The real API and SQLite transaction complete before response delivery is
        # delayed/lost. Intercepted transport alone is never treated as write proof.
        await candidate_app(scope, replay_receive, capture)
        _mode, seconds = fault
        await asyncio.sleep(seconds)
        for message in buffered:
            await send(message)


APP = ControlledApplication()


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def db_snapshot() -> dict[str, int]:
    with connect() as conn:
        return {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in (
                "body_metrics",
                "body_metric_revisions",
                "body_metric_operations",
            )
        }


def metric(metric_id: int) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT b.*, COALESCE(r.revision, 0) AS revision
            FROM body_metrics b
            LEFT JOIN body_metric_revisions r ON r.metric_id = b.id
            WHERE b.id = ?
            """,
            (metric_id,),
        ).fetchone()
        assert row is not None
        return dict(row)


def latest_metric() -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT b.*, COALESCE(r.revision, 0) AS revision
            FROM body_metrics b
            LEFT JOIN body_metric_revisions r ON r.metric_id = b.id
            ORDER BY b.id DESC LIMIT 1
            """
        ).fetchone()
        assert row is not None
        return dict(row)


def login(context: BrowserContext, origin: str) -> str:
    response = context.request.post(
        origin + "/api/auth/login",
        data={"username": "owner", "password": PASSWORD},
    )
    assert response.status == 200, response.text()
    return response.json()["csrf_token"]


def track_page(page: Page, observations: dict[str, list]) -> None:
    page.on("pageerror", lambda error: observations["page_errors"].append(str(error)))
    page.on(
        "console",
        lambda message: observations["console_errors"].append(message.text)
        if message.type == "error"
        else None,
    )
    page.on(
        "response",
        lambda response: observations["http_errors"].append(
            [response.status, urlparse(response.url).path]
        )
        if response.status >= 400
        else None,
    )
    page.on(
        "requestfailed",
        lambda request: observations["failed_requests"].append(
            [urlparse(request.url).path, request.failure]
        ),
    )


def new_page(
    browser: Browser,
    origin: str,
    *,
    viewport: dict[str, int],
    theme: str,
    text_scale: int,
    touch: bool = True,
) -> tuple[BrowserContext, Page, str, dict[str, list]]:
    context = browser.new_context(
        viewport=viewport,
        color_scheme=theme,
        device_scale_factor=3 if touch else 1,
        has_touch=touch,
        is_mobile=touch,
        service_workers="block",
    )
    context.route(
        "**/*",
        lambda route: route.continue_()
        if urlparse(route.request.url).hostname == "127.0.0.1"
        else route.abort("blockedbyclient"),
    )
    csrf = login(context, origin)
    if text_scale == 200:
        context.add_init_script(
            "document.addEventListener('DOMContentLoaded', () => "
            "document.documentElement.style.fontSize = '200%')"
        )
    observations = {
        "page_errors": [],
        "console_errors": [],
        "http_errors": [],
        "failed_requests": [],
    }
    page = context.new_page()
    track_page(page, observations)
    page.set_default_timeout(10_000)
    page.goto(origin + "/", wait_until="domcontentloaded")
    page.locator("body.signed-in").wait_for()
    page.locator("#app-hydration-status").wait_for(state="hidden")
    return context, page, csrf, observations


def history_edit_button(page: Page, container: str, metric_id: int):
    """Return the Edit button for one metric, with its history row expanded.

    Recent-log rows are collapsible disclosures now, so Edit and Delete sit one
    level inside the row instead of on it. The button is still reachable from
    the shipped history without a keyboard trap or a hidden click, which is what
    the callers assert; only the row has to be opened first.
    """
    row = page.locator(
        f'{container} details:has([data-action="edit-body"][data-id="{metric_id}"])'
    )
    row.wait_for()
    if not row.evaluate("node => node.open"):
        row.locator(":scope > summary").click()
    button = row.locator(f'[data-action="edit-body"][data-id="{metric_id}"]')
    button.wait_for()
    return button


def friendly_date(day: str) -> str:
    """Mirror of app.js friendlyDate(): en-GB short weekday, day, short month."""
    parsed = date.fromisoformat(day)
    return f"{parsed:%a} {parsed.day} {parsed:%b}"


def open_body_metric_entry(page: Page) -> None:
    """Open the full body-metric form by the route the app actually ships.

    Today's `#today-log-weigh` row opens the Today weight sheet now; the full
    form — body fat, waist, notes, history, edit and delete — lives in Trends
    and is opened from the History group's "Log weight" shortcut. Only the
    route is updated here; every assertion below is the original one.
    """
    page.locator('.tab-button[data-target="trends-panel"]').click()
    page.locator("#trends-panel:not(.hidden)").wait_for()
    page.locator("#body-entry-shortcut").click()
    assert page.locator("#body-metric-entry").evaluate("node => node.open")
    assert page.evaluate("document.activeElement?.id") == "weight-kg"
    # New-entry mode no longer narrates "New body metric for <date>": that line
    # is reserved for editing, and the day it would have repeated is already in
    # the date field. The same two facts — which day, which mode — are asserted
    # on the controls that carry them now.
    assert page.locator("#body-form-mode").inner_text() == ""
    assert page.locator("#body-date").input_value() == TODAY
    assert page.locator("#body-save").inner_text() == "Save body metric"
    assert page.locator("#body-cancel-edit").is_hidden()
    assert page.locator("#body-entry-shortcut").inner_text() == "Log weight"


def fill_body(page: Page, *, day: str, weight: str, notes: str) -> None:
    page.locator("#body-date").fill(day)
    page.locator("#body-date").dispatch_event("change")
    page.locator("#weight-kg").fill(weight)
    page.locator("#body-fat-pct").fill("14.2")
    page.locator("#waist-cm").fill("82.4")
    page.locator("#body-notes").fill(notes)


def wait_saved(page: Page) -> None:
    page.locator("#body-message").filter(has_text="Saved").wait_for()
    page.wait_for_function("!document.querySelector('#body-save').disabled")


def assert_db_delta(before: dict[str, int], *, rows: int, revisions: int, receipts: int) -> None:
    after = db_snapshot()
    expected = {
        "body_metrics": before["body_metrics"] + rows,
        "body_metric_revisions": before["body_metric_revisions"] + revisions,
        "body_metric_operations": before["body_metric_operations"] + receipts,
    }
    assert after == expected, (before, after, expected)


def target_and_overflow_checks(page: Page, *, mobile: bool) -> dict[str, Any]:
    geometry = page.evaluate(
        """() => ({
          rootFont: getComputedStyle(document.documentElement).fontSize,
          viewport: document.documentElement.clientWidth,
          scroll: document.documentElement.scrollWidth,
          active: document.activeElement?.id || '',
          controls: ['#body-save', '#body-cancel-edit'].map(selector => {
            const r = document.querySelector(selector).getBoundingClientRect();
            return {selector, width: r.width, height: r.height};
          })
        })"""
    )
    assert geometry["scroll"] <= geometry["viewport"] + 1, geometry
    assert all(item["height"] >= 44 for item in geometry["controls"]), geometry
    if mobile:
        page.locator("#body-date").focus()
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement !== document.body")
    return geometry


def exercise_cell(
    browser: Browser,
    origin: str,
    *,
    index: int,
    viewport: dict[str, int],
    theme: str,
    text_scale: int,
) -> dict[str, Any]:
    context, page, _csrf, observations = new_page(
        browser,
        origin,
        viewport=viewport,
        theme=theme,
        text_scale=text_scale,
    )
    try:
        open_body_metric_entry(page)
        entry_day = (date(2026, 7, 1) + timedelta(days=index)).isoformat()
        fill_body(
            page,
            day=entry_day,
            weight=str(80 + index / 10),
            notes=f"cell-{index}-{theme}-{text_scale}",
        )
        assert page.locator("#body-form-mode").inner_text() == ""
        assert page.locator("#body-date").input_value() == entry_day
        assert page.locator("#body-cancel-edit").is_hidden()
        before = db_snapshot()
        if index % 2:
            page.locator("#weight-kg").press("Enter")
        else:
            page.locator("#body-save").dblclick()
        wait_saved(page)
        assert_db_delta(before, rows=1, revisions=1, receipts=1)
        created = latest_metric()
        assert created["date"] == entry_day and created["revision"] == 0

        edit = history_edit_button(page, "#body-history", created["id"])
        assert edit.is_visible() and edit.inner_text() == "Edit"
        edit.click()
        # Edit mode names the day in the owner-facing format, not ISO.
        assert page.locator("#body-form-mode").inner_text() == (
            f"Editing body metric from {friendly_date(entry_day)}"
        )
        assert page.locator("#body-save").inner_text() == "Save changes"
        assert page.locator("#body-cancel-edit").is_visible()
        cancel_before = db_snapshot()
        page.locator("#weight-kg").fill("99.9")
        page.locator("#body-cancel-edit").click()
        assert db_snapshot() == cancel_before
        assert metric(created["id"])["weight_kg"] == created["weight_kg"]

        history_edit_button(page, "#body-history", created["id"]).click()
        page.locator("#weight-kg").fill(str(81 + index / 10))
        page.locator("#body-notes").fill(f"updated-cell-{index}")
        update_before = db_snapshot()
        page.locator("#body-save").click()
        wait_saved(page)
        assert_db_delta(update_before, rows=0, revisions=0, receipts=1)
        updated = metric(created["id"])
        assert updated["id"] == created["id"] and updated["revision"] == 1

        # Re-enter edit mode so Cancel is visible for geometry and focus checks.
        history_edit_button(page, "#body-history", created["id"]).click()
        geometry = target_and_overflow_checks(page, mobile=True)
        screenshot = RUN_DIR / "screenshots" / (
            f"cell-{viewport['width']}x{viewport['height']}-{theme}-{text_scale}.png"
        )
        page.screenshot(path=str(screenshot))
        aria = page.locator("#body-metric-entry").aria_snapshot()
        assert "Save changes" in aria and "Cancel edit" in aria and "Date" in aria
        assert not observations["page_errors"], observations
        assert not observations["console_errors"], observations
        assert not observations["http_errors"], observations
        assert not observations["failed_requests"], observations
        return {
            "viewport": viewport,
            "theme": theme,
            "root_text_percent": text_scale,
            "created_id": created["id"],
            "updated_revision": updated["revision"],
            "geometry": geometry,
            "aria_sha256": hashlib.sha256(aria.encode()).hexdigest(),
            "screenshot": str(screenshot),
        }
    finally:
        context.close()


def exercise_desktop_keyboard(
    browser: Browser, origin: str, theme: str
) -> dict[str, Any]:
    context, page, _csrf, observations = new_page(
        browser,
        origin,
        viewport={"width": 1440, "height": 1000},
        theme=theme,
        text_scale=100,
        touch=False,
    )
    try:
        open_body_metric_entry(page)
        page.locator("#weight-kg").fill("88.8")
        page.locator("#weight-kg").press("Tab")
        assert page.evaluate("document.activeElement?.id") == "body-fat-pct"
        assert page.evaluate(
            "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
        )
        assert not observations["page_errors"] and not observations["console_errors"]
        return {"theme": theme, "active_after_tab": "body-fat-pct"}
    finally:
        context.close()


def exercise_races(browser: Browser, origin: str) -> dict[str, Any]:
    context, page, csrf, observations = new_page(
        browser,
        origin,
        viewport={"width": 430, "height": 932},
        theme="dark",
        text_scale=100,
    )
    try:
        open_body_metric_entry(page)

        # A delayed acknowledgement cannot erase a newer draft.
        delayed_day = "2026-08-20"
        fill_body(page, day=delayed_day, weight="83.1", notes="submitted delayed")
        delayed_before = db_snapshot()
        CONTROL.arm_mutation("delay", 0.7)
        page.locator("#body-save").click()
        page.locator("#weight-kg").fill("84.9")
        page.locator("#body-notes").fill("newer draft preserved")
        page.locator("#body-message").filter(has_text="Newer edits remain unsaved").wait_for()
        assert page.locator("#weight-kg").input_value() == "84.9"
        assert page.locator("#body-notes").input_value() == "newer draft preserved"
        assert_db_delta(delayed_before, rows=1, revisions=1, receipts=1)
        assert latest_metric()["weight_kg"] == 83.1
        page.locator("#body-cancel-edit").click() if page.locator("#body-cancel-edit").is_visible() else page.evaluate("resetBodyMetricForm()")

        # The real backend commits, but its first response is withheld beyond the
        # 15-second client bound. Exact Retry reuses bytes and creates no second row.
        lost_day = "2026-08-21"
        fill_body(page, day=lost_day, weight="83.2", notes="lost response")
        lost_before = db_snapshot()
        mutation_index = len(CONTROL.mutations)
        CONTROL.arm_mutation("lost", 20.0)
        started = time.monotonic()
        page.locator("#body-save").click()
        deadline = time.monotonic() + 5
        while db_snapshot()["body_metrics"] != lost_before["body_metrics"] + 1:
            assert time.monotonic() < deadline, "server did not commit the synthetic lost response"
            page.wait_for_timeout(25)
        page.wait_for_timeout(13_800)
        assert page.locator("#body-retry-save").is_hidden()
        page.locator("#body-retry-save").wait_for(state="visible", timeout=3_000)
        elapsed = time.monotonic() - started
        assert 14.5 <= elapsed <= 18.0, elapsed
        assert_db_delta(lost_before, rows=1, revisions=1, receipts=1)
        page.locator("#body-retry-save").click()
        wait_saved(page)
        # wait_saved observes the acknowledgement message before the supporting
        # status/history refresh settles; do not let the next one-shot fault be
        # consumed by that prior operation's read.
        page.wait_for_timeout(500)
        assert_db_delta(lost_before, rows=1, revisions=1, receipts=1)
        attempts = CONTROL.mutations[mutation_index : mutation_index + 2]
        assert len(attempts) == 2 and attempts[0]["body_sha256"] == attempts[1]["body_sha256"]
        assert attempts[0]["key"] == attempts[1]["key"]

        # A confirmed write followed by a failed supporting read stays a success,
        # offers refresh rather than a second create, and has one durable receipt.
        refresh_day = "2026-08-22"
        fill_body(page, day=refresh_day, weight="83.3", notes="refresh fails")
        refresh_before = db_snapshot()
        CONTROL.arm_status_failure()
        page.locator("#body-save").click()
        page.locator("#body-message").filter(
            has_text="Saved submitted body metric. Could not refresh"
        ).wait_for()
        assert "Try refreshing again" in page.locator("#body-message").inner_text()
        assert page.locator("#body-retry-save").is_hidden()
        assert_db_delta(refresh_before, rows=1, revisions=1, receipts=1)

        # Direct auth/CSRF/date checks hit the real loopback API and real DB.
        unauth = browser.new_context(service_workers="block")
        try:
            unauth_result = unauth.request.post(
                origin + "/api/body-metrics",
                data={
                    "date": "2026-08-23",
                    "weight_kg": 80,
                    "idempotency_key": "browser-unauth-body-01",
                },
            )
            assert unauth_result.status == 401
        finally:
            unauth.close()
        forbidden = context.request.post(
            origin + "/api/body-metrics",
            data={
                "date": "2026-08-23",
                "weight_kg": 80,
                "idempotency_key": "browser-no-csrf-body-01",
            },
        )
        invalid_date = context.request.post(
            origin + "/api/body-metrics",
            data={
                "date": "not-a-date",
                "weight_kg": 80,
                "idempotency_key": "browser-bad-date-body-01",
            },
            headers={"X-CSRF-Token": csrf},
        )
        assert (forbidden.status, invalid_date.status) == (403, 422)

        expected_http_errors = [[503, "/api/status"]]
        expected_console_errors = [
            "Failed to load resource: the server responded with a status of 503 (Service Unavailable)"
        ]
        assert observations["http_errors"] == expected_http_errors, observations
        assert not observations["page_errors"], observations
        assert observations["console_errors"] == expected_console_errors, observations
        assert all(item[0] == "/api/body-metrics" for item in observations["failed_requests"]), observations
        return {
            "lost_response_seconds": round(elapsed, 3),
            "lost_attempts": attempts,
            "auth_statuses": [unauth_result.status, forbidden.status, invalid_date.status],
            "refresh_failure_wording": page.locator("#body-message").inner_text(),
        }
    finally:
        context.close()


def open_metric_for_edit(page: Page, metric_id: int) -> None:
    page.locator('[data-target="trends-panel"]').click()
    page.locator("#trends-panel:not(.hidden)").wait_for()
    # Recent logs sit inside nested disclosures now — a Coaching details card
    # wraps the Recent logs card — so every ancestor must be opened, outermost
    # first, by clicking its own summary. `details:has(#history-lists)` matched
    # both and is no longer unambiguous.
    ancestors = page.locator("xpath=//*[@id='history-lists']/ancestor::details")
    for position in range(ancestors.count()):
        disclosure = ancestors.nth(position)
        if not disclosure.evaluate("node => node.open"):
            disclosure.locator(":scope > summary").click()
    page.locator("#history-lists").wait_for()
    edit = history_edit_button(page, "#history-lists", metric_id)
    assert edit.is_visible(), "History body Edit must remain visibly reachable"
    edit.click()
    assert page.locator("#body-save").inner_text() == "Save changes"


def exercise_two_tab_conflict(browser: Browser, origin: str) -> dict[str, Any]:
    context = browser.new_context(
        viewport={"width": 430, "height": 932},
        color_scheme="light",
        service_workers="block",
    )
    context.route(
        "**/*",
        lambda route: route.continue_()
        if urlparse(route.request.url).hostname == "127.0.0.1"
        else route.abort("blockedbyclient"),
    )
    csrf = login(context, origin)
    seed = context.request.post(
        origin + "/api/body-metrics",
        data={
            "date": "2026-08-25",
            "weight_kg": 82,
            "notes": "two tab seed",
            "idempotency_key": "browser-two-tab-seed-01",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert seed.status == 200
    metric_id = seed.json()["id"]
    pages = [context.new_page(), context.new_page()]
    try:
        for page in pages:
            page.set_default_timeout(10_000)
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("body.signed-in").wait_for()
            page.locator("#app-hydration-status").wait_for(state="hidden")
            open_metric_for_edit(page, metric_id)
        pages[0].locator("#weight-kg").fill("82.5")
        pages[0].locator("#body-save").click()
        wait_saved(pages[0])
        assert metric(metric_id)["revision"] == 1
        conflict_before = db_snapshot()
        pages[1].locator("#weight-kg").fill("99.0")
        pages[1].locator("#body-save").click()
        pages[1].locator("#body-message").filter(has_text="Reload and review").wait_for()
        message = pages[1].locator("#body-message").inner_text()
        assert "changed" in message.lower() and "before saving again" in message
        assert db_snapshot() == conflict_before
        row = metric(metric_id)
        assert row["weight_kg"] == 82.5 and row["revision"] == 1
        return {"id": metric_id, "revision": row["revision"], "message": message}
    finally:
        context.close()


def exercise_stale_auth_completion(browser: Browser, origin: str) -> dict[str, Any]:
    context, page, _csrf, observations = new_page(
        browser,
        origin,
        viewport={"width": 430, "height": 932},
        theme="light",
        text_scale=100,
    )
    try:
        open_body_metric_entry(page)
        fill_body(page, day="2026-08-26", weight="81.4", notes="stale auth completion")
        before = db_snapshot()
        CONTROL.arm_mutation("delay", 0.8)
        page.locator("#body-save").click()
        page.evaluate("document.querySelector('#logout').click()")
        page.locator("#login-card:not(.hidden)").wait_for()
        page.wait_for_timeout(1_000)
        assert_db_delta(before, rows=1, revisions=1, receipts=1)
        assert page.locator("#app-card").is_hidden()
        assert page.locator("#body-message").inner_text() == ""
        assert page.locator("#body-retry-save").is_hidden()
        assert not observations["page_errors"] and not observations["console_errors"]
        return {"committed": True, "private_ui_hidden": True, "late_feedback_suppressed": True}
    finally:
        context.close()


def file_modes() -> dict[str, str]:
    result: dict[str, str] = {}
    for path in [RUN_DIR, *(item for item in RUN_DIR.rglob("*") if item.is_file())]:
        result[str(path.relative_to(RUN_DIR)) if path != RUN_DIR else "."] = oct(
            stat.S_IMODE(path.stat().st_mode)
        )
    return result


def main() -> None:
    started_at = time.time()
    init_db()
    os.chmod(DB_PATH, 0o600)
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(APP, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "synthetic loopback runtime did not start"
    origin = f"http://127.0.0.1:{port}"
    report: dict[str, Any] = {
        "kind": "synthetic-loopback-body-operation-acceptance",
        "started_at_epoch": started_at,
        "origin": "http://127.0.0.1:<ephemeral>",
        "cells": [],
    }
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                index = 0
                for viewport in (
                    {"width": 430, "height": 932},
                    {"width": 320, "height": 568},
                ):
                    for theme in ("light", "dark"):
                        for text_scale in (100, 200):
                            report["cells"].append(
                                exercise_cell(
                                    browser,
                                    origin,
                                    index=index,
                                    viewport=viewport,
                                    theme=theme,
                                    text_scale=text_scale,
                                )
                            )
                            index += 1
                report["desktop_keyboard"] = [
                    exercise_desktop_keyboard(browser, origin, theme)
                    for theme in ("light", "dark")
                ]
                report["races"] = exercise_races(browser, origin)
                report["two_tab_conflict"] = exercise_two_tab_conflict(browser, origin)
                report["stale_auth"] = exercise_stale_auth_completion(browser, origin)
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "synthetic loopback runtime did not stop"

    final_db = db_snapshot()
    with connect() as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchall()
        foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchall()
    assert [tuple(row) for row in integrity] == [("ok",)]
    assert foreign_keys == []
    assert final_db["body_metric_revisions"] == final_db["body_metrics"]
    assert final_db["body_metric_operations"] >= final_db["body_metrics"]
    report.update(
        {
            "completed_at_epoch": time.time(),
            "duration_seconds": round(time.time() - started_at, 3),
            "mandatory_layout_cells": len(report["cells"]),
            "desktop_keyboard_cells": len(report["desktop_keyboard"]),
            "db_counts": final_db,
            "integrity_check": "ok",
            "foreign_key_violations": 0,
            "mutation_requests_observed": len(CONTROL.mutations),
            "asset_sha256": {
                name: hashlib.sha256((ROOT / "app/static" / name).read_bytes()).hexdigest()
                for name in (
                    "index.html",
                    "app.js",
                    "shared-primitives.js",
                    "styles.css",
                    "service-worker.js",
                )
            },
        }
    )
    artifact = RUN_DIR / "result.json"
    artifact.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    os.chmod(artifact, 0o600)
    modes = file_modes()
    assert modes["."] == "0o700"
    assert all(mode in {"0o600", "0o700"} for mode in modes.values()), modes
    report["artifact_modes"] = modes
    artifact.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    os.chmod(artifact, 0o600)
    print(
        "Phase 1 body browser acceptance passed: "
        f"{len(report['cells'])} responsive cells + "
        f"{len(report['desktop_keyboard'])} desktop keyboard cells; "
        f"DB {final_db}; evidence: {artifact}"
    )


if __name__ == "__main__":
    main()
