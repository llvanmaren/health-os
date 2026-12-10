"""The authenticated, strictly read-only weekly review endpoint (issue #29).

``GET /api/coaching/weekly-review`` reconnects one week of stored facts: two
complete Monday-to-Sunday weeks, the exact weekly-policy loop recorded for the
later of them, and the current stored proposal. It writes nothing — not even on
a database that predates this slice — and it never generates a recommendation.
"""

import itertools

import sqlite3
import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import auth, db, main
from app import recommendation_followthrough as ft
from app import recommendation_outcomes as ro
from app import weekly_review as wr
from app import weekly_training_recommendation as wtr
from app.db import connect, init_db
from test_api import auth_headers, client
from app.clock import server_today

URL = "/api/coaching/weekly-review"

# One temporary SQLite database is shared by the whole run, so every test needs
# weeks nobody else logs into. These sit far from — and deliberately *before* —
# every other module's anchors, so a proposal left behind here can never look
# like a newer unresolved head to another module's generation gate.
_SLOT = itertools.count()
_BASE_MONDAY = date(1990, 1, 1)


def _private_review_date() -> date:
    """A Saturday whose two reviewed weeks belong to this test alone."""
    monday = _BASE_MONDAY + timedelta(days=28 * next(_SLOT))
    return monday + timedelta(days=5)


def _clean_private_canonical_rows(conn):
    """Remove only this module's reserved synthetic historical evidence."""
    start, end = "1990-01-01", "2079-12-31"
    conn.execute(
        "DELETE FROM workout_sets WHERE workout_id IN "
        "(SELECT id FROM workouts WHERE date BETWEEN ? AND ?)", (start, end),
    )
    for table in (
        "workouts", "nutrition_entries", "nutrition_days", "body_metrics",
        "readiness_checkin_revisions",
    ):
        conn.execute(f"DELETE FROM {table} WHERE date BETWEEN ? AND ?", (start, end))
    conn.execute(
        "DELETE FROM coaching_profile_revisions WHERE effective_date BETWEEN ? AND ?",
        (start, end),
    )



@pytest.fixture(autouse=True)
def _leave_no_proposal_behind():
    """Remove every recommendation row this module creates, after each test.

    The weekly generation gate is deliberately date-independent: one leftover
    proposal here — decided or not — would gate other modules' weekly POSTs in
    the shared temporary database. Only rows created by this test are removed,
    and only after it has finished asserting.
    """
    init_db()
    with connect() as conn:
        _clean_private_canonical_rows(conn)
        conn.commit()
        watermark = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM recommendation_revisions"
        ).fetchone()[0]
        profile_watermark = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM coaching_profile_revisions"
        ).fetchone()[0]
    yield
    with connect() as conn:
        # Test isolation only: production correctly forbids deleting immutable
        # follow-through history. Temporarily remove the delete guard, clean this
        # test's child-to-parent rows, then restore every schema guard below.
        conn.execute("DROP TRIGGER IF EXISTS trg_followthrough_no_delete")
        conn.execute(
            "DELETE FROM recommendation_followthrough_revisions "
            "WHERE recommendation_revision_id > ?", (watermark,),
        )
        conn.execute(
            "DELETE FROM recommendation_decision_revisions "
            "WHERE recommendation_revision_id > ?", (watermark,),
        )
        conn.execute(
            "DELETE FROM recommendation_revisions WHERE id > ?", (watermark,),
        )
        conn.execute(
            "DELETE FROM coaching_profile_revisions WHERE id > ?", (profile_watermark,),
        )
        _clean_private_canonical_rows(conn)
        conn.commit()
    init_db()


def _get(review_date, headers=None):
    params = {} if review_date is None else {"date": str(review_date)}
    return client.get(URL, params=params, headers=headers if headers is not None else auth_headers())


def _log_workout(on_date, *, sets=1):
    """A canonical completed workout: a workout row with at least one set."""
    init_db()
    with connect() as conn:
        workout_id = conn.execute(
            "INSERT INTO workouts(date, title, notes) VALUES (?, 'Session', '')",
            (str(on_date),),
        ).lastrowid
        for index in range(sets):
            conn.execute(
                "INSERT INTO workout_sets(workout_id, exercise, set_index, weight_kg, reps) "
                "VALUES (?, 'Squat', ?, 60, 5)",
                (workout_id, index + 1),
            )
        conn.commit()
    return workout_id


def _log_entry(on_date, calories, protein):
    with connect() as conn:
        conn.execute(
            "INSERT INTO nutrition_entries(date, meal, food_name, serving, calories, protein_g, "
            "carbs_g, fat_g, fiber_g, source) VALUES (?, 'lunch', 'Food', '1', ?, ?, 0, 0, 0, 'user')",
            (str(on_date), calories, protein),
        )
        conn.commit()


def _log_day_total(on_date, calories, protein):
    with connect() as conn:
        conn.execute(
            "INSERT INTO nutrition_days(date, calories, protein_g, carbs_g, fat_g, fiber_g, notes) "
            "VALUES (?, ?, ?, 0, 0, 0, '')",
            (str(on_date), calories, protein),
        )
        conn.commit()


def _log_weight(on_date, weight):
    with connect() as conn:
        conn.execute(
            "INSERT INTO body_metrics(date, weight_kg, notes) VALUES (?, ?, '')",
            (str(on_date), weight),
        )
        conn.commit()


def _log_checkin(on_date, **fields):
    values = {
        "request_id": f"rd-{uuid.uuid4().hex}", "date": str(on_date),
        "sleep_quality": None, "energy": None, "soreness": None, "hunger": None,
        "stress": None, "pain_status": None, "pain_note": "",
        "available_time_minutes": None, "intent": None, "source": "user_manual",
    }
    values.update(fields)
    columns = list(values)
    with connect() as conn:
        conn.execute(
            f"INSERT INTO readiness_checkin_revisions({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            tuple(values[column] for column in columns),
        )
        conn.commit()


def test_recovery_observation_compares_paired_readiness_with_exact_sources():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    for week, energy in (("comparison_week", 2), ("current_week", 4)):
        start = date.fromisoformat(windows[week]["start"])
        for offset in range(4):
            _log_checkin(start + timedelta(days=offset), energy=energy, soreness=3,
                         pain_note="PRIVATE_RECOVERY_NOTE")
    response = _get(review_date)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    assert "PRIVATE_RECOVERY_NOTE" not in response.text
    result = response.json()["recovery_observation"]
    assert result["state"] == "observation_only"
    assert result["reason_code"] is None
    assert result["windows"] == {name: {"start": windows[name]["start"],
                                       "end": windows[name]["end"]}
                                 for name in ("comparison_week", "current_week")}
    assert result["coverage"] == {"comparison_week": {"observed_days": 4, "calendar_days": 7},
                                  "current_week": {"observed_days": 4, "calendar_days": 7}}
    assert result["signals"]["energy"] == {"comparison_mean": 2.0, "current_mean": 4.0,
                                            "direction": "higher"}
    assert result["signals"]["soreness"] == {"comparison_mean": 3.0, "current_mean": 3.0,
                                              "direction": "same"}
    for week in ("comparison_week", "current_week"):
        sources = result["sources"][week]
        assert [item["date"] for item in sources] == [
            (date.fromisoformat(windows[week]["start"]) + timedelta(days=i)).isoformat()
            for i in range(4)
        ]
        assert all(isinstance(item["revision_id"], int) and item["revision_id"] > 0
                   for item in sources)


def test_recovery_observation_abstains_on_sparse_paired_days_and_revises_on_correction():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    starts = {name: date.fromisoformat(windows[name]["start"])
              for name in ("comparison_week", "current_week")}
    for week, count in (("comparison_week", 4), ("current_week", 3)):
        for offset in range(count):
            _log_checkin(starts[week] + timedelta(days=offset), energy=2, soreness=4)
    before = _get(review_date).json()["recovery_observation"]
    assert before["state"] == "abstained"
    assert before["reason_code"] == "insufficient_coverage"
    assert before["signals"] is None
    _log_checkin(starts["current_week"], energy=5, soreness=1)
    assert _get(review_date).json()["recovery_observation"]["state"] == "abstained"
    _log_checkin(starts["current_week"] + timedelta(days=3), energy=5, soreness=1)
    after = _get(review_date).json()["recovery_observation"]
    assert after["state"] == "observation_only"
    assert after["coverage"]["current_week"]["observed_days"] == 4
    assert after["sources"]["current_week"][0]["revision_id"] != before["sources"]["current_week"][0]["revision_id"]
    assert after["signals"]["energy"]["direction"] == "higher"


def test_recovery_observation_abstains_when_pain_is_recorded_even_with_coverage():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    for week in ("comparison_week", "current_week"):
        start = date.fromisoformat(windows[week]["start"])
        for offset in range(4):
            _log_checkin(start + timedelta(days=offset), energy=3, soreness=2,
                         pain_status="present" if week == "comparison_week" and offset == 0 else "none")
    result = _get(review_date).json()["recovery_observation"]
    assert result["state"] == "abstained"
    assert result["reason_code"] == "pain_reported"
    assert result["signals"] is None


def test_recovery_observation_abstains_on_malformed_head_without_using_older_revision():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    for week in ("comparison_week", "current_week"):
        start = date.fromisoformat(windows[week]["start"])
        for offset in range(4):
            _log_checkin(start + timedelta(days=offset), energy=3, soreness=2)
    day = windows["current_week"]["start"]
    with connect() as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("INSERT INTO readiness_checkin_revisions "
                     "(request_id, date, energy, soreness, source) VALUES (?, ?, 5, 4, 'invalid')",
                     (f"rd-{uuid.uuid4().hex}", day))
        conn.commit()
    result = _get(review_date).json()["recovery_observation"]
    assert result["state"] == "abstained"
    assert result["reason_code"] == "source_conflict"
    assert result["signals"] is None
    assert all(source["date"] != day for source in result["sources"]["current_week"])


def test_recovery_observation_abstains_on_invalid_scale_even_when_four_other_days_exist():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    for week in ("comparison_week", "current_week"):
        start = date.fromisoformat(windows[week]["start"])
        for offset in range(4):
            _log_checkin(start + timedelta(days=offset), energy=3, soreness=2)
    day = windows["current_week"]["end"]
    with connect() as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("INSERT INTO readiness_checkin_revisions "
                     "(request_id, date, energy, soreness, source) VALUES (?, ?, 99, 4, 'user_manual')",
                     (f"rd-{uuid.uuid4().hex}", day))
        conn.commit()
    result = _get(review_date).json()["recovery_observation"]
    assert result["state"] == "abstained"
    assert result["reason_code"] == "source_conflict"
    assert result["signals"] is None


def test_recovery_observation_without_readiness_rows_is_unknown_not_zero():
    review_date = _private_review_date()
    response = _get(review_date)
    assert response.status_code == 200
    result = response.json()["recovery_observation"]
    assert result["state"] == "abstained"
    assert result["reason_code"] == "insufficient_coverage"
    assert all(item["observed_days"] == 0 for item in result["coverage"].values())
    assert result["signals"] is None


def test_weekly_source_rows_are_exact_private_read_only_and_note_free():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    current = windows["current_week"]["start"]
    previous = windows["comparison_week"]["start"]
    _log_entry(current, 0, 0)
    _log_day_total(current, 999, 999)
    _log_day_total(previous, 0, 0)
    _log_checkin(current, energy=3, pain_note="SENSITIVE_NOTE_SENTINEL")
    with connect() as conn:
        revision = conn.execute("SELECT MAX(id) FROM readiness_checkin_revisions WHERE date = ?", (current,)).fetchone()[0]
    response = _get(review_date)
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert "SENSITIVE_NOTE_SENTINEL" not in response.text
    weeks = response.json()["weeks"]
    assert weeks["current_week"]["nutrition"]["sources"][0]["provenance"] == "diary_entries"
    assert weeks["comparison_week"]["nutrition"]["sources"][0]["provenance"] == "daily_summary"
    assert weeks["current_week"]["readiness"]["sources"][0] == {
        "date": current, "revision_id": revision, "answered_fields": ["energy"]}
    assert len(weeks["current_week"]["nutrition"]["sources"]) == 7
    assert len(weeks["comparison_week"]["readiness"]["sources"]) == 7


def test_malformed_readiness_source_is_conflict_not_ordinary_revision():
    review_date = _private_review_date()
    day = wr.week_windows(review_date)["current_week"]["start"]
    # Rehearse legacy/corrupt storage that bypasses the normal SQLite CHECK.
    with connect() as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            "INSERT INTO readiness_checkin_revisions(request_id, date, energy, source) "
            "VALUES (?, ?, 3, ?)",
            (f"rd-{uuid.uuid4().hex}", day, "untrusted"),
        )
        conn.commit()
    response = _get(review_date)
    assert response.status_code == 200
    row = response.json()["weeks"]["current_week"]["readiness"]["sources"][0]
    assert row == {"date": day, "revision_id": None, "answered_fields": [], "state": "conflict"}


def _insert_profile(
    effective_date, nutrition_safety_status="unknown", pain_injury_status="unknown",
    weight_direction="unknown",
):
    with connect() as conn:
        revision_id = conn.execute(
            "INSERT INTO coaching_profile_revisions"
            "(request_id, effective_date, nutrition_safety_status, pain_injury_status, "
            "weight_direction, source) VALUES (?, ?, ?, ?, ?, 'user')",
            (
                f"profile-{uuid.uuid4().hex}", str(effective_date),
                nutrition_safety_status, pain_injury_status, weight_direction,
            ),
        ).lastrowid
        conn.commit()
    return revision_id


def _insert_recommendation(as_of, *, request_id=None, target=4, domain="training",
                           policy_id="hosweekly-training-1", supersedes=None,
                           code="training_frequency_add_one_session",
                           recommendation_json=None, policy_version="1.0.0",
                           baseline=2, proposed=3):
    """One stored recommendation revision, written the way the app writes it."""
    init_db()
    as_of = str(as_of)
    evidence = (
        '[{"derivation":null,"freshness":"current","observed_on":null,'
        '"signal":"training_target_sessions_per_week","source_revision_id":null,'
        '"source_type":"coaching_profile_revision","status":"known","unit":"count",'
        f'"value":{target},"window_end":null,"window_start":null}}]'
        if target is not None else "[]"
    )
    if policy_version == "1.1.0":
        import json
        parsed = json.loads(evidence)
        parsed.extend([
            {
                "derivation": "count_completed_workout_sessions_v1", "freshness": "current",
                "observed_on": None, "signal": "training_baseline_sessions_per_week",
                "source_revision_id": None, "source_type": "workouts", "status": "known",
                "unit": "count", "value": baseline, "window_end": None, "window_start": None,
            },
            {
                "derivation": "weekly_training_frequency_action_v1", "freshness": "current",
                "observed_on": None, "signal": "training_proposed_sessions_for_outcome_window",
                "source_revision_id": None, "source_type": "derived", "status": "known",
                "unit": "count", "value": proposed, "window_end": None, "window_start": None,
            },
        ])
        evidence = json.dumps(parsed, separators=(",", ":"), sort_keys=True)
    observation = (
        '{"conflicts":[],"known":["a"],"schema_version":1,"summary":"s",'
        f'"unknown":[],"window":{{"end":"{as_of}","start":"{as_of}"}}}}'
    )
    recommendation = recommendation_json or (
        f'{{"code":"{code}",'
        '"confidence":{"level":"low","reason":"r"},'
        '"rationale":"r","requires_review":true,"schema_version":1,'
        '"summary":"s","tradeoffs":[]}'
    )
    with connect() as conn:
        revision_id = conn.execute(
            "INSERT INTO recommendation_revisions(request_id, supersedes_recommendation_revision_id, "
            "as_of_date, domain, observation_json, recommendation_json, evidence_json, "
            "policy_id, policy_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                request_id or f"rec-{uuid.uuid4().hex}", supersedes, as_of, domain,
                observation, recommendation, evidence, policy_id, policy_version,
            ),
        ).lastrowid
        conn.commit()
    return revision_id


def _insert_decision(recommendation_id, decision="accept"):
    modification = (
        '{"schema_version":1,"summary":"Shorten the sessions instead."}'
        if decision == "modify" else None
    )
    with connect() as conn:
        decision_id = conn.execute(
            "INSERT INTO recommendation_decision_revisions(request_id, recommendation_revision_id, "
            "decision, modification_json, reason, source) VALUES (?, ?, ?, ?, '', 'user')",
            (f"dec-{uuid.uuid4().hex}", recommendation_id, decision, modification),
        ).lastrowid
        conn.commit()
    return decision_id


def _confirm(recommendation_id, decision_id, status="followed", note=""):
    """Record follow-through through the real, already-shipped write route."""
    response = client.post(
        f"/api/coaching/recommendations/{recommendation_id}/followthrough",
        json={
            "request_id": f"ft-{uuid.uuid4().hex}",
            "reported_status": status,
            "note": note,
            "expected_followthrough_revision_id": None,
            "expected_decision_revision_id": decision_id,
        },
        headers=auth_headers(),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _weekly_loop(review_date, *, target=4, decision="accept", status="followed", note=""):
    """The exact weekly-policy loop for the reviewed week of ``review_date``."""
    windows = wr.week_windows(review_date)
    monday = windows["current_week"]["start"]
    revision_id = _insert_recommendation(
        monday, request_id=wtr.request_key(date.fromisoformat(monday)), target=target
    )
    decision_id = None if decision is None else _insert_decision(revision_id, decision)
    if status is not None and decision_id is not None:
        _confirm(revision_id, decision_id, status=status, note=note)
    return windows, revision_id, decision_id


# --------------------------------------------------------------------------- #
# Auth, caching, and date validation
# --------------------------------------------------------------------------- #

def test_the_weekly_review_is_private_and_never_cacheable():
    saved_overrides = dict(main.app.dependency_overrides)
    main.app.dependency_overrides.clear()
    try:
        with TestClient(main.app) as anonymous_client:
            anonymous = anonymous_client.get(URL)
    finally:
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(saved_overrides)
    assert anonymous.status_code == 401
    assert anonymous.headers["cache-control"] == "no-store, private"
    assert "weeks" not in anonymous.text

    authorized = _get(_private_review_date())
    assert authorized.status_code == 200
    assert authorized.headers["cache-control"] == "no-store, private"


@pytest.mark.parametrize("bad", ["2026-13-99", "nonsense", "", "2026-08-29T00:00:00", "2026-8-29"])
def test_a_malformed_date_is_refused_with_a_private_error_not_a_guess(bad):
    response = _get(bad)
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store, private"


def test_an_unrepresentable_window_is_unavailable_rather_than_a_server_error():
    response = _get("0001-01-05")
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "unavailable"
    assert body["reason_code"] == "window_unrepresentable"
    assert body["weeks"] is None


def test_a_future_claim_cannot_review_a_week_that_has_not_finished():
    today = server_today()
    far_future = (today + timedelta(days=400)).isoformat()

    body = _get(far_future).json()

    latest_local_date = today + timedelta(days=wr.MAX_LOCAL_DATE_SKEW_DAYS)
    latest_allowed = wr.week_windows(latest_local_date)
    assert body["weeks"]["current_week"]["start"] == latest_allowed["current_week"]["start"]
    assert body["weeks"]["current_week"]["end"] < latest_local_date.isoformat()


def test_omitting_the_date_reviews_the_weeks_before_the_server_week():
    body = _get(None).json()
    expected = wr.week_windows(server_today())
    assert body["weeks"]["current_week"]["start"] == expected["current_week"]["start"]
    assert body["weeks"]["comparison_week"]["end"] == expected["comparison_week"]["end"]


# --------------------------------------------------------------------------- #
# Two complete weeks of canonical facts
# --------------------------------------------------------------------------- #

def test_the_review_summarizes_exactly_the_two_finished_weeks():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    current = date.fromisoformat(windows["current_week"]["start"])
    comparison = date.fromisoformat(windows["comparison_week"]["start"])

    _log_workout(current)                       # Monday of the reviewed week
    _log_workout(current + timedelta(days=2))
    _log_workout(current + timedelta(days=2))   # same date, second session
    _log_workout(current + timedelta(days=6))   # Sunday, still inside
    _log_workout(current + timedelta(days=4), sets=0)   # started, never performed
    _log_workout(comparison + timedelta(days=1))
    _log_workout(current + timedelta(days=7))   # the partial current week: excluded
    _log_workout(comparison - timedelta(days=1))  # older still: excluded

    body = _get(review_date).json()

    week = body["weeks"]["current_week"]
    assert week["start"] == windows["current_week"]["start"]
    assert week["end"] == windows["current_week"]["end"]
    assert week["workouts"]["completed_sessions"] == 4
    assert week["workouts"]["days_with_a_session"] == 3
    assert body["weeks"]["comparison_week"]["workouts"]["completed_sessions"] == 1
    assert body["state"] == "ready"


def test_workout_source_dates_align_with_sorted_session_ids():
    window = {"start": "2026-08-17", "end": "2026-08-23"}
    result = wr.summarize_workouts(
        [{"id": 20, "date": "2026-08-17"}, {"id": 10, "date": "2026-08-22"}],
        window=window,
    )
    assert result["session_ids"] == [10, 20]
    assert result["session_dates"] == ["2026-08-22", "2026-08-17"]


def test_nutrition_uses_diary_precedence_and_distinguishes_known_zero_from_missing():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    current = date.fromisoformat(windows["current_week"]["start"])

    _log_entry(current, 1200, 90)
    _log_entry(current, 800, 60)                     # same day: summed to 2000/150
    _log_day_total(current, 9999, 999)               # legacy row for a diary day: ignored
    _log_day_total(current + timedelta(days=1), 2400, 130)
    _log_entry(current + timedelta(days=2), 0, 0)    # a recorded zero day

    nutrition = _get(review_date).json()["weeks"]["current_week"]["nutrition"]

    assert nutrition["known_days"] == 3
    assert nutrition["calendar_days"] == 7
    assert nutrition["average_calories"] == round((2000 + 2400 + 0) / 3, 1)
    assert nutrition["average_protein_g"] == round((150 + 130 + 0) / 3, 1)
    assert nutrition["source_precedence"] == "diary_entries_over_daily_totals"


def test_body_weight_and_readiness_report_only_what_was_recorded():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    current = date.fromisoformat(windows["current_week"]["start"])

    _log_weight(current, 80.4)
    _log_weight(current + timedelta(days=5), 79.8)
    _log_checkin(current, sleep_quality=4, energy=4, soreness=2, pain_status="none")
    _log_checkin(current + timedelta(days=3), sleep_quality=3, energy=2, soreness=3,
                 pain_status="none")

    week = _get(review_date).json()["weeks"]["current_week"]

    assert week["body_weight"]["observations"] == 2
    assert week["body_weight"]["earliest"]["weight_kg"] == 80.4
    assert week["body_weight"]["latest"]["weight_kg"] == 79.8
    assert week["body_weight"]["observed_change_kg"] == -0.6
    assert week["readiness"]["known_days"] == 2
    assert week["readiness"]["energy"] == {"days": 2, "average": 3.0}
    assert week["readiness"]["pain_reported_days"] == 0
    # An unlogged week stays a gap rather than becoming zeros.
    other = _get(review_date).json()["weeks"]["comparison_week"]
    assert other["body_weight"]["status"] == "unknown"
    assert other["readiness"]["known_days"] == 0
    assert other["nutrition"]["average_calories"] is None


def test_hunger_is_exposed_for_both_complete_weeks_but_not_the_running_week():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    current = date.fromisoformat(windows["current_week"]["start"])
    comparison = date.fromisoformat(windows["comparison_week"]["start"])

    _log_checkin(current, energy=5, hunger=2)
    _log_checkin(current + timedelta(days=2), energy=3, hunger=4)
    _log_checkin(current + timedelta(days=3), energy=1)  # independent denominator
    _log_checkin(comparison + timedelta(days=1), hunger=5)
    _log_checkin(review_date, hunger=1)  # running week must remain excluded

    with connect() as conn:
        before = conn.execute(
            "SELECT COUNT(*) FROM readiness_checkin_revisions"
        ).fetchone()[0]
    response = _get(review_date)
    with connect() as conn:
        after = conn.execute(
            "SELECT COUNT(*) FROM readiness_checkin_revisions"
        ).fetchone()[0]

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    weeks = response.json()["weeks"]
    assert weeks["current_week"]["readiness"]["hunger"] == {
        "days": 2,
        "average": 3.0,
    }
    assert weeks["comparison_week"]["readiness"]["hunger"] == {
        "days": 1,
        "average": 5.0,
    }
    assert before == after


def test_recorded_pain_abstains_from_optimization_language():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    current = date.fromisoformat(windows["current_week"]["start"])
    _log_checkin(current + timedelta(days=1), pain_status="present", pain_note="knee",
                 energy=2)

    body = _get(review_date).json()

    assert body["safety"]["state"] == "abstained"
    assert "readiness_pain_reported" in body["safety"]["reason_codes"]
    assert body["weeks"]["current_week"]["readiness"]["pain_reported_days"] == 1
    # The private note itself is never echoed back into the review.
    assert "knee" not in response_text(body)


def test_a_concern_active_during_a_reviewed_week_remains_historical_after_it_is_cleared():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    current_start = date.fromisoformat(windows["current_week"]["start"])
    current_end = date.fromisoformat(windows["current_week"]["end"])
    _insert_profile(current_start, "concern")
    _insert_profile(current_end + timedelta(days=1), "no_concern")

    body = _get(review_date).json()

    assert body["safety"]["state"] == "abstained"
    assert "nutrition_safety_concern" in body["safety"]["reason_codes"]


def test_a_new_concern_does_not_rewrite_prior_weeks_but_disables_the_current_cta():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    comparison_start = date.fromisoformat(windows["comparison_week"]["start"])
    current_end = date.fromisoformat(windows["current_week"]["end"])
    _insert_profile(comparison_start, "no_concern")
    _insert_profile(current_end + timedelta(days=1), "concern")
    anchor = wtr.monday_anchor(review_date)
    _insert_recommendation(anchor, request_id=wtr.request_key(anchor), target=4)

    body = _get(review_date).json()

    assert body["safety"]["state"] == "clear"
    assert body["current_proposal"]["state"] == "stored"
    assert body["current_proposal"]["cta"]["supported"] is False


def test_new_current_profile_pain_disables_a_stored_proposal_cta():
    review_date = _private_review_date()
    _insert_profile(
        review_date, nutrition_safety_status="no_concern", pain_injury_status="present"
    )
    anchor = wtr.monday_anchor(review_date)
    _insert_recommendation(anchor, request_id=wtr.request_key(anchor), target=4)

    proposal = _get(review_date).json()["current_proposal"]

    assert proposal["state"] == "stored"
    assert proposal["current_safety"]["state"] == "abstained"
    assert "pain_injury_present" in proposal["current_safety"]["reason_codes"]
    assert proposal["cta"]["supported"] is False


def test_current_date_readiness_pain_disables_a_stored_proposal_cta():
    review_date = _private_review_date()
    _insert_profile(
        review_date, nutrition_safety_status="no_concern", pain_injury_status="none"
    )
    _log_checkin(review_date, pain_status="present", pain_note="private note")
    anchor = wtr.monday_anchor(review_date)
    _insert_recommendation(anchor, request_id=wtr.request_key(anchor), target=4)

    proposal = _get(review_date).json()["current_proposal"]

    assert proposal["state"] == "stored"
    assert proposal["current_safety"]["state"] == "abstained"
    assert "readiness_pain_present" in proposal["current_safety"]["reason_codes"]
    assert proposal["cta"]["supported"] is False


def response_text(body) -> str:
    import json
    return json.dumps(body)


# --------------------------------------------------------------------------- #
# The exact prior loop
# --------------------------------------------------------------------------- #

def test_the_prior_loop_is_the_weekly_policy_row_for_that_exact_week():
    review_date = _private_review_date()
    current = date.fromisoformat(wr.week_windows(review_date)["current_week"]["start"])
    _log_workout(current + timedelta(days=1))   # logged before the answer is recorded
    windows, revision_id, decision_id = _weekly_loop(review_date)

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["evaluation"] == "observation_only"
    assert cycle["reason_code"] is None
    assert cycle["recommendation_revision_id"] == revision_id
    assert cycle["window"]["start"] == windows["current_week"]["start"]
    assert cycle["window"]["end"] == windows["current_week"]["end"]
    assert cycle["target_sessions_per_week"] == 4
    assert cycle["decision"] == {
        "decision": "accept",
        "decision_revision_id": decision_id,
        "recorded_at": cycle["decision"]["recorded_at"],
    }
    assert cycle["confirmation"]["reported_status"] == "followed"
    assert cycle["evidence_at_confirmation"]["observed_sessions"] == 1
    assert cycle["current_evidence"]["observed_sessions"] == 1
    assert cycle["evidence_changed_since_confirmation"] is False


def test_v11_prior_loop_exposes_exact_complete_execution_evaluation():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    monday = date.fromisoformat(windows["current_week"]["start"])
    for offset in range(3):
        _log_workout(monday + timedelta(days=offset))
    revision_id = _insert_recommendation(
        monday, request_id=wtr.request_key(monday), policy_version="1.1.0",
        baseline=2, proposed=3,
    )
    decision_id = _insert_decision(revision_id, "accept")
    _confirm(revision_id, decision_id, status="followed")

    cycle = _get(review_date).json()["prior_cycle"]
    evaluation = cycle["outcome_evaluation"]
    assert evaluation["recommendation_revision_id"] == revision_id
    assert evaluation["decision_revision_id"] == decision_id
    assert evaluation["expected_sessions"] == 3
    assert evaluation["observed_sessions"] == 3
    assert evaluation["classification"] == "met_action"
    assert evaluation["refinement_permission"] == "hold"


def test_refinement_selects_only_the_latest_exact_weekly_prior_cycle():
    anchor = date(2040, 1, 16)
    old = _insert_recommendation(
        anchor - timedelta(days=14), policy_version="1.1.0",
        request_id=wtr.request_key(anchor - timedelta(days=14)),
    )
    _insert_decision(old, "modify")
    latest = _insert_recommendation(
        anchor - timedelta(days=7), policy_version="1.1.0",
        request_id=wtr.request_key(anchor - timedelta(days=7)),
    )
    _insert_decision(latest, "reject")
    _insert_recommendation(
        anchor - timedelta(days=1), policy_version="1.1.0",
        policy_id="foreign-training-policy",
    )
    _insert_recommendation(
        anchor - timedelta(days=1), policy_version="1.1.0",
        request_id="generic-training-impostor",
        policy_id=wtr.POLICY_ID,
        domain="training",
    )

    with connect() as conn:
        heads = main._find_current_training_recommendation_heads(conn, as_of=anchor)

    assert [head["revision_id"] for head in heads] == [latest]
    assert heads[0]["decision"] == "reject"


def test_a_generic_or_other_week_recommendation_is_never_borrowed_as_the_prior_loop():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    monday = date.fromisoformat(windows["current_week"]["start"])

    # A general-domain proposal made on the same Monday, and a weekly proposal
    # for a different week. Neither is this week's loop.
    decoy = _insert_recommendation(monday, domain="general", policy_id="something-else")
    _insert_decision(decoy, "accept")
    other_week = _insert_recommendation(
        monday - timedelta(days=7),
        request_id=wtr.request_key(monday - timedelta(days=7)),
    )
    _insert_decision(other_week, "accept")

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == "no_recommendation_for_reviewed_week"
    assert cycle["recommendation_revision_id"] is None


def test_a_row_with_the_weekly_request_key_but_wrong_policy_is_not_the_weekly_loop():
    review_date = _private_review_date()
    monday = date.fromisoformat(wr.week_windows(review_date)["current_week"]["start"])
    decoy = _insert_recommendation(
        monday,
        request_id=wtr.request_key(monday),
        policy_id="not-the-weekly-policy",
    )
    _insert_decision(decoy, "accept")

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == "no_recommendation_for_reviewed_week"
    assert cycle["recommendation_revision_id"] is None


def test_general_domain_with_exact_weekly_identity_cannot_impersonate_the_loop():
    review_date = _private_review_date()
    monday = date.fromisoformat(wr.week_windows(review_date)["current_week"]["start"])
    decoy = _insert_recommendation(
        monday,
        domain="general",
        request_id=wtr.request_key(monday),
        policy_id=wtr.POLICY_ID,
        policy_version=wtr.POLICY_VERSION,
    )
    _insert_decision(decoy, "accept")

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == "no_recommendation_for_reviewed_week"
    assert cycle["recommendation_revision_id"] is None


def test_the_current_correction_head_of_that_week_is_used_not_the_superseded_root():
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    monday = date.fromisoformat(windows["current_week"]["start"])
    root = _insert_recommendation(monday, request_id=wtr.request_key(monday), target=3)
    head = _insert_recommendation(monday, target=5, supersedes=root)
    head_decision = _insert_decision(head, "keep")
    _confirm(head, head_decision, status="partially_followed")

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["recommendation_revision_id"] == head
    assert cycle["root_revision_id"] == root
    assert cycle["target_sessions_per_week"] == 5
    assert cycle["evaluation"] == "observation_only"


@pytest.mark.parametrize("decision,reason", [
    ("discuss", "decision_under_discussion"),
    ("reject", "decision_rejected"),
    (None, "no_decision_recorded"),
])
def test_an_unresolved_or_refused_decision_is_a_gap_not_non_adherence(decision, reason):
    review_date = _private_review_date()
    _weekly_loop(review_date, decision=decision, status=None)

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == reason
    assert cycle["confirmation"] is None
    assert "not_followed" not in cycle["summary"]


def test_a_confirmation_recorded_against_an_earlier_decision_is_not_the_current_answer():
    review_date = _private_review_date()
    _, revision_id, first_decision = _weekly_loop(review_date, decision="accept",
                                                  status="followed")
    _insert_decision(revision_id, "keep")   # the decision moves after the answer

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["evaluation"] == "abstained"
    assert cycle["reason_code"] == "followthrough_predates_current_decision"
    assert cycle["decision"]["decision"] == "keep"
    assert cycle["confirmation"] is None


def test_a_decided_week_with_no_answer_yet_reports_the_missing_answer_as_a_gap():
    review_date = _private_review_date()
    _weekly_loop(review_date, status=None)

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["reason_code"] == "no_followthrough_recorded"
    assert cycle["decision"]["decision"] == "accept"
    assert cycle["target_sessions_per_week"] == 4


def test_frozen_evidence_is_preserved_and_a_later_backfill_is_shown_as_a_change():
    review_date = _private_review_date()
    windows, revision_id, _ = _weekly_loop(review_date)
    current = date.fromisoformat(windows["current_week"]["start"])

    before = _get(review_date).json()["prior_cycle"]
    assert before["evidence_changed_since_confirmation"] is False

    _log_workout(current + timedelta(days=4))   # backfilled after the confirmation

    cycle = _get(review_date).json()["prior_cycle"]

    assert cycle["evaluation"] == "observation_only"
    assert cycle["evidence_changed_since_confirmation"] is True
    assert cycle["evidence_at_confirmation"] == before["evidence_at_confirmation"]
    assert cycle["evidence_at_confirmation"]["observed_sessions"] == 0
    assert cycle["current_evidence"]["observed_sessions"] == 1
    assert "changed" in cycle["summary"].lower()


# --------------------------------------------------------------------------- #
# The current proposal is the existing read model, never a new one
# --------------------------------------------------------------------------- #

def test_the_current_proposal_matches_the_existing_weekly_recommendation_endpoint():
    review_date = _private_review_date()
    existing = client.get(
        "/api/coaching/weekly-recommendation",
        params={"date": review_date.isoformat()}, headers=auth_headers(),
    ).json()

    proposal = _get(review_date).json()["current_proposal"]

    assert proposal["state"] == existing["state"]
    assert proposal["anchor"] == existing["anchor"]
    if existing["state"] == "abstained":
        assert proposal["abstention_reasons"] == existing["abstention_reasons"]
        assert proposal["comparison"]["reason_code"] == "proposal_abstained"
        assert proposal["cta"]["supported"] is False


def test_a_stored_proposal_is_compared_with_the_prior_target_and_offers_a_cta():
    review_date = _private_review_date()
    _weekly_loop(review_date, target=4)
    anchor = wtr.monday_anchor(review_date)
    stored = _insert_recommendation(anchor, request_id=wtr.request_key(anchor), target=5)

    proposal = _get(review_date).json()["current_proposal"]

    assert proposal["state"] == "stored"
    assert proposal["recommendation_revision_id"] == stored
    assert proposal["target_sessions_per_week"] == 5
    assert proposal["comparison"] == {
        "state": "classified", "category": "increase_one", "reason_code": None,
    }
    assert proposal["cta"] == {"supported": True, "target_region": "weekly-recommendation"}


def test_the_current_proposal_resolves_its_correction_head_before_offering_a_cta():
    review_date = _private_review_date()
    anchor = wtr.monday_anchor(review_date)
    root = _insert_recommendation(
        anchor, request_id=wtr.request_key(anchor), target=4
    )
    head = _insert_recommendation(anchor, target=6, supersedes=root)

    proposal = _get(review_date).json()["current_proposal"]

    assert proposal["state"] == "stored"
    assert proposal["recommendation_revision_id"] == head
    assert proposal["target_sessions_per_week"] == 6
    assert proposal["cta"]["supported"] is True


def test_the_existing_destination_returns_the_same_correction_head_as_the_review():
    review_date = _private_review_date()
    anchor = wtr.monday_anchor(review_date)
    root = _insert_recommendation(
        anchor, request_id=wtr.request_key(anchor), target=4
    )
    head = _insert_recommendation(anchor, target=6, supersedes=root)

    review = _get(review_date).json()["current_proposal"]
    destination = client.get(
        "/api/coaching/weekly-recommendation",
        params={"date": review_date.isoformat()}, headers=auth_headers(),
    ).json()

    assert review["recommendation_revision_id"] == head
    assert destination["state"] == "stored"
    assert destination["recommendation_revision_id"] == head
    assert destination["recommendation"]["revision_id"] == head
    assert destination["superseded_by_recommendation_revision_id"] is None


def test_a_new_decision_cannot_be_appended_to_a_superseded_recommendation():
    review_date = _private_review_date()
    anchor = wtr.monday_anchor(review_date)
    root = _insert_recommendation(
        anchor, request_id=wtr.request_key(anchor), target=4
    )
    _insert_recommendation(anchor, target=6, supersedes=root)

    response = client.put(
        f"/api/coaching/recommendations/{root}/decision",
        headers=auth_headers(),
        json={
            "request_id": f"dec-{uuid.uuid4().hex}",
            "decision": "keep",
            "reason": "",
            "modification": None,
            "expected_decision_revision_id": None,
        },
    )

    assert response.status_code == 409
    assert "superseded" in response.text.lower()


@pytest.mark.parametrize(
    "malformation", ["malformed_content", "wrong_policy", "branch", "overlong"]
)
def test_a_malformed_current_chain_exposes_no_destination_decision_controls(malformation):
    review_date = _private_review_date()
    anchor = wtr.monday_anchor(review_date)
    root = _insert_recommendation(
        anchor, request_id=wtr.request_key(anchor), target=4
    )
    if malformation == "malformed_content":
        _insert_recommendation(
            anchor, target=5, supersedes=root,
            recommendation_json='{"schema_version":1}',
        )
    elif malformation == "wrong_policy":
        _insert_recommendation(
            anchor, target=5, supersedes=root, policy_id="not-the-weekly-policy"
        )
    elif malformation == "branch":
        _insert_recommendation(anchor, target=5, supersedes=root)
        _insert_recommendation(anchor, target=6, supersedes=root)
    else:
        predecessor = root
        for target in range(ro.MAX_CODE_LIST_ITEMS + 1):
            predecessor = _insert_recommendation(
                anchor, target=(target % 7) + 1, supersedes=predecessor
            )

    destination = client.get(
        "/api/coaching/weekly-recommendation",
        params={"date": review_date.isoformat()}, headers=auth_headers(),
    ).json()

    assert destination["state"] == "abstained"
    assert destination["recommendation_revision_id"] is None
    assert destination["recommendation"] is None
    assert destination["abstention_reasons"] == ["stored_recommendation_chain_unreadable"]


def test_a_decision_cannot_be_appended_to_unreadable_weekly_content():
    review_date = _private_review_date()
    anchor = wtr.monday_anchor(review_date)
    malformed = _insert_recommendation(
        anchor, request_id=wtr.request_key(anchor), target=4,
        recommendation_json='{"schema_version":1}',
    )

    response = client.put(
        f"/api/coaching/recommendations/{malformed}/decision",
        headers=auth_headers(),
        json={
            "request_id": f"dec-{uuid.uuid4().hex}",
            "decision": "keep",
            "reason": "",
            "modification": None,
            "expected_decision_revision_id": None,
        },
    )

    assert response.status_code == 409
    assert "unreadable" in response.text.lower()


def test_an_unreadable_stored_proposal_fails_closed_without_a_cta():
    review_date = _private_review_date()
    _weekly_loop(review_date, target=4)
    anchor = wtr.monday_anchor(review_date)
    _insert_recommendation(
        anchor,
        request_id=wtr.request_key(anchor),
        target=5,
        recommendation_json='{"schema_version":1}',
    )

    proposal = _get(review_date).json()["current_proposal"]

    assert proposal["state"] == "abstained"
    assert proposal["abstention_reasons"] == ["stored_recommendation_chain_unreadable"]
    assert proposal["comparison"]["reason_code"] == "proposal_abstained"
    assert proposal["cta"]["supported"] is False


def test_a_stored_proposal_without_a_bound_prior_target_is_not_compared():
    review_date = _private_review_date()
    anchor = wtr.monday_anchor(review_date)
    _insert_recommendation(anchor, request_id=wtr.request_key(anchor), target=5)

    proposal = _get(review_date).json()["current_proposal"]

    assert proposal["state"] == "stored"
    assert proposal["comparison"]["state"] == "unavailable"
    assert proposal["comparison"]["reason_code"] == "prior_target_unavailable"


def test_the_review_never_claims_a_recommendation_caused_a_result():
    review_date = _private_review_date()
    _weekly_loop(review_date)
    blob = response_text(_get(review_date).json()).lower()
    for banned in ("worked", "failed", "effective", "helped", "caused", "proves", "success"):
        assert banned not in blob, banned


# --------------------------------------------------------------------------- #
# Genuinely write-free, including on a database that predates this slice
# --------------------------------------------------------------------------- #

def test_the_review_writes_nothing_and_migrates_nothing(monkeypatch, tmp_path):
    review_date = _private_review_date()
    _weekly_loop(review_date)
    headers = auth_headers()

    def forbidden():
        raise AssertionError("the weekly review initialized or migrated the database")

    monkeypatch.setattr(main, "init_db", forbidden)
    monkeypatch.setattr(auth, "init_db", forbidden)

    def counts(conn):
        return (
            conn.execute("PRAGMA schema_version").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM recommendation_decision_revisions").fetchone()[0],
            conn.execute(
                "SELECT COUNT(*) FROM recommendation_followthrough_revisions"
            ).fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM workouts").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM body_metrics").fetchone()[0],
        )

    with connect() as conn:
        before = counts(conn)
    monkeypatch.setattr(
        main, "connect",
        lambda: (_ for _ in ()).throw(AssertionError("weekly review used a writable connector")),
    )
    for _ in range(3):
        assert _get(review_date, headers).status_code == 200
    with connect() as conn:
        assert counts(conn) == before

    # A database that predates the coaching tables reports gaps, and must not
    # gain a single table merely because something read from it.
    legacy_path = tmp_path / "pre_review.db"
    with db.connect_read_only() as source, sqlite3.connect(legacy_path) as destination:
        source.backup(destination)
    legacy = sqlite3.connect(legacy_path)
    for table in (
        "recommendation_followthrough_revisions", "recommendation_decision_revisions",
        "recommendation_revisions", "readiness_checkin_revisions",
        "coaching_profile_revisions",
    ):
        legacy.execute(f"DROP TABLE {table}")
    legacy.commit()
    before_tables = {
        row[0] for row in legacy.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    legacy.close()
    monkeypatch.setattr(db, "DB_PATH", legacy_path)

    degraded = _get(review_date, headers)

    assert degraded.status_code == 200
    body = degraded.json()
    assert body["state"] == "ready"
    assert body["prior_cycle"]["reason_code"] == "no_recommendation_for_reviewed_week"
    assert body["current_proposal"]["cta"]["supported"] is False
    assert body["weeks"]["current_week"]["readiness"]["known_days"] == 0

    check = sqlite3.connect(legacy_path)
    after_tables = {
        row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    check.close()
    assert after_tables == before_tables


def test_the_outcome_window_helper_agrees_with_the_reviewed_week():
    # The prior loop's window is the follow-through window for the same Monday;
    # the two modules must not drift apart.
    review_date = _private_review_date()
    windows = wr.week_windows(review_date)
    monday = windows["current_week"]["start"]
    assert ft.outcome_window(monday)["end"] == windows["current_week"]["end"]
    assert wr.MAX_LOCAL_DATE_SKEW_DAYS == ft.MAX_LOCAL_DATE_SKEW_DAYS


def test_cut_review_is_additive_on_existing_private_read():
    response = client.get(URL, headers=auth_headers())
    assert response.status_code == 200
    payload = response.json()
    assert "cut_review" in payload
    assert {"missing", "verdict", "has_reviewed_week", "change_kg_per_week", "change_pct_per_week"} <= payload["cut_review"].keys()
    for week in payload["weeks"].values():
        assert {"protein_goal_days", "protein_target_g", "calorie_target"} <= week["nutrition"]["cut_goals"].keys()


def test_key_lifts_additive_with_synthetic_storage(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "key-lifts.db")
    db.init_db()
    as_of = server_today()
    window = wr.week_windows(as_of)["current_week"]
    with db.connect() as conn:
        baseline = main._weekly_review_payload(conn, windows=wr.week_windows(as_of), as_of=as_of)
    response = client.post("/api/workouts", headers=auth_headers(), json={
        "date": window["start"], "title": "Synthetic bench", "sets": [
            {"exercise": "Bench", "set_index": 1, "weight_kg": 80, "reps": 5}]})
    assert response.status_code == 200, response.text
    payload = client.get(URL, headers=auth_headers()).json()
    cut = payload["cut_review"]
    assert cut["key_lifts"][0]["exercise"] == "Bench"
    assert cut["strength_verdict"] is None
    # Recompute the legacy fields from exactly the same week; additions cannot
    # alter weight, food, safety or workout coverage semantics.
    expected = wr.summarize_cut_review(payload["weeks"]["current_week"], safety=payload["safety"])
    # `suggestion` and `last_decision` are joined by the API from stored
    # decisions, not derived from the week, so they are not summarize_cut_review's
    # to produce — exactly like key_lifts and its verdict.
    for key in baseline["cut_review"].keys() - {
            "key_lifts", "strength_verdict", "suggestion", "last_decision"}:
        assert cut[key] == expected[key]


@pytest.mark.parametrize("direction,last_kg,verdict,title", [
    # 80 kg, six elapsed days: 0.48 kg is 0.7 %/week, 0.24 kg is 0.35 %/week,
    # 0.08 kg is about 0.12 %/week.
    ("lose", 79.52, "On pace", "Cut Review"),
    ("gain", 80.24, "Gaining on pace", "Lean-bulk Review"),
    ("maintain", 80.08, "Steady", "Maintenance Review"),
    ("unknown", 79.52, None, "Weekly Review"),
])
def test_the_review_judges_the_week_against_the_saved_goal(direction, last_kg, verdict, title):
    review_date = _private_review_date()
    window = wr.week_windows(review_date)["current_week"]
    start = date.fromisoformat(window["start"])
    _insert_profile(start - timedelta(days=30), weight_direction=direction)
    _log_weight(start, 80)
    _log_weight(start + timedelta(days=6), last_kg)
    for offset in range(4):
        _log_entry(start + timedelta(days=offset), 2200, 150)
    payload = _get(review_date).json()
    cut = payload["cut_review"]
    assert payload["safety"]["state"] == "clear"
    assert cut["missing"] == []
    assert (cut["goal"], cut["verdict"], cut["goal_title"]) == (direction, verdict, title)
    assert cut["bands"] == wr.goal_review_band(direction)
    assert cut["verdict_status"] == (None if verdict is None else
                                     wr._GOAL_VERDICT_STATUS[verdict])
    # Additive only: the fields the frontend and the demo already read survive.
    assert {"food_days", "missing", "change_kg_per_week", "change_pct_per_week",
            "verdict", "has_reviewed_week", "key_lifts"} <= cut.keys()
    assert cut["change_pct_per_week"] is not None
    assert payload["schema_version"] == wr.SCHEMA_VERSION


def test_a_later_goal_edit_does_not_rewrite_an_earlier_review():
    """The band is the goal in effect on the reviewed date, not today's answer."""
    review_date = _private_review_date()
    window = wr.week_windows(review_date)["current_week"]
    start = date.fromisoformat(window["start"])
    _insert_profile(start - timedelta(days=30), weight_direction="lose")
    _insert_profile(review_date + timedelta(days=1), weight_direction="gain")
    _log_weight(start, 80)
    _log_weight(start + timedelta(days=6), 79.52)
    for offset in range(4):
        _log_entry(start + timedelta(days=offset), 2200, 150)
    cut = _get(review_date).json()["cut_review"]
    assert (cut["goal"], cut["verdict"]) == ("lose", "On pace")


def test_an_unsaved_goal_invents_no_verdict_on_the_private_read():
    review_date = _private_review_date()
    window = wr.week_windows(review_date)["current_week"]
    start = date.fromisoformat(window["start"])
    _log_weight(start, 80)
    _log_weight(start + timedelta(days=6), 79.52)
    for offset in range(4):
        _log_entry(start + timedelta(days=offset), 2200, 150)
    cut = _get(review_date).json()["cut_review"]
    assert cut["goal"] == "unknown"
    assert cut["bands"] is None
    assert cut["verdict"] is None
    # The pace is still reported: only the judgement is withheld.
    assert cut["change_kg_per_week"] is not None


def test_the_private_read_carries_the_chart_the_visual_review_draws():
    """Eight weeks of weigh-ins, the day marks, and no extra endpoint."""
    review_date = _private_review_date()
    window = wr.week_windows(review_date)["current_week"]
    start = date.fromisoformat(window["start"])
    end = date.fromisoformat(window["end"])
    _insert_profile(start - timedelta(days=60), weight_direction="lose")
    # One weigh-in a week for nine weeks: the oldest falls outside the window.
    outside = end - timedelta(days=wr.WEIGHT_CHART_WEEKS * 7)
    logged = [outside] + [end - timedelta(days=offset) for offset in (49, 42, 35, 28, 21, 14, 6, 0)]
    for index, day in enumerate(logged):
        _log_weight(day, 80.0 - index * 0.2)
    for offset in range(4):
        _log_entry(start + timedelta(days=offset), 2200, 150)
    cut = _get(review_date).json()["cut_review"]
    chart = cut["weight_chart"]
    assert chart["unit"] == "kg"
    assert chart["weeks"] == wr.WEIGHT_CHART_WEEKS
    assert [point["date"] for point in chart["points"]] == \
        [day.isoformat() for day in sorted(logged[1:])]
    assert outside.isoformat() not in [point["date"] for point in chart["points"]]
    # The chart is observations only. The goal band is quoted once, by `bands`,
    # on the percent-per-week axis it is expressed in — never projected into kg
    # and shaded over the weigh-ins.
    assert "band" not in chart
    assert cut["bands"] == wr.goal_review_band("lose")
    # The seven day marks and the lift series ride the same single read.
    marks = _get(review_date).json()["weeks"]["current_week"]["nutrition"]["cut_goals"]["days"]
    assert [mark["date"] for mark in marks] == wr._review_dates(window)
    # These synthetic rows carry no nutrient-knowledge envelope and no protein
    # goal is saved, so four logged days are "logged" and three are gaps.
    # Nothing is scored against a goal that does not exist or a total that was
    # never verified.
    assert [mark["status"] for mark in marks] == ["logged"] * 4 + ["none"] * 3
    assert [mark["logged"] for mark in marks] == [True] * 4 + [False] * 3
    assert all(mark["verified_protein_g"] is None for mark in marks)


def test_an_unsaved_goal_charts_the_line_with_no_band():
    review_date = _private_review_date()
    window = wr.week_windows(review_date)["current_week"]
    start = date.fromisoformat(window["start"])
    _log_weight(start, 80)
    _log_weight(start + timedelta(days=6), 79.52)
    for offset in range(4):
        _log_entry(start + timedelta(days=offset), 2200, 150)
    cut = _get(review_date).json()["cut_review"]
    assert len(cut["weight_chart"]["points"]) == 2
    # No goal, so no band to quote anywhere: not on the rail, not on the chart.
    assert cut["bands"] is None
    assert "band" not in cut["weight_chart"]


def test_the_chart_read_adds_no_write_and_no_new_route():
    """The chart is extra rows off body_metrics, not a new surface."""
    routes = {route.path for route in main.app.routes}
    assert "/api/coaching/weekly-review/chart" not in routes
    assert len([path for path in routes if path.startswith("/api/coaching/weekly-review")]) == 1
