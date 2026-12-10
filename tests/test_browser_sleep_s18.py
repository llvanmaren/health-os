"""Logging sleep on a 390x844 phone, in the shipped shell (S18).

``tests/test_sleep_s18.py`` proves the server's side of the loop and
``tests/assets/sleep_review_line_check.mjs`` proves the review line and the
prefill; neither can prove the thing Luka actually does, which is pick up a
phone in the morning, tap one row on Today and tap Save. This drives the real
``index.html``, ``styles.css`` and ``app.js`` in Chromium at the owner's device
width.

Static assets come from disk and every ``/api/*`` call is answered from an
in-memory list, so there is no server, no database and no real health data.
"""

from __future__ import annotations

import json
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import (  # noqa: F401
    AUTH_OK,
    STATUS_OK,
    browser,
    shell_server,
)

PHONE = {"width": 390, "height": 844}


def _duration(bed_time: str, wake_time: str) -> int:
    """The server's own arithmetic, so the fake answers what the real one would."""
    bed = int(bed_time[:2]) * 60 + int(bed_time[3:])
    wake = int(wake_time[:2]) * 60 + int(wake_time[3:])
    return (wake - bed) % 1440


def _view(night: dict) -> dict:
    """One night as the API hands it out: the duration is derived, not stored."""
    return dict(night) | {"duration_min": _duration(night["bed_time"], night["wake_time"])}


def _sleep_page(browser, shell_server, nights=()):
    """A signed-in Today tab whose sleep history is ``nights``."""
    page = browser.new_page(viewport=dict(PHONE), has_touch=True, is_mobile=True)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    store = {"nights": [dict(item) for item in nights], "next_id": 100 + len(nights)}

    def handler(route, request):
        path = urlparse(request.url).path
        if path.startswith("/api/sleep-nights"):
            body = _sleep_response(store, path, request)
            route.fulfill(
                status=body["status"],
                content_type="application/json",
                headers={"Cache-Control": "no-store, private"},
                body=json.dumps(body["payload"]),
            )
            return
        payload = AUTH_OK if path.startswith("/api/auth/status") else STATUS_OK
        route.fulfill(
            status=200,
            content_type="application/json",
            headers={"Cache-Control": "no-store, private"},
            body=json.dumps(payload),
        )

    page.route("**/api/**", handler)
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    expect(page.locator("#today-log-sleep")).to_be_visible()
    return page, errors, store


def _sleep_response(store, path: str, request) -> dict:
    """The four sleep routes, answered from ``store`` with the real shapes."""
    nights = store["nights"]
    if request.method == "GET":
        newest = sorted(nights, key=lambda item: item["wake_date"], reverse=True)
        return {"status": 200, "payload": {"nights": [_view(item) for item in newest]}}
    if request.method == "POST":
        sent = json.loads(request.post_data)
        existing = next((item for item in nights if item["wake_date"] == sent["wake_date"]), None)
        if existing is not None:
            existing.update(sent)
            return {"status": 200, "payload": {
                "ok": True, "id": existing["id"], "created": False, "night": _view(existing)}}
        night = {"id": store["next_id"], **sent}
        store["next_id"] += 1
        nights.append(night)
        return {"status": 200, "payload": {
            "ok": True, "id": night["id"], "created": True, "night": _view(night)}}
    night_id = int(path.rsplit("/", 1)[1])
    existing = next((item for item in nights if item["id"] == night_id), None)
    if existing is None:
        return {"status": 404, "payload": {"detail": "Sleep night not found"}}
    if request.method == "PUT":
        sent = json.loads(request.post_data)
        clash = next((item for item in nights
                      if item["wake_date"] == sent["wake_date"] and item["id"] != night_id), None)
        if clash is not None:
            return {"status": 409,
                    "payload": {"detail": "Another night is already logged for that date"}}
        existing.update(sent)
        return {"status": 200, "payload": {"ok": True, "id": night_id, "night": _view(existing)}}
    nights.remove(existing)
    return {"status": 200, "payload": {"ok": True, "id": night_id}}


def _night(page, **overrides) -> dict:
    """A night attributed to the morning the page thinks it is."""
    night = {
        "id": 42, "wake_date": page.evaluate("localDateYmd()"),
        "bed_time": "22:30", "wake_time": "06:45", "quality": 4, "note": "slept well",
    }
    night.update(overrides)
    return night


def _yesterday(page) -> str:
    return page.evaluate(
        "localDateYmd(new Date(Date.now() - 24 * 60 * 60 * 1000))"
    )


# --------------------------------------------------------------------------
# One row, one sheet
# --------------------------------------------------------------------------

def test_an_unlogged_morning_says_so_on_the_rail(browser, shell_server):
    page, errors, _ = _sleep_page(browser, shell_server)
    try:
        expect(page.locator("#today-sleep-status")).to_have_text("No sleep logged for last night.")
        expect(page.locator("#today-sleep-action")).to_have_text("Log sleep")
        expect(page.locator("#today-sleep-detail")).to_be_empty()
        expect(page.locator("#sleep-sheet")).to_be_hidden()
        assert errors == []
    finally:
        page.close()


def test_logging_last_night_is_one_tap_to_open_and_one_to_save(browser, shell_server):
    page, errors, store = _sleep_page(browser, shell_server)
    try:
        page.locator("#today-log-sleep").click()
        expect(page.locator("#sleep-sheet")).to_be_visible()
        # The whole night is already filled in: the target times, and the
        # morning the owner is standing in. Nothing has to be typed.
        assert page.input_value("#sleep-wake-date") == page.evaluate("localDateYmd()")
        assert page.input_value("#sleep-bed-time") == "22:00"
        assert page.input_value("#sleep-wake-time") == "07:00"
        assert page.input_value("#sleep-quality") == ""
        assert page.input_value("#sleep-note") == ""
        expect(page.locator("#sleep-duration")).to_have_text("9h between those times.")
        expect(page.locator("#delete-sleep")).to_be_hidden()

        page.locator("#save-sleep").click()

        expect(page.locator("#sleep-sheet")).to_be_hidden()
        expect(page.locator("#today-sleep-status")).to_have_text("9h")
        expect(page.locator("#today-sleep-action")).to_have_text("Edit sleep")
        assert len(store["nights"]) == 1
        logged = store["nights"][0]
        assert logged["bed_time"] == "22:00"
        assert logged["wake_time"] == "07:00"
        assert logged["quality"] is None
        assert logged["note"] == ""
        # No duration and no field the owner did not fill in was sent.
        assert set(logged) == {"id", "wake_date", "bed_time", "wake_time", "quality", "note"}
        assert errors == []
    finally:
        page.close()


def test_the_echo_follows_the_times_being_typed(browser, shell_server):
    page, errors, _ = _sleep_page(browser, shell_server)
    try:
        page.locator("#today-log-sleep").click()
        page.fill("#sleep-bed-time", "23:15")
        expect(page.locator("#sleep-duration")).to_have_text("7h 45m between those times.")
        page.fill("#sleep-wake-time", "05:00")
        expect(page.locator("#sleep-duration")).to_have_text("5h 45m between those times.")
        # Equal times describe no night, so there is nothing to echo.
        page.fill("#sleep-wake-time", "23:15")
        expect(page.locator("#sleep-duration")).to_be_empty()
        assert errors == []
    finally:
        page.close()


def test_a_night_needs_two_different_times_before_anything_is_sent(browser, shell_server):
    page, errors, store = _sleep_page(browser, shell_server)
    try:
        page.locator("#today-log-sleep").click()
        page.fill("#sleep-wake-time", "22:00")
        page.locator("#save-sleep").click()
        expect(page.locator("#sleep-message")).to_have_text(
            "Enter a bedtime and a different wake time."
        )
        expect(page.locator("#sleep-sheet")).to_be_visible()
        assert store["nights"] == []
        assert errors == []
    finally:
        page.close()


def test_quality_and_a_note_are_optional_and_kept_when_given(browser, shell_server):
    page, errors, store = _sleep_page(browser, shell_server)
    try:
        page.locator("#today-log-sleep").click()
        page.select_option("#sleep-quality", "5")
        page.fill("#sleep-note", "<img src=x onerror=1>")
        page.locator("#save-sleep").click()
        expect(page.locator("#today-sleep-detail")).to_have_text("22:00 – 07:00 · quality 5 of 5")
        logged = store["nights"][0]
        assert logged["quality"] == 5
        assert logged["note"] == "<img src=x onerror=1>"
        # The note is text on the rail, never markup.
        assert page.locator("#day-loop-rail img").count() == 0
        assert errors == []
    finally:
        page.close()


def test_closing_the_sheet_logs_nothing_and_returns_focus_to_the_row(browser, shell_server):
    page, errors, store = _sleep_page(browser, shell_server)
    try:
        page.locator("#today-log-sleep").click()
        page.fill("#sleep-bed-time", "01:30")
        page.locator("#close-sleep").click()
        expect(page.locator("#sleep-sheet")).to_be_hidden()
        expect(page.locator("#today-log-sleep")).to_be_focused()
        assert store["nights"] == []
        # Reopening offers the prefilled night, not the abandoned draft.
        page.locator("#today-log-sleep").click()
        assert page.input_value("#sleep-bed-time") == "22:00"
        assert errors == []
    finally:
        page.close()


def test_escape_closes_the_sheet_without_logging_anything(browser, shell_server):
    page, errors, store = _sleep_page(browser, shell_server)
    try:
        page.locator("#today-log-sleep").click()
        expect(page.locator("#close-sleep")).to_be_focused()
        page.keyboard.press("Escape")
        expect(page.locator("#sleep-sheet")).to_be_hidden()

        # And from outside the sheet's own subtree. Focus lands there for an
        # instant after the sheet opens, and stays there after a tap on the
        # backdrop, so a modal that only listens to itself cannot be dismissed.
        page.locator("#today-log-sleep").click()
        expect(page.locator("#sleep-sheet")).to_be_visible()
        page.evaluate("() => document.activeElement.blur()")
        page.keyboard.press("Escape")
        expect(page.locator("#sleep-sheet")).to_be_hidden()

        assert store["nights"] == []
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# Editing and deleting the night that is already there
# --------------------------------------------------------------------------

def test_the_rail_shows_a_logged_night_and_reopens_it_for_editing(browser, shell_server):
    page, errors, store = _sleep_page(browser, shell_server)
    night = _night(page)
    store["nights"].append(dict(night))
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    try:
        expect(page.locator("#today-sleep-status")).to_have_text("8h 15m")
        expect(page.locator("#today-sleep-detail")).to_have_text("22:30 – 06:45 · quality 4 of 5")
        page.locator("#today-log-sleep").click()

        expect(page.locator("#sleep-form-mode")).to_contain_text("Editing the night you logged")
        assert page.input_value("#sleep-bed-time") == "22:30"
        assert page.input_value("#sleep-wake-time") == "06:45"
        assert page.input_value("#sleep-quality") == "4"
        assert page.input_value("#sleep-note") == "slept well"
        expect(page.locator("#delete-sleep")).to_be_visible()

        page.fill("#sleep-wake-time", "07:30")
        page.locator("#save-sleep").click()

        expect(page.locator("#sleep-sheet")).to_be_hidden()
        expect(page.locator("#today-sleep-status")).to_have_text("9h")
        # Saving the same morning edits one night; it never adds a second.
        assert len(store["nights"]) == 1
        assert store["nights"][0]["wake_time"] == "07:30"
        assert errors == []
    finally:
        page.close()


def test_delete_asks_first_and_then_leaves_the_morning_unlogged(browser, shell_server):
    page, errors, store = _sleep_page(browser, shell_server)
    store["nights"].append(_night(page))
    store["nights"].append(_night(page, id=43, wake_date=_yesterday(page)))
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    try:
        page.locator("#today-log-sleep").click()

        # Dismissed: nothing is deleted.
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator("#delete-sleep").click()
        expect(page.locator("#sleep-sheet")).to_be_visible()
        assert len(store["nights"]) == 2

        prompts: list[str] = []

        def accept(dialog):
            prompts.append(dialog.message)
            dialog.accept()

        page.once("dialog", accept)
        page.locator("#delete-sleep").click()

        expect(page.locator("#sleep-sheet")).to_be_hidden()
        expect(page.locator("#today-sleep-status")).to_have_text("No sleep logged for last night.")
        assert prompts and "not kept anywhere else" in prompts[0]
        # Only this morning's night went; the night before it is untouched.
        assert [item["id"] for item in store["nights"]] == [43]
        assert errors == []
    finally:
        page.close()


def test_the_previous_nights_times_carry_over_to_an_unlogged_morning(browser, shell_server):
    page, errors, _ = _sleep_page(browser, shell_server)
    page.close()
    page, errors, store = _sleep_page(browser, shell_server)
    store["nights"].append(
        _night(page, id=50, wake_date=_yesterday(page), bed_time="23:45", wake_time="07:15")
    )
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    try:
        # This morning is not logged, so the row still asks for it.
        expect(page.locator("#today-sleep-status")).to_have_text("No sleep logged for last night.")
        page.locator("#today-log-sleep").click()
        expect(page.locator("#sleep-form-mode")).to_contain_text("carried over")
        assert page.input_value("#sleep-bed-time") == "23:45"
        assert page.input_value("#sleep-wake-time") == "07:15"
        # The judgement about last night is not carried into tonight.
        assert page.input_value("#sleep-quality") == ""
        assert page.input_value("#sleep-note") == ""
        assert page.input_value("#sleep-wake-date") == page.evaluate("localDateYmd()")
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# S20/N1: the morning field cannot be pointed at somebody else's night
# --------------------------------------------------------------------------

def test_changing_the_morning_to_a_logged_one_edits_that_night_instead(browser, shell_server):
    """The 22:00 -> 07:00 prefill must never land on a night already logged.

    The owner opens "Log sleep" for an unlogged morning, then corrects the date
    to the morning they actually mean — which already has a night. Saving used
    to POST, and the server answers a POST by *editing* the night that morning
    owns, so a real night was replaced by a prefill. The sheet now hands that
    night over: same times, same quality, same note, named as an edit.
    """
    page, errors, store = _sleep_page(browser, shell_server)
    yesterday = _yesterday(page)
    store["nights"].append(
        _night(page, id=43, wake_date=yesterday, bed_time="23:10", wake_time="06:20",
               quality=2, note="restless")
    )
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    try:
        page.locator("#today-log-sleep").click()
        # A fresh log for this morning: last night's times carried over, no Delete.
        expect(page.locator("#sleep-title")).to_have_text("Log sleep")
        expect(page.locator("#delete-sleep")).to_be_hidden()

        page.fill("#sleep-wake-date", yesterday)

        expect(page.locator("#sleep-title")).to_have_text("Edit sleep")
        expect(page.locator("#sleep-form-mode")).to_contain_text("already has a night logged")
        expect(page.locator("#sleep-form-mode")).to_contain_text("Editing the night you logged")
        expect(page.locator("#delete-sleep")).to_be_visible()
        assert page.input_value("#sleep-bed-time") == "23:10"
        assert page.input_value("#sleep-wake-time") == "06:20"
        assert page.input_value("#sleep-quality") == "2"
        assert page.input_value("#sleep-note") == "restless"

        page.locator("#save-sleep").click()
        expect(page.locator("#sleep-sheet")).to_be_hidden()
        # One night, still that morning's own, with nothing overwritten.
        assert len(store["nights"]) == 1, store["nights"]
        saved = store["nights"][0]
        assert saved["id"] == 43
        assert (saved["bed_time"], saved["wake_time"]) == ("23:10", "06:20")
        assert saved["quality"] == 2 and saved["note"] == "restless"
        assert errors == []
    finally:
        page.close()


def test_changing_the_morning_back_to_a_free_one_is_a_fresh_log_again(browser, shell_server):
    """Handing a night back must not take it with you.

    If the adopted edit kept its id, saving on another morning would PUT — and
    move the night off the morning it belongs to.
    """
    page, errors, store = _sleep_page(browser, shell_server)
    yesterday = _yesterday(page)
    two_days_ago = page.evaluate(
        "localDateYmd(new Date(Date.now() - 2 * 24 * 60 * 60 * 1000))"
    )
    store["nights"].append(
        _night(page, id=43, wake_date=yesterday, bed_time="23:10", wake_time="06:20")
    )
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    try:
        page.locator("#today-log-sleep").click()
        page.fill("#sleep-wake-date", yesterday)
        expect(page.locator("#sleep-title")).to_have_text("Edit sleep")

        page.fill("#sleep-wake-date", two_days_ago)

        expect(page.locator("#sleep-title")).to_have_text("Log sleep")
        expect(page.locator("#delete-sleep")).to_be_hidden()
        page.locator("#save-sleep").click()
        expect(page.locator("#sleep-sheet")).to_be_hidden()
        # Two nights: the one that was there, and the new one. Nothing moved.
        assert sorted(item["wake_date"] for item in store["nights"]) == [two_days_ago, yesterday]
        assert [item["id"] for item in store["nights"] if item["wake_date"] == yesterday] == [43]
        assert errors == []
    finally:
        page.close()


def test_the_sheet_opened_on_a_logged_night_says_it_is_an_edit(browser, shell_server):
    """The heading names the mode: a carried prefill looks like a saved night."""
    page, errors, store = _sleep_page(browser, shell_server)
    store["nights"].append(_night(page))
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    try:
        page.locator("#today-log-sleep").click()
        expect(page.locator("#sleep-title")).to_have_text("Edit sleep")
        page.locator("#close-sleep").click()
        # Deleting it leaves the morning unlogged, so the sheet asks again.
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#today-log-sleep").click()
        page.locator("#delete-sleep").click()
        expect(page.locator("#sleep-sheet")).to_be_hidden()
        page.locator("#today-log-sleep").click()
        expect(page.locator("#sleep-title")).to_have_text("Log sleep")
        assert errors == []
    finally:
        page.close()


def test_moving_a_night_onto_a_logged_morning_is_refused_in_the_sheet(browser, shell_server):
    page, errors, store = _sleep_page(browser, shell_server)
    yesterday = _yesterday(page)
    store["nights"].append(_night(page))
    store["nights"].append(_night(page, id=43, wake_date=yesterday))
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    try:
        page.locator("#today-log-sleep").click()
        page.fill("#sleep-wake-date", yesterday)
        page.locator("#save-sleep").click()
        expect(page.locator("#sleep-message")).to_contain_text(
            "Another night is already logged for that date"
        )
        expect(page.locator("#sleep-sheet")).to_be_visible()
        # Neither night moved and neither was absorbed into the other.
        assert sorted(item["wake_date"] for item in store["nights"]) == sorted(
            [yesterday, page.evaluate("localDateYmd()")]
        )
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# It has to fit the phone
# --------------------------------------------------------------------------

@pytest.mark.parametrize("viewport", [{"width": 390, "height": 844}, {"width": 430, "height": 932}])
def test_the_sleep_sheet_fits_the_phone_with_tappable_controls(browser, shell_server, viewport):
    page, errors, store = _sleep_page(browser, shell_server)
    store["nights"].append(_night(page))
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    try:
        page.set_viewport_size(viewport)
        page.locator("#today-log-sleep").click()
        geometry = page.evaluate("""() => {
          const sheet = document.querySelector('#sleep-sheet .sleep-sheet');
          const box = sheet.getBoundingClientRect();
          const controls = [...sheet.querySelectorAll('button, input, select')]
            .filter(node => node.getClientRects().length)
            .map(node => {
              const rect = node.getBoundingClientRect();
              return {id: node.id, left: rect.left, right: rect.right, height: rect.height};
            });
          return {scroll: document.documentElement.scrollWidth, sheet: {left: box.left, right: box.right}, controls};
        }""")
        assert geometry["scroll"] <= viewport["width"] + 1, geometry
        assert geometry["controls"]
        for control in geometry["controls"]:
            assert geometry["sheet"]["left"] - 1 <= control["left"], control
            assert control["right"] <= geometry["sheet"]["right"] + 1, control
            assert control["height"] >= 43.5, control
        assert errors == []
    finally:
        page.close()


def test_the_rail_row_is_one_tappable_control_beside_the_others(browser, shell_server):
    page, errors, _ = _sleep_page(browser, shell_server)
    try:
        geometry = page.evaluate("""() => {
          const rows = [...document.querySelectorAll('#day-loop-rail .day-loop-row')]
            .filter(node => node.getClientRects().length);
          return rows.map(node => {
            const rect = node.getBoundingClientRect();
            return {id: node.id, loop: node.dataset.loopRow, height: rect.height, width: rect.width};
          });
        }""")
        rows = {row["loop"]: row for row in geometry}
        assert "sleep" in rows, geometry
        assert rows["sleep"]["height"] >= 43.5, rows["sleep"]
        # The sleep row is the same shape as the rows it sits beside, not a
        # special case that happens to be on the same list.
        assert rows["sleep"]["width"] == pytest.approx(rows["weigh"]["width"], abs=1)
        assert errors == []
    finally:
        page.close()
