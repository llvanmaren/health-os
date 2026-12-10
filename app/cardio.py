"""Logged cardio sessions: the one kind of training this app could not record.

A cardio session is one row, exactly as a workout session is, so "did I train"
keeps one meaning across both: two walks on one date are two sessions. Only
what the owner typed is stored — minutes, an optional distance, an optional
effort word and an optional note. Nothing here estimates calories burned,
reads a wearable or derives a pace: those are not observed, and a number the
owner never entered has no place in their own record.

Every function takes a caller-owned connection and runs one statement against
it, like ``app/body_operations.py``; the HTTP layer owns the transaction. Reads
are missing-table safe, because a database that has not been through
``init_db()`` since this slice shipped observes no cardio rather than failing.
"""
from __future__ import annotations

import sqlite3

# The five activities the entry form offers, in the order it offers them.
ACTIVITIES = ("walk", "run", "bike", "row", "other")
# Effort is optional: '' is "not answered", never an assumed middle value.
EFFORTS = ("easy", "moderate", "hard")

_COLUMNS = "id, date, activity, duration_min, distance_km, effort, note, created_at, updated_at"


def _missing_table(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


def session_view(row) -> dict:
    """One session as the API and the client read it.

    ``duration_min`` is stored as REAL so half-minutes survive, and is handed
    out as an ``int`` when it is whole, so a 30-minute walk reads "30" rather
    than "30.0" in every payload that quotes it.
    """
    minutes = float(row["duration_min"])
    distance = row["distance_km"]
    return {
        "id": int(row["id"]),
        "date": row["date"],
        "activity": row["activity"],
        "duration_min": int(minutes) if minutes.is_integer() else minutes,
        "distance_km": None if distance is None else float(distance),
        "effort": row["effort"],
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def session_for_key(conn: sqlite3.Connection, idempotency_key: str) -> dict | None:
    """The session one replay key already logged, or ``None``.

    This is the whole of cardio's replay protection: the key is the client's
    own name for one intended session, so the second of two taps finds the
    walk the first one logged instead of appending a second. Nothing is
    compared but the key — a retry carries the same key *and* the same body,
    and the owner editing the session afterwards is a PUT, which never touches
    the key the create was given.
    """
    try:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM cardio_sessions WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc) or "no such column" in str(exc).lower():
            return None
        raise
    return None if row is None else session_view(row)


def read_session(conn: sqlite3.Connection, session_id: int) -> dict | None:
    try:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM cardio_sessions WHERE id = ?", (session_id,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return None
        raise
    return None if row is None else session_view(row)


def recent_sessions(conn: sqlite3.Connection, *, limit: int = 30) -> list[dict]:
    """The most recently dated sessions, newest first; id breaks a date tie."""
    try:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM cardio_sessions ORDER BY date DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [session_view(row) for row in rows]


def sessions_between(conn: sqlite3.Connection, start: str, end: str) -> list[dict]:
    """Every session dated in ``[start, end]``, oldest first."""
    try:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM cardio_sessions WHERE date BETWEEN ? AND ? "
            "ORDER BY date, id",
            (start, end),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [session_view(row) for row in rows]


def insert_session(conn: sqlite3.Connection, values: dict) -> int:
    """Log one session. ``idempotency_key`` is optional and stored as given.

    A caller that omits it stores NULL, which the unique index ignores: the
    key only ever makes a *replayed* save safe, and never becomes a value the
    owner has to supply for their walk to be recorded.
    """
    cursor = conn.execute(
        "INSERT INTO cardio_sessions "
        "(date, activity, duration_min, distance_km, effort, note, idempotency_key) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            values["date"],
            values["activity"],
            values["duration_min"],
            values["distance_km"],
            values["effort"],
            values["note"],
            values.get("idempotency_key"),
        ),
    )
    return int(cursor.lastrowid)


def update_session(conn: sqlite3.Connection, session_id: int, values: dict) -> bool:
    """Replace one session's own fields. False when no such session exists.

    ``idempotency_key`` is not one of them: it names the create the session
    came from, and an edit is a different intention with its own route.
    """
    cursor = conn.execute(
        "UPDATE cardio_sessions SET date = ?, activity = ?, duration_min = ?, "
        "distance_km = ?, effort = ?, note = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ?",
        (
            values["date"],
            values["activity"],
            values["duration_min"],
            values["distance_km"],
            values["effort"],
            values["note"],
            session_id,
        ),
    )
    return cursor.rowcount == 1


def delete_session(conn: sqlite3.Connection, session_id: int) -> bool:
    """Remove one session. False when no such session exists.

    Nothing else references a cardio session, so there is no tombstone, no
    cascade and nothing to restore from: the row is the whole record of it.
    """
    cursor = conn.execute("DELETE FROM cardio_sessions WHERE id = ?", (session_id,))
    return cursor.rowcount == 1
