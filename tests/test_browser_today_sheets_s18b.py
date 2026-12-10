"""Today's own entry sheets on a phone, after the owner reviewed the S18 shots.

Luka looked at the 430x932 contact sheet and said two things: "make the pop up
fit the full screen and not crop", and "make add weight also a pop up". The
first is a layout claim that only a real browser can settle — the Note value was
running off the end of its field and the sheet was parked in the lower part of
the screen — and the second is a flow that has to end with Today reporting the
weigh-in the server kept.

So this drives the shipped ``index.html``, ``styles.css`` and ``app.js`` in
Chromium at both device widths. Static assets come from disk and every
``/api/*`` call is answered from an in-memory store, so there is no server, no
database and no real health data.
"""

from __future__ import annotations

import json
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import (  # noqa: F401
    AUTH_OK,
    browser,
    shell_server,
)

PHONES = [{"width": 390, "height": 844}, {"width": 430, "height": 932}]

# The note Luka saw cut off, and then some: a real sentence about a night, far
# longer than one line of a 195px field.
LONG_NOTE = (
    "Woke up once, late dinner and a long film kept me up well past midnight; "
    "groggy until the second coffee, and the room was far too warm all night."
)


def _duration(bed_time: str, wake_time: str) -> int:
    bed = int(bed_time[:2]) * 60 + int(bed_time[3:])
    wake = int(wake_time[:2]) * 60 + int(wake_time[3:])
    return (wake - bed) % 1440


def _today_page(browser, shell_server, viewport, *, nights=(), latest_weight=None):
    """A signed-in Today tab at ``viewport``, with a stubbed status and sleep API."""
    page = browser.new_page(viewport=dict(viewport), has_touch=True, is_mobile=True)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    store = {
        "nights": [dict(item) for item in nights],
        "weigh_ins": [],
        "latest_weight": dict(latest_weight) if latest_weight else None,
        # Filled in below, once the page can say what date it thinks it is.
        "today": None,
    }

    def handler(route, request):
        path = urlparse(request.url).path
        status, payload = _answer(store, path, request)
        route.fulfill(
            status=status,
            content_type="application/json",
            headers={"Cache-Control": "no-store, private"},
            body=json.dumps(payload),
        )

    page.route("**/api/**", handler)
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    expect(page.locator("#today-log-weigh")).to_be_visible()
    store["today"] = page.evaluate("localDateYmd()")
    return page, errors, store


def _answer(store, path: str, request):
    """The three routes these flows touch; everything else is the status read."""
    if path.startswith("/api/auth/status"):
        return 200, AUTH_OK
    if path.startswith("/api/sleep-nights"):
        if request.method == "GET":
            newest = sorted(store["nights"], key=lambda item: item["wake_date"], reverse=True)
            return 200, {"nights": [
                dict(item) | {"duration_min": _duration(item["bed_time"], item["wake_time"])}
                for item in newest
            ]}
        return 200, {"ok": True, "id": 1, "created": True}
    if path.startswith("/api/body-metrics") and request.method == "POST":
        sent = json.loads(request.post_data)
        store["weigh_ins"].append(sent)
        # The server is the only thing that ever says what the latest weigh-in
        # is; Today reads it back here rather than trusting the typed number.
        if sent.get("weight_kg") is not None:
            store["latest_weight"] = {"date": sent["date"], "weight_kg": sent["weight_kg"]}
        return 200, {"ok": True, "id": 7, "created": True}
    return 200, {
        "today": store["today"],
        "csrf_token": AUTH_OK["csrf_token"],
        "nutrition": None,
        "latest_weight": store["latest_weight"],
        "latest_workout": None,
        "goals": {},
        "trends": {},
    }


def _open(page, row: str, sheet: str):
    page.locator(row).click()
    expect(page.locator(sheet)).to_be_visible()
    page.wait_for_timeout(120)


def _geometry(page, sheet: str) -> dict:
    """What the owner can actually see of ``sheet`` and everything in it."""
    return page.evaluate(
        """(selector) => {
          const backdrop = document.querySelector(selector);
          const panel = backdrop.firstElementChild;
          const box = panel.getBoundingClientRect();
          const body = panel.querySelector('.today-sheet-body');
          const fields = [...panel.querySelectorAll('input, select, textarea, p, label, button')]
            .filter(node => node.getClientRects().length)
            .map(node => {
              const rect = node.getBoundingClientRect();
              const style = getComputedStyle(node);
              return {
                id: node.id || node.tagName.toLowerCase(),
                top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right,
                overflowX: node.scrollWidth - node.clientWidth,
                overflowY: node.scrollHeight - node.clientHeight,
                ellipsis: style.textOverflow === 'ellipsis',
              };
            });
          return {
            viewport: {width: innerWidth, height: innerHeight},
            panel: {top: box.top, bottom: box.bottom, left: box.left, right: box.right},
            body: body ? {scrollHeight: body.scrollHeight, clientHeight: body.clientHeight} : null,
            documentScrollWidth: document.documentElement.scrollWidth,
            fields,
          };
        }""",
        sheet,
    )


# --------------------------------------------------------------------------
# "Make the pop up fit the full screen and not crop."
# --------------------------------------------------------------------------

@pytest.mark.parametrize("viewport", PHONES)
@pytest.mark.parametrize(
    "row,sheet",
    [("#today-log-sleep", "#sleep-sheet"), ("#today-log-weigh", "#weight-sheet")],
)
def test_todays_sheets_take_the_whole_phone_screen(browser, shell_server, viewport, row, sheet):
    page, errors, _ = _today_page(
        browser, shell_server,
        viewport,
        nights=[{"id": 42, "wake_date": "2026-11-01", "bed_time": "22:30",
                 "wake_time": "06:45", "quality": 4, "note": LONG_NOTE}],
        latest_weight={"date": "2026-11-01", "weight_kg": 80.4},
    )
    try:
        _open(page, row, sheet)
        geometry = _geometry(page, sheet)
        panel, port = geometry["panel"], geometry["viewport"]
        # Top to bottom, side to side: the sheet is the screen, not a panel
        # floating in the lower part of it. S44 re-point: weight (two fields)
        # is a half sheet instead, content-sized, at most 60% of the screen,
        # still on the bottom edge and edge to edge.
        if sheet == "#weight-sheet":
            assert panel["top"] >= port["height"] * 0.4 - 1, geometry
        else:
            assert panel["top"] <= 1, geometry
        assert panel["bottom"] >= port["height"] - 1, geometry
        assert panel["left"] <= 1 and panel["right"] >= port["width"] - 1, geometry
        # Nothing is pushed off the bottom of the viewport, and the page itself
        # never gains a sideways scroll from the sheet being open.
        assert panel["bottom"] <= port["height"] + 1, geometry
        assert geometry["documentScrollWidth"] <= port["width"] + 1, geometry
        assert errors == []
    finally:
        page.close()


@pytest.mark.parametrize("viewport", PHONES)
@pytest.mark.parametrize(
    "row,sheet,save",
    [("#today-log-sleep", "#sleep-sheet", "#save-sleep"),
     ("#today-log-weigh", "#weight-sheet", "#save-weight-sheet")],
)
def test_save_stays_on_screen_above_the_home_indicator(
    browser, shell_server, viewport, row, sheet, save
):
    page, errors, _ = _today_page(
        browser, shell_server,
        viewport,
        nights=[{"id": 42, "wake_date": "2026-11-01", "bed_time": "22:30",
                 "wake_time": "06:45", "quality": 4, "note": LONG_NOTE}],
        latest_weight={"date": "2026-11-01", "weight_kg": 80.4},
    )
    try:
        _open(page, row, sheet)
        expect(page.locator(save)).to_be_visible()
        box = page.locator(save).bounding_box()
        assert box is not None
        assert box["y"] >= 0, box
        assert box["y"] + box["height"] <= viewport["height"], box
        assert box["height"] >= 43.5, box
        # It is in the sheet's footer, not at the end of a scrolling list, so
        # scrolling the body as far as it goes cannot carry it away.
        page.evaluate(
            """(selector) => {
              const body = document.querySelector(`${selector} .today-sheet-body`);
              body.scrollTop = body.scrollHeight;
            }""",
            sheet,
        )
        page.wait_for_timeout(80)
        after = page.locator(save).bounding_box()
        assert after["y"] == pytest.approx(box["y"], abs=1), (box, after)
        assert errors == []
    finally:
        page.close()


@pytest.mark.parametrize("viewport", PHONES)
@pytest.mark.parametrize(
    "row,sheet",
    [("#today-log-sleep", "#sleep-sheet"), ("#today-log-weigh", "#weight-sheet")],
)
def test_no_value_in_a_sheet_is_cropped_or_ellipsised(browser, shell_server, viewport, row, sheet):
    page, errors, _ = _today_page(
        browser, shell_server,
        viewport,
        nights=[{"id": 42, "wake_date": "2026-11-01", "bed_time": "22:30",
                 "wake_time": "06:45", "quality": 4, "note": LONG_NOTE}],
        latest_weight={"date": "2026-11-01", "weight_kg": 80.4},
    )
    try:
        _open(page, row, sheet)
        geometry = _geometry(page, sheet)
        panel = geometry["panel"]
        for field in geometry["fields"]:
            assert field["overflowX"] <= 1, field
            assert not field["ellipsis"], field
            assert panel["left"] - 1 <= field["left"], field
            assert field["right"] <= panel["right"] + 1, field
        assert errors == []
    finally:
        page.close()


@pytest.mark.parametrize("viewport", PHONES)
def test_a_long_note_wraps_and_is_shown_whole(browser, shell_server, viewport):
    page, errors, _ = _today_page(
        browser, shell_server,
        viewport,
        nights=[{"id": 42, "wake_date": "2026-11-01", "bed_time": "22:30",
                 "wake_time": "06:45", "quality": 4, "note": LONG_NOTE}],
    )
    try:
        # The state the owner's screenshot was taken in: a real sentence about
        # the night, in the field that used to show the first 23 characters.
        page.locator("#today-log-sleep").click()
        expect(page.locator("#sleep-sheet")).to_be_visible()
        page.fill("#sleep-note", LONG_NOTE)
        page.wait_for_timeout(120)
        note = page.evaluate(
            """() => {
              const el = document.querySelector('#sleep-note');
              const rect = el.getBoundingClientRect();
              const line = parseFloat(getComputedStyle(el).lineHeight);
              return {
                value: el.value,
                hiddenBelow: el.scrollHeight - el.clientHeight,
                hiddenBeside: el.scrollWidth - el.clientWidth,
                height: rect.height, line,
                top: rect.top, bottom: rect.bottom,
                tag: el.tagName,
              };
            }"""
        )
        assert note["tag"] == "TEXTAREA", note
        assert note["value"] == LONG_NOTE
        # Every character the owner typed is rendered: nothing is scrolled out
        # of the field in either direction.
        assert note["hiddenBelow"] <= 1, note
        assert note["hiddenBeside"] <= 1, note
        # And it got there by wrapping, not by one very long line.
        assert note["height"] >= note["line"] * 2, note
        # The whole field is inside the sheet's scrolling body, reachable by
        # scrolling rather than cut off by it.
        geometry = _geometry(page, "#sleep-sheet")
        assert geometry["body"]["clientHeight"] > 0, geometry
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# "Make add weight also a pop up."
# --------------------------------------------------------------------------

def test_the_weight_row_opens_the_same_sheet_as_sleep_and_check_in(browser, shell_server):
    page, errors, _ = _today_page(
        browser, shell_server, PHONES[0],
        latest_weight={"date": "2026-11-01", "weight_kg": 80.4},
    )
    try:
        expect(page.locator("#weight-sheet")).to_be_hidden()
        page.locator("#today-log-weigh").click()
        expect(page.locator("#weight-sheet")).to_be_visible()
        # Same chrome as the two sheets beside it on the rail, not a new one.
        classes = page.evaluate(
            """() => ['#weight-sheet', '#sleep-sheet', '#readiness-sheet']
                 .map(id => document.querySelector(id).className.replace(' hidden', ''))"""
        )
        assert classes[0] == classes[1], classes
        assert "s6-sheet" in classes[2], classes
        expect(page.locator("#weight-sheet-title")).to_have_text("Log weight")
        assert errors == []
    finally:
        page.close()


def test_the_weight_sheet_opens_empty_and_only_quotes_the_last_weigh_in(browser, shell_server):
    """S20/N2: the last weigh-in is something to read, never something to save.

    It used to be the value in the field, so one tap on Save logged yesterday's
    number as today's weight — and ``body_metrics`` has no unique date to catch
    it. The field opens empty; the number survives as the quote line and as a
    greyed placeholder, neither of which Save can store.
    """
    page, errors, store = _today_page(
        browser, shell_server, PHONES[0],
        latest_weight={"date": "2026-11-01", "weight_kg": 80.4},
    )
    try:
        page.locator("#today-log-weigh").click()
        expect(page.locator("#weight-sheet")).to_be_visible()
        assert page.input_value("#weight-sheet-date") == page.evaluate("localDateYmd()")
        assert page.input_value("#weight-sheet-kg") == ""
        assert page.get_attribute("#weight-sheet-kg", "placeholder") == "80.4"
        # The quoted number is the server's, and it says where it came from.
        expect(page.locator("#weight-sheet-mode")).to_contain_text("80.4 kg")

        # Save with nothing typed writes nothing and says what is missing.
        page.locator("#save-weight-sheet").click()
        expect(page.locator("#weight-sheet-message")).to_have_text(
            "Enter the weight you read, in kilograms."
        )
        expect(page.locator("#weight-sheet")).to_be_visible()
        assert store["weigh_ins"] == [], store["weigh_ins"]
        assert errors == []
    finally:
        page.close()


def test_an_owner_with_no_weigh_in_yet_gets_an_empty_field_and_is_told_so(browser, shell_server):
    page, errors, _ = _today_page(browser, shell_server, PHONES[0])
    try:
        page.locator("#today-log-weigh").click()
        expect(page.locator("#weight-sheet")).to_be_visible()
        assert page.input_value("#weight-sheet-kg") == ""
        assert page.get_attribute("#weight-sheet-kg", "placeholder") == ""
        expect(page.locator("#weight-sheet-mode")).to_have_text("No weigh-in recorded yet.")
        assert errors == []
    finally:
        page.close()


def test_saving_the_sheet_writes_one_weigh_in_and_today_reports_it(browser, shell_server):
    page, errors, store = _today_page(
        browser, shell_server, PHONES[1],
        latest_weight={"date": "2026-11-01", "weight_kg": 80.4},
    )
    try:
        page.locator("#today-log-weigh").click()
        expect(page.locator("#weight-sheet")).to_be_visible()
        page.fill("#weight-sheet-kg", "79.8")
        page.locator("#save-weight-sheet").click()

        expect(page.locator("#weight-sheet")).to_be_hidden()
        # Today now says what the server kept, read back off the status route.
        expect(page.locator("#today-weigh-status")).to_have_text("79.8 kg")
        assert len(store["weigh_ins"]) == 1, store["weigh_ins"]
        saved = store["weigh_ins"][0]
        assert saved["weight_kg"] == 79.8
        assert saved["date"] == page.evaluate("localDateYmd()")
        # The existing contract, unchanged: the other measurements stay empty
        # and the write carries the idempotency key the route demands.
        assert saved["body_fat_pct"] is None and saved["waist_cm"] is None
        assert saved["notes"] == ""
        assert saved["idempotency_key"].startswith("body-")
        assert errors == []
    finally:
        page.close()


def test_a_refused_save_keeps_the_sheet_open_and_says_why(browser, shell_server):
    page, errors, store = _today_page(browser, shell_server, PHONES[0])
    try:
        page.locator("#today-log-weigh").click()
        expect(page.locator("#weight-sheet")).to_be_visible()
        page.locator("#save-weight-sheet").click()
        expect(page.locator("#weight-sheet")).to_be_visible()
        expect(page.locator("#weight-sheet-message")).to_have_text(
            "Enter the weight you read, in kilograms."
        )
        assert store["weigh_ins"] == []
        assert errors == []
    finally:
        page.close()


def test_the_trends_re_weigh_form_still_exists_and_is_untouched(browser, shell_server):
    page, errors, _ = _today_page(browser, shell_server, PHONES[0])
    try:
        # The sheet is an entry point, not a replacement: the full body-metric
        # form on Trends still takes body fat and waist, which it alone does.
        for selector in ("#body-metric-entry", "#body-form", "#weight-kg",
                         "#body-fat-pct", "#waist-cm", "#body-save"):
            assert page.locator(selector).count() == 1, selector
        assert errors == []
    finally:
        page.close()


def test_escape_closes_the_weight_sheet_from_wherever_focus_is(browser, shell_server):
    page, errors, _ = _today_page(browser, shell_server, PHONES[0])
    try:
        page.locator("#today-log-weigh").click()
        expect(page.locator("#weight-sheet")).to_be_visible()
        # The bug CI caught on the sleep sheet: focus can be outside the sheet's
        # own subtree the instant after it opens.
        page.evaluate("() => document.activeElement.blur()")
        page.keyboard.press("Escape")
        expect(page.locator("#weight-sheet")).to_be_hidden()
        assert errors == []
    finally:
        page.close()
