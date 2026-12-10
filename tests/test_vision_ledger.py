"""Fail-closed monthly spend ledger for the vision gateway (issue #143).

The ledger holds no media and no content: it is a cost/attempt record only. Its
one job is that concurrent requests can never overrun the monthly cap, and that
a reservation is released only when the bytes definitely did not leave.
"""
import threading
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app import vision_ledger
from app.db import connect, init_db

CAP = 700
RESERVATION = 25


def clear_ledger() -> None:
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM vision_spend_reservations")


def reserve(key: str, *, purpose: str = "label", month: str = "2026-08", cents: int = RESERVATION):
    with connect() as conn:
        return vision_ledger.reserve(
            conn,
            request_key=key,
            purpose=purpose,
            usage_month=month,
            reserved_cents=cents,
            cap_cents=CAP,
        )


@pytest.mark.parametrize("amount", [1, 24, 26, 100, 101])
def test_only_the_fixed_twenty_five_cent_reservation_is_accepted(amount):
    clear_ledger()
    with connect() as conn, pytest.raises(vision_ledger.LedgerError) as excinfo:
        vision_ledger.reserve(
            conn,
            request_key=f"wrong-reservation-{amount}",
            purpose="label",
            usage_month="2026-08",
            reserved_cents=amount,
            cap_cents=CAP,
        )
    assert excinfo.value.code == "invalid_reservation"


def test_a_reservation_is_recorded_against_the_utc_month_before_transmission():
    clear_ledger()
    receipt = reserve("vision-label-0001")
    assert receipt["reserved_cents"] == 25
    assert receipt["usage_month"] == "2026-08"
    assert receipt["status"] == "reserved"
    assert receipt["remaining_cents"] == CAP - 25


def test_the_exact_cap_boundary_is_inclusive_and_the_next_request_is_refused():
    clear_ledger()
    for index in range(CAP // RESERVATION):
        receipt = reserve(f"vision-label-cap-{index:04d}")
        assert receipt["status"] == "reserved"
    assert receipt["remaining_cents"] == 0

    with pytest.raises(vision_ledger.LedgerError) as excinfo:
        reserve("vision-label-cap-overflow")
    assert excinfo.value.code == "monthly_cap_reached"
    assert excinfo.value.detail["spent_cents"] == CAP
    assert excinfo.value.detail["cap_cents"] == CAP


def test_concurrent_reservations_can_never_overrun_the_cap():
    clear_ledger()
    attempts = 40
    granted: list[dict] = []
    refused: list[str] = []
    lock = threading.Lock()
    start = threading.Barrier(attempts)

    def worker(index: int) -> None:
        start.wait()
        try:
            receipt = reserve(f"vision-label-race-{index:04d}")
        except vision_ledger.LedgerError as error:
            with lock:
                refused.append(error.code)
            return
        with lock:
            granted.append(receipt)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(attempts)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(granted) == CAP // RESERVATION
    assert refused == ["monthly_cap_reached"] * (attempts - len(granted))
    with connect() as conn:
        assert vision_ledger.month_usage(conn, "2026-08")["spent_cents"] == CAP
        assert min(row["remaining_cents"] for row in granted) == 0


def test_the_cap_is_per_utc_month_not_per_local_month():
    clear_ledger()
    for index in range(CAP // RESERVATION):
        reserve(f"vision-label-aug-{index:04d}", month="2026-08")
    with pytest.raises(vision_ledger.LedgerError):
        reserve("vision-label-aug-extra", month="2026-08")

    # A new UTC month starts from a clean budget.
    receipt = reserve("vision-label-sep-0001", month="2026-09")
    assert receipt["remaining_cents"] == CAP - RESERVATION


    # 2026-09-01T00:30Z is still 2026-08-31 in Zurich; the ledger must use UTC.
    zurich_evening = datetime(2026, 9, 1, 0, 30, tzinfo=timezone(timedelta(hours=2)))
    assert vision_ledger.utc_month(zurich_evening) == "2026-08"
    assert vision_ledger.utc_month(datetime(2026, 9, 1, 0, 30, tzinfo=UTC)) == "2026-09"


def test_a_released_reservation_returns_budget_but_a_consumed_one_does_not():
    clear_ledger()
    reserve("vision-label-release-1")
    reserve("vision-label-consume-1")
    with connect() as conn:
        assert vision_ledger.month_usage(conn, "2026-08")["spent_cents"] == 50

    with connect() as conn:
        vision_ledger.release(conn, request_key="vision-label-release-1", outcome="image_too_large")
    with connect() as conn:
        assert vision_ledger.month_usage(conn, "2026-08")["spent_cents"] == 25

    with connect() as conn:
        vision_ledger.consume(
            conn,
            request_key="vision-label-consume-1",
            outcome="provider_timeout",
            provider_model="gpt-4.1-mini",
            input_tokens=800,
            output_tokens=120,
        )
    with connect() as conn:
        assert vision_ledger.month_usage(conn, "2026-08")["spent_cents"] == 25
        row = conn.execute(
            "SELECT * FROM vision_spend_reservations WHERE request_key = 'vision-label-consume-1'"
        ).fetchone()
    assert row["status"] == "consumed"
    assert row["outcome"] == "provider_timeout"
    assert "provider_request_id" not in row


def test_a_settled_reservation_can_never_be_resettled():
    """A late/stale settle must not resurrect budget that was already spent."""
    clear_ledger()
    reserve("vision-label-settled-1")
    with connect() as conn:
        vision_ledger.consume(conn, request_key="vision-label-settled-1", outcome="ok")
    with connect() as conn:
        vision_ledger.release(conn, request_key="vision-label-settled-1", outcome="late_release")
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM vision_spend_reservations WHERE request_key = 'vision-label-settled-1'"
        ).fetchone()
        assert row["status"] == "consumed"
        assert row["outcome"] == "ok"
        assert vision_ledger.month_usage(conn, "2026-08")["spent_cents"] == 25


def test_an_exact_duplicate_request_key_is_refused_without_a_second_reservation():
    clear_ledger()
    reserve("vision-label-dup-0001")
    with connect() as conn:
        vision_ledger.consume(conn, request_key="vision-label-dup-0001", outcome="ok")

    with pytest.raises(vision_ledger.LedgerError) as excinfo:
        reserve("vision-label-dup-0001")
    assert excinfo.value.code == "duplicate_request_key"
    assert excinfo.value.detail["prior_status"] == "consumed"
    with connect() as conn:
        assert vision_ledger.month_usage(conn, "2026-08")["requests"] == 1


def test_the_ledger_schema_holds_no_media_prompt_or_free_text_column():
    clear_ledger()
    with connect() as conn:
        columns = {
            row["name"]: row["type"]
            for row in conn.execute("PRAGMA table_info(vision_spend_reservations)")
        }
    assert set(columns) == {
        "id", "request_key", "purpose", "usage_month", "reserved_cents", "status", "outcome",
        "provider_model", "input_tokens", "output_tokens",
        "created_at", "updated_at",
    }
    for banned in ("image", "photo", "prompt", "response", "notes", "context", "ingredient", "text", "blob"):
        assert not any(banned in name for name in columns), banned
    assert "BLOB" not in {value.upper() for value in columns.values()}


@pytest.mark.parametrize(
    "kwargs, code",
    [
        ({"purpose": "diagnosis"}, "invalid_purpose"),
        ({"cents": 0}, "invalid_reservation"),
        ({"cents": -25}, "invalid_reservation"),
        ({"cents": CAP + 1}, "invalid_reservation"),
    ],
)
def test_an_invalid_reservation_is_refused_before_any_row_exists(kwargs, code):
    clear_ledger()
    with pytest.raises(vision_ledger.LedgerError) as excinfo:
        reserve("vision-label-invalid-1", **kwargs)
    assert excinfo.value.code == code
    with connect() as conn:
        assert vision_ledger.month_usage(conn, "2026-08")["requests"] == 0
