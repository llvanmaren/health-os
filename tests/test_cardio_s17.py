"""Logging cardio: the one kind of training Health OS could not record (S17).

The promises these tests hold:

* **A session is what the owner typed.** Minutes are required and bounded;
  distance and effort are genuinely optional and stay absent rather than being
  given an assumed value; there is no field at all for calories burned, heart
  rate, pace or a device, so none can be invented.
* **The owner owns the row.** Create, list, edit and delete all work, all four
  are 401 when logged out, and editing or deleting something that is not there
  is a 404 rather than a silent success.
* **The week's minutes are a server number.** The weekly review's cardio line
  is summed from logged sessions inside the reviewed Monday–Sunday window, and
  a reviewed week with nothing logged says zero rather than guessing.
* **Cardio leaves with the owner's data.** ``/api/export`` derives its tables
  from the live schema, so the new table is in the file; this asserts it.

Every database here is pytest's own temporary file and every session is
synthetic.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from app import cardio, weekly_review
from app.db import connect
from test_api import auth_headers, client

CARDIO = "/api/cardio-sessions"
WEEK = {"start": "2026-10-26", "end": "2026-11-01"}


def _session(**overrides) -> dict:
    payload = {
        "date": "2026-10-28",
        "activity": "run",
        "duration_min": 32,
        "distance_km": 6.1,
        "effort": "moderate",
        "note": "seawall, synthetic",
    }
    payload.update(overrides)
    return payload


def _create(headers, **overrides) -> dict:
    response = client.post(CARDIO, json=_session(**overrides), headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _delete_every_session(headers) -> None:
    """Leave no cardio behind: this module shares one database with the suite."""
    for item in client.get(CARDIO, headers=headers).json()["sessions"]:
        assert client.delete(f"{CARDIO}/{item['id']}", headers=headers).status_code == 200


@pytest.fixture()
def headers():
    own = auth_headers()
    _delete_every_session(own)
    yield own
    _delete_every_session(own)


# --- the four routes ---------------------------------------------------------


def test_every_cardio_route_is_401_when_logged_out():
    client.cookies.clear()
    for method, path in (
        ("GET", CARDIO),
        ("POST", CARDIO),
        ("PUT", f"{CARDIO}/1"),
        ("DELETE", f"{CARDIO}/1"),
    ):
        response = client.request(method, path, json=_session())
        assert response.status_code == 401, (method, path, response.text)
        assert response.json()["detail"] == "Authentication required"
        assert response.headers["Cache-Control"] == "no-store, private"


def test_a_logged_session_comes_back_exactly_as_it_was_entered(headers):
    created = _create(headers)
    assert created["ok"] is True
    session = created["session"]
    assert session["id"] == created["id"]
    assert session["date"] == "2026-10-28"
    assert session["activity"] == "run"
    # Whole minutes read as an integer, not 32.0, in every payload that quotes it.
    assert session["duration_min"] == 32
    assert isinstance(session["duration_min"], int)
    assert session["distance_km"] == 6.1
    assert session["effort"] == "moderate"
    assert session["note"] == "seawall, synthetic"

    listed = client.get(CARDIO, headers=headers)
    assert listed.status_code == 200
    assert listed.json()["sessions"] == [session]


def test_an_unmeasured_distance_and_an_unanswered_effort_stay_absent(headers):
    session = _create(headers, distance_km=None, effort="", note="")["session"]
    assert session["distance_km"] is None
    assert session["effort"] == ""
    assert session["note"] == ""


def test_half_minutes_survive_storage(headers):
    session = _create(headers, duration_min=32.5)["session"]
    assert session["duration_min"] == 32.5


def test_two_sessions_on_one_date_are_two_sessions(headers):
    first = _create(headers, activity="walk", duration_min=20)
    second = _create(headers, activity="bike", duration_min=45)
    assert first["id"] != second["id"]
    sessions = client.get(CARDIO, headers=headers).json()["sessions"]
    assert [item["id"] for item in sessions] == [second["id"], first["id"]]


def test_the_list_is_newest_dated_first(headers):
    older = _create(headers, date="2026-10-26")
    newer = _create(headers, date="2026-10-30")
    sessions = client.get(CARDIO, headers=headers).json()["sessions"]
    assert [item["date"] for item in sessions] == ["2026-10-30", "2026-10-26"]
    assert [item["id"] for item in sessions] == [newer["id"], older["id"]]


def test_an_edit_replaces_the_sessions_own_fields(headers):
    session_id = _create(headers)["id"]
    response = client.put(
        f"{CARDIO}/{session_id}",
        json=_session(activity="walk", duration_min=55, distance_km=None, effort="easy", note=""),
        headers=headers,
    )
    assert response.status_code == 200, response.text
    edited = response.json()["session"]
    assert edited["id"] == session_id
    assert edited["activity"] == "walk"
    assert edited["duration_min"] == 55
    assert edited["distance_km"] is None
    assert edited["effort"] == "easy"
    assert edited["note"] == ""
    assert client.get(CARDIO, headers=headers).json()["sessions"] == [edited]


def test_a_delete_removes_the_session_and_nothing_else(headers):
    kept = _create(headers, date="2026-10-26")["id"]
    doomed = _create(headers, date="2026-10-27")["id"]
    assert client.delete(f"{CARDIO}/{doomed}", headers=headers).json() == {"ok": True, "id": doomed}
    assert [item["id"] for item in client.get(CARDIO, headers=headers).json()["sessions"]] == [kept]


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_editing_or_deleting_a_session_that_is_not_there_is_a_404(headers, method):
    response = client.request(method, f"{CARDIO}/987654", json=_session(), headers=headers)
    assert response.status_code == 404
    assert response.json()["detail"] == "Cardio session not found"


# --- one tap, one session (S22, code review N7) ------------------------------


def test_two_taps_on_one_save_log_one_session(headers):
    """Save is an inline form, so a double tap on a slow connection is easy."""
    key = "cardio-7f2b1c44-double-tap"
    first = client.post(CARDIO, json=_session(idempotency_key=key), headers=headers)
    second = client.post(CARDIO, json=_session(idempotency_key=key), headers=headers)
    assert first.status_code == 200 and second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]
    # The replay hands back the session the key already logged, unchanged.
    assert second.json()["session"] == first.json()["session"]
    assert [item["id"] for item in client.get(CARDIO, headers=headers).json()["sessions"]] == [
        first.json()["id"]
    ]
    with closing(connect()) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM cardio_sessions WHERE idempotency_key = ?", (key,)
        ).fetchone()[0] == 1


def test_a_replay_never_rewrites_the_session_the_key_already_logged(headers):
    """The key names one intended save, so the first body is the record of it."""
    key = "cardio-5a9d0e31-same-key"
    first = client.post(CARDIO, json=_session(idempotency_key=key), headers=headers)
    changed = client.post(
        CARDIO, json=_session(idempotency_key=key, duration_min=99, note="a different walk"),
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["session"] == first.json()["session"]
    assert changed.json()["session"]["duration_min"] == 32


def test_two_different_keys_are_two_sessions(headers):
    """The guard is against a repeated request, never against training twice."""
    first = _create(headers, idempotency_key="cardio-aaaa1111-morning")
    second = _create(headers, idempotency_key="cardio-bbbb2222-evening")
    assert first["id"] != second["id"]
    assert len(client.get(CARDIO, headers=headers).json()["sessions"]) == 2


def test_a_session_saved_without_a_key_is_still_a_session(headers):
    """A client too old to send one is logging a walk, not failing to."""
    first = _create(headers)
    second = _create(headers)
    assert first["id"] != second["id"]
    assert len(client.get(CARDIO, headers=headers).json()["sessions"]) == 2
    with closing(connect()) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM cardio_sessions WHERE idempotency_key IS NULL"
        ).fetchone()[0] == 2


def test_the_replay_key_is_not_part_of_the_session_the_owner_reads(headers):
    """It is a fact about one request, not about the training."""
    session = _create(headers, idempotency_key="cardio-cccc3333-shape")["session"]
    assert "idempotency_key" not in session
    assert sorted(session) == [
        "activity", "created_at", "date", "distance_km", "duration_min", "effort",
        "id", "note", "updated_at",
    ]


def test_an_edit_leaves_the_key_the_create_was_given(headers):
    """An edit is its own intention and carries no replay key of its own."""
    key = "cardio-dddd4444-edited"
    session_id = _create(headers, idempotency_key=key)["id"]
    edited = client.put(
        f"{CARDIO}/{session_id}", json=_session(duration_min=41), headers=headers
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["session"]["duration_min"] == 41
    with closing(connect()) as conn:
        assert conn.execute(
            "SELECT idempotency_key FROM cardio_sessions WHERE id = ?", (session_id,)
        ).fetchone()[0] == key
    # And replaying the original save still finds the session, now edited.
    replay = client.post(CARDIO, json=_session(idempotency_key=key), headers=headers)
    assert replay.json()["id"] == session_id
    assert replay.json()["session"]["duration_min"] == 41


@pytest.mark.parametrize("key", ["short", "a" * 201, "has spaces", "semi;colon", ""])
def test_an_unusable_replay_key_is_refused(headers, key):
    response = client.post(CARDIO, json=_session(idempotency_key=key), headers=headers)
    assert response.status_code == 422, (key, response.text)
    assert client.get(CARDIO, headers=headers).json()["sessions"] == []


def test_a_refused_session_names_the_field_in_a_shape_the_form_can_read(headers):
    """Code review N8: `new Error(detail)` printed a pydantic list as an object.

    The shared describer in ``shared-primitives.js`` turns this exact shape into
    one sentence, so what the server owes the form is a named ``loc`` and a
    readable ``msg`` — never a bare code.
    """
    response = client.post(CARDIO, json=_session(duration_min=2000), headers=headers)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and len(detail) == 1
    assert detail[0]["loc"] == ["body", "duration_min"]
    assert detail[0]["msg"] == "Input should be less than or equal to 1440"
    assert client.get(CARDIO, headers=headers).json()["sessions"] == []


def test_storage_itself_refuses_an_unusable_replay_key(headers):
    """Declared at the column, not only in the model (S22)."""
    with closing(connect()) as conn, conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO cardio_sessions (date, activity, duration_min, idempotency_key) "
                "VALUES ('2026-10-28', 'walk', 30, 'short')"
            )
        conn.execute(
            "INSERT INTO cardio_sessions (date, activity, duration_min, idempotency_key) "
            "VALUES ('2026-10-28', 'walk', 30, 'cardio-eeee5555-storage')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO cardio_sessions (date, activity, duration_min, idempotency_key) "
                "VALUES ('2026-10-29', 'run', 20, 'cardio-eeee5555-storage')"
            )


# --- what the model refuses --------------------------------------------------


@pytest.mark.parametrize("overrides", [
    {"activity": "swim"},            # not one of the five the form offers
    {"activity": ""},
    {"duration_min": 0},             # a session of no minutes is not a session
    {"duration_min": -10},
    {"duration_min": 1441},          # more than a day
    {"duration_min": None},
    {"distance_km": 0},              # measured as zero is not "unmeasured"
    {"distance_km": -1},
    {"distance_km": 1001},
    {"effort": "brutal"},
    {"note": "x" * 501},
    {"date": "not-a-date"},
    {"date": "2026-02-30"},
])
def test_an_unusable_session_is_refused(headers, overrides):
    assert client.post(CARDIO, json=_session(**overrides), headers=headers).status_code == 422


def test_a_field_the_server_would_have_to_invent_is_refused(headers):
    """No calories, heart rate or pace may be smuggled in as an extra field."""
    for field in ("calories_burned", "avg_heart_rate", "pace_min_per_km", "device"):
        payload = _session()
        payload[field] = 123
        assert client.post(CARDIO, json=payload, headers=headers).status_code == 422, field


def test_storage_itself_refuses_an_impossible_session(headers):
    """The CHECK constraints stand on their own, not only the request model."""
    from contextlib import closing

    from app.db import connect

    with closing(connect()) as conn, conn:
        for values in (
            {"date": "2026-10-28", "activity": "swim", "duration_min": 30,
             "distance_km": None, "effort": "", "note": ""},
            {"date": "28-10-2026", "activity": "run", "duration_min": 30,
             "distance_km": None, "effort": "", "note": ""},
            {"date": "2026-10-28", "activity": "run", "duration_min": 0,
             "distance_km": None, "effort": "", "note": ""},
            {"date": "2026-10-28", "activity": "run", "duration_min": 30,
             "distance_km": 0, "effort": "", "note": ""},
            {"date": "2026-10-28", "activity": "run", "duration_min": 30,
             "distance_km": None, "effort": "brutal", "note": ""},
        ):
            with pytest.raises(sqlite3.IntegrityError):
                cardio.insert_session(conn, values)


# --- the week's minutes ------------------------------------------------------


def test_the_week_sums_the_minutes_that_were_logged_inside_it():
    summary = weekly_review.summarize_cardio([
        {"id": 1, "date": "2026-10-26", "duration_min": 30},
        {"id": 2, "date": "2026-11-01", "duration_min": 22.5},
        {"id": 3, "date": "2026-10-26", "duration_min": 15},
    ], window=WEEK)
    assert summary == {
        "status": "known",
        "total_minutes": 68,            # 30 + 22.5 + 15, rounded up once at the end
        "session_count": 3,
        "days_with_a_session": 2,
        "source_type": "cardio_sessions",
        "derivation": "sum_logged_cardio_minutes_v1",
    }


def test_a_week_with_nothing_logged_is_a_known_zero():
    assert weekly_review.summarize_cardio([], window=WEEK) == {
        "status": "known",
        "total_minutes": 0,
        "session_count": 0,
        "days_with_a_session": 0,
        "source_type": "cardio_sessions",
        "derivation": "sum_logged_cardio_minutes_v1",
    }


@pytest.mark.parametrize("row", [
    {"id": 9, "date": "2026-10-25", "duration_min": 40},   # the day before
    {"id": 9, "date": "2026-11-02", "duration_min": 40},   # the day after
    {"id": 9, "date": "nonsense", "duration_min": 40},
    {"id": 9, "date": None, "duration_min": 40},
    {"id": 0, "date": "2026-10-28", "duration_min": 40},
    {"id": 9, "date": "2026-10-28", "duration_min": 0},
    {"id": 9, "date": "2026-10-28", "duration_min": None},
    {"id": 9, "date": "2026-10-28", "duration_min": "40"},
    {"id": 9, "date": "2026-10-28"},
    "not even a row",
])
def test_a_row_that_cannot_be_counted_is_dropped_not_guessed(row):
    summary = weekly_review.summarize_cardio([row], window=WEEK)
    assert summary["total_minutes"] == 0
    assert summary["session_count"] == 0


def test_the_same_session_offered_twice_is_counted_once():
    summary = weekly_review.summarize_cardio([
        {"id": 4, "date": "2026-10-28", "duration_min": 30},
        {"id": 4, "date": "2026-10-28", "duration_min": 30},
    ], window=WEEK)
    assert summary == weekly_review.summarize_cardio(
        [{"id": 4, "date": "2026-10-28", "duration_min": 30}], window=WEEK
    )


def test_a_database_without_the_cardio_table_observes_no_cardio(tmp_path):
    """A pre-S17 database reads as "none logged", never as an error."""
    conn = sqlite3.connect(tmp_path / "pre-s17.db")
    conn.row_factory = sqlite3.Row
    try:
        assert cardio.sessions_between(conn, "2026-10-26", "2026-11-01") == []
        assert cardio.recent_sessions(conn) == []
        assert cardio.read_session(conn, 1) is None
    finally:
        conn.close()


def test_the_weekly_review_quotes_the_weeks_logged_cardio(headers):
    """The card's line is a server number, computed from the owner's rows."""
    _create(headers, date="2026-10-28", duration_min=30, activity="walk")
    _create(headers, date="2026-10-30", duration_min=22.5, activity="bike")
    _create(headers, date="2026-11-05", duration_min=99, activity="run")  # a later week
    response = client.get("/api/coaching/weekly-review?date=2026-11-02", headers=headers)
    assert response.status_code == 200, response.text
    week = response.json()["weeks"]["current_week"]
    assert week["start"] == WEEK["start"] and week["end"] == WEEK["end"]
    assert week["cardio"]["total_minutes"] == 53
    assert week["cardio"]["session_count"] == 2
    assert week["cardio"]["status"] == "known"
    # Additive: the workout count the card already showed is untouched.
    assert "completed_sessions" in week["workouts"]


# --- the owner's own copy ----------------------------------------------------


def test_cardio_leaves_in_the_owners_data_export(headers):
    created = _create(headers, note="exported, synthetic")["session"]
    payload = client.get("/api/export", headers=headers).json()
    assert "cardio_sessions" not in payload["excluded_tables"]
    rows = payload["tables"]["cardio_sessions"]
    assert [row["id"] for row in rows] == [created["id"]]
    assert rows[0]["note"] == "exported, synthetic"
    assert rows[0]["activity"] == "run"
