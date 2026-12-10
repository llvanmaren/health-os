"""A workout save that can be sent twice and stored once (S42).

The promises these tests hold:

* **The same key twice is one workout.** A Finish whose reply was lost is sent
  again with the key it was first sent with; the second request inserts
  nothing and answers with the workout already stored, in the create's shape.
* **A key names one body.** The same key with a different workout is a 409,
  and nothing is stored or changed by it.
* **No key is the old create.** A shell too old to send one still appends.
* **Racing twins store one row.** Two concurrent requests with one key give
  one row and the same id, because the lookup and the insert share one
  ``BEGIN IMMEDIATE``.
* **The column is additive.** A database from before S42 gains a nullable
  column and a unique index; its workouts keep NULL and are untouched.

Every database here is pytest's own temporary file and every workout is
synthetic.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import closing

import pytest

from app import db as app_db
from app.db import connect
from test_api import auth_headers, client

WORKOUTS = "/api/workouts"


def _workout(**overrides) -> dict:
    payload = {
        "date": "2026-11-12",
        "title": "Synthetic Lower B",
        "notes": "",
        "sets": [
            {"exercise": "Back squat", "set_index": 1, "reps": 5, "weight_kg": 100.0, "rpe": None, "notes": ""},
            {"exercise": "Back squat", "set_index": 2, "reps": 5, "weight_kg": 100.0, "rpe": 8.0, "notes": ""},
            {"exercise": "Romanian deadlift", "set_index": 1, "reps": 8, "weight_kg": 80.0, "rpe": None, "notes": ""},
        ],
    }
    payload.update(overrides)
    return payload


def _rows_for_key(key: str) -> int:
    with closing(connect()) as conn:
        return conn.execute("SELECT COUNT(*) FROM workouts WHERE idempotency_key = ?", (key,)).fetchone()[0]


def _workout_count() -> int:
    with closing(connect()) as conn:
        return conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0]


@pytest.fixture()
def headers():
    return auth_headers()


def test_the_same_key_twice_stores_one_workout_and_answers_with_it(headers):
    key = "workout-create-s42-same-twice"
    before = _workout_count()
    first = client.post(WORKOUTS, json=_workout(idempotency_key=key), headers=headers)
    second = client.post(WORKOUTS, json=_workout(idempotency_key=key), headers=headers)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    assert set(second.json()) == {"ok", "id", "workout"}
    assert _workout_count() == before + 1
    assert _rows_for_key(key) == 1
    with closing(connect()) as conn:
        sets = conn.execute(
            "SELECT COUNT(*) FROM workout_sets WHERE workout_id = ?", (first.json()["id"],)
        ).fetchone()[0]
    assert sets == 3


def test_the_same_key_with_a_different_body_is_a_409_and_changes_nothing(headers):
    key = "workout-create-s42-different-body"
    first = client.post(WORKOUTS, json=_workout(idempotency_key=key), headers=headers)
    assert first.status_code == 200, first.text
    before = _workout_count()
    changed_set = _workout(idempotency_key=key)
    changed_set["sets"][2]["reps"] = 9
    for body in (changed_set, _workout(idempotency_key=key, title="Another session"),
                 _workout(idempotency_key=key, date="2026-11-13")):
        response = client.post(WORKOUTS, json=body, headers=headers)
        assert response.status_code == 409, response.text
        assert isinstance(response.json()["detail"], str)
    assert _workout_count() == before
    stored = client.get(f"{WORKOUTS}/{first.json()['id']}", headers=headers)
    assert stored.status_code == 200
    assert stored.json()["workout"]["title"] == "Synthetic Lower B"
    assert sorted(item["reps"] for item in stored.json()["workout"]["sets"]) == [5, 5, 8]


def test_without_a_key_every_create_appends_as_before(headers):
    before = _workout_count()
    first = client.post(WORKOUTS, json=_workout(), headers=headers)
    second = client.post(WORKOUTS, json=_workout(), headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] != second.json()["id"]
    assert _workout_count() == before + 2
    with closing(connect()) as conn:
        keys = conn.execute(
            "SELECT idempotency_key FROM workouts WHERE id IN (?, ?)",
            (first.json()["id"], second.json()["id"]),
        ).fetchall()
    assert [row[0] for row in keys] == [None, None]


def test_two_different_keys_are_two_workouts(headers):
    first = client.post(WORKOUTS, json=_workout(idempotency_key="workout-create-s42-key-a"), headers=headers)
    second = client.post(WORKOUTS, json=_workout(idempotency_key="workout-create-s42-key-b"), headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] != second.json()["id"]


def test_the_key_is_not_part_of_the_workout_the_owner_reads(headers):
    created = client.post(
        WORKOUTS, json=_workout(idempotency_key="workout-create-s42-shape"), headers=headers
    ).json()
    assert "idempotency_key" not in created["workout"]
    status = client.get("/api/status", headers=headers).json()
    latest = status.get("latest_workout")
    if latest is not None:
        assert "idempotency_key" not in latest


def test_a_replay_sorts_sets_like_the_stored_read(headers):
    """Sets sent out of set_index order still replay as the same workout."""
    key = "workout-create-s42-order"
    body = _workout(idempotency_key=key)
    body["sets"] = [body["sets"][2], body["sets"][0], body["sets"][1]]
    first = client.post(WORKOUTS, json=body, headers=headers)
    second = client.post(WORKOUTS, json=body, headers=headers)
    assert first.status_code == second.status_code == 200, second.text
    assert first.json()["id"] == second.json()["id"]


@pytest.mark.parametrize("key", ["short", "has space key", "x" * 201])
def test_an_unusable_key_is_refused(headers, key):
    response = client.post(WORKOUTS, json=_workout(idempotency_key=key), headers=headers)
    assert response.status_code == 422


def test_two_concurrent_requests_with_one_key_store_one_row(headers):
    from app.main import Workout, create_workout

    key = "workout-create-s42-concurrent"
    payload = Workout(**_workout(idempotency_key=key))
    barrier = threading.Barrier(2)
    results: list[dict] = []
    errors: list[BaseException] = []

    def save() -> None:
        try:
            barrier.wait(timeout=5)
            results.append(create_workout(payload, {"username": "owner"}))
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=save) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not errors, errors
    assert len(results) == 2
    assert results[0]["id"] == results[1]["id"]
    assert _rows_for_key(key) == 1


def test_a_pre_s42_database_gains_a_nullable_key_and_a_unique_index(tmp_path, monkeypatch):
    path = tmp_path / "pre-s42.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE workouts (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, "
            "title TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '', "
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        conn.execute("INSERT INTO workouts(date, title) VALUES ('2026-10-01', 'Old synthetic session')")
    monkeypatch.setattr(app_db, "DB_PATH", path)
    app_db.init_db()
    app_db.init_db()  # idempotent
    with closing(sqlite3.connect(path)) as conn:
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(workouts)")}
        assert "idempotency_key" in columns
        assert columns["idempotency_key"][3] == 0  # nullable
        assert conn.execute("SELECT title, idempotency_key FROM workouts").fetchall() == [
            ("Old synthetic session", None)
        ]
        indexes = {row[1]: row[2] for row in conn.execute("PRAGMA index_list(workouts)")}
        assert indexes.get("uq_workouts_idempotency_key") == 1
        conn.execute("INSERT INTO workouts(date, title) VALUES ('2026-10-02', 'No key a')")
        conn.execute("INSERT INTO workouts(date, title) VALUES ('2026-10-02', 'No key b')")
        conn.execute("INSERT INTO workouts(date, title, idempotency_key) VALUES ('2026-10-03', 'K', 'workout-key-1')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO workouts(date, title, idempotency_key) VALUES ('2026-10-04', 'K2', 'workout-key-1')"
            )
