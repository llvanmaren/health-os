"""Logging sleep: bedtime and wake time, and nothing read off a wrist (S18).

The promises these tests hold:

* **A night is two clock times the owner typed.** The duration is computed from
  them on every read and is not a column, not a request field and not something
  a client can override; there is no field at all for sleep stages, a score, an
  HRV reading or a device, so none can be invented.
* **Midnight is not a special case.** 22:00 -> 07:00 is nine hours because the
  arithmetic wraps, and an afternoon nap shape (01:00 -> 09:00) is eight.
* **One night per morning.** ``wake_date`` is unique, saving the same morning
  twice edits the entry that is already there rather than keeping two records
  of one night, and moving a night onto an occupied morning is a 409.
* **The owner owns the row.** Save, list, edit and delete all work, all four are
  401 when logged out, and editing or deleting something that is not there is a
  404 rather than a silent success.
* **One save is one transaction.** The save looks the morning up and writes it
  under one ``BEGIN IMMEDIATE``, so a retried POST is the documented edit and
  never a 500 (S20/N3).
* **A morning has to have happened.** ``wake_date`` beyond tomorrow is a 422
  with one printable sentence; tomorrow itself stays reachable (S20/N4).
* **The week's average is a server number.** It averages over the nights
  actually logged, never over seven, and a week with nothing logged reports no
  average rather than a zero.
* **Sleep leaves with the owner's data.** ``/api/export`` derives its tables
  from the live schema, so the new table is in the file; this asserts it.

Every database here is pytest's own temporary file and every night is synthetic.
"""
from __future__ import annotations

import sqlite3

import pytest

from app import sleep as sleep_log
from app import weekly_review
from test_api import auth_headers, client

SLEEP = "/api/sleep-nights"
WEEK = {"start": "2026-10-26", "end": "2026-11-01"}


def _night(**overrides) -> dict:
    payload = {
        "wake_date": "2026-10-28",
        "bed_time": "22:30",
        "wake_time": "06:45",
        "quality": 4,
        "note": "synthetic night",
    }
    payload.update(overrides)
    return payload


def _save(headers, **overrides) -> dict:
    response = client.post(SLEEP, json=_night(**overrides), headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _delete_every_night(headers) -> None:
    """Leave no sleep behind: this module shares one database with the suite."""
    for item in client.get(SLEEP, headers=headers).json()["nights"]:
        assert client.delete(f"{SLEEP}/{item['id']}", headers=headers).status_code == 200


@pytest.fixture()
def headers():
    own = auth_headers()
    _delete_every_night(own)
    yield own
    _delete_every_night(own)


# --- the four routes ---------------------------------------------------------


def test_every_sleep_route_is_401_when_logged_out():
    client.cookies.clear()
    for method, path in (
        ("GET", SLEEP),
        ("POST", SLEEP),
        ("PUT", f"{SLEEP}/1"),
        ("DELETE", f"{SLEEP}/1"),
    ):
        response = client.request(method, path, json=_night())
        assert response.status_code == 401, (method, path, response.text)
        assert response.json()["detail"] == "Authentication required"
        assert response.headers["Cache-Control"] == "no-store, private"


def test_a_logged_night_comes_back_exactly_as_it_was_entered(headers):
    saved = _save(headers)
    assert saved["ok"] is True
    assert saved["created"] is True
    night = saved["night"]
    assert night["id"] == saved["id"]
    assert night["wake_date"] == "2026-10-28"
    assert night["bed_time"] == "22:30"
    assert night["wake_time"] == "06:45"
    assert night["quality"] == 4
    assert night["note"] == "synthetic night"
    # 22:30 -> 06:45 is 8h 15m, and the server is the only place that is worked out.
    assert night["duration_min"] == 495

    listed = client.get(SLEEP, headers=headers)
    assert listed.status_code == 200
    assert listed.json()["nights"] == [night]


def test_an_unanswered_quality_and_note_stay_absent(headers):
    night = _save(headers, quality=None, note="")["night"]
    assert night["quality"] is None
    assert night["note"] == ""


@pytest.mark.parametrize("bed_time,wake_time,expected", [
    ("22:00", "07:00", 540),   # the target night: nine hours across midnight
    ("23:59", "00:01", 2),     # two minutes, with midnight in between
    ("00:10", "07:40", 450),   # a night that does not cross midnight at all
    ("01:00", "09:00", 480),
    ("13:00", "14:30", 90),    # a long afternoon sleep, in the same afternoon
    ("07:00", "06:59", 1439),  # all but a minute of a day: still just arithmetic
])
def test_the_duration_is_the_forward_distance_between_the_two_times(
    headers, bed_time, wake_time, expected
):
    night = _save(headers, bed_time=bed_time, wake_time=wake_time)["night"]
    assert night["duration_min"] == expected
    assert sleep_log.duration_minutes(bed_time, wake_time) == expected


def test_the_list_is_newest_morning_first(headers):
    older = _save(headers, wake_date="2026-10-26")
    newer = _save(headers, wake_date="2026-10-30")
    nights = client.get(SLEEP, headers=headers).json()["nights"]
    assert [item["wake_date"] for item in nights] == ["2026-10-30", "2026-10-26"]
    assert [item["id"] for item in nights] == [newer["id"], older["id"]]


def test_saving_the_same_morning_twice_edits_the_night_that_is_there(headers):
    first = _save(headers, bed_time="22:00", wake_time="07:00", quality=3)
    again = _save(headers, bed_time="23:15", wake_time="06:30", quality=5, note="corrected")
    assert again["created"] is False
    assert again["id"] == first["id"]
    nights = client.get(SLEEP, headers=headers).json()["nights"]
    assert len(nights) == 1
    assert nights[0]["bed_time"] == "23:15"
    assert nights[0]["wake_time"] == "06:30"
    assert nights[0]["duration_min"] == 435
    assert nights[0]["quality"] == 5
    assert nights[0]["note"] == "corrected"


def test_an_edit_replaces_the_nights_own_fields(headers):
    night_id = _save(headers)["id"]
    response = client.put(
        f"{SLEEP}/{night_id}",
        json=_night(bed_time="21:45", wake_time="05:15", quality=None, note=""),
        headers=headers,
    )
    assert response.status_code == 200, response.text
    edited = response.json()["night"]
    assert edited["id"] == night_id
    assert edited["bed_time"] == "21:45"
    assert edited["wake_time"] == "05:15"
    assert edited["duration_min"] == 450
    assert edited["quality"] is None
    assert edited["note"] == ""
    assert client.get(SLEEP, headers=headers).json()["nights"] == [edited]


def test_an_edit_may_move_a_night_to_a_free_morning(headers):
    night_id = _save(headers, wake_date="2026-10-28")["id"]
    response = client.put(
        f"{SLEEP}/{night_id}", json=_night(wake_date="2026-10-29"), headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["night"]["wake_date"] == "2026-10-29"


def test_an_edit_onto_an_occupied_morning_is_refused_not_merged(headers):
    kept = _save(headers, wake_date="2026-10-27")["id"]
    moving = _save(headers, wake_date="2026-10-28")["id"]
    response = client.put(
        f"{SLEEP}/{moving}", json=_night(wake_date="2026-10-27"), headers=headers
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "Another night is already logged for that date"
    # Neither night moved and neither was absorbed into the other.
    nights = client.get(SLEEP, headers=headers).json()["nights"]
    assert sorted(item["id"] for item in nights) == sorted([kept, moving])
    assert sorted(item["wake_date"] for item in nights) == ["2026-10-27", "2026-10-28"]


def test_a_delete_removes_the_night_and_nothing_else(headers):
    kept = _save(headers, wake_date="2026-10-26")["id"]
    doomed = _save(headers, wake_date="2026-10-27")["id"]
    assert client.delete(f"{SLEEP}/{doomed}", headers=headers).json() == {"ok": True, "id": doomed}
    assert [item["id"] for item in client.get(SLEEP, headers=headers).json()["nights"]] == [kept]


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_editing_or_deleting_a_night_that_is_not_there_is_a_404(headers, method):
    response = client.request(method, f"{SLEEP}/987654", json=_night(), headers=headers)
    assert response.status_code == 404
    assert response.json()["detail"] == "Sleep night not found"


# --- what the model refuses --------------------------------------------------


@pytest.mark.parametrize("overrides", [
    {"bed_time": "24:00"},            # not a time on a 24-hour clock
    {"bed_time": "22:60"},
    {"bed_time": "2:00"},             # not zero-padded HH:MM
    {"bed_time": "22:00:00"},
    {"bed_time": "ten pm"},
    {"bed_time": ""},
    {"bed_time": None},
    {"wake_time": "25:10"},
    {"wake_time": "07:99"},
    {"wake_time": None},
    # The same time twice is either no night or a whole day; neither was slept.
    {"bed_time": "22:00", "wake_time": "22:00"},
    {"quality": 0},                   # the scale is 1-5, and 0 is not "unanswered"
    {"quality": 6},
    {"quality": 3.5},
    {"quality": "4"},
    {"note": "x" * 501},
    {"wake_date": "not-a-date"},
    {"wake_date": "2026-02-30"},
    {"wake_date": None},
])
def test_an_unusable_night_is_refused(headers, overrides):
    assert client.post(SLEEP, json=_night(**overrides), headers=headers).status_code == 422


def test_a_field_the_server_would_have_to_invent_is_refused(headers):
    """No duration, score, stages, HRV or device may be smuggled in as a field.

    ``duration_min`` is on this list on purpose: it is computed from the two
    times, so a client that could submit one could make a night report a length
    its own bedtime and wake time contradict.
    """
    for field in (
        "duration_min", "sleep_score", "deep_min", "rem_min", "hrv_ms",
        "resting_heart_rate", "device",
    ):
        payload = _night()
        payload[field] = 123
        assert client.post(SLEEP, json=payload, headers=headers).status_code == 422, field


def test_storage_itself_refuses_an_impossible_night(headers):
    """The CHECK constraints stand on their own, not only the request model."""
    from contextlib import closing

    from app.db import connect

    with closing(connect()) as conn, conn:
        for values in (
            {"wake_date": "28-10-2026", "bed_time": "22:00", "wake_time": "07:00",
             "quality": None, "note": ""},
            {"wake_date": "2026-10-28", "bed_time": "24:00", "wake_time": "07:00",
             "quality": None, "note": ""},
            {"wake_date": "2026-10-28", "bed_time": "22:70", "wake_time": "07:00",
             "quality": None, "note": ""},
            {"wake_date": "2026-10-28", "bed_time": "10pm", "wake_time": "07:00",
             "quality": None, "note": ""},
            {"wake_date": "2026-10-28", "bed_time": "22:00", "wake_time": "99:00",
             "quality": None, "note": ""},
            {"wake_date": "2026-10-28", "bed_time": "07:00", "wake_time": "07:00",
             "quality": None, "note": ""},
            {"wake_date": "2026-10-28", "bed_time": "22:00", "wake_time": "07:00",
             "quality": 0, "note": ""},
            {"wake_date": "2026-10-28", "bed_time": "22:00", "wake_time": "07:00",
             "quality": 6, "note": ""},
            {"wake_date": "2026-10-28", "bed_time": "22:00", "wake_time": "07:00",
             "quality": None, "note": "x" * 501},
        ):
            with pytest.raises(sqlite3.IntegrityError):
                sleep_log.insert_night(conn, values)


def test_storage_itself_keeps_one_night_per_morning(headers):
    from contextlib import closing

    from app.db import connect

    kept = _save(headers, wake_date="2026-10-28")["id"]
    with closing(connect()) as conn, conn:
        with pytest.raises(sqlite3.IntegrityError):
            sleep_log.insert_night(conn, {
                "wake_date": "2026-10-28", "bed_time": "01:00", "wake_time": "08:00",
                "quality": None, "note": "",
            })
    assert [item["id"] for item in client.get(SLEEP, headers=headers).json()["nights"]] == [kept]


def test_equal_times_are_refused_by_the_derivation_too():
    """Nothing downstream has to decide whether 0 or 1440 was meant."""
    with pytest.raises(ValueError):
        sleep_log.duration_minutes("22:00", "22:00")
    for clock in ("24:00", "22:60", "2:00", "", "ten pm", "22:00:00"):
        with pytest.raises(ValueError):
            sleep_log.minutes_of_day(clock)


# --- the week's average ------------------------------------------------------


def test_the_week_averages_the_nights_logged_inside_it():
    summary = weekly_review.summarize_sleep([
        {"id": 1, "wake_date": "2026-10-26", "duration_min": 480},
        {"id": 2, "wake_date": "2026-11-01", "duration_min": 420},
        {"id": 3, "wake_date": "2026-10-28", "duration_min": 495},
    ], window=WEEK)
    assert summary == {
        "status": "known",
        "nights_logged": 3,
        "average_duration_min": 465,   # (480 + 420 + 495) / 3
        "source_type": "sleep_nights",
        "derivation": "average_logged_sleep_minutes_v1",
    }


def test_the_average_is_over_the_nights_logged_not_over_seven():
    """Two logged nights of eight hours average eight hours, not two sevenths."""
    summary = weekly_review.summarize_sleep([
        {"id": 1, "wake_date": "2026-10-26", "duration_min": 480},
        {"id": 2, "wake_date": "2026-10-27", "duration_min": 480},
    ], window=WEEK)
    assert summary["nights_logged"] == 2
    assert summary["average_duration_min"] == 480


def test_a_half_minute_average_rounds_up_once_at_the_end():
    summary = weekly_review.summarize_sleep([
        {"id": 1, "wake_date": "2026-10-26", "duration_min": 480},
        {"id": 2, "wake_date": "2026-10-27", "duration_min": 481},
    ], window=WEEK)
    assert summary["average_duration_min"] == 481   # 480.5, not 480


def test_a_week_with_nothing_logged_has_no_average_rather_than_a_zero():
    assert weekly_review.summarize_sleep([], window=WEEK) == {
        "status": "known",
        "nights_logged": 0,
        "average_duration_min": None,
        "source_type": "sleep_nights",
        "derivation": "average_logged_sleep_minutes_v1",
    }


@pytest.mark.parametrize("row", [
    {"id": 9, "wake_date": "2026-10-25", "duration_min": 480},   # the day before
    {"id": 9, "wake_date": "2026-11-02", "duration_min": 480},   # the day after
    {"id": 9, "wake_date": "nonsense", "duration_min": 480},
    {"id": 9, "wake_date": None, "duration_min": 480},
    {"id": 0, "wake_date": "2026-10-28", "duration_min": 480},
    {"id": 9, "wake_date": "2026-10-28", "duration_min": 0},
    {"id": 9, "wake_date": "2026-10-28", "duration_min": None},
    {"id": 9, "wake_date": "2026-10-28", "duration_min": "480"},
    {"id": 9, "wake_date": "2026-10-28"},
    "not even a row",
])
def test_a_row_that_cannot_be_counted_is_dropped_not_guessed(row):
    summary = weekly_review.summarize_sleep([row], window=WEEK)
    assert summary["nights_logged"] == 0
    assert summary["average_duration_min"] is None


def test_the_same_night_offered_twice_is_counted_once():
    summary = weekly_review.summarize_sleep([
        {"id": 4, "wake_date": "2026-10-28", "duration_min": 480},
        {"id": 4, "wake_date": "2026-10-28", "duration_min": 480},
    ], window=WEEK)
    assert summary == weekly_review.summarize_sleep(
        [{"id": 4, "wake_date": "2026-10-28", "duration_min": 480}], window=WEEK
    )


def test_a_database_without_the_sleep_table_observes_no_sleep(tmp_path):
    """A pre-S18 database reads as "none logged", never as an error."""
    conn = sqlite3.connect(tmp_path / "pre-s18.db")
    conn.row_factory = sqlite3.Row
    try:
        assert sleep_log.nights_between(conn, "2026-10-26", "2026-11-01") == []
        assert sleep_log.recent_nights(conn) == []
        assert sleep_log.read_night(conn, 1) is None
        assert sleep_log.read_night_for_wake_date(conn, "2026-10-28") is None
    finally:
        conn.close()


def test_the_weekly_review_quotes_the_weeks_logged_sleep(headers):
    """The card's line is a server number, computed from the owner's rows."""
    _save(headers, wake_date="2026-10-28", bed_time="22:00", wake_time="07:00")   # 540
    _save(headers, wake_date="2026-10-30", bed_time="23:30", wake_time="06:30")   # 420
    _save(headers, wake_date="2026-11-05", bed_time="20:00", wake_time="10:00")   # later week
    response = client.get("/api/coaching/weekly-review?date=2026-11-02", headers=headers)
    assert response.status_code == 200, response.text
    week = response.json()["weeks"]["current_week"]
    assert week["start"] == WEEK["start"] and week["end"] == WEEK["end"]
    assert week["sleep"]["average_duration_min"] == 480
    assert week["sleep"]["nights_logged"] == 2
    assert week["sleep"]["status"] == "known"
    # Additive: the lines the card already showed are untouched.
    assert "completed_sessions" in week["workouts"]
    assert "total_minutes" in week["cardio"]


# --- the owner's own copy ----------------------------------------------------


def test_sleep_leaves_in_the_owners_data_export(headers):
    created = _save(headers, note="exported, synthetic")["night"]
    payload = client.get("/api/export", headers=headers).json()
    assert "sleep_nights" not in payload["excluded_tables"]
    rows = payload["tables"]["sleep_nights"]
    assert [row["id"] for row in rows] == [created["id"]]
    assert rows[0]["note"] == "exported, synthetic"
    assert rows[0]["bed_time"] == "22:30"
    assert rows[0]["wake_time"] == "06:45"
    # The duration is not in the export because it is not in the table: the two
    # times are the record, and anything reading the file derives the rest.
    assert "duration_min" not in rows[0]


# --- S20: one transaction, and no morning that has not happened -------------


def _write_reservation_is_held() -> bool:
    """Can another connection start a write right now? (N3)

    A second connection asking for SQLite's write reservation with a 50 ms
    timeout answers the only question that matters about the transaction the
    route is in: whether the decision it is about to act on can be invalidated
    by somebody else's INSERT before it writes.
    """
    from contextlib import closing

    from app.db import connect

    with closing(connect()) as other:
        other.execute("PRAGMA busy_timeout = 50")
        try:
            other.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            return "locked" in str(exc) or "busy" in str(exc)
        other.rollback()
        return False


def test_a_save_decides_and_writes_under_one_write_reservation(headers, monkeypatch):
    """N3: ``save_night`` looks the morning up and then writes it.

    Both statements have to be inside one ``BEGIN IMMEDIATE`` transaction, or a
    retry whose first response was lost can read "no night yet", lose the INSERT
    race to its own twin and come back as a 500 instead of the documented edit.
    Proven from inside the route: while it is deciding, no other connection can
    begin a write.
    """
    observed: list[bool] = []
    real = sleep_log.save_night

    def probing(conn, values):
        observed.append(_write_reservation_is_held())
        return real(conn, values)

    monkeypatch.setattr(sleep_log, "save_night", probing)
    assert client.post(SLEEP, json=_night(), headers=headers).status_code == 200
    assert observed == [True]


def test_an_edit_checks_the_target_morning_under_the_same_reservation(headers, monkeypatch):
    """N3, the other half: the 409 is a decision taken on a read as well."""
    night_id = _save(headers, wake_date="2026-10-28")["id"]
    observed: list[bool] = []
    real = sleep_log.read_night_for_wake_date

    def probing(conn, wake_date):
        observed.append(_write_reservation_is_held())
        return real(conn, wake_date)

    monkeypatch.setattr(sleep_log, "read_night_for_wake_date", probing)
    response = client.put(
        f"{SLEEP}/{night_id}", json=_night(wake_date="2026-10-29"), headers=headers
    )
    assert response.status_code == 200, response.text
    assert observed and observed[0] is True


def test_a_retried_save_for_one_morning_is_an_edit_not_a_failure(headers):
    """The same POST sent twice (a lost response, retried) logs one night."""
    first = client.post(SLEEP, json=_night(), headers=headers)
    second = client.post(SLEEP, json=_night(), headers=headers)
    assert (first.status_code, second.status_code) == (200, 200), second.text
    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert second.json()["id"] == first.json()["id"]
    assert len(client.get(SLEEP, headers=headers).json()["nights"]) == 1


def test_a_morning_the_owner_has_not_woken_on_yet_is_refused(headers):
    """N4: a mis-tapped picker cannot log a night Today will never show."""
    from datetime import timedelta

    from app.clock import server_today

    too_far = server_today() + timedelta(days=2)
    response = client.post(SLEEP, json=_night(wake_date=too_far.isoformat()), headers=headers)
    assert response.status_code == 422, response.text
    # One sentence the sheet can print as it stands, not a pydantic error list.
    assert response.json()["detail"] == (
        "That morning has not happened yet. Pick the morning you woke up on."
    )
    assert client.get(SLEEP, headers=headers).json()["nights"] == []


def test_tomorrow_morning_is_still_reachable(headers):
    """One day of lookahead is deliberate: 23:55, or a zone ahead of the server."""
    from datetime import timedelta

    from app.clock import server_today

    tomorrow = (server_today() + timedelta(days=1)).isoformat()
    response = client.post(SLEEP, json=_night(wake_date=tomorrow), headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["night"]["wake_date"] == tomorrow


def test_an_edit_cannot_move_a_night_onto_a_morning_that_has_not_happened(headers):
    from datetime import timedelta

    from app.clock import server_today

    night_id = _save(headers, wake_date="2026-10-28")["id"]
    too_far = (server_today() + timedelta(days=2)).isoformat()
    response = client.put(f"{SLEEP}/{night_id}", json=_night(wake_date=too_far), headers=headers)
    assert response.status_code == 422, response.text
    # The night did not move.
    nights = client.get(SLEEP, headers=headers).json()["nights"]
    assert [item["wake_date"] for item in nights] == ["2026-10-28"]
