"""Logging cardio on a 390x844 phone, in the shipped shell (S17).

``tests/test_cardio_s17.py`` proves the server's side of the loop and
``tests/assets/cardio_review_line_check.mjs`` proves the review line; neither
can prove the thing Luka actually does, which is open Workouts on a phone, tap
one button and type three numbers. This drives the real ``index.html``,
``styles.css`` and ``app.js`` in Chromium at the owner's device width.

Static assets come from disk and every ``/api/*`` call is answered from an
in-memory list, so there is no server, no database and no real health data.
"""

from __future__ import annotations

import json
import re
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


def _cardio_page(browser, shell_server, sessions=()):
    """A signed-in Workouts tab whose cardio list is ``sessions``."""
    page = browser.new_page(viewport=dict(PHONE), has_touch=True, is_mobile=True)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    # ``posts`` is every create the page actually sent, so a double tap is
    # counted rather than inferred; ``post_answer`` lets a test make the server
    # refuse one (S22).
    store = {
        "sessions": [dict(item) for item in sessions], "next_id": 100 + len(sessions),
        "posts": [], "post_answer": None,
    }

    def handler(route, request):
        path = urlparse(request.url).path
        if path.startswith("/api/cardio-sessions"):
            body = _cardio_response(store, path, request)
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
    page.locator('[data-target="workouts-panel"]').click()
    expect(page.locator("#cardio-list")).to_be_visible()
    return page, errors, store


def _cardio_response(store, path: str, request) -> dict:
    """The four cardio routes, answered from ``store`` with the real shapes."""
    sessions = store["sessions"]
    if request.method == "GET":
        newest = sorted(sessions, key=lambda item: (item["date"], item["id"]), reverse=True)
        return {"status": 200, "payload": {"sessions": newest}}
    if request.method == "POST":
        body = json.loads(request.post_data)
        store["posts"].append(body)
        if store["post_answer"] is not None:
            answer = store["post_answer"]
            store["post_answer"] = None if answer.get("once") else answer
            return {"status": answer["status"], "payload": answer["payload"]}
        session = {"id": store["next_id"], **body}
        store["next_id"] += 1
        sessions.append(session)
        return {"status": 200, "payload": {"ok": True, "id": session["id"], "session": session}}
    session_id = int(path.rsplit("/", 1)[1])
    existing = next((item for item in sessions if item["id"] == session_id), None)
    if existing is None:
        return {"status": 404, "payload": {"detail": "Cardio session not found"}}
    if request.method == "PUT":
        existing.update(json.loads(request.post_data))
        return {"status": 200, "payload": {"ok": True, "id": session_id, "session": existing}}
    sessions.remove(existing)
    return {"status": 200, "payload": {"ok": True, "id": session_id}}


def _walk(**overrides) -> dict:
    session = {
        "id": 42, "date": "2026-10-28", "activity": "walk", "duration_min": 40,
        "distance_km": 3.4, "effort": "easy", "note": "to the seawall",
    }
    session.update(overrides)
    return session


# --------------------------------------------------------------------------
# One button, one form
# --------------------------------------------------------------------------

def test_an_empty_cardio_card_says_so_and_offers_one_action(browser, shell_server):
    page, errors, _ = _cardio_page(browser, shell_server)
    try:
        expect(page.locator("#cardio-list")).to_contain_text("No cardio logged yet")
        expect(page.locator("#add-cardio")).to_be_visible()
        expect(page.locator("#cardio-form")).to_be_hidden()
        # One clear action, not two competing ones.
        assert page.locator("#cardio-card button:visible").count() == 1
        assert errors == []
    finally:
        page.close()


def test_logging_a_walk_takes_one_tap_then_the_numbers(browser, shell_server):
    page, errors, store = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        expect(page.locator("#cardio-form")).to_be_visible()
        expect(page.locator("#add-cardio")).to_be_hidden()
        # The form opens on the field that cannot be left blank, with today's
        # date already filled in and the activity already chosen.
        expect(page.locator("#cardio-duration")).to_be_focused()
        assert page.input_value("#cardio-date") == page.evaluate("localDateYmd()")
        assert page.input_value("#cardio-activity") == "walk"

        page.fill("#cardio-duration", "40")
        page.fill("#cardio-distance", "3.4")
        page.select_option("#cardio-effort", "easy")
        page.fill("#cardio-note", "to the seawall")
        page.locator("#cardio-save").click()

        expect(page.locator("#cardio-message")).to_have_text("Cardio session saved.")
        expect(page.locator("#cardio-form")).to_be_hidden()
        expect(page.locator("#add-cardio")).to_be_visible()
        row = page.locator("#cardio-list details").first
        expect(row).to_contain_text("Walk")
        expect(row).to_contain_text("40 min · 3.4 km · easy")
        assert len(store["sessions"]) == 1
        logged = store["sessions"][0]
        assert logged["activity"] == "walk"
        assert logged["duration_min"] == 40
        assert logged["distance_km"] == 3.4
        assert logged["effort"] == "easy"
        assert logged["note"] == "to the seawall"
        # No field the owner did not fill in was sent. S22 adds exactly one, and
        # it is not a value the owner typed: it is the name of this one save.
        assert set(logged) == {
            "id", "date", "activity", "duration_min", "distance_km", "effort", "note",
            "idempotency_key",
        }
        assert re.fullmatch(r"cardio-[0-9a-f-]{36}", logged["idempotency_key"])
        assert errors == []
    finally:
        page.close()


def test_a_session_with_only_minutes_is_enough(browser, shell_server):
    page, errors, store = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        page.fill("#cardio-duration", "22")
        page.select_option("#cardio-activity", "row")
        page.locator("#cardio-save").click()
        expect(page.locator("#cardio-message")).to_have_text("Cardio session saved.")
        expect(page.locator("#cardio-list details").first).to_contain_text("22 min")
        logged = store["sessions"][0]
        assert logged["distance_km"] is None
        assert logged["effort"] == ""
        assert logged["note"] == ""
        assert errors == []
    finally:
        page.close()


def test_minutes_are_required_before_anything_is_sent(browser, shell_server):
    page, errors, store = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        page.locator("#cardio-save").click()
        expect(page.locator("#cardio-message")).to_have_text("Enter how many minutes it lasted.")
        expect(page.locator("#cardio-form")).to_be_visible()
        assert store["sessions"] == []
        assert errors == []
    finally:
        page.close()


def test_cancel_closes_the_form_without_logging_anything(browser, shell_server):
    page, errors, store = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        page.fill("#cardio-duration", "40")
        page.locator("#cardio-cancel").click()
        expect(page.locator("#cardio-form")).to_be_hidden()
        expect(page.locator("#add-cardio")).to_be_focused()
        assert store["sessions"] == []
        # Reopening offers a clean form, not the abandoned draft.
        page.locator("#add-cardio").click()
        assert page.input_value("#cardio-duration") == ""
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# One tap, one session (S22, code review N7-N9; visual review s01, p41)
# --------------------------------------------------------------------------

def test_two_taps_on_save_send_one_create(browser, shell_server):
    """Save is an inline form, not a sheet, so a double tap is easy to do.

    Both clicks are dispatched in one task, which is what a double tap is: the
    first call disables the control before it yields, so the second never
    reaches a handler at all.
    """
    page, errors, store = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        page.fill("#cardio-duration", "40")
        page.evaluate("""() => {
          const save = document.querySelector('#cardio-save');
          save.click();
          window.__disabledBetweenTaps = save.disabled;
          save.click();
        }""")
        expect(page.locator("#cardio-message")).to_have_text("Cardio session saved.")
        assert page.evaluate("window.__disabledBetweenTaps") is True
        assert len(store["posts"]) == 1, store["posts"]
        assert len(store["sessions"]) == 1
        assert errors == []
    finally:
        page.close()


def test_a_retried_save_carries_the_key_the_first_attempt_used(browser, shell_server):
    """So an answer that was lost on the way back cannot append a second walk."""
    page, errors, store = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        page.fill("#cardio-duration", "40")
        store["post_answer"] = {
            "status": 503, "once": True,
            "payload": {"detail": "Synthetic failure: the reply was lost."},
        }
        page.locator("#cardio-save").click()
        expect(page.locator("#cardio-message")).to_contain_text("Synthetic failure")
        # The form is still there, with the numbers still in it, and usable.
        expect(page.locator("#cardio-form")).to_be_visible()
        assert page.locator("#cardio-save").is_enabled()
        page.locator("#cardio-save").click()
        expect(page.locator("#cardio-message")).to_have_text("Cardio session saved.")
        assert len(store["posts"]) == 2
        assert store["posts"][0]["idempotency_key"] == store["posts"][1]["idempotency_key"]
        # A second, separately opened session is a different intention.
        page.locator("#add-cardio").click()
        page.fill("#cardio-duration", "20")
        page.locator("#cardio-save").click()
        expect(page.locator("#cardio-message")).to_have_text("Cardio session saved.")
        assert store["posts"][2]["idempotency_key"] != store["posts"][0]["idempotency_key"]
        assert errors == []
    finally:
        page.close()


def test_a_refused_save_reads_as_a_sentence_above_the_button_that_caused_it(browser, shell_server):
    """Code review N8 / visual review s01: this printed "[object Object]"."""
    page, errors, store = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        page.fill("#cardio-duration", "2000")
        store["post_answer"] = {"status": 422, "payload": {"detail": [{
            "type": "less_than_equal", "loc": ["body", "duration_min"],
            "msg": "Input should be less than or equal to 1440", "input": 2000,
        }]}}
        page.locator("#cardio-save").click()
        message = page.locator("#cardio-message")
        expect(message).to_have_text("Duration min: Input should be less than or equal to 1440.")
        assert "object Object" not in message.inner_text()
        # An error, in the colour the rest of the app says error in: the panel's
        # own secondary ink would otherwise print a 422 as a quiet hint.
        assert message.get_attribute("class") == "message error"
        assert page.evaluate("""() => {
          const colour = getComputedStyle(document.querySelector('#cardio-message')).color;
          const probe = document.createElement('span');
          probe.style.color = 'var(--danger)';
          document.body.append(probe);
          const danger = getComputedStyle(probe).color;
          probe.remove();
          return {colour, danger};
        }""") == page.evaluate("""() => {
          const probe = document.createElement('span');
          probe.style.color = 'var(--danger)';
          document.body.append(probe);
          const danger = getComputedStyle(probe).color;
          probe.remove();
          return {colour: danger, danger};
        }""")
        # And on screen without scrolling: above Save, inside the viewport.
        geometry = page.evaluate("""() => {
          const box = document.querySelector('#cardio-message').getBoundingClientRect();
          const save = document.querySelector('#cardio-save').getBoundingClientRect();
          return {top: box.top, bottom: box.bottom, save: save.top,
                  height: window.innerHeight, scrolled: window.scrollY};
        }""")
        assert geometry["bottom"] <= geometry["save"] + 1, geometry
        assert 0 <= geometry["top"] and geometry["bottom"] <= geometry["height"], geometry
        # Nothing was logged, and the form kept the numbers.
        assert store["sessions"] == []
        assert page.input_value("#cardio-duration") == "2000"
        assert page.locator("#cardio-save").is_enabled()
        assert errors == []
    finally:
        page.close()


def test_saving_hands_focus_back_to_the_action_that_opened_the_form(browser, shell_server):
    """Code review N9: Save hid the focused field and dropped focus to nowhere."""
    page, errors, _ = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        page.fill("#cardio-duration", "40")
        page.locator("#cardio-save").click()
        expect(page.locator("#cardio-message")).to_have_text("Cardio session saved.")
        expect(page.locator("#add-cardio")).to_be_focused()
        assert errors == []
    finally:
        page.close()


def test_deleting_hands_focus_back_rather_than_to_the_removed_row(browser, shell_server):
    page, errors, _ = _cardio_page(browser, shell_server, [_walk()])
    try:
        row = page.locator('#cardio-list details[data-cardio-id="42"]')
        row.locator("summary").click()
        page.once("dialog", lambda dialog: dialog.accept())
        row.locator('button[data-action="delete-cardio"]').click()
        expect(page.locator("#cardio-message")).to_have_text("Cardio session deleted.")
        expect(page.locator("#add-cardio")).to_be_focused()
        assert errors == []
    finally:
        page.close()


def test_the_message_is_still_readable_once_the_form_has_closed(browser, shell_server):
    """It lives beside the controls, not inside the part that gets hidden."""
    page, errors, _ = _cardio_page(browser, shell_server)
    try:
        page.locator("#add-cardio").click()
        page.fill("#cardio-duration", "40")
        page.locator("#cardio-save").click()
        expect(page.locator("#cardio-form")).to_be_hidden()
        expect(page.locator("#cardio-actions")).to_be_hidden()
        expect(page.locator("#cardio-message")).to_be_visible()
        expect(page.locator("#cardio-message")).to_have_text("Cardio session saved.")
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# Editing and deleting what is already there
# --------------------------------------------------------------------------

def test_edit_reopens_the_same_form_on_the_rows_own_values(browser, shell_server):
    page, errors, store = _cardio_page(browser, shell_server, [_walk()])
    try:
        row = page.locator('#cardio-list details[data-cardio-id="42"]')
        expect(row).to_contain_text("40 min · 3.4 km · easy")
        row.locator("summary").click()
        row.locator('button[data-action="edit-cardio"]').click()

        expect(page.locator("#cardio-form")).to_be_visible()
        expect(page.locator("#cardio-form-mode")).to_contain_text("Editing walk from")
        assert page.input_value("#cardio-duration") == "40"
        assert page.input_value("#cardio-distance") == "3.4"
        assert page.input_value("#cardio-effort") == "easy"
        assert page.input_value("#cardio-date") == "2026-10-28"
        assert page.input_value("#cardio-note") == "to the seawall"

        page.fill("#cardio-duration", "55")
        page.select_option("#cardio-activity", "bike")
        page.locator("#cardio-save").click()

        expect(page.locator("#cardio-message")).to_have_text("Cardio session updated.")
        expect(page.locator("#cardio-form")).to_be_hidden()
        updated = page.locator('#cardio-list details[data-cardio-id="42"]')
        expect(updated).to_contain_text("Bike")
        expect(updated).to_contain_text("55 min")
        # An edit replaces one session; it never adds a second.
        assert len(store["sessions"]) == 1
        assert store["sessions"][0]["duration_min"] == 55
        assert errors == []
    finally:
        page.close()


def test_delete_asks_first_and_then_removes_only_that_session(browser, shell_server):
    page, errors, store = _cardio_page(
        browser, shell_server, [_walk(), _walk(id=43, date="2026-10-29", activity="run")]
    )
    try:
        row = page.locator('#cardio-list details[data-cardio-id="43"]')
        row.locator("summary").click()

        # Dismissed: nothing is deleted.
        page.once("dialog", lambda dialog: dialog.dismiss())
        row.locator('button[data-action="delete-cardio"]').click()
        expect(page.locator('#cardio-list details[data-cardio-id="43"]')).to_have_count(1)
        assert len(store["sessions"]) == 2

        prompts: list[str] = []

        def accept(dialog):
            prompts.append(dialog.message)
            dialog.accept()

        page.once("dialog", accept)
        row.locator('button[data-action="delete-cardio"]').click()
        expect(page.locator('#cardio-list details[data-cardio-id="43"]')).to_have_count(0)
        expect(page.locator('#cardio-list details[data-cardio-id="42"]')).to_have_count(1)
        expect(page.locator("#cardio-message")).to_have_text("Cardio session deleted.")
        assert prompts and "not kept anywhere else" in prompts[0]
        assert [item["id"] for item in store["sessions"]] == [42]
        assert errors == []
    finally:
        page.close()


def test_the_list_is_newest_first_and_a_note_is_shown_as_text(browser, shell_server):
    page, errors, _ = _cardio_page(browser, shell_server, [
        _walk(id=42, date="2026-10-26"),
        _walk(id=43, date="2026-10-30", activity="run", note="<img src=x onerror=1>"),
    ])
    try:
        rows = page.locator("#cardio-list details")
        expect(rows).to_have_count(2)
        assert rows.nth(0).get_attribute("data-cardio-id") == "43"
        assert rows.nth(1).get_attribute("data-cardio-id") == "42"
        newest = rows.nth(0)
        newest.locator("summary").click()
        expect(newest).to_contain_text("<img src=x onerror=1>")
        assert page.locator("#cardio-list img").count() == 0
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# It has to fit the phone
# --------------------------------------------------------------------------

@pytest.mark.parametrize("viewport", [{"width": 390, "height": 844}, {"width": 430, "height": 932}])
def test_the_cardio_card_fits_the_phone_with_tappable_controls(browser, shell_server, viewport):
    page, errors, _ = _cardio_page(browser, shell_server, [_walk()])
    try:
        page.set_viewport_size(viewport)
        page.locator("#add-cardio").click()
        page.locator('#cardio-list details[data-cardio-id="42"] summary').click()
        geometry = page.evaluate("""() => {
          const card = document.querySelector('#cardio-card, .cardio-card');
          const box = card.getBoundingClientRect();
          const controls = [...card.querySelectorAll('button, input, select')]
            .filter(node => node.getClientRects().length)
            .map(node => {
              const rect = node.getBoundingClientRect();
              return {id: node.id || node.dataset.action, left: rect.left, right: rect.right, height: rect.height};
            });
          return {scroll: document.documentElement.scrollWidth, card: {left: box.left, right: box.right}, controls};
        }""")
        assert geometry["scroll"] <= viewport["width"] + 1, geometry
        assert geometry["controls"]
        for control in geometry["controls"]:
            assert geometry["card"]["left"] - 1 <= control["left"], control
            assert control["right"] <= geometry["card"]["right"] + 1, control
            assert control["height"] >= 43.5, control
        assert errors == []
    finally:
        page.close()
