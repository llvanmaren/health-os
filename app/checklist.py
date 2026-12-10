"""The owner's daily checklist: the items they wrote, and the days they ticked.

Health OS ships no checklist items. A habit the app invented would be a goal
the owner never set, so an empty list is the honest starting state and the only
thing the card offers then is a way to write the first item.

Two tables, read here and nowhere else:

* ``checklist_items`` — the list itself, in the order the owner arranged it.
  An item counts on a day when it had already started and had not yet been
  archived, which is why ``start_date`` and ``archived_on`` are the owner's own
  local days rather than UTC timestamps.
* ``checklist_completions`` — one row per item per day it was ticked. Unticking
  deletes the row: "not done" and "never said" are the same fact, and storing a
  false would invent a statement the owner never made.

Every function takes a caller-owned connection and runs its statements against
it, like ``app/cardio.py`` and ``app/body_operations.py``; the HTTP layer owns
the transaction. Reads are missing-table safe, so a database that has not been
through ``init_db()`` since this slice shipped observes an empty checklist
rather than failing.
"""
from __future__ import annotations

import sqlite3

# The longest item name the editor accepts. Long enough for "In bed by 22:00",
# short enough that one item stays one line on a 390px phone.
NAME_MAX_LENGTH = 60

_ITEM_COLUMNS = "id, name, position, start_date, archived_on, created_at, updated_at"


def _missing_table(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


def item_view(row) -> dict:
    """One item as the Settings editor reads it."""
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "position": int(row["position"]),
        "start_date": row["start_date"],
        "archived_on": row["archived_on"],
        "archived": row["archived_on"] is not None,
    }


def read_item(conn: sqlite3.Connection, item_id: int) -> dict | None:
    try:
        row = conn.execute(
            f"SELECT {_ITEM_COLUMNS} FROM checklist_items WHERE id = ?", (item_id,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return None
        raise
    return None if row is None else item_view(row)


def all_items(conn: sqlite3.Connection) -> list[dict]:
    """Every item the owner has ever defined, archived ones included.

    Ordered the way the owner arranged it, with ``id`` breaking a tie, because
    ``position`` is deliberately not unique.
    """
    try:
        rows = conn.execute(
            f"SELECT {_ITEM_COLUMNS} FROM checklist_items ORDER BY position, id"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [item_view(row) for row in rows]


def items_active_on(conn: sqlite3.Connection, date: str) -> list[dict]:
    """The items that were on the list on ``date``.

    An item that was added today is not retrospectively missing from
    yesterday, and an archived item stays on the days it was actually part of
    the list. Both halves of that come from the owner's own local days.
    """
    return [
        item for item in all_items(conn)
        if item["start_date"] <= date
        and (item["archived_on"] is None or date < item["archived_on"])
    ]


def completed_on(conn: sqlite3.Connection, date: str) -> set[int]:
    """The ids ticked on ``date``."""
    try:
        rows = conn.execute(
            "SELECT item_id FROM checklist_completions WHERE date = ?", (date,)
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return set()
        raise
    return {int(row["item_id"]) for row in rows}


def completions_between(conn: sqlite3.Connection, start: str, end: str) -> list[dict]:
    """Every tick dated in ``[start, end]``, oldest first."""
    try:
        rows = conn.execute(
            "SELECT item_id, date FROM checklist_completions "
            "WHERE date BETWEEN ? AND ? ORDER BY date, item_id",
            (start, end),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _missing_table(exc):
            return []
        raise
    return [{"item_id": int(row["item_id"]), "date": row["date"]} for row in rows]


def day_view(conn: sqlite3.Connection, date: str) -> dict:
    """Everything the checklist card and its editor show for one day.

    The counts are computed here rather than in the client, so "3/5 done" is a
    server number over the items that were actually on the list that day.
    """
    done = completed_on(conn, date)
    items = [
        {"id": item["id"], "name": item["name"], "position": item["position"],
         "done": item["id"] in done}
        for item in items_active_on(conn, date)
    ]
    return {
        "date": date,
        "items": items,
        "done_count": sum(1 for item in items if item["done"]),
        "total_count": len(items),
        # The editor's own list: archived items included, so the owner can see
        # where an item went instead of wondering whether it was deleted.
        "all_items": all_items(conn),
    }


def insert_item(conn: sqlite3.Connection, name: str, start_date: str) -> int:
    """Add one item at the end of the list, starting today."""
    position = conn.execute(
        "SELECT COALESCE(MAX(position) + 1, 0) FROM checklist_items"
    ).fetchone()[0]
    cursor = conn.execute(
        "INSERT INTO checklist_items (name, position, start_date) VALUES (?, ?, ?)",
        (name, int(position), start_date),
    )
    return int(cursor.lastrowid)


def rename_item(conn: sqlite3.Connection, item_id: int, name: str) -> bool:
    """Rename one item. False when no such item exists.

    A rename is not a new item: the ticks already recorded against it stay
    attached, because the owner renamed the habit rather than starting another.
    """
    cursor = conn.execute(
        "UPDATE checklist_items SET name = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (name, item_id),
    )
    return cursor.rowcount == 1


def set_archived(conn: sqlite3.Connection, item_id: int, archived_on: str | None) -> bool:
    """Archive one item from ``archived_on``, or put it back on the list.

    Archiving keeps every tick the item ever had and every day it counted for;
    it only stops the item from counting from that day on. ``archived_on``
    never moves earlier than ``start_date`` — storage refuses that outright —
    so an item cannot be made to have never existed.
    """
    cursor = conn.execute(
        "UPDATE checklist_items SET archived_on = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ?",
        (archived_on, item_id),
    )
    return cursor.rowcount == 1


def move_item(conn: sqlite3.Connection, item_id: int, direction: str) -> bool:
    """Move one active item one step up or down the owner's order.

    The two items swap positions, so the list the owner sees is the list that
    is stored. Moving the first item up, or the last one down, is a no-op that
    still succeeds: nothing was wrong with the request, there was simply
    nowhere to go.
    """
    active = [item for item in all_items(conn) if not item["archived"]]
    index = next((i for i, item in enumerate(active) if item["id"] == item_id), None)
    if index is None:
        return False
    other = index - 1 if direction == "up" else index + 1
    if not 0 <= other < len(active):
        return True
    here, there = active[index], active[other]
    # Positions are not unique, so an equal pair would make the swap a no-op.
    # Renumber the whole active list once instead; it is at most a few rows.
    order = [item["id"] for item in active]
    order[index], order[other] = there["id"], here["id"]
    for position, moved_id in enumerate(order):
        conn.execute(
            "UPDATE checklist_items SET position = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (position, moved_id),
        )
    return True


def set_done(conn: sqlite3.Connection, item_id: int, date: str, done: bool) -> None:
    """Record, or withdraw, one tick for one item on one day.

    Ticking twice is the same as ticking once: the existing row goes first, so
    there is never a second tick for the same item and day, and unticking
    leaves no trace of a tick that was withdrawn.
    """
    conn.execute(
        "DELETE FROM checklist_completions WHERE item_id = ? AND date = ?",
        (item_id, date),
    )
    if done:
        conn.execute(
            "INSERT INTO checklist_completions (item_id, date) VALUES (?, ?)",
            (item_id, date),
        )
