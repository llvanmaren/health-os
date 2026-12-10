"""The owner's daily checklist: the habits Health OS had nowhere to keep (S19).

The promises these tests hold:

* **The list is the owner's.** Health OS defines no items; an empty checklist
  stays empty until the owner writes something, and the name they typed is the
  whole item — there is no schedule, weekday mask or target count to invent.
* **A tick is a dated fact.** Ticking and unticking the visible day is
  idempotent, unticking removes the tick rather than storing a false, and an
  item the day did not have cannot be ticked for it.
* **Archiving is not deleting.** Every tick an archived item recorded stays in
  the record and in the export, and the days it counted for still count it.
* **The week's numbers are server numbers.** The weekly percentage divides by
  the items that were actually on the list each day, so an item written on
  Friday was not missed on Monday.
* **The owner owns the rows.** All five routes are 401 logged out, the writes
  need CSRF, and editing something that is not there is a 404.

Every database here is pytest's own temporary file and every item is synthetic.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest

from app import checklist, weekly_review
from app.db import connect
from test_api import auth_headers, client

CHECKLIST = "/api/checklist"
ITEMS = "/api/checklist/items"
WEEK = {"start": "2026-10-26", "end": "2026-11-01"}


def _wipe() -> None:
    """Leave no checklist behind: this module shares one database.

    Items are archived rather than deleted through the API, so the only honest
    way to reset is to clear the two tables directly.
    """
    with closing(connect()) as conn, conn:
        conn.execute("DELETE FROM checklist_completions")
        conn.execute("DELETE FROM checklist_items")


@pytest.fixture()
def headers():
    own = auth_headers()
    _wipe()
    yield own
    _wipe()


def _add(headers, name: str) -> int:
    response = client.post(ITEMS, json={"name": name}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _day(headers, date: str | None = None) -> dict:
    url = CHECKLIST if date is None else f"{CHECKLIST}?date={date}"
    response = client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _tick(headers, item_id: int, date: str, done: bool = True):
    return client.put(f"{ITEMS}/{item_id}/check", json={"date": date, "done": done}, headers=headers)


def _today(headers) -> str:
    return _day(headers)["date"]


# --- the five routes ---------------------------------------------------------


def test_every_checklist_route_is_401_when_logged_out():
    client.cookies.clear()
    for method, path, body in (
        ("GET", CHECKLIST, None),
        ("POST", ITEMS, {"name": "Creatine"}),
        ("PUT", f"{ITEMS}/1", {"name": "Creatine"}),
        ("POST", f"{ITEMS}/1/position", {"direction": "up"}),
        ("PUT", f"{ITEMS}/1/check", {"date": "2026-10-28", "done": True}),
    ):
        response = client.request(method, path, json=body)
        assert response.status_code == 401, (method, path, response.text)
        assert response.json()["detail"] == "Authentication required"
        assert response.headers["Cache-Control"] == "no-store, private"


@pytest.mark.parametrize("method, path, body", [
    ("POST", ITEMS, {"name": "Creatine"}),
    ("PUT", f"{ITEMS}/1", {"name": "Creatine"}),
    ("POST", f"{ITEMS}/1/position", {"direction": "up"}),
    ("PUT", f"{ITEMS}/1/check", {"date": "2026-10-28", "done": True}),
])
def test_every_checklist_write_requires_the_csrf_header(headers, method, path, body):
    """A logged-in cookie alone must not be able to change the list."""
    without_csrf = {key: value for key, value in headers.items() if key.lower() != "x-csrf-token"}
    assert without_csrf != headers
    assert client.request(method, path, json=body, headers=without_csrf).status_code == 403


def test_an_owner_with_no_items_has_an_empty_checklist(headers):
    """Health OS ships no default items, so the first read is honestly empty."""
    view = _day(headers)
    assert view["items"] == []
    assert view["all_items"] == []
    assert view["done_count"] == 0
    assert view["total_count"] == 0


def test_an_added_item_is_on_todays_list_and_not_done(headers):
    item_id = _add(headers, "Creatine")
    view = _day(headers)
    assert view["items"] == [{"id": item_id, "name": "Creatine", "position": 0, "done": False}]
    assert view["done_count"] == 0 and view["total_count"] == 1
    assert view["all_items"] == [{
        "id": item_id, "name": "Creatine", "position": 0,
        "start_date": view["date"], "archived_on": None, "archived": False,
    }]


def test_the_name_is_stored_as_the_owner_typed_it_once_trimmed(headers):
    item_id = _add(headers, "  In bed by 22:00  ")
    assert _day(headers)["items"][0] == {
        "id": item_id, "name": "In bed by 22:00", "position": 0, "done": False
    }


def test_items_keep_the_order_they_were_added_in(headers):
    names = ["Creatine", "Water", "Steps", "Stretch"]
    for name in names:
        _add(headers, name)
    assert [item["name"] for item in _day(headers)["items"]] == names


def test_ticking_an_item_is_counted_for_that_day_only(headers):
    first = _add(headers, "Creatine")
    _add(headers, "Water")
    today = _today(headers)
    response = _tick(headers, first, today)
    assert response.status_code == 200, response.text
    view = response.json()["checklist"]
    assert view["done_count"] == 1 and view["total_count"] == 2
    assert [item["done"] for item in view["items"]] == [True, False]
    # Another day of the same two items is untouched: a tick is dated.
    other = _day(headers, "2026-10-28")
    assert other["done_count"] == 0


def test_ticking_twice_is_the_same_as_ticking_once(headers):
    item_id = _add(headers, "Creatine")
    today = _today(headers)
    _tick(headers, item_id, today)
    view = _tick(headers, item_id, today).json()["checklist"]
    assert view["done_count"] == 1
    with closing(connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM checklist_completions").fetchone()[0] == 1


def test_unticking_removes_the_tick_rather_than_storing_a_false(headers):
    item_id = _add(headers, "Creatine")
    today = _today(headers)
    _tick(headers, item_id, today)
    view = _tick(headers, item_id, today, done=False).json()["checklist"]
    assert view["done_count"] == 0
    assert view["items"][0]["done"] is False
    with closing(connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM checklist_completions").fetchone()[0] == 0


def test_unticking_something_that_was_never_ticked_is_not_an_error(headers):
    item_id = _add(headers, "Creatine")
    response = _tick(headers, item_id, _today(headers), done=False)
    assert response.status_code == 200
    assert response.json()["checklist"]["done_count"] == 0


def test_renaming_keeps_the_ticks_the_habit_already_has(headers):
    item_id = _add(headers, "Creatin")
    today = _today(headers)
    _tick(headers, item_id, today)
    response = client.put(f"{ITEMS}/{item_id}", json={"name": "Creatine"}, headers=headers)
    assert response.status_code == 200, response.text
    view = response.json()["checklist"]
    assert view["items"] == [{"id": item_id, "name": "Creatine", "position": 0, "done": True}]
    assert view["done_count"] == 1


def test_an_archived_item_leaves_todays_list_but_stays_in_the_record(headers):
    kept = _add(headers, "Creatine")
    archived = _add(headers, "Cold shower")
    today = _today(headers)
    _tick(headers, archived, today)
    response = client.put(
        f"{ITEMS}/{archived}", json={"name": "Cold shower", "archived": True}, headers=headers
    )
    assert response.status_code == 200, response.text
    view = response.json()["checklist"]
    assert [item["id"] for item in view["items"]] == [kept]
    assert view["total_count"] == 1
    # The editor still sees it, so the owner knows where the item went.
    assert [(item["id"], item["archived"]) for item in view["all_items"]] == [
        (kept, False), (archived, True)
    ]
    with closing(connect()) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM checklist_completions WHERE item_id = ?", (archived,)
        ).fetchone()[0] == 1


def test_putting_an_archived_item_back_starts_a_new_item_from_today(headers):
    """S22, code review N12: a restore adds an item; it does not undo the archive.

    Clearing ``archived_on`` would have turned every day between the archive and
    the restore into a day the item was on the list and not ticked, which lowers
    weekly percentages the owner has already read.
    """
    item_id = _add(headers, "Cold shower")
    client.put(f"{ITEMS}/{item_id}", json={"name": "Cold shower", "archived": True}, headers=headers)
    response = client.put(
        f"{ITEMS}/{item_id}", json={"name": "Cold shower", "archived": False}, headers=headers
    )
    assert response.status_code == 200, response.text
    restored = response.json()["id"]
    assert restored != item_id
    view = response.json()["checklist"]
    # Exactly one item is on today's list, and it is the new one.
    assert [item["id"] for item in view["items"]] == [restored]
    by_id = {item["id"]: item for item in view["all_items"]}
    assert by_id[restored]["start_date"] == view["date"]
    assert by_id[restored]["archived_on"] is None
    assert by_id[restored]["name"] == "Cold shower"
    # The archived item is left exactly as the archive left it.
    assert by_id[item_id]["archived"] is True
    assert by_id[item_id]["archived_on"] == view["date"]


def test_a_restore_leaves_every_past_week_reading_exactly_what_it_read(headers):
    """The whole point of N12: the owner's history cannot move under them."""
    item_id = _add(headers, "Cold shower")
    with closing(connect()) as conn, conn:
        # A week the owner has already read: on the list all seven days, ticked
        # on two of them. The API cannot back-date either fact.
        conn.execute("UPDATE checklist_items SET start_date = '2026-10-01'")
        for day in ("2026-10-26", "2026-10-27"):
            conn.execute(
                "INSERT INTO checklist_completions (item_id, date) VALUES (?, ?)", (item_id, day)
            )

    def reviewed_week() -> dict:
        week = client.get(
            "/api/coaching/weekly-review?date=2026-11-02", headers=headers
        ).json()["weeks"]["current_week"]["checklist"]
        return {key: week[key] for key in ("status", "percent_done", "items_expected", "days_complete")}

    before = reviewed_week()
    assert before == {"status": "known", "percent_done": 29, "items_expected": 7, "days_complete": 2}
    client.put(f"{ITEMS}/{item_id}", json={"name": "Cold shower", "archived": True}, headers=headers)
    archived = reviewed_week()
    response = client.put(
        f"{ITEMS}/{item_id}", json={"name": "Cold shower", "archived": False}, headers=headers
    )
    assert response.status_code == 200, response.text
    # Archiving today cannot change a finished week, and neither can the restore.
    assert archived == before
    assert reviewed_week() == before
    # And the ticks the archived item recorded are all still there.
    with closing(connect()) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM checklist_completions WHERE item_id = ?", (item_id,)
        ).fetchone()[0] == 2


def test_a_tick_cannot_be_dated_after_the_servers_own_day(headers):
    """S22, code review N13: a day nobody has lived through is not a day."""
    item_id = _add(headers, "Creatine")
    today = date.fromisoformat(_today(headers))
    response = _tick(headers, item_id, (today + timedelta(days=1)).isoformat())
    assert response.status_code == 422, response.text
    # One printable sentence, not a pydantic error list: the card prints it as-is.
    assert response.json()["detail"] == (
        "That day has not happened yet. Tick the item on the day you did it."
    )
    assert response.headers["Cache-Control"] == "no-store, private"
    # Nothing was written, for that day or any other.
    with closing(connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM checklist_completions").fetchone()[0] == 0
    # Today itself is still reachable, and so is unticking a future day refused.
    assert _tick(headers, item_id, today.isoformat()).status_code == 200
    assert _tick(
        headers, item_id, (today + timedelta(days=1)).isoformat(), done=False
    ).status_code == 422


def test_an_item_cannot_be_ticked_for_a_day_it_was_not_on_the_list(headers):
    item_id = _add(headers, "Creatine")
    # The day before it was written: the item was not missed, it did not exist.
    response = _tick(headers, item_id, "2026-10-28")
    assert response.status_code == 404
    assert response.json()["detail"] == "Checklist item not found"


def test_moving_an_item_swaps_it_with_its_neighbour(headers):
    first = _add(headers, "Creatine")
    second = _add(headers, "Water")
    third = _add(headers, "Steps")
    response = client.post(f"{ITEMS}/{third}/position", json={"direction": "up"}, headers=headers)
    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()["checklist"]["items"]] == [first, third, second]
    moved = client.post(f"{ITEMS}/{first}/position", json={"direction": "down"}, headers=headers)
    assert [item["id"] for item in moved.json()["checklist"]["items"]] == [third, first, second]


def test_the_stored_order_is_the_order_the_owner_sees(headers):
    first = _add(headers, "Creatine")
    second = _add(headers, "Water")
    client.post(f"{ITEMS}/{second}/position", json={"direction": "up"}, headers=headers)
    assert [item["id"] for item in _day(headers)["items"]] == [second, first]
    assert [item["position"] for item in _day(headers)["items"]] == [0, 1]


def test_moving_the_first_item_up_leaves_the_order_alone(headers):
    first = _add(headers, "Creatine")
    second = _add(headers, "Water")
    response = client.post(f"{ITEMS}/{first}/position", json={"direction": "up"}, headers=headers)
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["checklist"]["items"]] == [first, second]
    last = client.post(f"{ITEMS}/{second}/position", json={"direction": "down"}, headers=headers)
    assert [item["id"] for item in last.json()["checklist"]["items"]] == [first, second]


def test_reordering_ignores_archived_items(headers):
    first = _add(headers, "Creatine")
    archived = _add(headers, "Cold shower")
    last = _add(headers, "Steps")
    client.put(f"{ITEMS}/{archived}", json={"name": "Cold shower", "archived": True}, headers=headers)
    response = client.post(f"{ITEMS}/{last}/position", json={"direction": "up"}, headers=headers)
    assert [item["id"] for item in response.json()["checklist"]["items"]] == [last, first]


@pytest.mark.parametrize("method, path, body", [
    ("PUT", f"{ITEMS}/987654", {"name": "Creatine"}),
    ("POST", f"{ITEMS}/987654/position", {"direction": "up"}),
    ("PUT", f"{ITEMS}/987654/check", {"date": "2026-10-28", "done": True}),
])
def test_editing_an_item_that_is_not_there_is_a_404(headers, method, path, body):
    response = client.request(method, path, json=body, headers=headers)
    assert response.status_code == 404
    assert response.json()["detail"] == "Checklist item not found"


# --- what the model refuses --------------------------------------------------


@pytest.mark.parametrize("payload", [
    {"name": ""},
    {"name": "   "},
    {"name": "x" * 61},
    {"name": None},
    {},
    {"name": "Creatine", "archived": "maybe"},
    {"name": "Creatine", "archived": 2},
    # No schedule, weekday mask, target count or streak may be smuggled in.
    {"name": "Creatine", "weekdays": "MWF"},
    {"name": "Creatine", "target_count": 3},
    {"name": "Creatine", "position": 0},
    {"name": "Creatine", "streak": 7},
])
def test_an_unusable_item_is_refused(headers, payload):
    assert client.post(ITEMS, json=payload, headers=headers).status_code == 422


@pytest.mark.parametrize("payload", [
    {"direction": "sideways"},
    {"direction": ""},
    {},
    {"direction": "up", "to": 3},
])
def test_an_unusable_move_is_refused(headers, payload):
    item_id = _add(headers, "Creatine")
    assert client.post(f"{ITEMS}/{item_id}/position", json=payload, headers=headers).status_code == 422


@pytest.mark.parametrize("payload", [
    {"date": "not-a-date", "done": True},
    {"date": "2026-02-30", "done": True},
    {"date": "2026-10-28"},
    {"done": True},
    {"date": "2026-10-28", "done": "sure"},
    {"date": "2026-10-28", "done": True, "note": "felt good"},
])
def test_an_unusable_tick_is_refused(headers, payload):
    item_id = _add(headers, "Creatine")
    assert client.put(f"{ITEMS}/{item_id}/check", json=payload, headers=headers).status_code == 422


def test_an_unusable_read_date_is_refused(headers):
    assert client.get(f"{CHECKLIST}?date=not-a-date", headers=headers).status_code == 422


def test_storage_itself_refuses_an_impossible_item(headers):
    """The CHECK constraints stand on their own, not only the request model."""
    with closing(connect()) as conn, conn:
        for sql, values in (
            ("INSERT INTO checklist_items (name, position, start_date) VALUES (?, ?, ?)",
             ("", 0, "2026-10-28")),
            ("INSERT INTO checklist_items (name, position, start_date) VALUES (?, ?, ?)",
             ("  padded  ", 0, "2026-10-28")),
            ("INSERT INTO checklist_items (name, position, start_date) VALUES (?, ?, ?)",
             ("x" * 61, 0, "2026-10-28")),
            ("INSERT INTO checklist_items (name, position, start_date) VALUES (?, ?, ?)",
             ("Creatine", -1, "2026-10-28")),
            ("INSERT INTO checklist_items (name, position, start_date) VALUES (?, ?, ?)",
             ("Creatine", 0, "28-10-2026")),
            ("INSERT INTO checklist_items (name, position, start_date, archived_on) VALUES (?, ?, ?, ?)",
             ("Creatine", 0, "2026-10-28", "2026-10-27")),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql, values)


def test_storage_itself_refuses_an_impossible_tick(headers):
    item_id = _add(headers, "Creatine")
    with closing(connect()) as conn, conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO checklist_completions (item_id, date) VALUES (?, ?)",
                (item_id, "28-10-2026"),
            )
        # A tick must name a real item, and only one tick exists per item-day.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO checklist_completions (item_id, date) VALUES (?, ?)",
                (987654, "2026-10-28"),
            )
        conn.execute(
            "INSERT INTO checklist_completions (item_id, date) VALUES (?, ?)",
            (item_id, "2026-10-28"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO checklist_completions (item_id, date) VALUES (?, ?)",
                (item_id, "2026-10-28"),
            )


# --- the week's own numbers --------------------------------------------------


def _item(item_id: int, start: str = "2026-10-01", archived_on: str | None = None) -> dict:
    return {"id": item_id, "start_date": start, "archived_on": archived_on}


def test_the_week_divides_ticks_by_the_item_days_that_were_on_the_list():
    summary = weekly_review.summarize_checklist(
        [_item(1), _item(2)],
        [{"item_id": 1, "date": "2026-10-26"}, {"item_id": 2, "date": "2026-10-26"},
         {"item_id": 1, "date": "2026-10-27"}],
        window=WEEK,
    )
    assert summary == {
        "status": "known",
        "percent_done": 21,          # 3 ticks of 14 item-days, rounded once
        "items_expected": 14,
        "items_done": 3,
        "days_complete": 1,          # only the 26th had both items ticked
        "days_with_items": 7,
        "days_in_week": 7,
        "source_type": "checklist_completions",
        "derivation": "checklist_ticks_over_active_item_days_v1",
    }


def test_a_week_with_no_items_on_the_list_carries_no_percentage():
    """0 of 0 is not 0 %, so the week says there were no items instead."""
    assert weekly_review.summarize_checklist([], [], window=WEEK) == {
        "status": "no_items",
        "percent_done": None,
        "items_expected": 0,
        "items_done": 0,
        "days_complete": 0,
        "days_with_items": 0,
        "days_in_week": 7,
        "source_type": "checklist_completions",
        "derivation": "checklist_ticks_over_active_item_days_v1",
    }


def test_an_item_written_mid_week_is_not_missed_on_the_days_before_it():
    summary = weekly_review.summarize_checklist(
        [_item(1, start="2026-10-31")],
        [{"item_id": 1, "date": "2026-10-31"}, {"item_id": 1, "date": "2026-11-01"}],
        window=WEEK,
    )
    assert summary["items_expected"] == 2
    assert summary["items_done"] == 2
    assert summary["percent_done"] == 100
    assert summary["days_complete"] == 2
    assert summary["days_with_items"] == 2


def test_an_item_archived_mid_week_stops_counting_from_that_day():
    summary = weekly_review.summarize_checklist(
        [_item(1, archived_on="2026-10-28")], [{"item_id": 1, "date": "2026-10-26"}], window=WEEK
    )
    # It was on the list on the 26th and 27th only.
    assert summary["items_expected"] == 2
    assert summary["items_done"] == 1
    assert summary["percent_done"] == 50
    assert summary["days_with_items"] == 2
    assert summary["days_complete"] == 1


def test_a_full_week_is_a_hundred_percent_and_seven_complete_days():
    summary = weekly_review.summarize_checklist(
        [_item(1)],
        [{"item_id": 1, "date": day} for day in (
            "2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29",
            "2026-10-30", "2026-10-31", "2026-11-01")],
        window=WEEK,
    )
    assert summary["percent_done"] == 100
    assert summary["days_complete"] == 7


@pytest.mark.parametrize("tick", [
    {"item_id": 1, "date": "2026-10-25"},   # the day before the week
    {"item_id": 1, "date": "2026-11-02"},   # the day after
    {"item_id": 1, "date": "nonsense"},
    {"item_id": 1, "date": None},
    {"item_id": 0, "date": "2026-10-28"},
    {"item_id": 9, "date": "2026-10-28"},   # an item that is not on the list
    {"item_id": 1},
    "not even a row",
])
def test_a_tick_that_cannot_be_counted_is_dropped_not_guessed(tick):
    summary = weekly_review.summarize_checklist([_item(1)], [tick], window=WEEK)
    assert summary["items_done"] == 0
    assert summary["percent_done"] == 0


@pytest.mark.parametrize("item", [
    {"id": 0, "start_date": "2026-10-01"},
    {"id": 1, "start_date": "nonsense"},
    {"id": 1, "start_date": None},
    {"id": 1},
    "not even a row",
])
def test_an_item_that_cannot_be_counted_is_dropped_not_guessed(item):
    assert weekly_review.summarize_checklist([item], [], window=WEEK)["status"] == "no_items"


def test_the_same_tick_offered_twice_is_counted_once():
    twice = weekly_review.summarize_checklist(
        [_item(1)],
        [{"item_id": 1, "date": "2026-10-28"}, {"item_id": 1, "date": "2026-10-28"}],
        window=WEEK,
    )
    assert twice == weekly_review.summarize_checklist(
        [_item(1)], [{"item_id": 1, "date": "2026-10-28"}], window=WEEK
    )


def test_a_database_without_the_checklist_tables_observes_an_empty_checklist(tmp_path):
    """A pre-S19 database reads as "no items defined", never as an error."""
    conn = sqlite3.connect(tmp_path / "pre-s19.db")
    conn.row_factory = sqlite3.Row
    try:
        assert checklist.all_items(conn) == []
        assert checklist.items_active_on(conn, "2026-10-28") == []
        assert checklist.completed_on(conn, "2026-10-28") == set()
        assert checklist.completions_between(conn, "2026-10-26", "2026-11-01") == []
        assert checklist.read_item(conn, 1) is None
        assert checklist.day_view(conn, "2026-10-28") == {
            "date": "2026-10-28", "items": [], "done_count": 0, "total_count": 0, "all_items": [],
        }
    finally:
        conn.close()


def test_the_weekly_review_quotes_the_weeks_own_checklist(headers):
    """The review line is a server number, computed from the owner's rows."""
    creatine = _add(headers, "Creatine")
    water = _add(headers, "Water")
    # Backdate both items so the reviewed week had them on the list, and tick
    # three of their fourteen item-days.
    with closing(connect()) as conn, conn:
        conn.execute("UPDATE checklist_items SET start_date = '2026-10-01'")
        for item_id, day in ((creatine, "2026-10-26"), (water, "2026-10-26"), (creatine, "2026-10-27")):
            conn.execute(
                "INSERT INTO checklist_completions (item_id, date) VALUES (?, ?)", (item_id, day)
            )
    response = client.get("/api/coaching/weekly-review?date=2026-11-02", headers=headers)
    assert response.status_code == 200, response.text
    week = response.json()["weeks"]["current_week"]
    assert week["start"] == WEEK["start"] and week["end"] == WEEK["end"]
    assert week["checklist"]["status"] == "known"
    assert week["checklist"]["percent_done"] == 21
    assert week["checklist"]["items_expected"] == 14
    assert week["checklist"]["days_complete"] == 1
    # Additive: the workout count the card already showed is untouched.
    assert "completed_sessions" in week["workouts"]


def test_a_week_before_the_checklist_existed_reports_no_items(headers):
    week = client.get(
        "/api/coaching/weekly-review?date=2026-11-02", headers=headers
    ).json()["weeks"]["current_week"]
    assert week["checklist"]["status"] == "no_items"
    assert week["checklist"]["percent_done"] is None


# --- the owner's own copy ----------------------------------------------------


def test_the_checklist_leaves_in_the_owners_data_export(headers):
    item_id = _add(headers, "Creatine, synthetic")
    today = _today(headers)
    _tick(headers, item_id, today)
    payload = client.get("/api/export", headers=headers).json()
    for table in ("checklist_items", "checklist_completions"):
        assert table not in payload["excluded_tables"]
    items = payload["tables"]["checklist_items"]
    assert [row["id"] for row in items] == [item_id]
    assert items[0]["name"] == "Creatine, synthetic"
    assert items[0]["start_date"] == today
    assert payload["tables"]["checklist_completions"] == [
        {"item_id": item_id, "date": today, "created_at": items[0]["created_at"]}
    ]
