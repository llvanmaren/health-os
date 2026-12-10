"""Fail-closed monthly spend ledger for the OpenAI vision gateway (issue #143).

The ledger is cost and attempt accounting, nothing else. It stores a request
key, a purpose, a UTC month, a reserved amount, a status/outcome code, and
minimal provider request/usage metadata. It never stores an image, a prompt, a
raw provider response, ingredient context, or a user note — there is no column
that could hold one.

Two rules make the cap real rather than advisory:

1. *Reserve before transmitting.* The reservation is committed before any byte
   leaves the process, under ``BEGIN IMMEDIATE``, so two concurrent requests
   serialise against each other and the sum can never exceed the cap.
2. *Release only when the bytes definitely did not leave.* A timeout, a network
   error, or any ambiguous provider outcome keeps the reservation consumed. The
   money may already have been spent, and the ledger must assume it was.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

ACTIVE_STATUSES = ("reserved", "consumed")
FIXED_RESERVATION_CENTS = 25


class LedgerError(Exception):
    """Ledger refusal carrying a controlled machine code."""

    def __init__(self, code: str, detail: dict | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail or {}


def utc_month(now: datetime | None = None) -> str:
    """The billing month is UTC, not the browser's local month."""
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m")


def month_usage(conn: sqlite3.Connection, usage_month: str) -> dict:
    row = conn.execute(
        "SELECT COALESCE(SUM(reserved_cents), 0) AS spent, COUNT(*) AS requests "
        "FROM vision_spend_reservations WHERE usage_month = ? AND status IN ('reserved', 'consumed')",
        (usage_month,),
    ).fetchone()
    return {"usage_month": usage_month, "spent_cents": int(row["spent"]), "requests": int(row["requests"])}


def reserve(
    conn: sqlite3.Connection,
    *,
    request_key: str,
    purpose: str,
    usage_month: str,
    reserved_cents: int,
    cap_cents: int,
) -> dict:
    """Atomically reserve one request's cost, or refuse. Never transmits anything."""
    if purpose not in ("label", "plate"):
        raise LedgerError("invalid_purpose")
    if reserved_cents != FIXED_RESERVATION_CENTS or cap_cents <= 0 or reserved_cents > cap_cents:
        raise LedgerError("invalid_reservation")

    conn.execute("BEGIN IMMEDIATE")
    prior = conn.execute(
        "SELECT * FROM vision_spend_reservations WHERE request_key = ?", (request_key,)
    ).fetchone()
    if prior is not None:
        # An exact replay must never retransmit. Nothing safe to replay is
        # stored (the result is derived from a photo we deliberately do not
        # keep), so a reused key is refused deterministically instead.
        raise LedgerError(
            "duplicate_request_key",
            {"prior_status": prior["status"], "prior_outcome": prior["outcome"], "purpose": prior["purpose"]},
        )

    spent = month_usage(conn, usage_month)["spent_cents"]
    if spent + reserved_cents > cap_cents:
        raise LedgerError(
            "monthly_cap_reached",
            {"usage_month": usage_month, "spent_cents": spent, "cap_cents": cap_cents},
        )

    conn.execute(
        "INSERT INTO vision_spend_reservations("
        "request_key, purpose, usage_month, reserved_cents, status, outcome"
        ") VALUES (?, ?, ?, ?, 'reserved', '')",
        (request_key, purpose, usage_month, reserved_cents),
    )
    conn.commit()
    return {
        "request_key": request_key,
        "purpose": purpose,
        "usage_month": usage_month,
        "reserved_cents": reserved_cents,
        "status": "reserved",
        "cap_cents": cap_cents,
        "remaining_cents": cap_cents - (spent + reserved_cents),
    }


def _settle(
    conn: sqlite3.Connection,
    *,
    request_key: str,
    status: str,
    outcome: str,
    provider_model: str = "",
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> None:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "UPDATE vision_spend_reservations SET status = ?, outcome = ?, "
        "provider_model = ?, input_tokens = ?, output_tokens = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE request_key = ? AND status = 'reserved'",
        (
            status,
            outcome[:40],
            provider_model[:80],
            input_tokens,
            output_tokens,
            request_key,
        ),
    )
    conn.commit()


def release(conn: sqlite3.Connection, *, request_key: str, outcome: str) -> None:
    """Give the money back. Only legal when transmission definitely did not start."""
    _settle(conn, request_key=request_key, status="released", outcome=outcome)


def consume(
    conn: sqlite3.Connection,
    *,
    request_key: str,
    outcome: str,
    provider_model: str = "",
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> None:
    """Keep the reservation spent: bytes were handed to the transport."""
    _settle(
        conn,
        request_key=request_key,
        status="consumed",
        outcome=outcome,
        provider_model=provider_model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )
