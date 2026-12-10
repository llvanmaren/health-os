"""One note per reviewed week, booked before it is asked for (S13 step 2).

The ledger is the cache *and* the spend record, and the single UNIQUE(week_start)
row is what makes "at most one model call per reviewed week" a storage fact
rather than an application promise. It holds the accepted note and nothing else:
no prompt, no rejected answer, no raw provider envelope.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app import coaching_note_ledger as ledger
from app import db, vision_ledger
from app.db import connect, init_db

CAP = 50
MONTH = "2026-10"
WEEK = "2026-10-19"
FINGERPRINT = "a" * 64


@pytest.fixture(autouse=True)
def fresh_db(monkeypatch, tmp_path):
    """One synthetic database per test; nothing here is ever reset by deleting."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "note-ledger.db")
    init_db()
    return tmp_path


def reserve(*, week_start=WEEK, month=MONTH, cap=CAP, fingerprint=FINGERPRINT,
            suggestion_id="a1b2c3d4e5f60718", model="claude-haiku-5-5",
            prompt_version=None):
    week_end = (date.fromisoformat(week_start) + timedelta(days=6)).isoformat()
    with connect() as conn:
        return ledger.reserve(
            conn, week_start=week_start, week_end=week_end,
            suggestion_id=suggestion_id, input_fingerprint=fingerprint,
            usage_month=month, cap_cents=cap, model=model,
            prompt_version=prompt_version,
        )


def settle(*, week_start=WEEK, status="ok", outcome="ok", note="Solid week.",
           input_tokens=400, output_tokens=30):
    with connect() as conn:
        ledger.settle(conn, week_start=week_start, status=status, outcome=outcome,
                      note=note, input_tokens=input_tokens, output_tokens=output_tokens)


def read(week_start=WEEK):
    with connect() as conn:
        return ledger.read_week(conn, week_start)


def month_usage(month=MONTH):
    with connect() as conn:
        return ledger.month_usage(conn, month)


# --------------------------------------------------------------------------- #
# One call per reviewed week
# --------------------------------------------------------------------------- #

def test_a_reservation_is_booked_before_anything_is_asked_for():
    booked = reserve()
    assert booked["status"] == "reserved"
    assert booked["reserved_cents"] == ledger.RESERVATION_CENTS == 1
    assert booked["remaining_cents"] == CAP - ledger.RESERVATION_CENTS
    stored = read()
    assert stored["status"] == "reserved"
    assert stored["note"] == ""
    assert stored["model"] == "claude-haiku-5-5"


def test_a_second_reservation_for_the_same_week_is_refused():
    reserve()
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve()
    assert raised.value.code == "week_already_generated"


def test_a_week_whose_call_crashed_before_settling_is_never_retried():
    reserve()
    # No settle: the request may have been received, so the week stays spent.
    assert read()["status"] == "reserved"
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve()
    assert raised.value.code == "week_already_generated"
    assert month_usage(MONTH)["spent_cents"] == ledger.RESERVATION_CENTS


def test_each_reviewed_week_gets_its_own_row():
    reserve()
    other = reserve(week_start="2026-10-26")
    assert other["status"] == "reserved"
    assert month_usage(MONTH)["notes"] == 2


# --------------------------------------------------------------------------- #
# Settling: the accepted note, and nothing else
# --------------------------------------------------------------------------- #

def test_an_accepted_note_is_stored_and_read_back():
    reserve()
    settle(note="Solid week. Keep the plan.")
    stored = read()
    assert stored["status"] == "ok"
    assert stored["note"] == "Solid week. Keep the plan."
    assert stored["outcome"] == "ok"
    assert (stored["input_tokens"], stored["output_tokens"]) == (400, 30)
    assert stored["input_fingerprint"] == FINGERPRINT


@pytest.mark.parametrize("status,outcome", [
    ("rejected", "invented_number"),
    ("failed", "provider_timeout"),
])
def test_a_refused_answer_is_recorded_without_storing_the_answer(status, outcome):
    reserve()
    settle(status=status, outcome=outcome, note="")
    stored = read()
    assert stored["status"] == status and stored["outcome"] == outcome
    assert stored["note"] == ""


def test_a_rejected_answer_may_never_be_stored_as_the_note():
    reserve()
    with pytest.raises(ValueError):
        settle(status="rejected", outcome="invented_number", note="Try 2750 kcal.")


def test_settling_twice_never_rewrites_a_decided_row():
    reserve()
    settle(note="First and only.")
    settle(note="Second attempt.")
    assert read()["note"] == "First and only."


def test_a_note_longer_than_the_card_allows_is_refused_by_storage():
    reserve()
    with pytest.raises(ValueError):
        settle(note="x" * 241)


def test_an_unknown_status_is_refused():
    reserve()
    with pytest.raises(ValueError):
        settle(status="brilliant")


def test_the_module_offers_no_way_to_delete_or_rewrite_a_settled_row():
    """Settling once is this module's convention, as it is for the vision ledger.

    There is no storage guard here on purpose (see the schema comment): a row
    that is reserved and then settled cannot carry an unconditional BEFORE
    UPDATE trigger. So the guarantee is the module's own: it contains no DELETE
    statement at all, and each of its two UPDATEs names the only status it is
    allowed to act on — ``settle`` touches a reserved row, and the regeneration
    touches a rejected one. Neither can rewrite a row that settled as ``ok``.
    """
    import inspect

    from app import coaching_note_ledger
    source = inspect.getsource(coaching_note_ledger)
    assert "DELETE" not in source.upper().replace("DELETED", "")
    assert source.count("UPDATE coaching_note_generations") == 2
    assert "WHERE week_start = ? AND status = 'reserved'" in source
    assert "WHERE week_start = ? AND status = 'rejected'" in source
    reserve()
    settle(note="Solid week.")
    settle(status="failed", outcome="provider_timeout", note="")
    stored = read()
    assert stored["note"] == "Solid week." and stored["status"] == "ok"


# --------------------------------------------------------------------------- #
# The cap, shared with the vision gateway
# --------------------------------------------------------------------------- #

def test_the_note_cap_is_enforced_against_this_months_notes():
    for index in range(3):
        reserve(week_start=f"2026-10-0{index + 1}", cap=3)
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve(week_start="2026-10-12", cap=3)
    assert raised.value.code == "monthly_cap_reached"
    assert raised.value.detail["spent_cents"] == 3
    assert raised.value.detail["cap_cents"] == 3


def test_a_full_vision_month_closes_the_note_gate_too():
    with connect() as conn:
        for index in range(28):
            vision_ledger.reserve(
                conn, request_key=f"vision-full-{index}", purpose="label",
                usage_month=MONTH, reserved_cents=25,
                cap_cents=vision_ledger.FIXED_RESERVATION_CENTS * 28,
            )
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve()
    assert raised.value.code == "shared_cap_reached"
    assert raised.value.detail["spent_cents"] == 700
    assert raised.value.detail["cap_cents"] == ledger.SHARED_HARD_CAP_CENTS


def test_last_months_notes_do_not_count_against_this_month():
    reserve(week_start="2026-09-21", month="2026-09", cap=1)
    booked = reserve(week_start=WEEK, month=MONTH, cap=1)
    assert booked["status"] == "reserved"
    assert month_usage("2026-09")["spent_cents"] == 1
    assert month_usage(MONTH)["spent_cents"] == 1


def test_the_billing_month_is_the_shared_utc_month():
    assert ledger.utc_month is vision_ledger.utc_month


# --------------------------------------------------------------------------- #
# Reading the cache
# --------------------------------------------------------------------------- #

def test_an_unknown_week_reads_as_nothing_rather_than_an_error():
    assert read("2026-01-05") is None


def test_the_cached_note_is_only_offered_while_its_numbers_still_match():
    reserve()
    settle(note="Solid week.")
    with connect() as conn:
        assert ledger.cached_note(conn, WEEK, input_fingerprint=FINGERPRINT) == "Solid week."
        assert ledger.cached_note(conn, WEEK, input_fingerprint="b" * 64) is None
        assert ledger.cached_note(conn, "2026-10-26", input_fingerprint=FINGERPRINT) is None


def test_a_refused_week_offers_no_note_however_it_is_read():
    reserve()
    settle(status="failed", outcome="provider_timeout", note="")
    with connect() as conn:
        assert ledger.cached_note(conn, WEEK, input_fingerprint=FINGERPRINT) is None
        assert ledger.week_is_spent(conn, WEEK) is True


def test_an_older_database_without_the_table_reads_as_no_note_at_all(tmp_path):
    import sqlite3
    legacy = sqlite3.connect(tmp_path / "legacy.db")
    legacy.row_factory = sqlite3.Row
    assert ledger.cached_note(legacy, WEEK, input_fingerprint=FINGERPRINT) is None
    assert ledger.week_is_spent(legacy, WEEK) is False
    assert ledger.month_usage(legacy, MONTH) == {
        "usage_month": MONTH, "spent_cents": 0, "notes": 0,
    }
    legacy.close()


# --------------------------------------------------------------------------- #
# One regeneration, and only for a note that was merely too long
# --------------------------------------------------------------------------- #

def test_the_card_length_is_one_shared_constant():
    from pathlib import Path

    from app import coaching_note

    assert ledger.MAX_NOTE_CHARS == coaching_note.MAX_NOTE_CHARS
    # Declared once, imported here: two copies of the card's width is how a
    # note that fits one check gets refused by the other.
    source = Path(ledger.__file__).read_text(encoding="utf-8")
    assert "MAX_NOTE_CHARS = " not in source


def test_the_shape_refusals_are_the_only_retryable_ones():
    # Both are the server's prompt being too loose rather than the week being
    # unanswerable, and both cost the owner the whole card.
    assert ledger.RETRYABLE_OUTCOMES == ("too_long", "too_many_sentences")


@pytest.mark.parametrize("outcome", ledger.RETRYABLE_OUTCOMES)
def test_a_week_rejected_only_for_its_shape_may_be_asked_once_more(outcome):
    reserve()
    settle(status="rejected", outcome=outcome, note="")
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is True
        assert ledger.week_is_spent(conn, WEEK) is False
    again = reserve(fingerprint="b" * 64)
    assert again["status"] == "reserved"
    stored = read()
    assert stored["status"] == "reserved"
    assert stored["outcome"] == "" and stored["note"] == ""
    assert stored["input_fingerprint"] == "b" * 64
    # Still one row for the week, and the second attempt books its own cent so
    # the month's cap sees both.
    assert month_usage()["notes"] == 1
    assert month_usage()["spent_cents"] == 2 * ledger.RESERVATION_CENTS
    assert again["remaining_cents"] == CAP - 2 * ledger.RESERVATION_CENTS


def test_the_second_attempt_settles_into_the_same_row():
    reserve()
    settle(status="rejected", outcome="too_long", note="")
    reserve()
    settle(note="Solid week.")
    stored = read()
    assert stored["status"] == "ok" and stored["note"] == "Solid week."
    with connect() as conn:
        assert ledger.cached_note(conn, WEEK, input_fingerprint=FINGERPRINT) == "Solid week."
        assert ledger.week_is_spent(conn, WEEK) is True


def test_the_regeneration_is_allowed_exactly_once():
    reserve()
    settle(status="rejected", outcome="too_long", note="")
    reserve()
    settle(status="rejected", outcome="too_long", note="")
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is False
        assert ledger.week_is_spent(conn, WEEK) is True
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve()
    assert raised.value.code == "week_already_generated"
    assert month_usage()["spent_cents"] == 2 * ledger.RESERVATION_CENTS


@pytest.mark.parametrize("status,outcome", [
    ("rejected", "invented_number"),
    ("rejected", "banned_word"),
    ("rejected", "unsupported_characters"),
    ("failed", "provider_timeout"),
    ("ok", "ok"),
])
def test_a_week_refused_for_anything_but_length_is_never_regenerated(status, outcome):
    reserve()
    settle(status=status, outcome=outcome, note="Solid week." if status == "ok" else "")
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is False
        assert ledger.week_is_spent(conn, WEEK) is True
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve()
    assert raised.value.code == "week_already_generated"


def test_a_week_still_reserved_is_not_a_regeneration_candidate():
    reserve()
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is False
    with pytest.raises(vision_ledger.LedgerError):
        reserve()


def test_the_regeneration_still_respects_the_monthly_cap():
    reserve(cap=ledger.RESERVATION_CENTS)
    settle(status="rejected", outcome="too_long", note="")
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve(cap=ledger.RESERVATION_CENTS)
    assert raised.value.code == "monthly_cap_reached"
    assert month_usage()["spent_cents"] == ledger.RESERVATION_CENTS


def test_the_regeneration_still_respects_the_shared_ceiling(monkeypatch):
    # A one-cent shared ceiling: the first attempt fills it, so the second is
    # refused by the ceiling the note shares with the vision gateway.
    monkeypatch.setattr(ledger, "SHARED_HARD_CAP_CENTS", ledger.RESERVATION_CENTS)
    reserve(cap=ledger.RESERVATION_CENTS)
    settle(status="rejected", outcome="too_long", note="")
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve(cap=ledger.RESERVATION_CENTS)
    assert raised.value.code == "shared_cap_reached"
    assert month_usage()["spent_cents"] == ledger.RESERVATION_CENTS


def test_a_regeneration_in_a_new_month_is_booked_against_the_new_month():
    reserve()
    settle(status="rejected", outcome="too_long", note="")
    again = reserve(month="2026-11")
    assert again["usage_month"] == "2026-11"
    # One row, one month: the whole week's spend follows the live attempt rather
    # than being split across two months nobody can reconcile.
    assert month_usage("2026-10")["spent_cents"] == 0
    assert month_usage("2026-11")["spent_cents"] == 2 * ledger.RESERVATION_CENTS


# --------------------------------------------------------------------------- #
# One more attempt when the prompt itself has moved on
# --------------------------------------------------------------------------- #

def _exhaust(outcome="too_many_sentences", prompt_version="3", cap=CAP):
    """Spend both of a week's attempts on an older prompt, refused retryably."""
    for _ in range(ledger.MAX_ATTEMPTS):
        reserve(cap=cap, prompt_version=prompt_version)
        settle(status="rejected", outcome=outcome, note="")


def test_the_prompt_version_is_the_one_the_note_module_declares():
    from app import coaching_note

    assert ledger.PROMPT_VERSION == coaching_note.PROMPT_VERSION


@pytest.mark.parametrize("outcome", ledger.RETRYABLE_OUTCOMES)
def test_a_week_out_of_attempts_on_an_older_prompt_earns_one_more(outcome):
    # The live week 2026-10-26: two attempts, both refused for the answer's
    # shape, both written against a prompt that has since been corrected. The
    # fix has to reach that week or it was no fix at all.
    _exhaust(outcome=outcome)
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is True
        assert ledger.week_is_spent(conn, WEEK) is False
    again = reserve()
    assert again["attempt"] == ledger.MAX_ATTEMPTS + 1
    stored = read()
    assert stored["status"] == "reserved"
    assert stored["prompt_version"] == ledger.PROMPT_VERSION
    assert stored["outcome"] == "" and stored["note"] == ""
    # Still one row, and the third attempt books its own cent like the others.
    assert month_usage()["notes"] == 1
    assert month_usage()["spent_cents"] == 3 * ledger.RESERVATION_CENTS


def test_the_reopened_attempt_is_the_last_one_at_that_prompt_version():
    _exhaust()
    reserve()
    settle(status="rejected", outcome="too_many_sentences", note="")
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is False
        assert ledger.week_is_spent(conn, WEEK) is True
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve()
    assert raised.value.code == "week_already_generated"
    assert month_usage()["spent_cents"] == 3 * ledger.RESERVATION_CENTS


def test_the_rule_never_reopens_a_week_at_the_current_prompt_version():
    # No loop of asks can get past the budget while the prompt stands still:
    # the version in the row is the one being compared against.
    _exhaust(prompt_version=None)
    for _ in range(5):
        with connect() as conn:
            assert ledger.week_may_retry(conn, WEEK) is False
        with pytest.raises(vision_ledger.LedgerError):
            reserve()
    assert month_usage()["spent_cents"] == ledger.MAX_ATTEMPTS * ledger.RESERVATION_CENTS


@pytest.mark.parametrize("status,outcome,note", [
    ("rejected", "invented_number", ""),
    ("rejected", "banned_word", ""),
    ("rejected", "unsupported_characters", ""),
    ("failed", "provider_timeout", ""),
    ("ok", "ok", "Solid week."),
])
def test_an_older_prompt_never_reopens_a_week_refused_for_anything_else(
        status, outcome, note):
    reserve(prompt_version="3")
    settle(status=status, outcome=outcome, note=note)
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is False
        assert ledger.week_is_spent(conn, WEEK) is True
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve()
    assert raised.value.code == "week_already_generated"


def test_a_week_still_reserved_on_an_older_prompt_is_not_reopened():
    # A crash mid-call leaves the row reserved, and a reserved week is a spent
    # week whatever prompt it was asked with.
    reserve(prompt_version="3")
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is False
    with pytest.raises(vision_ledger.LedgerError):
        reserve()


def test_the_reopened_attempt_still_respects_the_monthly_cap():
    cap = ledger.MAX_ATTEMPTS * ledger.RESERVATION_CENTS
    _exhaust(cap=cap)
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is True
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve(cap=cap)
    assert raised.value.code == "monthly_cap_reached"
    assert month_usage()["spent_cents"] == cap


def test_the_reopened_attempt_still_respects_the_shared_ceiling(monkeypatch):
    cap = ledger.MAX_ATTEMPTS * ledger.RESERVATION_CENTS
    _exhaust(cap=cap)
    monkeypatch.setattr(ledger, "SHARED_HARD_CAP_CENTS", cap)
    with pytest.raises(vision_ledger.LedgerError) as raised:
        reserve(cap=cap)
    assert raised.value.code == "shared_cap_reached"
    assert month_usage()["spent_cents"] == cap


def test_a_row_whose_prompt_version_is_unreadable_is_treated_as_older():
    _exhaust(prompt_version="unknown")
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is True


def test_a_prompt_version_ahead_of_this_build_does_not_reopen_a_week():
    # A rollback must not hand every week another call: only an *older* row
    # qualifies, so a database written by a newer build stays spent.
    _exhaust(prompt_version="99")
    with connect() as conn:
        assert ledger.week_may_retry(conn, WEEK) is False
