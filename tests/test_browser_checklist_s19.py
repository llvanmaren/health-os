"""Ticking the daily checklist on a 390x844 phone, in the shipped shell (S19).

``tests/test_checklist_s19.py`` proves the server's side of the loop and
``tests/assets/checklist_review_line_check.mjs`` proves the review line;
neither can prove the thing Luka actually does, which is open Today in the
morning and tap three rows. This drives the real ``index.html``, ``styles.css``
and ``app.js`` in Chromium at the owner's device width.

Static assets come from disk and every ``/api/*`` call is answered from an
in-memory list that keeps the server's own shapes — including the counts, which
the card is only ever allowed to quote. There is no server, no database and no
real health data.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import (  # noqa: F401
    AUTH_OK,
    STATUS_OK,
    browser,
    shell_server,
)
from tests.browser_bounds import bounded

PHONE = {"width": 390, "height": 844}
# The day the server would name, which for every test but the midnight one is
# the day the browser is standing in. The card is always the server's own day,
# so a fixed date here would make every tick look like the stale-day case S22
# added (code review N13).
TODAY = date.today().isoformat()
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()


class Store:
    """The two checklist tables, in memory, with the server's own day view."""

    def __init__(self, names=(), done=(), day=TODAY):
        self.day = day
        self.items = [
            {"id": 10 + index, "name": name, "position": index,
             "start_date": "2026-10-01", "archived_on": None, "archived": False}
            for index, name in enumerate(names)
        ]
        self.next_id = 10 + len(self.items)
        self.ticks = {(10 + index, day) for index in done}
        # Every write the page actually sent, and a way to make a read fail.
        self.writes = []
        self.read_fails = False

    def active(self):
        return [item for item in sorted(self.items, key=lambda row: (row["position"], row["id"]))
                if not item["archived"]]

    def view(self):
        items = [{"id": item["id"], "name": item["name"], "position": item["position"],
                  "done": (item["id"], self.day) in self.ticks} for item in self.active()]
        return {
            "date": self.day,
            "items": items,
            "done_count": sum(1 for item in items if item["done"]),
            "total_count": len(items),
            "all_items": sorted(self.items, key=lambda row: (row["position"], row["id"])),
        }

    def find(self, item_id):
        return next((item for item in self.items if item["id"] == item_id), None)

    def respond(self, path, request) -> dict:
        if request.method == "GET":
            if self.read_fails:
                return {"status": 500, "payload": {"detail": "Synthetic read failure."}}
            return {"status": 200, "payload": self.view()}
        body = json.loads(request.post_data)
        self.writes.append({"path": path, "body": body})
        if path == "/api/checklist/items":
            self.items.append({
                "id": self.next_id, "name": body["name"], "position": len(self.items),
                "start_date": self.day, "archived_on": None, "archived": False,
            })
            created = self.next_id
            self.next_id += 1
            return {"status": 200, "payload": {"ok": True, "id": created, "checklist": self.view()}}
        item_id = int(path.split("/api/checklist/items/", 1)[1].split("/", 1)[0])
        item = self.find(item_id)
        if item is None:
            return {"status": 404, "payload": {"detail": "Checklist item not found"}}
        if path.endswith("/check"):
            # `done` has no default on the server, so a tick that does not say
            # which way it goes is a 422 here too rather than a stub crash.
            if not isinstance(body.get("done"), bool):
                return {"status": 422, "payload": {"detail": [{
                    "type": "bool_type", "loc": ["body", "done"],
                    "msg": "Input should be a valid boolean"}]}}
            # The server refuses a day that has not happened yet (S22, N13).
            if body["date"] > date.today().isoformat():
                return {"status": 422, "payload": {
                    "detail": "That day has not happened yet. Tick the item on the day you did it."}}
            key = (item_id, body["date"])
            self.ticks.discard(key)
            if body["done"]:
                self.ticks.add(key)
        elif path.endswith("/position"):
            order = [row["id"] for row in self.active()]
            index = order.index(item_id)
            other = index - 1 if body["direction"] == "up" else index + 1
            if 0 <= other < len(order):
                order[index], order[other] = order[other], order[index]
                for position, moved in enumerate(order):
                    self.find(moved)["position"] = position
        elif item["archived"] and not bool(body.get("archived")):
            # Putting an item back adds a new one starting today and leaves the
            # archived one exactly as it is (S22, code review N12).
            item_id = self.next_id
            self.items.append({
                "id": item_id, "name": body["name"], "position": len(self.items),
                "start_date": self.day, "archived_on": None, "archived": False,
            })
            self.next_id += 1
        else:
            item["name"] = body["name"]
            item["archived"] = bool(body.get("archived"))
            item["archived_on"] = self.day if item["archived"] else None
        return {"status": 200, "payload": {"ok": True, "id": item_id, "checklist": self.view()}}


def _today_page(browser, shell_server, store):
    """A signed-in Today tab whose checklist is ``store``."""
    page = browser.new_page(viewport=dict(PHONE), has_touch=True, is_mobile=True)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    # The shell captures `fetch` when it builds its API client, so the hook has
    # to be in place before any page script runs. With it, a test can hold one
    # checklist *read* back and make its reply land after a write the owner made
    # afterwards — which is the race in code review N14, and cannot be staged
    # from the stub, because the stub answers in arrival order.
    page.add_init_script("""
      window.__holdChecklistRead = 0;
      const real = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const method = ((init && init.method) || 'GET').toUpperCase();
        const url = String(typeof input === 'string' ? input : input.url);
        const sent = real(input, init);
        if (method === 'GET' && url.includes('/api/checklist') && window.__holdChecklistRead) {
          const wait = window.__holdChecklistRead;
          return sent.then(response => new Promise(done => setTimeout(() => done(response), wait)));
        }
        return sent;
      };
    """)

    def handler(route, request):
        path = urlparse(request.url).path
        if path.startswith("/api/checklist"):
            body = store.respond(path, request)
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
    page.locator('[data-target="overview-panel"]').click()
    expect(page.locator("#checklist-card")).to_be_visible()
    return page, errors


def _open_editor(page):
    page.locator("#checklist-settings").click()
    expect(page.locator('[data-settings-view="checklist"]')).to_be_visible()


# --------------------------------------------------------------------------
# The card on Today
# --------------------------------------------------------------------------

def test_an_empty_checklist_asks_for_the_first_item(browser, shell_server):
    page, errors = _today_page(browser, shell_server, Store())
    try:
        expect(page.locator("#checklist-items")).to_contain_text("No checklist items yet")
        expect(page.locator("#checklist-progress")).to_have_text("Nothing on the list yet")
        # Nothing is pre-seeded: an invented habit is a goal the owner never set.
        assert page.locator("#checklist-items button").count() == 0
        expect(page.locator("#checklist-settings")).to_be_visible()
        assert errors == []
    finally:
        page.close()


def test_the_card_shows_every_item_and_the_servers_own_count(browser, shell_server):
    store = Store(["Creatine", "Water", "8k steps", "Stretch", "In bed by 22:00"], done=[0, 2])
    page, errors = _today_page(browser, shell_server, store)
    try:
        rows = page.locator("#checklist-items button")
        expect(rows).to_have_count(5)
        expect(page.locator("#checklist-progress")).to_have_text("2 of 5")
        assert rows.nth(0).get_attribute("aria-pressed") == "true"
        assert rows.nth(1).get_attribute("aria-pressed") == "false"
        expect(rows.nth(4)).to_contain_text("In bed by 22:00")
        # Today never prints a raw date, and the card adds no second one.
        assert "2026-" not in page.inner_text("#checklist-card")
        assert errors == []
    finally:
        page.close()


def test_one_tap_ticks_an_item_and_another_takes_it_back(browser, shell_server):
    store = Store(["Creatine", "Water"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        row = page.locator("#checklist-items button").first
        row.click()
        expect(page.locator("#checklist-progress")).to_have_text("1 of 2")
        expect(row).to_have_attribute("aria-pressed", "true")
        assert store.ticks == {(10, TODAY)}

        row.click()
        expect(page.locator("#checklist-progress")).to_have_text("0 of 2")
        expect(row).to_have_attribute("aria-pressed", "false")
        # Unticking removes the tick rather than storing a false.
        assert store.ticks == set()
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# The day the tick belongs to, and the state it reports (S22, N13/N14/N16)
# --------------------------------------------------------------------------

def test_a_card_left_open_overnight_ticks_the_day_it_is_now(browser, shell_server):
    """Code review N13: a PWA left open across midnight wrote to yesterday."""
    store = Store(["Creatine"], day=YESTERDAY)
    page, errors = _today_page(browser, shell_server, store)
    try:
        # The card as it was painted last night, on the day the server named.
        expect(page.locator("#checklist-progress")).to_have_text("0 of 1")
        # Midnight passes: the server is now on today, the card is not.
        store.day = date.today().isoformat()
        page.locator("#checklist-items button").first.click()
        expect(page.locator("#checklist-items button").first).to_have_attribute(
            "aria-pressed", "true"
        )
        ticks = [write for write in store.writes if write["path"].endswith("/check")]
        assert len(ticks) == 1, store.writes
        assert ticks[0]["body"]["date"] == date.today().isoformat()
        assert store.ticks == {(10, date.today().isoformat())}
        assert (10, YESTERDAY) not in store.ticks
        assert errors == []
    finally:
        page.close()


def test_a_tap_and_an_untap_end_untouched_rather_than_ticked(browser, shell_server):
    """Code review N14: both taps read the row the first reply had not repainted."""
    store = Store(["Creatine"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        page.evaluate(bounded("""async () => {
          const first = toggleChecklistItem(10);
          const second = toggleChecklistItem(10);
          await Promise.allSettled([first, second]);
        }"""))
        sent = [write["body"]["done"] for write in store.writes if write["path"].endswith("/check")]
        assert sent == [True, False], sent
        assert store.ticks == set()
        expect(page.locator("#checklist-items button").first).to_have_attribute(
            "aria-pressed", "false"
        )
        expect(page.locator("#checklist-progress")).to_have_text("0 of 1")
        assert errors == []
    finally:
        page.close()


def test_a_read_that_started_before_the_tick_cannot_repaint_it(browser, shell_server):
    """Code review N14: a late visibilitychange read undid the tick on screen."""
    store = Store(["Creatine"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        # The read leaves first and is answered with the pre-tick day, but its
        # reply is held until after the tick has been written and painted.
        page.evaluate(bounded("""async () => {
          window.__holdChecklistRead = 400;
          const late = loadChecklist().catch(() => null);
          const tick = toggleChecklistItem(10);
          await Promise.allSettled([tick, late]);
          window.__holdChecklistRead = 0;
        }"""))
        assert store.ticks == {(10, TODAY)}
        expect(page.locator("#checklist-items button").first).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator("#checklist-progress")).to_have_text("1 of 1")
        assert errors == []
    finally:
        page.close()


def test_a_failed_read_replaces_the_loading_line_instead_of_leaving_it(browser, shell_server):
    """Code review N16: "Loading checklist…" stood for the rest of the session."""
    store = Store(["Creatine"])
    store.read_fails = True
    page, errors = _today_page(browser, shell_server, store)
    try:
        items = page.locator("#checklist-items")
        expect(items).to_contain_text("Couldn't load your checklist.")
        expect(items).not_to_contain_text("Loading checklist…")
        expect(page.locator("#checklist-progress")).to_have_text("Checklist unavailable")
        expect(page.locator("#checklist-message")).to_contain_text("Couldn't load your checklist.")
        # And a read that works afterwards puts the rows back in the same place.
        store.read_fails = False
        page.evaluate(bounded("() => loadChecklist()"))
        expect(page.locator("#checklist-items button")).to_have_count(1)
        expect(page.locator("#checklist-progress")).to_have_text("0 of 1")
        assert errors == []
    finally:
        page.close()


def test_a_ticked_row_does_not_read_as_a_visited_link(browser, shell_server):
    """Visual review p04/p09: the pressed state underlined and greyed the label."""
    store = Store(["Creatine", "Water"], done=[0])
    page, errors = _today_page(browser, shell_server, store)
    try:
        rows = page.locator("#checklist-items button")
        expect(rows).to_have_count(2)
        ticked, plain = rows.nth(0), rows.nth(1)
        expect(ticked).to_have_attribute("aria-pressed", "true")
        style = """node => {
          const label = node.querySelector('.list-row-label strong');
          const computed = getComputedStyle(label);
          return {decoration: computed.textDecorationLine, colour: computed.color};
        }"""
        resting = ticked.evaluate(style)
        assert resting["decoration"] == "none", resting
        # S37 (spec §2.3): a done label drops to --ink-3 beside its green mark,
        # with no strikethrough and no underline; it is still not a link colour.
        ink3 = page.evaluate("() => { const i = document.createElement('i'); i.style.color = 'var(--ink-3)'; document.body.append(i); const c = getComputedStyle(i).color; i.remove(); return c; }")
        assert resting["colour"] == ink3, resting
        assert resting["colour"] != plain.evaluate(style)["colour"]
        ticked.hover()
        hovered = ticked.evaluate(style)
        assert hovered["decoration"] == "none", hovered
        # The mark itself still says which one is done.
        assert ticked.evaluate(
            "node => getComputedStyle(node.querySelector('.checklist-mark')).backgroundColor"
        ) != plain.evaluate(
            "node => getComputedStyle(node.querySelector('.checklist-mark')).backgroundColor"
        )
        assert errors == []
    finally:
        page.close()


def test_every_row_is_a_phone_sized_target(browser, shell_server):
    store = Store(["Creatine", "A name long enough to wrap on a narrow phone screen"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        # The rows arrive with the checklist read, after `#checklist-card` is
        # visible, and `bounding_box()` does not wait for paint — it returns
        # None. Wait for both rows first, so a slow runner measures the rendered
        # row instead of reporting it as a missing one.
        rows = page.locator("#checklist-items button")
        expect(rows).to_have_count(2)
        expect(rows.last).to_be_visible()
        for index in range(2):
            box = rows.nth(index).bounding_box()
            assert box is not None, index
            assert box["height"] >= 44, box
            assert box["width"] >= 300, box
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.set_viewport_size({"width": 320, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert errors == []
    finally:
        page.close()


def test_a_failed_tick_says_so_and_does_not_fake_the_count(browser, shell_server):
    store = Store(["Creatine", "Water"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        page.route("**/api/checklist/items/*/check",
                   lambda route: route.fulfill(status=503, json={"detail": "Synthetic failure"}))
        page.locator("#checklist-items button").first.click()
        expect(page.locator("#checklist-message")).to_contain_text("Synthetic failure")
        expect(page.locator("#checklist-progress")).to_have_text("0 of 2")
        expect(page.locator("#checklist-items button").first).to_have_attribute("aria-pressed", "false")
        assert store.ticks == set()
        assert errors == []
    finally:
        page.close()


# --------------------------------------------------------------------------
# The editor in Settings
# --------------------------------------------------------------------------

def test_the_card_leads_to_the_editor_and_the_first_item_lands_on_today(browser, shell_server):
    store = Store()
    page, errors = _today_page(browser, shell_server, store)
    try:
        _open_editor(page)
        expect(page.locator("#checklist-name")).to_be_focused()
        page.fill("#checklist-name", "Creatine")
        page.locator("#checklist-save").click()
        expect(page.locator("#checklist-editor-message")).to_have_text("Item added.")
        expect(page.locator("#checklist-editor-list")).to_contain_text("Creatine")
        assert [item["name"] for item in store.items] == ["Creatine"]
        assert page.input_value("#checklist-name") == ""
        # The Settings row and the Today card both move with it.
        expect(page.locator("#settings-checklist-status")).to_have_text("1 item")
        page.locator('[data-settings-view="checklist"] .settings-back').click()
        page.locator('[data-target="overview-panel"]').click()
        expect(page.locator("#checklist-items button")).to_have_count(1)
        expect(page.locator("#checklist-progress")).to_have_text("0 of 1")
        assert errors == []
    finally:
        page.close()


def test_an_empty_name_is_refused_before_anything_is_sent(browser, shell_server):
    store = Store()
    page, errors = _today_page(browser, shell_server, store)
    try:
        _open_editor(page)
        page.locator("#checklist-save").click()
        expect(page.locator("#checklist-editor-message")).to_have_text("Write what the item is.")
        assert store.items == []
        assert errors == []
    finally:
        page.close()


def test_renaming_an_item_reuses_the_one_form(browser, shell_server):
    store = Store(["Creatin"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        _open_editor(page)
        page.locator('[data-action="rename-checklist"]').click()
        expect(page.locator("#checklist-form-mode")).to_contain_text("Renaming “Creatin”")
        assert page.input_value("#checklist-name") == "Creatin"
        expect(page.locator("#checklist-save")).to_have_text("Save name")
        page.fill("#checklist-name", "Creatine")
        page.locator("#checklist-save").click()
        expect(page.locator("#checklist-editor-message")).to_have_text("Item renamed.")
        expect(page.locator("#checklist-editor-list")).to_contain_text("Creatine")
        assert [item["name"] for item in store.items] == ["Creatine"]
        # The form is back to adding, not stuck in the rename it finished.
        expect(page.locator("#checklist-save")).to_have_text("Add item")
        expect(page.locator("#checklist-cancel")).to_be_hidden()
        assert errors == []
    finally:
        page.close()


def test_cancelling_a_rename_leaves_the_item_alone(browser, shell_server):
    store = Store(["Creatine"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        _open_editor(page)
        page.locator('[data-action="rename-checklist"]').click()
        page.fill("#checklist-name", "Something else")
        page.locator("#checklist-cancel").click()
        expect(page.locator("#checklist-form-mode")).to_be_hidden()
        assert page.input_value("#checklist-name") == ""
        assert [item["name"] for item in store.items] == ["Creatine"]
        assert errors == []
    finally:
        page.close()


def test_the_owner_arranges_the_order_with_up_and_down(browser, shell_server):
    store = Store(["Creatine", "Water", "8k steps"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        _open_editor(page)
        rows = page.locator(".checklist-editor-row")
        expect(rows).to_have_count(3)
        # The first item cannot go up and the last cannot go down.
        expect(rows.nth(0).locator('[data-action="move-checklist-up"]')).to_be_disabled()
        expect(rows.nth(2).locator('[data-action="move-checklist-down"]')).to_be_disabled()
        rows.nth(2).locator('[data-action="move-checklist-up"]').click()
        expect(page.locator(".checklist-editor-row strong").nth(1)).to_have_text("8k steps")
        assert [item["name"] for item in store.active()] == ["Creatine", "8k steps", "Water"]
        rows.nth(0).locator('[data-action="move-checklist-down"]').click()
        assert [item["name"] for item in store.active()] == ["8k steps", "Creatine", "Water"]
        # Today shows the order the owner arranged.
        page.locator('[data-settings-view="checklist"] .settings-back').click()
        page.locator('[data-target="overview-panel"]').click()
        expect(page.locator("#checklist-items button").first).to_contain_text("8k steps")
        assert errors == []
    finally:
        page.close()


def test_archiving_asks_first_and_keeps_the_item_recoverable(browser, shell_server):
    store = Store(["Creatine", "Cold shower"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        _open_editor(page)
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator(".checklist-editor-row").nth(1).locator('[data-action="archive-checklist"]').click()
        expect(page.locator(".checklist-editor-row")).to_have_count(2)
        assert [item["name"] for item in store.active()] == ["Creatine", "Cold shower"]

        page.once("dialog", lambda dialog: dialog.accept())
        page.locator(".checklist-editor-row").nth(1).locator('[data-action="archive-checklist"]').click()
        expect(page.locator("#checklist-editor-message")).to_have_text("Item archived.")
        assert [item["name"] for item in store.active()] == ["Creatine"]
        expect(page.locator("#settings-checklist-status")).to_have_text("1 item")

        # It is still there, said to be archived, and can be put back.
        archived = page.locator(".checklist-archived")
        expect(archived).to_contain_text("Archived · 1")
        archived.locator("summary").click()
        expect(archived).to_contain_text("Every day you already ticked them stays in your record")
        # S22 (code review N12): and putting it back says what that does, which
        # is start the item again from today rather than undo the archive.
        expect(archived).to_contain_text("Putting one back starts it again from today")
        archived.locator('[data-action="restore-checklist"]').click()
        expect(page.locator("#checklist-editor-message")).to_have_text(
            "Item back on the list, counting from today."
        )
        assert [item["name"] for item in store.active()] == ["Creatine", "Cold shower"]
        # The archived item is still archived, so no past week moved.
        assert [item["name"] for item in store.items if item["archived"]] == ["Cold shower"]
        expect(page.locator(".checklist-archived")).to_contain_text("Archived · 1")
        assert errors == []
    finally:
        page.close()


@pytest.mark.parametrize("width", [390, 430])
def test_the_editor_rows_keep_their_controls_inside_the_screen(browser, shell_server, width):
    store = Store(["Creatine", "A deliberately long daily item name for wrapping"])
    page, errors = _today_page(browser, shell_server, store)
    try:
        page.set_viewport_size({"width": width, "height": 932})
        _open_editor(page)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        # The editor list is repainted by its own read, so handles collected up
        # front can be detached by the time they are measured and hand back a
        # null box (seen once on CI). Resolve each row and button at the moment
        # it is measured, and require a box rather than reading through a None.
        rows = page.locator(".checklist-editor-row")
        expect(rows).to_have_count(len(store.active()))
        for row_index in range(rows.count()):
            row = rows.nth(row_index)
            expect(row).to_be_visible()
            outer = row.bounding_box()
            assert outer, row_index
            buttons = row.locator("button")
            assert buttons.count()
            for button_index in range(buttons.count()):
                button = buttons.nth(button_index)
                expect(button).to_be_visible()
                box = button.bounding_box()
                assert box, (row_index, button_index)
                assert box["height"] >= 44, box
                assert outer["x"] <= box["x"] and box["x"] + box["width"] <= outer["x"] + outer["width"] + 1
        assert errors == []
    finally:
        page.close()
