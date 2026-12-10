"""Observed follow-through for a stored recommendation (issue #29).

Three things are deliberately separate here:

- What the *logs* show inside the recommendation's exact fixed seven-day
  outcome window. This is observation only, counted in completed workout
  **sessions** because that is the unit the recommendation's target is in.
- Whether the recommendation's current *decision* makes follow-through
  meaningful at all. No decision, `discuss`, and `reject` are explicitly
  inapplicable — they are not "not followed".
- What the *user* explicitly confirms about that window.

Nothing in this contract says a recommendation worked, did not work, or caused
an outcome, and nothing applies a proposal.
"""

import itertools

import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import auth, coaching_eligibility, db, main
from app import recommendation_followthrough as ft
from app.db import connect, init_db
from app.main import app
from test_api import auth_headers, client
from app.clock import server_today

FOLLOWTHROUGH_TABLE = "recommendation_followthrough_revisions"
RECOMMENDATIONS_URL = "/api/coaching/recommendations"
TODAY = server_today()


# --------------------------------------------------------------------------- #
# The exact fixed seven-day outcome window
# --------------------------------------------------------------------------- #

def test_outcome_window_is_seven_days_from_the_as_of_date_and_matches_eligibility():
    window = ft.outcome_window(date(2026, 8, 24))

    assert window == {
        "start": "2026-08-24",
        "end": "2026-08-30",
        "calendar_days": 7,
        "evaluable_on": "2026-08-31",
    }
    # The window a recommendation is judged on must be the same window
    # eligibility already promises when it says "could be judged on".
    assert ft.OUTCOME_WINDOW_DAYS == coaching_eligibility.OUTCOME_WINDOW_DAYS
    assert window == coaching_eligibility.build_windows(date(2026, 8, 24))["outcome"]


def test_outcome_window_accepts_an_iso_string_and_rejects_a_malformed_date():
    assert ft.outcome_window("2026-08-24")["end"] == "2026-08-30"
    for bad in ("2026-13-99", "2026-08-24T00:00:00", "not-a-date", "", None):
        with pytest.raises(ValueError):
            ft.outcome_window(bad)


def test_a_window_whose_end_is_not_representable_fails_closed():
    with pytest.raises((OverflowError, ValueError)):
        ft.outcome_window("9999-12-31")


# --------------------------------------------------------------------------- #
# Browser-local date authority, bounded so a client cannot confirm early
# --------------------------------------------------------------------------- #

def test_local_date_authority_is_honoured_but_clamped_to_real_timezone_skew():
    server = date(2026, 8, 24)

    # No claim at all falls back to the server's own date.
    assert ft.resolve_local_today(None, server_today=server) == server
    # A real browser-local date can legitimately sit one day either side of UTC.
    assert ft.resolve_local_today("2026-08-25", server_today=server) == date(2026, 8, 25)
    assert ft.resolve_local_today("2026-08-23", server_today=server) == date(2026, 8, 23)
    assert ft.MAX_LOCAL_DATE_SKEW_DAYS == 1

    # Anything beyond that is clamped, so claiming a far-future "today" can
    # never unlock a window that has not actually elapsed.
    assert ft.resolve_local_today("2026-12-31", server_today=server) == date(2026, 8, 25)
    assert ft.resolve_local_today("9999-12-31", server_today=server) == date(2026, 8, 25)
    assert ft.resolve_local_today("2020-01-01", server_today=server) == date(2026, 8, 23)
    assert ft.resolve_local_today("0001-01-01", server_today=server) == date(2026, 8, 23)


def test_local_date_clamping_is_overflow_safe_at_the_edges_of_the_calendar():
    assert ft.resolve_local_today(None, server_today=date(9999, 12, 31)) == date(9999, 12, 31)
    assert ft.resolve_local_today("9999-12-31", server_today=date(9999, 12, 31)) == date(9999, 12, 31)
    assert ft.resolve_local_today("0001-01-01", server_today=date(1, 1, 1)) == date(1, 1, 1)


@pytest.mark.parametrize("bad", ["2026-13-99", "2026-08-24T00:00:00", "nonsense", "", 5])
def test_a_malformed_local_date_is_rejected_rather_than_guessed(bad):
    with pytest.raises(ValueError):
        ft.resolve_local_today(bad, server_today=date(2026, 8, 24))


# --------------------------------------------------------------------------- #
# Observed follow-through: completed workout SESSIONS, not distinct days
# --------------------------------------------------------------------------- #

def _session(workout_id, day):
    return {"id": workout_id, "date": day}


def _observed(**over):
    base = {
        "as_of": date(2026, 8, 24),
        "today": date(2026, 8, 31),
        "sessions": [],
        "target_sessions_per_week": 4,
    }
    base.update(over)
    return ft.build_observed_followthrough(**base)


def test_the_window_includes_its_first_and_last_day_and_excludes_the_days_around_it():
    observed = _observed(sessions=[
        _session(1, "2026-08-23"),   # D-1: excluded
        _session(2, "2026-08-24"),   # D: included
        _session(3, "2026-08-30"),   # D+6: included
        _session(4, "2026-08-31"),   # D+7: excluded
    ])

    assert observed["observed_sessions"] == 2
    assert observed["observed_session_ids"] == [2, 3]
    assert observed["observed_session_dates"] == ["2026-08-24", "2026-08-30"]


def test_multiple_completed_sessions_on_one_date_are_counted_separately():
    observed = _observed(sessions=[
        _session(9, "2026-08-25"),
        _session(4, "2026-08-25"),
        _session(7, "2026-08-25"),
    ])

    # The target is sessions per week, so three sessions on one day is three,
    # never one "training day".
    assert observed["observed_sessions"] == 3
    # Ids and dates are stable and sorted, so frozen evidence is reproducible.
    assert observed["observed_session_ids"] == [4, 7, 9]
    assert observed["observed_session_dates"] == ["2026-08-25", "2026-08-25", "2026-08-25"]


def test_the_same_workout_offered_twice_is_one_session():
    observed = _observed(sessions=[
        _session(5, "2026-08-25"),
        _session(5, "2026-08-25"),
    ])

    assert observed["observed_sessions"] == 1
    assert observed["observed_session_ids"] == [5]


def test_zero_sessions_is_a_known_count_not_an_unknown():
    observed = _observed(sessions=[])

    assert observed["observed_sessions"] == 0
    assert observed["observed_session_ids"] == []
    assert observed["completeness"] == "complete"
    assert observed["comparison"] == "below_target"


@pytest.mark.parametrize("bad", [
    {"id": None, "date": "2026-08-25"},
    {"id": "5", "date": "2026-08-25"},
    {"id": True, "date": "2026-08-25"},
    {"id": 0, "date": "2026-08-25"},
    {"id": 5, "date": "garbage"},
    {"id": 5, "date": None},
    {"id": 5},
    "not a session",
])
def test_an_unusable_session_row_is_dropped_and_never_counted(bad):
    observed = _observed(sessions=[bad, _session(2, "2026-08-25")])

    assert observed["observed_sessions"] == 1
    assert observed["observed_session_ids"] == [2]


def test_an_open_window_is_explicitly_partial_and_reports_no_comparison():
    observed = _observed(today=date(2026, 8, 26), sessions=[
        _session(1, "2026-08-24"), _session(2, "2026-08-30"),
    ])

    assert observed["window_state"] == "pending"
    assert observed["completeness"] == "partial"
    # Only elapsed days are counted; a future logged date is not claimed today.
    assert observed["observed_sessions"] == 1
    assert observed["counted_through"] == "2026-08-26"
    assert observed["days_until_evaluable"] == 5
    assert observed["comparison"] == "unknown"


def test_a_window_that_has_not_started_observes_nothing_rather_than_zero():
    observed = _observed(as_of=date(2026, 9, 10), today=date(2026, 9, 1))

    assert observed["completeness"] == "not_started"
    assert observed["window_state"] == "pending"
    assert observed["observed_sessions"] is None
    assert observed["observed_session_ids"] == []
    assert observed["counted_through"] is None
    assert observed["comparison"] == "unknown"


@pytest.mark.parametrize("count, target, comparison", [
    (4, 4, "at_or_above_target"),
    (5, 4, "at_or_above_target"),
    (3, 4, "below_target"),
    (0, 4, "below_target"),
    (0, 0, "at_or_above_target"),
])
def test_comparison_is_reported_only_against_a_known_target(count, target, comparison):
    sessions = [_session(index + 1, "2026-08-25") for index in range(count)]
    observed = _observed(sessions=sessions, target_sessions_per_week=target)

    assert observed["target_status"] == "known"
    assert observed["target_sessions_per_week"] == target
    assert observed["comparison"] == comparison


@pytest.mark.parametrize("target", [None, "4", 4.5, True, -1])
def test_an_unusable_target_is_explicitly_unknown_and_never_invented(target):
    observed = _observed(sessions=[_session(1, "2026-08-24")], target_sessions_per_week=target)

    assert observed["target_status"] == "unknown"
    assert observed["target_sessions_per_week"] is None
    assert observed["comparison"] == "unknown"
    assert observed["observed_sessions"] == 1


def test_target_is_read_only_from_a_known_evidence_signal():
    known = {"signal": "training_target_sessions_per_week", "status": "known", "value": 3}
    assert ft.target_from_evidence([known]) == 3
    assert ft.target_from_evidence([dict(known, status="unknown", value=None)]) is None
    assert ft.target_from_evidence([dict(known, signal="training_sessions_recent_week")]) is None
    assert ft.target_from_evidence([dict(known, value=True)]) is None
    assert ft.target_from_evidence([dict(known, value="3")]) is None
    assert ft.target_from_evidence([]) is None
    assert ft.target_from_evidence(None) is None
    assert ft.target_from_evidence("nonsense") is None


# --------------------------------------------------------------------------- #
# Decision applicability: reject and discuss are not "not followed"
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("decision", ["accept", "modify", "keep"])
def test_a_resolved_actionable_decision_makes_follow_through_meaningful(decision):
    verdict = ft.decision_applicability(
        {"decision": decision, "decision_revision_id": 7}, has_decision_row=True
    )

    assert verdict["state"] == "actionable"
    assert verdict["decision"] == decision
    assert verdict["decision_revision_id"] == 7
    assert verdict["reason_code"] is None


@pytest.mark.parametrize("decision, reason", [
    ("discuss", "decision_under_discussion"),
    ("reject", "decision_rejected"),
])
def test_an_unresolved_or_rejected_decision_is_inapplicable_not_not_followed(decision, reason):
    verdict = ft.decision_applicability(
        {"decision": decision, "decision_revision_id": 7}, has_decision_row=True
    )

    assert verdict["state"] == "inapplicable"
    assert verdict["reason_code"] == reason
    # Crucially, an inapplicable decision never degrades into a claim that the
    # user did not follow the recommendation.
    assert verdict["reason_code"] not in ft.FOLLOWTHROUGH_STATUSES
    assert verdict["decision"] == decision


def test_no_decision_and_an_unreadable_decision_are_distinct_inapplicable_states():
    absent = ft.decision_applicability(None, has_decision_row=False)
    assert absent["state"] == "inapplicable"
    assert absent["reason_code"] == "no_decision_recorded"
    assert absent["decision"] is None
    assert absent["decision_revision_id"] is None

    # The row exists but failed closed on read: that is not the same as never
    # having decided, and it must not be reported as such.
    unreadable = ft.decision_applicability(None, has_decision_row=True)
    assert unreadable["state"] == "inapplicable"
    assert unreadable["reason_code"] == "decision_unreadable"


def test_the_actionable_decision_vocabulary_excludes_discuss_and_reject():
    assert ft.ACTIONABLE_DECISIONS == ("accept", "modify", "keep")
    assert "discuss" not in ft.ACTIONABLE_DECISIONS
    assert "reject" not in ft.ACTIONABLE_DECISIONS


# --------------------------------------------------------------------------- #
# Language: observed comparison only, never a causal claim
# --------------------------------------------------------------------------- #

CAUSAL_PHRASES = (
    "worked", "did not work", "didn't work", "caused", "because of this",
    "effective", "ineffective", "succeeded", "success", "failed", "failure",
    "proves", "proven", "thanks to", "led to", "resulted in", "helped",
)


def test_every_observed_summary_states_a_comparison_without_claiming_causation():
    summaries = [
        _observed(sessions=[_session(i, "2026-08-2%d" % (4 + i)) for i in range(3)])["summary"],
        _observed(sessions=[_session(1, "2026-08-24")], target_sessions_per_week=1)["summary"],
        _observed(sessions=[], target_sessions_per_week=None)["summary"],
        _observed(today=date(2026, 8, 26), sessions=[_session(1, "2026-08-24")])["summary"],
        _observed(as_of=date(2026, 9, 10), today=date(2026, 9, 1))["summary"],
    ]

    for summary in summaries:
        assert summary and isinstance(summary, str)
        lowered = summary.lower()
        for phrase in CAUSAL_PHRASES:
            assert phrase not in lowered, (phrase, summary)

    # A completed comparison quotes its own date bounds and both numbers.
    complete = _observed(sessions=[
        _session(1, "2026-08-24"), _session(2, "2026-08-26"), _session(3, "2026-08-28"),
    ])["summary"]
    assert "2026-08-24" in complete and "2026-08-30" in complete
    assert "3" in complete and "4" in complete

    # A pending window names the date it becomes comparable instead of guessing.
    pending = _observed(today=date(2026, 8, 26), sessions=[_session(1, "2026-08-24")])["summary"]
    assert "2026-08-31" in pending


def test_the_controlled_confirmation_vocabulary_is_exactly_four_states():
    assert ft.FOLLOWTHROUGH_STATUSES == (
        "followed", "partially_followed", "not_followed", "unknown",
    )
    for status in ft.FOLLOWTHROUGH_STATUSES:
        assert status not in {"applied", "worked", "succeeded", "effective"}


# --------------------------------------------------------------------------- #
# Stored observed JSON is fully revalidated on read
# --------------------------------------------------------------------------- #

def _frozen_observed():
    return _observed(sessions=[_session(2, "2026-08-24"), _session(9, "2026-08-30")])


def test_a_well_formed_observed_snapshot_round_trips_through_revalidation():
    original = _frozen_observed()
    assert ft.normalize_observed(original) == original


@pytest.mark.parametrize("change", [
    {"schema_version": 2},
    {"window_state": "done"},
    {"completeness": "mostly"},
    {"comparison": "better"},
    {"target_status": "maybe"},
    {"source_type": "readiness_revision"},
    {"derivation": "guessed"},
    {"observed_sessions": -1},
    {"observed_sessions": "2"},
    {"observed_sessions": 2.5},
    {"observed_sessions": True},
    # The id list must be sorted, unique, positive integers, and must agree
    # with both the count and the date list.
    {"observed_session_ids": [9, 2]},
    {"observed_session_ids": [2, 2]},
    {"observed_session_ids": [2, 0]},
    {"observed_session_ids": [2]},
    {"observed_session_ids": "two"},
    {"observed_session_dates": ["2026-08-30", "2026-08-24"]},
    {"observed_session_dates": ["2026-08-24", "garbage"]},
    # A session cannot sit outside the window it was counted in.
    {"observed_session_dates": ["2026-08-24", "2026-09-30"]},
    {"observed_session_dates": ["2026-08-24"]},
    {"counted_through": "garbage"},
    {"counted_through": "2026-09-30"},
    {"window": {"start": "2026-08-24"}},
    {"window": "2026-08-24"},
    {"days_until_evaluable": -1},
    {"summary": ""},
    {"summary": 5},
    {"target_sessions_per_week": -2},
    # A complete window that claims an unknown count is self-contradictory.
    {"observed_sessions": None},
])
def test_a_malformed_observed_snapshot_fails_closed_on_read(change):
    with pytest.raises(ValueError):
        ft.normalize_observed(dict(_frozen_observed(), **change))


@pytest.mark.parametrize("bad", [None, "text", [], 5, {"schema_version": 1}])
def test_observed_snapshots_that_are_not_complete_objects_fail_closed(bad):
    with pytest.raises(ValueError):
        ft.normalize_observed(bad)


def test_an_extra_field_cannot_be_smuggled_into_a_frozen_observed_snapshot():
    with pytest.raises(ValueError):
        ft.normalize_observed(dict(_frozen_observed(), applied=True))


# --------------------------------------------------------------------------- #
# Storage contract: additive, append-only, linear, server-owned provenance
# --------------------------------------------------------------------------- #

def _insert_recommendation_row(conn, as_of="2026-08-24", target=4):
    evidence = (
        '[{"derivation":null,"freshness":"current","observed_on":null,'
        '"signal":"training_target_sessions_per_week","source_revision_id":null,'
        '"source_type":"coaching_profile_revision","status":"known","unit":"count",'
        f'"value":{target},"window_end":null,"window_start":null}}]'
        if target is not None else "[]"
    )
    observation = (
        '{"conflicts":[],"known":["a"],"schema_version":1,"summary":"s",'
        f'"unknown":[],"window":{{"end":"{as_of}","start":"{as_of}"}}}}'
    )
    recommendation = (
        '{"code":"training_frequency_add_one_session",'
        '"confidence":{"level":"low","reason":"r"},'
        '"rationale":"r","requires_review":true,"schema_version":1,'
        '"summary":"s","tradeoffs":[]}'
    )
    return conn.execute(
        "INSERT INTO recommendation_revisions(request_id, as_of_date, domain, "
        "observation_json, recommendation_json, evidence_json, policy_id, policy_version) "
        "VALUES (?, ?, 'training', ?, ?, ?, 'p', '1')",
        (f"rec-{uuid.uuid4().hex}", as_of, observation, recommendation, evidence),
    ).lastrowid


def _insert_decision_row(conn, recommendation_id, decision="accept", supersedes=None):
    # A 'modify' decision is unrepresentable without its bounded alternative.
    modification = (
        '{"schema_version":1,"summary":"Shorten the sessions instead."}'
        if decision == "modify" else None
    )
    return conn.execute(
        "INSERT INTO recommendation_decision_revisions(request_id, recommendation_revision_id, "
        "supersedes_decision_revision_id, decision, modification_json, reason, source) "
        "VALUES (?, ?, ?, ?, ?, '', 'user')",
        (f"dec-{uuid.uuid4().hex}", recommendation_id, supersedes, decision, modification),
    ).lastrowid


def _insert_followthrough_sql(conn, recommendation_id, decision_id, **over):
    values = {
        "request_id": f"ft-{uuid.uuid4().hex}",
        "recommendation_revision_id": recommendation_id,
        "decision_revision_id": decision_id,
        "supersedes_followthrough_revision_id": None,
        "outcome_window_start": "2026-08-24",
        "outcome_window_end": "2026-08-30",
        "reported_status": "followed",
        "note": "",
        "observed_json": ft.canonical_json(_frozen_observed()),
        "source": "user",
        "content_schema_version": 1,
    }
    values.update(over)
    columns = list(values)
    return conn.execute(
        f"INSERT INTO {FOLLOWTHROUGH_TABLE}({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})",
        tuple(values[column] for column in columns),
    )


def test_followthrough_schema_is_additive_append_only_and_enforces_the_contract():
    init_db()
    with connect() as conn:
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert FOLLOWTHROUGH_TABLE in tables
        # Purely additive: every table this slice builds on is untouched.
        assert {
            "recommendation_revisions", "recommendation_decision_revisions",
            "workouts", "workout_sets", "coaching_profile_revisions",
            "readiness_checkin_revisions", "app_settings",
        } <= tables

        recommendation_id = _insert_recommendation_row(conn)
        decision_id = _insert_decision_row(conn, recommendation_id)
        conn.commit()

        for change in (
            {"reported_status": "applied"},        # not in the vocabulary
            {"reported_status": "worked"},
            {"reported_status": ""},
            {"source": "coach"},                   # the server owns the source
            {"source": "health_os_rule"},
            {"content_schema_version": 2},
            {"request_id": "short"},
            {"request_id": "x" * 201},
            {"note": "x" * 501},
            {"observed_json": ""},
            {"outcome_window_start": "2026-13-99"},
            {"outcome_window_end": "2026-08-30T00:00:00"},
            {"outcome_window_start": "2026-08-30", "outcome_window_end": "2026-08-24"},
            # Valid ISO dates still cannot describe a different seven-day window.
            {"outcome_window_start": "2026-08-25", "outcome_window_end": "2026-08-31"},
            {"recommendation_revision_id": 10_000_000},
            # A confirmation must name a real decision revision.
            {"decision_revision_id": 10_000_000},
            {"decision_revision_id": None},
        ):
            with pytest.raises(sqlite3.IntegrityError):
                _insert_followthrough_sql(conn, recommendation_id, decision_id, **change)
            conn.rollback()

        first = _insert_followthrough_sql(conn, recommendation_id, decision_id).lastrowid
        conn.commit()
        frozen = dict(conn.execute(
            f"SELECT * FROM {FOLLOWTHROUGH_TABLE} WHERE id=?", (first,)
        ).fetchone())

        # The same request key can never append twice.
        with pytest.raises(sqlite3.IntegrityError):
            _insert_followthrough_sql(
                conn, recommendation_id, decision_id, request_id=frozen["request_id"]
            )
        conn.rollback()

        # A correction appends and names its parent; it never rewrites history.
        second = _insert_followthrough_sql(
            conn, recommendation_id, decision_id,
            reported_status="partially_followed",
            supersedes_followthrough_revision_id=first,
        ).lastrowid
        conn.commit()

        assert second > first
        assert dict(conn.execute(
            f"SELECT * FROM {FOLLOWTHROUGH_TABLE} WHERE id=?", (first,)
        ).fetchone()) == frozen


def test_the_database_itself_refuses_to_branch_a_followthrough_chain():
    """Two roots or two successors are unrepresentable, not merely unreachable.

    The endpoint serializes with BEGIN IMMEDIATE, but a direct writer — a
    migration, a repair script, a future bug — must not be able to fork the
    history either.
    """
    init_db()
    with connect() as conn:
        recommendation_id = _insert_recommendation_row(conn)
        decision_id = _insert_decision_row(conn, recommendation_id)
        root = _insert_followthrough_sql(conn, recommendation_id, decision_id).lastrowid
        conn.commit()

        # A second root for the same recommendation is impossible.
        with pytest.raises(sqlite3.IntegrityError):
            _insert_followthrough_sql(conn, recommendation_id, decision_id)
        conn.rollback()

        successor = _insert_followthrough_sql(
            conn, recommendation_id, decision_id,
            supersedes_followthrough_revision_id=root,
        ).lastrowid
        conn.commit()

        # A second successor of the same parent is impossible.
        with pytest.raises(sqlite3.IntegrityError):
            _insert_followthrough_sql(
                conn, recommendation_id, decision_id,
                supersedes_followthrough_revision_id=root,
            )
        conn.rollback()

        # A successor cannot jump across recommendation histories. The partial
        # unique indexes alone do not compare the parent row's recommendation,
        # so this must be enforced explicitly at storage level.
        other_id = _insert_recommendation_row(conn)
        other_decision = _insert_decision_row(conn, other_id)
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            _insert_followthrough_sql(
                conn, other_id, other_decision,
                supersedes_followthrough_revision_id=successor,
            )
        conn.rollback()

        # The bound decision must belong to this exact recommendation and must
        # be actionable even for direct writers that bypass the endpoint.
        with pytest.raises(sqlite3.IntegrityError):
            _insert_followthrough_sql(conn, other_id, decision_id)
        conn.rollback()
        rejected_decision = _insert_decision_row(conn, other_id, "reject")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            _insert_followthrough_sql(conn, other_id, rejected_decision)
        conn.rollback()

        # A different recommendation still gets its own independent root once
        # its current decision is actionable again.
        restored_decision = _insert_decision_row(
            conn, other_id, "keep", supersedes=rejected_decision
        )
        conn.commit()
        _insert_followthrough_sql(conn, other_id, restored_decision)
        conn.commit()

        assert successor > root


def test_followthrough_history_is_immutable_even_to_direct_sql_writers():
    init_db()
    with connect() as conn:
        recommendation_id = _insert_recommendation_row(conn)
        decision_id = _insert_decision_row(conn, recommendation_id)
        revision_id = _insert_followthrough_sql(
            conn, recommendation_id, decision_id
        ).lastrowid
        conn.commit()
        frozen = dict(conn.execute(
            f"SELECT * FROM {FOLLOWTHROUGH_TABLE} WHERE id = ?", (revision_id,)
        ).fetchone())

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                f"UPDATE {FOLLOWTHROUGH_TABLE} SET reported_status = 'unknown' WHERE id = ?",
                (revision_id,),
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"DELETE FROM {FOLLOWTHROUGH_TABLE} WHERE id = ?", (revision_id,))
        conn.rollback()

        assert dict(conn.execute(
            f"SELECT * FROM {FOLLOWTHROUGH_TABLE} WHERE id = ?", (revision_id,)
        ).fetchone()) == frozen


def test_a_followthrough_row_that_cannot_be_revalidated_fails_closed():
    valid = {
        "id": 5,
        "request_id": "ft-abcdefgh",
        "recommendation_revision_id": 3,
        "decision_revision_id": 11,
        "supersedes_followthrough_revision_id": None,
        "outcome_window_start": "2026-08-24",
        "outcome_window_end": "2026-08-30",
        "reported_status": "followed",
        "note": "",
        "observed_json": ft.canonical_json(_frozen_observed()),
        "source": "user",
        "content_schema_version": 1,
        "created_at": "2026-08-31T09:00:00",
    }
    view = ft.row_to_followthrough(valid)
    assert view["reported_status"] == "followed"
    assert view["decision_revision_id"] == 11
    assert view["observed_at_confirmation"]["observed_sessions"] == 2
    assert ft.row_to_followthrough(None) is None

    for change in (
        {"reported_status": "applied"},
        {"source": "coach"},
        {"content_schema_version": 2},
        {"observed_json": "not json"},
        {"observed_json": "[]"},
        {"observed_json": '{"schema_version":1}'},
        # A structurally valid object whose contents are malformed still fails.
        {"observed_json": ft.canonical_json(dict(_frozen_observed(), comparison="better"))},
        {"observed_json": ft.canonical_json(dict(_frozen_observed(), observed_session_ids=[9, 2]))},
        {"observed_json": ft.canonical_json(dict(_frozen_observed(), comparison="at_or_above_target"))},
        {"observed_json": ft.canonical_json(dict(_frozen_observed(), days_until_evaluable=999))},
        {"observed_json": ft.canonical_json(dict(_frozen_observed(), counted_through="2026-08-29"))},
        {"observed_json": ft.canonical_json(dict(_frozen_observed(), summary="This recommendation worked."))},
        {"outcome_window_start": "2026-08-25"},  # disagrees with frozen evidence
        {"outcome_window_start": "garbage"},
        {"outcome_window_start": "2026-09-30"},   # inverted window
        {"id": 0},
        {"recommendation_revision_id": None},
        {"decision_revision_id": None},
        {"decision_revision_id": 0},
        {"note": "x" * 501},
    ):
        assert ft.row_to_followthrough(dict(valid, **change)) is None, change


# --------------------------------------------------------------------------- #
# Endpoint fixtures
# --------------------------------------------------------------------------- #

def _url(revision_id):
    return f"{RECOMMENDATIONS_URL}/{revision_id}/followthrough"


def _get_ft(revision_id, headers=None, params=None):
    return client.get(_url(revision_id), headers=headers or auth_headers(), params=params)


def _seed(as_of, *, target=4, decision="accept"):
    """One stored recommendation, optionally with a current decision."""
    init_db()
    with connect() as conn:
        revision_id = _insert_recommendation_row(conn, as_of, target=target)
        decision_id = (
            None if decision is None else _insert_decision_row(conn, revision_id, decision)
        )
        conn.commit()
    return revision_id, decision_id


_WINDOW_SLOT = itertools.count()


def _private_window():
    """A window that no other test in this module logs into.

    One temporary SQLite database is shared by the whole module, so overlapping
    windows would make observed counts depend on test order.
    """
    return TODAY - timedelta(days=60 + 10 * next(_WINDOW_SLOT))


def _closed(days_ago=None, **over):
    as_of = _private_window() if days_ago is None else TODAY - timedelta(days=days_ago)
    return _seed(as_of.isoformat(), **over)


def _log_workout(on_date, *, sets=1):
    """A canonical completed workout log: a workout row with performed sets."""
    with connect() as conn:
        workout_id = conn.execute(
            "INSERT INTO workouts(date, title, notes) VALUES (?, 'Session', '')",
            (on_date,),
        ).lastrowid
        for index in range(sets):
            conn.execute(
                "INSERT INTO workout_sets(workout_id, exercise, set_index, weight_kg, reps) "
                "VALUES (?, 'Squat', ?, 60, 5)",
                (workout_id, index + 1),
            )
        conn.commit()
    return workout_id


def _confirm_payload(decision_id, **over):
    base = {
        "request_id": f"followthrough-{uuid.uuid4().hex}",
        "reported_status": "followed",
        "note": "",
        "expected_followthrough_revision_id": None,
        "expected_decision_revision_id": decision_id,
        "date": TODAY.isoformat(),
    }
    base.update(over)
    return base


def _confirm(revision_id, payload, headers=None):
    return client.post(_url(revision_id), json=payload, headers=headers or auth_headers())


def _followthrough_count(conn):
    return conn.execute(f"SELECT COUNT(*) FROM {FOLLOWTHROUGH_TABLE}").fetchone()[0]


# --------------------------------------------------------------------------- #
# The authenticated read
# --------------------------------------------------------------------------- #

def test_followthrough_read_exposes_the_window_and_counts_completed_sessions():
    as_of = _private_window()
    revision_id, decision_id = _seed(as_of.isoformat(), target=4)

    inside_first = _log_workout(as_of.isoformat())
    inside_same_day_a = _log_workout((as_of + timedelta(days=2)).isoformat())
    inside_same_day_b = _log_workout((as_of + timedelta(days=2)).isoformat())
    inside_many_sets = _log_workout((as_of + timedelta(days=6)).isoformat(), sets=4)
    _log_workout((as_of - timedelta(days=1)).isoformat())            # D-1
    _log_workout((as_of + timedelta(days=7)).isoformat())            # D+7
    _log_workout((as_of + timedelta(days=3)).isoformat(), sets=0)    # never completed

    response = _get_ft(revision_id)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    body = response.json()

    assert body["recommendation_revision_id"] == revision_id
    assert body["as_of_date"] == as_of.isoformat()
    assert body["outcome_window"] == {
        "start": as_of.isoformat(),
        "end": (as_of + timedelta(days=6)).isoformat(),
        "calendar_days": 7,
        "evaluable_on": (as_of + timedelta(days=7)).isoformat(),
    }

    observed = body["observed"]
    assert observed["completeness"] == "complete"
    assert observed["window_state"] == "evaluable"
    # Four completed sessions: two of them on the same date, one with four sets.
    assert observed["observed_sessions"] == 4
    assert observed["observed_session_ids"] == sorted([
        inside_first, inside_same_day_a, inside_same_day_b, inside_many_sets,
    ])
    assert observed["target_sessions_per_week"] == 4
    assert observed["comparison"] == "at_or_above_target"
    assert observed["derivation"] == "count_completed_workout_sessions_v1"

    assert body["decision_applicability"]["state"] == "actionable"
    assert body["decision_applicability"]["decision_revision_id"] == decision_id
    assert body["followthrough"] is None
    assert body["concurrency_head_followthrough_revision_id"] is None
    assert "not whether the recommendation worked" in body["provenance"]["summary"]


def test_an_open_window_reports_pending_dates_without_a_comparison(monkeypatch):
    # Seed and endpoint must share a date even if UTC midnight follows collection.
    class FixedDate(date):
        @classmethod
        def today(cls):
            return TODAY

    monkeypatch.setattr(main, "date", FixedDate)
    as_of = TODAY - timedelta(days=2)
    revision_id, _ = _seed(as_of.isoformat())
    _log_workout(as_of.isoformat())

    observed = _get_ft(revision_id).json()["observed"]

    assert observed["window_state"] == "pending"
    assert observed["completeness"] == "partial"
    assert observed["comparison"] == "unknown"
    assert observed["days_until_evaluable"] == 5
    assert observed["counted_through"] == TODAY.isoformat()


def test_a_recommendation_without_a_known_target_reports_unknown_not_zero():
    as_of = _private_window()
    revision_id, _ = _seed(as_of.isoformat(), target=None)
    _log_workout(as_of.isoformat())

    observed = _get_ft(revision_id).json()["observed"]

    assert observed["observed_sessions"] == 1
    assert observed["target_status"] == "unknown"
    assert observed["target_sessions_per_week"] is None
    assert observed["comparison"] == "unknown"


@pytest.mark.parametrize("decision, state, reason", [
    ("accept", "actionable", None),
    ("modify", "actionable", None),
    ("keep", "actionable", None),
    ("discuss", "inapplicable", "decision_under_discussion"),
    ("reject", "inapplicable", "decision_rejected"),
    (None, "inapplicable", "no_decision_recorded"),
])
def test_the_read_reports_whether_the_current_decision_makes_this_answerable(
    decision, state, reason
):
    revision_id, decision_id = _closed(decision=decision)

    body = _get_ft(revision_id).json()

    assert body["decision_applicability"]["state"] == state
    assert body["decision_applicability"]["reason_code"] == reason
    assert body["decision_applicability"]["decision_revision_id"] == decision_id


def test_the_read_honours_the_browser_local_date_but_clamps_a_false_claim():
    as_of = TODAY - timedelta(days=3)
    revision_id, _ = _seed(as_of.isoformat())

    # Claiming a far-future "today" cannot open a window that has not elapsed.
    forged = _get_ft(revision_id, params={"date": (TODAY + timedelta(days=90)).isoformat()})
    assert forged.status_code == 200
    assert forged.json()["observed"]["completeness"] == "partial"
    assert forged.json()["observed"]["window_state"] == "pending"

    malformed = _get_ft(revision_id, params={"date": "2026-13-99"})
    assert malformed.status_code == 422
    assert malformed.headers["cache-control"] == "no-store, private"


def test_an_unrepresentable_outcome_window_fails_closed_on_get_and_post():
    revision_id, decision_id = _seed("9999-12-31")

    read = _get_ft(revision_id)
    assert read.status_code == 409
    assert read.headers["cache-control"] == "no-store, private"

    with connect() as conn:
        before = _followthrough_count(conn)
    write = _confirm(revision_id, _confirm_payload(decision_id))
    assert write.status_code == 409
    assert write.headers["cache-control"] == "no-store, private"
    with connect() as conn:
        assert _followthrough_count(conn) == before


def test_followthrough_read_requires_auth_is_private_and_404s_for_unknown():
    anonymous = TestClient(app)
    unauthenticated = anonymous.get(_url(1))
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["cache-control"] == "no-store, private"

    missing = _get_ft(10_000_000)
    assert missing.status_code == 404
    assert missing.headers["cache-control"] == "no-store, private"


def test_followthrough_read_is_strictly_read_only(monkeypatch, tmp_path):
    as_of = _private_window().isoformat()
    revision_id, _ = _seed(as_of)
    headers = auth_headers()

    def forbidden(*args, **kwargs):
        raise AssertionError("the follow-through read initialized or mutated state")

    monkeypatch.setattr(main, "init_db", forbidden)
    monkeypatch.setattr(auth, "init_db", forbidden)

    def counts(conn):
        return (
            conn.execute("PRAGMA schema_version").fetchone()[0],
            conn.execute(f"SELECT COUNT(*) FROM {FOLLOWTHROUGH_TABLE}").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0],
        )

    with connect() as conn:
        before = counts(conn)
    for _ in range(3):
        assert _get_ft(revision_id, headers).status_code == 200
    with connect() as conn:
        assert counts(conn) == before

    # A database that predates this slice reports "nothing confirmed" and must
    # never gain the table merely because something read from it.
    legacy_path = tmp_path / "pre_followthrough.db"
    with db.connect_read_only() as source, sqlite3.connect(legacy_path) as destination:
        source.backup(destination)
    legacy = sqlite3.connect(legacy_path)
    legacy.execute(f"DROP TABLE {FOLLOWTHROUGH_TABLE}")
    legacy.commit()
    legacy.close()
    monkeypatch.setattr(db, "DB_PATH", legacy_path)

    degraded = _get_ft(revision_id, headers)
    assert degraded.status_code == 200
    assert degraded.json()["followthrough"] is None
    assert degraded.json()["observed"]["completeness"] == "complete"

    check = sqlite3.connect(legacy_path)
    tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    schema_objects = {
        row[0] for row in check.execute("SELECT name FROM sqlite_master")
    }
    check.close()
    assert FOLLOWTHROUGH_TABLE not in tables
    assert not any(name.startswith("uq_followthrough") for name in schema_objects)


# --------------------------------------------------------------------------- #
# The append-only confirmation
# --------------------------------------------------------------------------- #

def _all_tables(conn):
    return sorted(
        row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
        # auth_sessions legitimately changes whenever a test authenticates.
        if row["name"] not in {FOLLOWTHROUGH_TABLE, "auth_sessions"}
    )


def _whole_database_except_followthrough(conn):
    """Every row of every table this slice must leave byte-identical."""
    return {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in _all_tables(conn)
    }


@pytest.mark.parametrize("status", ["followed", "partially_followed", "not_followed", "unknown"])
def test_each_confirmation_state_is_recorded_and_changes_nothing_else(status):
    as_of = _private_window()
    revision_id, decision_id = _seed(as_of.isoformat())
    _log_workout(as_of.isoformat())
    with connect() as conn:
        untouched_before = _whole_database_except_followthrough(conn)

    saved = _confirm(revision_id, _confirm_payload(
        decision_id, reported_status=status, note="Recorded for review."
    ))

    assert saved.status_code == 200
    assert saved.headers["cache-control"] == "no-store, private"
    body = saved.json()
    assert body["ok"] is True
    assert body["duplicate"] is False
    recorded = body["followthrough"]
    assert recorded["reported_status"] == status
    assert recorded["note"] == "Recorded for review."
    assert recorded["source"] == "user"
    assert recorded["content_schema_version"] == 1
    assert recorded["supersedes_followthrough_revision_id"] is None
    assert recorded["recommendation_revision_id"] == revision_id
    # The confirmation is bound to the exact decision it was made against.
    assert recorded["decision_revision_id"] == decision_id
    assert body["concurrency_head_followthrough_revision_id"] == (
        recorded["followthrough_revision_id"]
    )
    assert recorded["outcome_window"]["start"] == body["outcome_window"]["start"]
    assert recorded["outcome_window"]["end"] == body["outcome_window"]["end"]
    assert recorded["observed_at_confirmation"]["completeness"] == "complete"
    assert recorded["observed_at_confirmation"]["observed_sessions"] == 1

    assert _get_ft(revision_id).json()["followthrough"]["reported_status"] == status

    # Confirming follow-through is observation. Exactly one table changed.
    with connect() as conn:
        assert _whole_database_except_followthrough(conn) == untouched_before


def test_a_confirmation_is_refused_while_the_observation_window_is_still_open():
    for days_ago in (0, 3, 6):
        revision_id, decision_id = _seed((TODAY - timedelta(days=days_ago)).isoformat())
        with connect() as conn:
            before = _followthrough_count(conn)

        refused = _confirm(revision_id, _confirm_payload(decision_id))

        assert refused.status_code == 409, days_ago
        assert refused.headers["cache-control"] == "no-store, private"
        with connect() as conn:
            assert _followthrough_count(conn) == before

    # The first day the window is complete, the same confirmation is accepted.
    revision_id, decision_id = _seed((TODAY - timedelta(days=7)).isoformat())
    assert _confirm(revision_id, _confirm_payload(decision_id)).status_code == 200


def test_a_client_cannot_confirm_early_by_claiming_a_future_local_date():
    as_of = TODAY - timedelta(days=3)
    revision_id, decision_id = _seed(as_of.isoformat())
    with connect() as conn:
        before = _followthrough_count(conn)

    forged = _confirm(revision_id, _confirm_payload(
        decision_id, date=(TODAY + timedelta(days=365)).isoformat()
    ))

    assert forged.status_code == 409
    with connect() as conn:
        assert _followthrough_count(conn) == before

    # The clamp allows exactly one day of real timezone skew, no more.
    edge_id, edge_decision = _seed((TODAY - timedelta(days=6)).isoformat())
    accepted = _confirm(edge_id, _confirm_payload(
        edge_decision, date=(TODAY + timedelta(days=1)).isoformat()
    ))
    assert accepted.status_code == 200


@pytest.mark.parametrize("decision, reason", [
    ("discuss", "decision_under_discussion"),
    ("reject", "decision_rejected"),
    (None, "no_decision_recorded"),
])
def test_an_inapplicable_decision_cannot_be_confirmed_and_is_never_not_followed(
    decision, reason
):
    revision_id, decision_id = _closed(decision=decision)
    with connect() as conn:
        before = _followthrough_count(conn)

    # A recommendation with no decision at all still needs a syntactically
    # valid id in the body, so the request reaches the applicability gate.
    refused = _confirm(revision_id, _confirm_payload(decision_id or 10_000_000))

    assert refused.status_code == 409
    assert refused.headers["cache-control"] == "no-store, private"
    detail = refused.json()["detail"]
    assert detail["reason_code"] == reason
    assert detail["reason_code"] not in ft.FOLLOWTHROUGH_STATUSES
    with connect() as conn:
        assert _followthrough_count(conn) == before


def test_a_confirmation_must_name_the_current_decision_head():
    revision_id, first_decision = _closed(decision="accept")
    confirmed = _confirm(revision_id, _confirm_payload(first_decision))
    assert confirmed.status_code == 200
    head_id = confirmed.json()["followthrough"]["followthrough_revision_id"]
    with connect() as conn:
        frozen = dict(conn.execute(
            f"SELECT * FROM {FOLLOWTHROUGH_TABLE} WHERE id=?", (head_id,)
        ).fetchone())

    # The user changes their mind about the recommendation itself.
    with connect() as conn:
        second_decision = _insert_decision_row(
            conn, revision_id, "keep", supersedes=first_decision
        )
        conn.commit()

    # The already-frozen confirmation still names the decision it was made
    # against, and its evidence is untouched.
    with connect() as conn:
        assert dict(conn.execute(
            f"SELECT * FROM {FOLLOWTHROUGH_TABLE} WHERE id=?", (head_id,)
        ).fetchone()) == frozen
    assert _get_ft(revision_id).json()["followthrough"]["decision_revision_id"] == first_decision

    # A new confirmation against the stale decision head is refused...
    stale = _confirm(revision_id, _confirm_payload(
        first_decision, expected_followthrough_revision_id=head_id,
    ))
    assert stale.status_code == 409

    # ...but appends as a successor once it names the new decision head.
    fresh = _confirm(revision_id, _confirm_payload(
        second_decision,
        reported_status="partially_followed",
        expected_followthrough_revision_id=head_id,
    ))
    assert fresh.status_code == 200
    appended = fresh.json()["followthrough"]
    assert appended["supersedes_followthrough_revision_id"] == head_id
    assert appended["decision_revision_id"] == second_decision


@pytest.mark.parametrize("payload", [
    {"reported_status": "applied"},
    {"reported_status": "worked"},
    {"reported_status": "accept"},
    {"reported_status": ""},
    {"reported_status": None},
    {"note": "x" * 501},
    {"note": 5},
    {"request_id": "short"},
    {"request_id": "x" * 201},
    {"request_id": "has spaces and $ymbols"},
    {"date": "2026-13-99"},
    {"date": "not-a-date"},
    {"expected_decision_revision_id": 0},
    {"expected_decision_revision_id": "3"},
    {"expected_decision_revision_id": None},
])
def test_a_confirmation_outside_the_controlled_contract_is_rejected_before_sql(payload):
    revision_id, decision_id = _closed()
    with connect() as conn:
        before = _followthrough_count(conn)

    rejected = _confirm(revision_id, _confirm_payload(decision_id, **payload))

    assert rejected.status_code == 422
    assert rejected.headers["cache-control"] == "no-store, private"
    with connect() as conn:
        assert _followthrough_count(conn) == before


@pytest.mark.parametrize("field, value", [
    ("source", "health_os_rule"),
    ("content_schema_version", 2),
    ("id", 1),
    ("created_at", "2000-01-01T00:00:00"),
    ("outcome_window_start", "2000-01-01"),
    ("outcome_window_end", "2000-01-08"),
    ("observed_json", '{"schema_version":1,"observed_sessions":99}'),
    ("observed", {"observed_sessions": 99}),
    ("recommendation_revision_id", 1),
    ("decision_revision_id", 1),
    ("supersedes_followthrough_revision_id", 1),
])
def test_a_client_cannot_set_server_owned_followthrough_fields(field, value):
    revision_id, decision_id = _closed()
    payload = dict(_confirm_payload(decision_id), **{field: value})
    assert _confirm(revision_id, payload).status_code == 422


def test_followthrough_write_requires_auth_and_csrf():
    revision_id, decision_id = _closed()
    with connect() as conn:
        before = _followthrough_count(conn)

    anonymous = TestClient(app)
    unauthenticated = anonymous.post(_url(revision_id), json=_confirm_payload(decision_id))
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["cache-control"] == "no-store, private"

    # Authenticated but without the CSRF header, the write is refused.
    auth_headers()
    no_csrf = client.post(_url(revision_id), json=_confirm_payload(decision_id))
    assert no_csrf.status_code == 403
    assert no_csrf.headers["cache-control"] == "no-store, private"

    with connect() as conn:
        assert _followthrough_count(conn) == before


def test_confirmation_on_an_unknown_recommendation_is_404_and_appends_nothing():
    _, decision_id = _closed()
    with connect() as conn:
        before = _followthrough_count(conn)
    assert _confirm(10_000_000, _confirm_payload(decision_id)).status_code == 404
    assert _confirm(0, _confirm_payload(decision_id)).status_code == 404
    with connect() as conn:
        assert _followthrough_count(conn) == before


def test_a_decision_belonging_to_another_recommendation_is_refused():
    revision_id, _ = _closed()
    _, foreign_decision = _closed()
    with connect() as conn:
        before = _followthrough_count(conn)

    refused = _confirm(revision_id, _confirm_payload(foreign_decision))

    assert refused.status_code == 409
    with connect() as conn:
        assert _followthrough_count(conn) == before


def test_exact_replay_returns_the_original_receipt_and_the_current_head():
    revision_id, decision_id = _closed()
    payload = _confirm_payload(
        decision_id, reported_status="partially_followed", note="Two of four."
    )

    first = _confirm(revision_id, payload)
    assert first.status_code == 200
    original_id = first.json()["followthrough"]["followthrough_revision_id"]

    # A newer confirmation supersedes it.
    newer = _confirm(revision_id, _confirm_payload(
        decision_id,
        reported_status="followed",
        expected_followthrough_revision_id=original_id,
    ))
    assert newer.status_code == 200
    newer_id = newer.json()["followthrough"]["followthrough_revision_id"]

    with connect() as conn:
        before = _followthrough_count(conn)

    # Replaying the old key returns its own original receipt, while the view
    # reports the *current* head so a stale answer is never shown as current.
    replay = _confirm(revision_id, payload)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    assert replay.json()["followthrough_revision_id"] == original_id
    assert replay.json()["concurrency_head_followthrough_revision_id"] == newer_id
    assert replay.json()["followthrough"]["followthrough_revision_id"] == newer_id

    with connect() as conn:
        assert _followthrough_count(conn) == before


def test_a_replay_still_matches_after_the_workout_logs_change_underneath_it():
    """Newly derived evidence is not part of the client's intent.

    Backfilling a workout inside an already-confirmed window must not turn an
    honest network retry into a conflict — and must not rewrite what was frozen.
    """
    as_of = _private_window()
    revision_id, decision_id = _seed(as_of.isoformat())
    _log_workout(as_of.isoformat())
    payload = _confirm_payload(decision_id)

    first = _confirm(revision_id, payload)
    assert first.status_code == 200
    frozen_evidence = first.json()["followthrough"]["observed_at_confirmation"]
    assert frozen_evidence["observed_sessions"] == 1

    backfilled = _log_workout((as_of + timedelta(days=1)).isoformat())

    replay = _confirm(revision_id, payload)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    # The frozen evidence is history and does not move.
    assert replay.json()["followthrough"]["observed_at_confirmation"] == frozen_evidence
    # The live observation does move, and says so separately.
    assert replay.json()["observed"]["observed_sessions"] == 2
    assert backfilled in replay.json()["observed"]["observed_session_ids"]


def test_deleting_a_workout_does_not_rewrite_already_frozen_evidence():
    as_of = _private_window()
    revision_id, decision_id = _seed(as_of.isoformat())
    workout_id = _log_workout(as_of.isoformat())

    confirmed = _confirm(revision_id, _confirm_payload(decision_id))
    frozen = confirmed.json()["followthrough"]["observed_at_confirmation"]
    assert frozen["observed_session_ids"] == [workout_id]

    with connect() as conn:
        conn.execute("DELETE FROM workout_sets WHERE workout_id = ?", (workout_id,))
        conn.execute("DELETE FROM workouts WHERE id = ?", (workout_id,))
        conn.commit()

    current = _get_ft(revision_id).json()
    assert current["followthrough"]["observed_at_confirmation"] == frozen
    assert current["observed"]["observed_sessions"] == 0


def test_conflicting_reuse_of_one_request_key_is_409_without_appending():
    revision_id, decision_id = _closed()
    payload = _confirm_payload(decision_id, reported_status="partially_followed")
    assert _confirm(revision_id, payload).status_code == 200

    with connect() as conn:
        before = _followthrough_count(conn)

    for change in (
        {"reported_status": "not_followed"},
        {"note": "Something else."},
    ):
        conflict = _confirm(revision_id, dict(payload, **change))
        assert conflict.status_code == 409, change
        assert conflict.headers["cache-control"] == "no-store, private"

    # Replaying the same key against a different recommendation is a conflict.
    other_id, other_decision = _closed()
    assert _confirm(other_id, dict(payload, expected_decision_revision_id=other_decision)
                    ).status_code == 409

    with connect() as conn:
        assert _followthrough_count(conn) == before


def test_a_correction_appends_with_lineage_and_never_rewrites_the_original():
    revision_id, decision_id = _closed()

    first = _confirm(revision_id, _confirm_payload(decision_id, reported_status="not_followed"))
    assert first.status_code == 200
    head_id = first.json()["followthrough"]["followthrough_revision_id"]
    with connect() as conn:
        frozen = dict(conn.execute(
            f"SELECT * FROM {FOLLOWTHROUGH_TABLE} WHERE id=?", (head_id,)
        ).fetchone())

    corrected = _confirm(revision_id, _confirm_payload(
        decision_id,
        reported_status="partially_followed",
        note="Corrected: I did train twice.",
        expected_followthrough_revision_id=head_id,
    ))

    assert corrected.status_code == 200
    correction = corrected.json()["followthrough"]
    assert correction["followthrough_revision_id"] > head_id
    assert correction["supersedes_followthrough_revision_id"] == head_id
    assert correction["reported_status"] == "partially_followed"

    current = _get_ft(revision_id).json()
    assert current["followthrough"]["followthrough_revision_id"] == correction[
        "followthrough_revision_id"
    ]
    with connect() as conn:
        assert dict(conn.execute(
            f"SELECT * FROM {FOLLOWTHROUGH_TABLE} WHERE id=?", (head_id,)
        ).fetchone()) == frozen


def test_a_stale_or_absent_head_is_409_without_appending():
    revision_id, decision_id = _closed()
    first = _confirm(revision_id, _confirm_payload(decision_id))
    head_id = first.json()["followthrough"]["followthrough_revision_id"]

    with connect() as conn:
        before = _followthrough_count(conn)

    for expected in (None, head_id - 1, head_id + 1, 10_000_000):
        stale = _confirm(revision_id, _confirm_payload(
            decision_id,
            reported_status="unknown",
            expected_followthrough_revision_id=expected,
        ))
        assert stale.status_code == 409, expected
        assert stale.headers["cache-control"] == "no-store, private"

    with connect() as conn:
        assert _followthrough_count(conn) == before


def _race(revision_id, decision_id, expected_head, statuses):
    barrier = threading.Barrier(2)

    def competing(status):
        body = main.RecommendationFollowthroughRequest(**_confirm_payload(
            decision_id,
            reported_status=status,
            expected_followthrough_revision_id=expected_head,
        ))
        barrier.wait(timeout=5)
        try:
            with connect() as conn:
                return "saved", int(main.save_recommendation_followthrough_revision(
                    conn, revision_id, body, server_today=TODAY
                )["row"]["id"])
        except HTTPException as exc:
            return "conflict", exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(competing, statuses))


def test_two_concurrent_first_confirmations_produce_exactly_one_root():
    revision_id, decision_id = _closed()
    with connect() as conn:
        before = _followthrough_count(conn)

    results = _race(revision_id, decision_id, None, ("followed", "not_followed"))

    assert sorted(outcome for outcome, _ in results) == ["conflict", "saved"]
    assert [detail for outcome, detail in results if outcome == "conflict"] == [409]
    with connect() as conn:
        assert _followthrough_count(conn) == before + 1
        assert conn.execute(
            f"SELECT COUNT(*) FROM {FOLLOWTHROUGH_TABLE} "
            "WHERE recommendation_revision_id = ? "
            "AND supersedes_followthrough_revision_id IS NULL",
            (revision_id,),
        ).fetchone()[0] == 1


def test_two_concurrent_corrections_of_one_head_produce_exactly_one_successor():
    revision_id, decision_id = _closed()
    head_id = _confirm(revision_id, _confirm_payload(decision_id)).json()[
        "followthrough"
    ]["followthrough_revision_id"]
    with connect() as conn:
        before = _followthrough_count(conn)

    results = _race(revision_id, decision_id, head_id, ("followed", "not_followed"))

    assert sorted(outcome for outcome, _ in results) == ["conflict", "saved"]
    with connect() as conn:
        assert _followthrough_count(conn) == before + 1
        assert conn.execute(
            f"SELECT COUNT(*) FROM {FOLLOWTHROUGH_TABLE} "
            "WHERE supersedes_followthrough_revision_id = ?",
            (head_id,),
        ).fetchone()[0] == 1


def test_no_update_delete_or_apply_route_exists_for_followthrough():
    revision_id, _ = _closed()
    headers = auth_headers()

    for method in ("PUT", "PATCH", "DELETE"):
        assert client.request(method, _url(revision_id), headers=headers).status_code == 405, method

    # Follow-through never becomes a way to apply the recommendation.
    for path in ("apply", "action", "actions", "outcome", "outcomes", "evaluation"):
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            url = f"{_url(revision_id)}/{path}"
            assert client.request(method, url, headers=headers).status_code in (404, 405), url
