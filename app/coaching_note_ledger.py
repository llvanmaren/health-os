"""One note per reviewed week: the cache and the spend record, in one row.

This is the vision ledger's pattern (``app/vision_ledger.py``, issue #143) with
one extra job. The two rules that make the cap real are unchanged:

1. *Reserve before asking.* The row is committed under ``BEGIN IMMEDIATE``
   before any byte leaves the process, so two concurrent requests serialise
   against each other and against the month's caps.
2. *Never give the money back.* A timeout, a network error or a crash leaves the
   row ``reserved``: the request may already have been received and billed, and
   the ledger must assume it was. A reserved week is a spent week, so it is
   never asked for a second time.

The extra job is the cache. ``UNIQUE(week_start)`` is simultaneously the
reservation, the per-week call budget and the stored note, which is why "at most
one model call per reviewed week" cannot drift: there is physically nowhere to
put a second one. ``input_fingerprint`` is the other half of that — a cached
note is only ever handed back while the numbers it rephrases still hash to the
same value, so a week whose numbers moved shows no note rather than a stale one.

There is exactly one exception, and it exists because the first version of this
feature spent a real week and showed the owner nothing: an answer refused for
nothing but its *shape* (:data:`RETRYABLE_OUTCOMES`) may be asked for once
more. That is a repair for the server's own prompt having been too loose, not a
retry policy — a timeout, a refusal, an invented number or a crash all still
leave the week spent for good. The bound is :data:`MAX_ATTEMPTS`, and it is a
storage fact rather than a promise: every attempt books its own
:data:`RESERVATION_CENTS` into the row's ``reserved_cents``, so the row's own
spend *is* its attempt count and the regeneration is checked against the
month's caps exactly like a first call.

The exception has one extension, and it exists for the same reason the
exception does. Week 2026-10-26 used both of its attempts against prompt
version 3 and was refused both times for the answer's shape, so under
:data:`MAX_ATTEMPTS` alone it would stay noteless for good even after the
prompt that caused it was fixed. So a week that is *out* of attempts earns one
more when its last attempt was written against an **older**
:data:`PROMPT_VERSION` and was refused for a retryable reason: the correction
reaches the weeks it was written for, and the attempt budget is keyed to the
prompt instead of to all time. It cannot loop — the fresh attempt re-stamps the
row with the current version, so the week is spent again the moment that
attempt is settled, and no number of asks moves it while the prompt stands
still. An accepted note, a timeout and an invented number are untouched by it,
a row from a *newer* build is not reopened by a rollback, and the extra call is
booked and capped exactly like every other one.

Two caps are checked, both before anything is asked for: the note's own
configured monthly cap, and the one shared application ceiling
(:data:`SHARED_HARD_CAP_CENTS`) across the note *and* the vision gateway, so the
two features cannot together spend more than the owner allowed in a month.
"""

from __future__ import annotations

import sqlite3

from .anthropic_note import RESERVATION_CENTS
from .coaching_note import MAX_NOTE_CHARS, PROMPT_VERSION
from .openai_vision import HARD_MONTHLY_CAP_CENTS as SHARED_HARD_CAP_CENTS
from .vision_ledger import LedgerError, utc_month
from .vision_ledger import month_usage as vision_month_usage

__all__ = [
    "LedgerError", "MAX_ATTEMPTS", "MAX_NOTE_CHARS", "PROMPT_VERSION",
    "RESERVATION_CENTS",
    "RETRYABLE_OUTCOMES", "SHARED_HARD_CAP_CENTS", "STATUSES", "cached_note",
    "month_usage", "read_week", "reserve", "settle", "shared_month_usage",
    "utc_month", "week_is_spent", "week_may_retry",
]

STATUSES = ("reserved", "ok", "rejected", "failed")
ACTIVE_STATUSES = STATUSES  # every booked attempt counts; nothing is refunded

# The only refusals a week may be asked about again, and how many times it may
# be asked at one prompt version. Both are the server's fault rather than the
# week's: the prompt asked for a note the guard then dropped — once for its
# length, once for its sentence count — so the week is allowed one call with
# the corrected prompt. Two is the whole budget at a given prompt version,
# whatever the second answer is.
RETRYABLE_OUTCOMES = ("too_long", "too_many_sentences")
MAX_ATTEMPTS = 2

COLUMNS = (
    "id, week_start, week_end, suggestion_id, input_fingerprint, status, note, "
    "outcome, provider, model, prompt_version, usage_month, reserved_cents, "
    "input_tokens, output_tokens, created_at, updated_at"
)


def _missing_table(error: sqlite3.OperationalError) -> bool:
    return "no such table" in str(error).lower()


def month_usage(conn: sqlite3.Connection, usage_month: str) -> dict:
    """What the weekly note has booked in one UTC month.

    An older database without the table has booked nothing, which is a real
    answer rather than a failure: it means no note has ever been generated.
    """
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(reserved_cents), 0) AS spent, COUNT(*) AS notes "
            "FROM coaching_note_generations WHERE usage_month = ?",
            (usage_month,),
        ).fetchone()
    except sqlite3.OperationalError as error:
        if not _missing_table(error):
            raise
        return {"usage_month": usage_month, "spent_cents": 0, "notes": 0}
    return {"usage_month": usage_month, "spent_cents": int(row["spent"]),
            "notes": int(row["notes"])}


def shared_month_usage(conn: sqlite3.Connection, usage_month: str) -> int:
    """Every cent this month's AI features have booked, note and vision alike."""
    try:
        vision = int(vision_month_usage(conn, usage_month)["spent_cents"])
    except sqlite3.OperationalError as error:
        if not _missing_table(error):
            raise
        vision = 0
    return vision + int(month_usage(conn, usage_month)["spent_cents"])


def read_week(conn: sqlite3.Connection, week_start: str) -> dict | None:
    """The one generation row for a reviewed week, or ``None``."""
    try:
        row = conn.execute(
            f"SELECT {COLUMNS} FROM coaching_note_generations WHERE week_start = ?",
            (week_start,),
        ).fetchone()
    except sqlite3.OperationalError as error:
        if not _missing_table(error):
            raise
        return None
    return dict(row) if row is not None else None


def attempts(row) -> int:
    """How many calls this week has booked, read off the money it booked them with.

    Every attempt adds exactly :data:`RESERVATION_CENTS` to the row, which is
    what makes the count impossible to lose: there is no separate counter to
    forget to increment, and a week cannot be asked again without the cap
    having been charged for it.
    """
    return int(row["reserved_cents"]) // RESERVATION_CENTS


def _version_rank(value) -> int:
    """``value`` as a comparable prompt generation. An unreadable one is oldest.

    The column is free text, so a row written by a build that numbered its
    prompts differently must not compare as newer than this one: anything that
    is not a plain integer reads as ``-1`` and is treated as older, which costs
    at most one extra call and never withholds the correction.
    """
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return -1


def _prompt_is_older(row) -> bool:
    """Whether this row's attempt predates the prompt this build would send."""
    return _version_rank(row["prompt_version"]) < _version_rank(PROMPT_VERSION)


def _may_retry(row) -> bool:
    """Whether this week is one of the two cases that earns another call.

    Either it was refused for its shape and still has an attempt inside
    :data:`MAX_ATTEMPTS`, or it is out of attempts but every one of them was
    spent on a prompt this build has since replaced. Nothing else qualifies,
    and in both cases the call is still booked and still capped.
    """
    if row["status"] != "rejected" or row["outcome"] not in RETRYABLE_OUTCOMES:
        return False
    return attempts(row) < MAX_ATTEMPTS or _prompt_is_older(row)


def week_may_retry(conn: sqlite3.Connection, week_start: str) -> bool:
    """True for a week whose only failure was shape and that has a call left."""
    row = read_week(conn, week_start)
    return row is not None and _may_retry(row)


def week_is_spent(conn: sqlite3.Connection, week_start: str) -> bool:
    """True once this week has no attempt left, whatever came of the ones it had.

    A week refused for nothing but its shape is *not* spent until it has used
    its regeneration, and a week whose attempts all predate the current
    :data:`PROMPT_VERSION` earns one more: see :data:`RETRYABLE_OUTCOMES`.
    """
    row = read_week(conn, week_start)
    return row is not None and not _may_retry(row)


def cached_note(conn: sqlite3.Connection, week_start: str, *, input_fingerprint: str):
    """The stored note, but only while it still describes the current numbers."""
    row = read_week(conn, week_start)
    if row is None or row["status"] != "ok" or not row["note"]:
        return None
    if row["input_fingerprint"] != input_fingerprint:
        # The week's numbers moved after the note was written. The card may not
        # quote a sentence about numbers it no longer shows, and the week has
        # already spent its one call, so it simply shows nothing.
        return None
    return row["note"]


def reserve(conn: sqlite3.Connection, *, week_start: str, week_end: str,
            suggestion_id: str, input_fingerprint: str, usage_month: str,
            cap_cents: int, model: str, provider: str = "anthropic",
            prompt_version: str | None = None) -> dict:
    """Book this week's one note, or refuse. Never transmits anything.

    A week whose only refusal was its shape (:func:`week_may_retry`) is
    re-booked into the same row instead: the row is the week, so a regeneration
    adds another :data:`RESERVATION_CENTS` to it rather than creating a row the
    ``UNIQUE(week_start)`` constraint would not allow anyway. Re-stamping
    ``prompt_version`` here is what closes the prompt-version exception: the
    week is spent again as soon as the reopened attempt settles.
    """
    if prompt_version is None:
        prompt_version = PROMPT_VERSION
    reserved_cents = RESERVATION_CENTS
    if cap_cents <= 0 or reserved_cents > cap_cents or cap_cents > SHARED_HARD_CAP_CENTS:
        raise LedgerError("invalid_reservation")

    conn.execute("BEGIN IMMEDIATE")
    existing = read_week(conn, week_start)
    if existing is not None and not _may_retry(existing):
        # One note per reviewed week, whatever became of the attempts it had.
        raise LedgerError("week_already_generated", {"week_start": week_start})
    # A regeneration carries the week's earlier cents into the month it is
    # actually asked in, so re-stamping ``usage_month`` can never quietly move
    # spend out of the month whose cap is being checked here.
    carried = (0 if existing is None or existing["usage_month"] == usage_month
               else int(existing["reserved_cents"]))
    booking = reserved_cents + carried

    shared_spent = shared_month_usage(conn, usage_month)
    if shared_spent + booking > SHARED_HARD_CAP_CENTS:
        raise LedgerError("shared_cap_reached", {
            "usage_month": usage_month, "spent_cents": shared_spent,
            "cap_cents": SHARED_HARD_CAP_CENTS,
        })
    spent = month_usage(conn, usage_month)["spent_cents"]
    if spent + booking > cap_cents:
        raise LedgerError("monthly_cap_reached", {
            "usage_month": usage_month, "spent_cents": spent, "cap_cents": cap_cents,
        })

    if existing is None:
        conn.execute(
            "INSERT INTO coaching_note_generations("
            "week_start, week_end, suggestion_id, input_fingerprint, status, "
            "provider, model, prompt_version, usage_month, reserved_cents"
            ") VALUES (?, ?, ?, ?, 'reserved', ?, ?, ?, ?, ?)",
            (week_start, week_end, suggestion_id, input_fingerprint, provider, model,
             prompt_version, usage_month, reserved_cents),
        )
    else:
        # Back to ``reserved`` so :func:`settle` can record what the second call
        # produced, with the refused outcome cleared and the cost kept.
        conn.execute(
            "UPDATE coaching_note_generations SET status = 'reserved', note = '', "
            "outcome = '', week_end = ?, suggestion_id = ?, input_fingerprint = ?, "
            "provider = ?, model = ?, prompt_version = ?, usage_month = ?, "
            "reserved_cents = reserved_cents + ?, input_tokens = NULL, "
            "output_tokens = NULL, updated_at = CURRENT_TIMESTAMP "
            "WHERE week_start = ? AND status = 'rejected'",
            (week_end, suggestion_id, input_fingerprint, provider, model,
             prompt_version, usage_month, reserved_cents, week_start),
        )
    conn.commit()
    return {
        "week_start": week_start,
        "usage_month": usage_month,
        "status": "reserved",
        "reserved_cents": reserved_cents,
        "attempt": 1 if existing is None else attempts(existing) + 1,
        "cap_cents": cap_cents,
        "remaining_cents": cap_cents - (spent + booking),
    }


def settle(conn: sqlite3.Connection, *, week_start: str, status: str, outcome: str,
           note: str = "", input_tokens: int | None = None,
           output_tokens: int | None = None) -> None:
    """Record what came of this week's one attempt. The cost stays booked.

    Only a reserved row settles, and it settles once: a second call writes
    nothing, so a retry can never replace a note that was already shown.
    """
    if status not in ("ok", "rejected", "failed"):
        raise ValueError(f"unknown note status {status!r}")
    if status != "ok" and note:
        # A refused answer has no column to live in, and must not get one: the
        # only text this table may hold is a note that passed the guard.
        raise ValueError("only an accepted note may be stored")
    if status == "ok" and not (1 <= len(note) <= MAX_NOTE_CHARS):
        raise ValueError("an accepted note must fit the card")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "UPDATE coaching_note_generations SET status = ?, note = ?, outcome = ?, "
        "input_tokens = ?, output_tokens = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE week_start = ? AND status = 'reserved'",
        (status, note, outcome[:40], input_tokens, output_tokens, week_start),
    )
    conn.commit()
