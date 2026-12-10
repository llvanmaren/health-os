"""Logged nights of sleep: two clock times, and nothing inferred from them.

A night is one row, attributed to the date the owner woke up, because that is
the morning they are sitting in when they log it. ``wake_date`` is unique: a
person wakes once on a given morning, so a second save for the same morning
corrects the first rather than adding a second night.

The duration is **computed, never stored**. ``duration_minutes`` derives it
from the two times on every read, so a minute count can never drift out of
agreement with the times printed next to it, and a night that crosses midnight
needs no flag — the arithmetic wraps. Nothing here reads a wearable, scores the
night or estimates a stage breakdown: a number the owner did not enter has no
place in their own record.

Every function takes a caller-owned connection and runs one statement against
it, like ``app/cardio.py``; the HTTP layer owns the transaction. Reads are
missing-table safe, because a database that has not been through ``init_db()``
since this slice shipped observes no sleep rather than failing.
"""
from __future__ import annotations

import sqlite3

MINUTES_PER_DAY = 24 * 60
# The entry form's defaults when there is no previous night to copy: Luka's
# target bed and wake times, so the common case is a save with nothing typed.
DEFAULT_BED_TIME = "22:00"
DEFAULT_WAKE_TIME = "07:00"

_COLUMNS = "id, wake_date, bed_time, wake_time, quality, note, created_at, updated_at"


def _missing_table(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


def minutes_of_day(clock: str) -> int:
    """``"22:30"`` -> 1350. Raises ValueError on anything else."""
    hours, _, minutes = str(clock).partition(":")
    if len(hours) != 2 or len(minutes) != 2 or not hours.isdigit() or not minutes.isdigit():
        raise ValueError(f"not a HH:MM clock time: {clock!r}")
    hour, minute = int(hours), int(minutes)
    if hour > 23 or minute > 59:
        raise ValueError(f"not a clock time on a 24-hour day: {clock!r}")
    return hour * 60 + minute


def duration_minutes(bed_time: str, wake_time: str) -> int:
    """How long the night lasted, in whole minutes.

    The night is the forward distance from bedtime to wake time, so 22:00 ->
    07:00 is 540 minutes without the caller having to say that it crossed
    midnight. Equal times are refused rather than reported as 0 or 1440: they
    describe no night anybody slept, which is why the table refuses them too.
    """
    bed = minutes_of_day(bed_time)
    wake = minutes_of_day(wake_time)
    if bed == wake:
        raise ValueError("bedtime and wake time are the same")
    return (wake - bed) % MINUTES_PER_DAY


def night_view(row) -> dict:
    """One night as the API and the client read it.

    ``duration_min`` is derived here and is the only place it exists, so every
    payload that quotes it quotes the same arithmetic over the same two times.
    """
    quality = row["quality"]
    return {
        "id": int(row["id"]),
        "wake_date": row["wake_date"],
        "bed_time": row["bed_time"],
        "wake_time": row["wake_time"],
        "duration_min": duration_minutes(row["bed_time"], row["wake_time"]),
        "quality": None if quality is None else int(quality),
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def read_night(conn: sqlite3.Connection, night_id: int) -> dict | None:
    try:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM sleep_nights WHERE id = ?", (night_id,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return None
        raise
    return None if row is None else night_view(row)


def read_night_for_wake_date(conn: sqlite3.Connection, wake_date: str) -> dict | None:
    """The night already logged for one morning, if there is one."""
    try:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM sleep_nights WHERE wake_date = ?", (wake_date,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return None
        raise
    return None if row is None else night_view(row)


def recent_nights(conn: sqlite3.Connection, *, limit: int = 30) -> list[dict]:
    """The most recent nights, newest morning first."""
    try:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM sleep_nights ORDER BY wake_date DESC LIMIT ?",
            (limit,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [night_view(row) for row in rows]


def nights_between(conn: sqlite3.Connection, start: str, end: str) -> list[dict]:
    """Every night whose wake date is in ``[start, end]``, oldest first."""
    try:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM sleep_nights WHERE wake_date BETWEEN ? AND ? "
            "ORDER BY wake_date",
            (start, end),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [night_view(row) for row in rows]


def insert_night(conn: sqlite3.Connection, values: dict) -> int:
    cursor = conn.execute(
        "INSERT INTO sleep_nights (wake_date, bed_time, wake_time, quality, note) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            values["wake_date"],
            values["bed_time"],
            values["wake_time"],
            values["quality"],
            values["note"],
        ),
    )
    return int(cursor.lastrowid)


def update_night(conn: sqlite3.Connection, night_id: int, values: dict) -> bool:
    """Replace one night's own fields. False when no such night exists."""
    cursor = conn.execute(
        "UPDATE sleep_nights SET wake_date = ?, bed_time = ?, wake_time = ?, "
        "quality = ?, note = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (
            values["wake_date"],
            values["bed_time"],
            values["wake_time"],
            values["quality"],
            values["note"],
            night_id,
        ),
    )
    return cursor.rowcount == 1


def save_night(conn: sqlite3.Connection, values: dict) -> tuple[int, bool]:
    """Log one night, editing the row that already owns that morning.

    Returns ``(id, created)``. There is one night per wake date by construction,
    so the form that opens on this morning and the form that reopens an entry
    are the same form, and saving it twice cannot leave two records of one
    night.

    This looks the morning up and then writes it, so the caller must already
    hold SQLite's write reservation (``BEGIN IMMEDIATE``) before calling: in
    autocommit the SELECT runs outside any transaction, and a concurrent save
    for the same morning can land between the two statements and turn the
    second one into an ``IntegrityError``. ``POST /api/sleep-nights`` takes the
    reservation first for exactly that reason.
    """
    existing = read_night_for_wake_date(conn, values["wake_date"])
    if existing is None:
        return insert_night(conn, values), True
    update_night(conn, existing["id"], values)
    return existing["id"], False


def delete_night(conn: sqlite3.Connection, night_id: int) -> bool:
    """Remove one night. False when no such night exists.

    Nothing else references a night and nothing is derived from one but the
    week's own average, so this is a plain delete with no tombstone: the row is
    the entire record of the night, and the owner asked for it to be gone.
    """
    cursor = conn.execute("DELETE FROM sleep_nights WHERE id = ?", (night_id,))
    return cursor.rowcount == 1
