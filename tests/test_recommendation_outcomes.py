"""Immutable recommendation + append-only decision storage contract (issue #29).

A stored recommendation is inert memory, never a command: nothing here may apply
a proposal, mutate a plan, or evaluate an outcome.
"""


import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import auth, db, main
from app import recommendation_outcomes as ro
from app import weekly_training_recommendation as wtr
from app.db import connect, init_db
from app.main import app
from test_api import auth_headers, client

AS_OF = "2060-09-16"


def _observation(**over):
    base = {
        "schema_version": 1,
        "window": {"start": "2060-09-10", "end": AS_OF},
        "summary": "Training frequency was below the recorded weekly target.",
        "known": ["workouts_completed", "workouts_target"],
        "unknown": ["sleep", "hrv"],
        "conflicts": [],
    }
    base.update(over)
    return base


def _recommendation(**over):
    base = {
        "schema_version": 1,
        "code": "training_frequency_review",
        "summary": "Review whether one smaller training session fits this week.",
        "rationale": "Two workouts were recorded against a target of four.",
        "tradeoffs": ["A shorter session may preserve consistency but not planned volume."],
        "confidence": {"level": "low", "reason": "Readiness and recovery evidence are incomplete."},
        "requires_review": True,
    }
    base.update(over)
    return base


def _evidence_item(**over):
    base = {
        "signal": "workouts_completed",
        "status": "known",
        "value": 2,
        "unit": "count",
        "observed_on": None,
        "window_start": "2060-09-10",
        "window_end": AS_OF,
        "source_type": "workouts",
        "source_revision_id": None,
        "freshness": "current",
        "derivation": "count_workouts_inclusive_v1",
    }
    base.update(over)
    return base


def _row(**over):
    base = {
        "id": 12,
        "request_id": "recommendation-00000001",
        "supersedes_recommendation_revision_id": None,
        "as_of_date": AS_OF,
        "domain": "training",
        "observation_json": ro.canonical_json(_observation()),
        "recommendation_json": ro.canonical_json(_recommendation()),
        "evidence_json": ro.canonical_json([_evidence_item()]),
        "producer_type": "health_os_rule",
        "policy_id": "contract_fixture",
        "policy_version": "1",
        "content_schema_version": 1,
        "created_at": "2060-09-16T09:00:00",
    }
    base.update(over)
    return base


def test_snapshot_normalization_preserves_unknown_zero_and_provenance():
    """Zero is a measured value; missing stays explicitly unknown, never zero."""
    evidence = ro.normalize_evidence(
        [
            _evidence_item(signal="workouts_completed", value=0),
            _evidence_item(
                signal="pain_status",
                status="unknown",
                value=None,
                unit=None,
                window_start=None,
                window_end=None,
                source_type="readiness_revision",
                freshness="unknown",
                derivation=None,
            ),
        ],
        as_of=AS_OF,
    )
    view = ro.row_to_recommendation(_row(evidence_json=ro.canonical_json(evidence)))

    measured, missing = view["evidence"]
    assert measured["status"] == "known" and measured["value"] == 0
    assert measured["unit"] == "count" and measured["window_start"] == "2060-09-10"
    assert measured["derivation"] == "count_workouts_inclusive_v1"
    assert missing["status"] == "unknown" and missing["value"] is None
    assert missing["freshness"] == "unknown" and missing["source_type"] == "readiness_revision"

    # Provenance lives outside the frozen JSON and must round-trip exactly.
    assert view["as_of_date"] == AS_OF and view["domain"] == "training"
    assert view["producer_type"] == "health_os_rule"
    assert view["policy_id"] == "contract_fixture" and view["policy_version"] == "1"
    assert view["content_schema_version"] == 1
    assert view["revision_id"] == 12 and view["supersedes_recommendation_revision_id"] is None
    # Producer-declared unknowns keep their stated order, never a silent [].
    assert view["observation"]["unknown"] == ["sleep", "hrv"]
    assert view["recommendation"]["requires_review"] is True


@pytest.mark.parametrize("build", [
    # A snapshot may never claim knowledge from after the day it reasons about.
    lambda: ro.normalize_observation(_observation(window={"start": "2060-09-10", "end": "2060-09-17"}), as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(window_end="2060-09-17")], as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(observed_on="2060-09-17")], as_of=AS_OF),
    # Reversed windows.
    lambda: ro.normalize_observation(_observation(window={"start": "2060-09-16", "end": "2060-09-10"}), as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(window_start=AS_OF, window_end="2060-09-10")], as_of=AS_OF),
    # A signal cannot be known and unknown at once.
    lambda: ro.normalize_observation(_observation(known=["sleep"], unknown=["sleep"]), as_of=AS_OF),
    lambda: ro.normalize_observation(_observation(known=["sleep"], conflicts=["sleep"]), as_of=AS_OF),
    # Non-finite numbers are not storable measurements.
    lambda: ro.normalize_evidence([_evidence_item(value=float("nan"))], as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(value=float("inf"))], as_of=AS_OF),
    # Raw source payloads and free text must not ride in as an evidence value.
    lambda: ro.normalize_evidence([_evidence_item(value={"row": 1})], as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(value=["2"])], as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(value="left knee hurts after squats")], as_of=AS_OF),
    # Unknown means unknown; it can never carry a value.
    lambda: ro.normalize_evidence([_evidence_item(status="unknown", value=0)], as_of=AS_OF),
    # Extra fields are rejected everywhere.
    lambda: ro.normalize_observation(_observation(extra="no"), as_of=AS_OF),
    lambda: ro.normalize_recommendation(_recommendation(extra="no")),
    lambda: ro.normalize_evidence([_evidence_item(extra="no")], as_of=AS_OF),
    lambda: ro.normalize_modification({"schema_version": 1, "summary": "ok", "target_id": 4}),
    # Over-limit text and lists.
    lambda: ro.normalize_observation(_observation(summary="x" * 501), as_of=AS_OF),
    lambda: ro.normalize_observation(_observation(known=[f"code_{n}" for n in range(51)]), as_of=AS_OF),
    lambda: ro.normalize_observation(_observation(known=["x" * 81]), as_of=AS_OF),
    lambda: ro.normalize_recommendation(_recommendation(summary="x" * 501)),
    lambda: ro.normalize_recommendation(_recommendation(rationale="x" * 1001)),
    lambda: ro.normalize_recommendation(_recommendation(tradeoffs=["t"] * 11)),
    lambda: ro.normalize_evidence([_evidence_item()] * 51, as_of=AS_OF),
    # Blank/absent required text and wrong enums.
    lambda: ro.normalize_observation(_observation(summary="   "), as_of=AS_OF),
    lambda: ro.normalize_recommendation(_recommendation(code="Training Frequency")),
    lambda: ro.normalize_recommendation(_recommendation(confidence={"level": "certain", "reason": "r"})),
    lambda: ro.normalize_evidence([_evidence_item(status="maybe")], as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(source_type="raw_sql")], as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(freshness="fresh")], as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(source_revision_id=0)], as_of=AS_OF),
    lambda: ro.normalize_evidence([_evidence_item(source_revision_id=True)], as_of=AS_OF),
    # Nothing may be stored as already-approved.
    lambda: ro.normalize_recommendation(_recommendation(requires_review=False)),
    lambda: ro.normalize_recommendation(_recommendation(requires_review=1)),
    # Wrong schema versions.
    lambda: ro.normalize_observation(_observation(schema_version=2), as_of=AS_OF),
    lambda: ro.normalize_recommendation(_recommendation(schema_version=True)),
])
def test_snapshot_validation_rejects_future_wrong_window_overlap_and_nonfinite_values(build):
    with pytest.raises(ValueError):
        build()


def _decision_row(**over):
    base = {
        "id": 5,
        "request_id": "decision-00000001",
        "recommendation_revision_id": 12,
        "supersedes_decision_revision_id": None,
        "decision": "accept",
        "modification_json": None,
        "reason": "",
        "source": "user",
        "created_at": "2060-09-16T10:00:00",
    }
    base.update(over)
    return base


@pytest.mark.parametrize("row", [
    # Truncated / hand-edited / non-object JSON.
    _row(observation_json='{"schema_version":1,"window":'),
    _row(recommendation_json="null"),
    _row(evidence_json='{"signal":"x"}'),
    _row(observation_json="[]"),
    # A non-finite literal must never decode into a stored measurement.
    _row(evidence_json='[{"signal":"weight","status":"known","value":NaN,'
                       '"source_type":"body_metrics","freshness":"current"}]'),
    # Wrong content/snapshot schema versions.
    _row(content_schema_version=2),
    _row(observation_json=ro.canonical_json(_observation(schema_version=2))),
    # Invalid enums and provenance.
    _row(domain="finance"),
    _row(producer_type="llm_provider"),
    _row(policy_id=""),
    _row(policy_version=None),
    _row(evidence_json=ro.canonical_json([dict(_evidence_item(), source_type="raw_sql")])),
    # Invalid dates and source ids that a direct write could have slipped past.
    _row(as_of_date="2060-13-99"),
    _row(as_of_date=None),
    _row(evidence_json=ro.canonical_json([dict(_evidence_item(), source_revision_id=0)])),
    # A window from after the day the recommendation reasons about.
    _row(as_of_date="2060-09-11"),
])
def test_stored_malformed_snapshot_fails_closed(row):
    assert ro.row_to_recommendation(row) is None


@pytest.mark.parametrize("row", [
    _decision_row(decision="approve"),
    _decision_row(decision=None),
    _decision_row(source="coach"),
    # 'modify' without its bounded alternative, and an alternative on a state
    # that has none — either way the stored row is not a readable decision.
    _decision_row(decision="modify", modification_json=None),
    _decision_row(decision="accept", modification_json='{"schema_version":1,"summary":"x"}'),
    _decision_row(decision="modify", modification_json="{not json"),
    _decision_row(decision="modify", modification_json='{"schema_version":1,"summary":"x","plan_id":3}'),
    _decision_row(recommendation_revision_id=0),
    _decision_row(supersedes_decision_revision_id=-1),
    _decision_row(reason="x" * 501),
])
def test_stored_malformed_decision_fails_closed(row):
    assert ro.row_to_decision(row) is None


def test_valid_stored_decision_round_trips_only_bounded_inert_fields():
    view = ro.row_to_decision(_decision_row(
        decision="modify",
        modification_json=ro.canonical_json({"schema_version": 1, "summary": "Shorten it to 45 minutes."}),
        supersedes_decision_revision_id=4,
        reason="  Time is tight this week.  ",
    ))
    assert view == {
        "decision_revision_id": 5,
        "request_id": "decision-00000001",
        "recommendation_revision_id": 12,
        "supersedes_decision_revision_id": 4,
        "decision": "modify",
        "modification": {"schema_version": 1, "summary": "Shorten it to 45 minutes."},
        "reason": "Time is tight this week.",
        "source": "user",
        "created_at": "2060-09-16T10:00:00",
    }


def _insert_recommendation_sql(conn, **over):
    values = {
        "request_id": f"recommendation-{uuid.uuid4().hex}",
        "as_of_date": AS_OF,
        "domain": "training",
        "observation_json": ro.canonical_json(_observation()),
        "recommendation_json": ro.canonical_json(_recommendation()),
        "evidence_json": ro.canonical_json([_evidence_item()]),
        "policy_id": "contract_fixture",
        "policy_version": "1",
    }
    values.update(over)
    columns = list(values)
    return conn.execute(
        f"INSERT INTO recommendation_revisions({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})",
        tuple(values[column] for column in columns),
    )


def _insert_decision_sql(conn, recommendation_revision_id, **over):
    values = {
        "request_id": f"decision-{uuid.uuid4().hex}",
        "recommendation_revision_id": recommendation_revision_id,
        "decision": "accept",
    }
    values.update(over)
    columns = list(values)
    return conn.execute(
        f"INSERT INTO recommendation_decision_revisions({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})",
        tuple(values[column] for column in columns),
    )


def test_schema_is_additive_append_only_and_enforces_contract():
    init_db()
    with connect() as conn:
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert {"recommendation_revisions", "recommendation_decision_revisions"} <= tables
        # Legacy tables are untouched by this additive slice.
        assert {"coaching_profile_revisions", "readiness_checkin_revisions", "app_settings"} <= tables

        for change in (
            {"as_of_date": "2060-garbage"},
            {"as_of_date": "2060-13-99"},
            {"as_of_date": "2060-09-16T00:00:00"},
            {"domain": "finance"},
            {"producer_type": "llm_provider"},
            {"content_schema_version": 2},
            {"request_id": "short"},
            {"request_id": "x" * 201},
            {"policy_id": ""},
            {"policy_version": ""},
            {"observation_json": ""},
            {"recommendation_json": "x" * 10001},
        ):
            with pytest.raises(sqlite3.IntegrityError):
                _insert_recommendation_sql(conn, **change)
            conn.rollback()

        original = _insert_recommendation_sql(conn).lastrowid
        conn.commit()
        frozen = dict(conn.execute(
            "SELECT * FROM recommendation_revisions WHERE id=?", (original,)
        ).fetchone())

        for change in (
            {"decision": "approve"},
            {"decision": "apply"},
            {"source": "coach"},
            {"request_id": "short"},
            # 'modify' without its bounded alternative, and an alternative on a
            # state that has none: both are unrepresentable, not merely ignored.
            {"decision": "modify"},
            {"decision": "accept", "modification_json": '{"schema_version":1,"summary":"x"}'},
            {"decision": "modify", "modification_json": "x" * 5001},
            {"reason": "x" * 501},
        ):
            with pytest.raises(sqlite3.IntegrityError):
                _insert_decision_sql(conn, original, **change)
            conn.rollback()

        first = _insert_decision_sql(conn, original, decision="discuss").lastrowid
        conn.commit()
        frozen_decision = dict(conn.execute(
            "SELECT * FROM recommendation_decision_revisions WHERE id=?", (first,)
        ).fetchone())

        # A later revision appends; it never rewrites what came before.
        correction = _insert_recommendation_sql(
            conn, supersedes_recommendation_revision_id=original
        ).lastrowid
        second = _insert_decision_sql(
            conn, original, decision="accept", supersedes_decision_revision_id=first
        ).lastrowid
        conn.commit()

        assert correction > original and second > first
        assert dict(conn.execute(
            "SELECT * FROM recommendation_revisions WHERE id=?", (original,)
        ).fetchone()) == frozen
        assert dict(conn.execute(
            "SELECT * FROM recommendation_decision_revisions WHERE id=?", (first,)
        ).fetchone()) == frozen_decision


RECOMMENDATIONS_URL = "/api/coaching/recommendations"


def _create_payload(**over):
    base = {
        "request_id": f"recommendation-{uuid.uuid4().hex}",
        "supersedes_recommendation_revision_id": None,
        "as_of_date": AS_OF,
        "domain": "training",
        "policy_id": "contract_fixture",
        "policy_version": "1",
        "observation": _observation(),
        "recommendation": _recommendation(),
        "evidence": [_evidence_item()],
    }
    base.update(over)
    return base


def _decision_payload(**over):
    base = {
        "request_id": f"decision-{uuid.uuid4().hex}",
        "expected_decision_revision_id": None,
        "decision": "accept",
        "modification": None,
        "reason": "",
    }
    base.update(over)
    return base


def _post(payload):
    return client.post(RECOMMENDATIONS_URL, json=payload, headers=auth_headers())


def _get(revision_id, headers=None):
    return client.get(f"{RECOMMENDATIONS_URL}/{revision_id}", headers=headers or auth_headers())


def _put_decision(revision_id, payload):
    return client.put(
        f"{RECOMMENDATIONS_URL}/{revision_id}/decision", json=payload, headers=auth_headers()
    )


def _stored(revision_id):
    """One saved recommendation id, created through the authenticated endpoint."""
    return _post(_create_payload(**revision_id)).json()["recommendation_revision_id"]


def test_recommendation_endpoints_require_auth_csrf_and_are_private():
    anonymous = TestClient(app)
    anonymous_responses = [
        anonymous.post(RECOMMENDATIONS_URL, json=_create_payload()),
        anonymous.get(f"{RECOMMENDATIONS_URL}/1"),
        anonymous.put(
        f"{RECOMMENDATIONS_URL}/1/decision", json=_decision_payload()
        ),
    ]
    assert [response.status_code for response in anonymous_responses] == [401, 401, 401]
    assert all(response.headers["cache-control"] == "no-store, private" for response in anonymous_responses)

    # Authenticated but without the CSRF header, every mutation is refused.
    auth_headers()
    csrf_responses = [
        client.post(RECOMMENDATIONS_URL, json=_create_payload()),
        client.put(f"{RECOMMENDATIONS_URL}/1/decision", json=_decision_payload()),
    ]
    assert [response.status_code for response in csrf_responses] == [403, 403]
    assert all(response.headers["cache-control"] == "no-store, private" for response in csrf_responses)

    validation_error = _post(dict(_create_payload(), domain="finance"))
    assert validation_error.status_code == 422
    assert validation_error.headers["cache-control"] == "no-store, private"

    missing = _get(10_000_000)
    assert missing.status_code == 404
    assert missing.headers["cache-control"] == "no-store, private"

    conflict_payload = _create_payload()
    assert _post(conflict_payload).status_code == 200
    conflict = _post(dict(conflict_payload, policy_version="different"))
    assert conflict.status_code == 409
    assert conflict.headers["cache-control"] == "no-store, private"

    created = _post(_create_payload())
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store, private"
    revision_id = created.json()["recommendation_revision_id"]

    detail = _get(revision_id)
    assert detail.status_code == 200
    assert detail.headers["cache-control"] == "no-store, private"

    decided = _put_decision(revision_id, _decision_payload())
    assert decided.status_code == 200
    assert decided.headers["cache-control"] == "no-store, private"


def test_generic_ingress_cannot_claim_the_server_owned_weekly_policy_identity():
    anchor = wtr.monday_anchor(date.fromisoformat(AS_OF))
    payload = _create_payload(
        request_id=wtr.request_key(anchor),
        as_of_date=anchor.isoformat(),
        domain="training",
        policy_id=wtr.POLICY_ID,
        policy_version=wtr.POLICY_VERSION,
        observation=_observation(window={"start": "2060-09-07", "end": "2060-09-13"}),
        evidence=[_evidence_item(window_start="2060-09-07", window_end="2060-09-13")],
    )

    response = _post(payload)

    assert response.status_code == 422
    assert "weekly training policy identity is server-owned" in response.text
    with connect() as conn:
        assert conn.execute(
            "SELECT id FROM recommendation_revisions WHERE request_id = ?",
            (wtr.request_key(anchor),),
        ).fetchone() is None


def test_oversized_canonical_evidence_is_rejected_before_sql():
    huge = int("9" * 1200)
    payload = _create_payload(evidence=[
        _evidence_item(signal=f"signal_{index}", value=huge, source_revision_id=huge)
        for index in range(50)
    ])

    response = _post(payload)

    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store, private"
    with connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM recommendation_revisions WHERE request_id=?",
            (payload["request_id"],),
        ).fetchone()[0] == 0


def _store_counts(conn):
    return (
        conn.execute("PRAGMA schema_version").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM recommendation_decision_revisions").fetchone()[0],
    )


def test_recommendation_get_is_strictly_read_only(monkeypatch, tmp_path):
    headers = auth_headers()
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    _put_decision(revision_id, _decision_payload(decision="discuss"))

    def forbidden(*args, **kwargs):
        raise AssertionError("the detail read initialized schema or loaded writable state")

    monkeypatch.setattr(main, "init_db", forbidden)
    monkeypatch.setattr(auth, "init_db", forbidden)
    monkeypatch.setattr(main, "load_goals", forbidden)
    monkeypatch.setattr(main, "load_workout_templates", forbidden)

    with connect() as conn:
        before = _store_counts(conn)
    for _ in range(3):
        assert _get(revision_id, headers).status_code == 200
    with connect() as conn:
        assert _store_counts(conn) == before

    # A database that predates this slice reports "no recommendation"; it must
    # never gain the tables merely because something read from it.
    legacy_path = tmp_path / "pre_slice.db"
    with db.connect_read_only() as source, sqlite3.connect(legacy_path) as destination:
        source.backup(destination)
    legacy = sqlite3.connect(legacy_path)
    legacy.execute("DROP TABLE recommendation_decision_revisions")
    legacy.execute("DROP TABLE recommendation_revisions")
    legacy.commit()
    legacy.close()
    monkeypatch.setattr(db, "DB_PATH", legacy_path)

    assert _get(revision_id, headers).status_code == 404

    check = sqlite3.connect(legacy_path)
    tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    check.close()
    assert "recommendation_revisions" not in tables
    assert "recommendation_decision_revisions" not in tables


def _recommendation_count(conn):
    return conn.execute("SELECT COUNT(*) FROM recommendation_revisions").fetchone()[0]


def _decision_count(conn):
    return conn.execute("SELECT COUNT(*) FROM recommendation_decision_revisions").fetchone()[0]


def test_recommendation_exact_replay_returns_original_revision():
    payload = _create_payload()
    first = _post(payload).json()
    assert first["duplicate"] is False
    with connect() as conn:
        after_first = _recommendation_count(conn)

    replay = _post(payload)

    assert replay.status_code == 200
    body = replay.json()
    assert body["duplicate"] is True
    assert body["recommendation_revision_id"] == first["recommendation_revision_id"]
    assert body["recommendation"] == first["recommendation"]
    with connect() as conn:
        assert _recommendation_count(conn) == after_first


@pytest.mark.parametrize("change", [
    {"as_of_date": "2060-09-17"},
    {"domain": "nutrition"},
    {"policy_id": "other_policy"},
    {"policy_version": "2"},
    {"observation": _observation(summary="Something else entirely.")},
    {"observation": _observation(unknown=["sleep"])},
    {"recommendation": _recommendation(code="other_code")},
    {"recommendation": _recommendation(confidence={"level": "high", "reason": "Complete data."})},
    {"evidence": [_evidence_item(value=3)]},
    {"evidence": []},
])
def test_recommendation_conflicting_key_reuse_returns_409(change):
    payload = _create_payload()
    assert _post(payload).status_code == 200
    with connect() as conn:
        before = _recommendation_count(conn)

    conflict = _post(dict(payload, **change))

    assert conflict.status_code == 409
    with connect() as conn:
        assert _recommendation_count(conn) == before


def test_recommendation_correction_is_append_only_and_cannot_branch():
    original_id = _post(_create_payload()).json()["recommendation_revision_id"]
    with connect() as conn:
        frozen = dict(conn.execute(
            "SELECT * FROM recommendation_revisions WHERE id=?", (original_id,)
        ).fetchone())

    correction = _post(_create_payload(
        supersedes_recommendation_revision_id=original_id,
        recommendation=_recommendation(summary="Correction: two workouts were recorded, not three."),
    ))
    assert correction.status_code == 200
    correction_id = correction.json()["recommendation_revision_id"]
    assert correction_id > original_id

    # The corrected revision is still stored verbatim and still readable; the
    # successor is reported alongside it, never substituted for it.
    with connect() as conn:
        assert dict(conn.execute(
            "SELECT * FROM recommendation_revisions WHERE id=?", (original_id,)
        ).fetchone()) == frozen
    detail = _get(original_id).json()
    assert detail["recommendation"]["revision_id"] == original_id
    assert detail["recommendation"]["recommendation"]["summary"] == _recommendation()["summary"]
    assert detail["superseded_by_recommendation_revision_id"] == correction_id

    with connect() as conn:
        before = _recommendation_count(conn)
    # A second correction of the same revision would branch the history.
    assert _post(_create_payload(supersedes_recommendation_revision_id=original_id)).status_code == 409
    # Correcting a revision that does not exist leaves no dangling lineage.
    assert _post(_create_payload(supersedes_recommendation_revision_id=10_000_000)).status_code == 404
    with connect() as conn:
        assert _recommendation_count(conn) == before


def test_concurrent_corrections_of_one_revision_allow_exactly_one_append():
    original_id = _post(_create_payload()).json()["recommendation_revision_id"]
    with connect() as conn:
        before = _recommendation_count(conn)
    barrier = threading.Barrier(2)

    def competing(code):
        body = main.RecommendationRequest(**_create_payload(
            supersedes_recommendation_revision_id=original_id,
            recommendation=_recommendation(code=code),
        ))
        barrier.wait(timeout=5)
        try:
            with connect() as conn:
                return "saved", int(main.save_recommendation_revision(conn, body)["row"]["id"])
        except HTTPException as exc:
            return "conflict", exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(competing, ("correction_a", "correction_b")))

    assert sorted(outcome for outcome, _ in results) == ["conflict", "saved"]
    assert [detail for outcome, detail in results if outcome == "conflict"] == [409]
    with connect() as conn:
        assert _recommendation_count(conn) == before + 1


# Every canonical health/settings table this slice must leave byte-identical.
_CANONICAL_TABLES = (
    "app_settings", "nutrition_days", "nutrition_entries", "foods",
    "meal_templates", "meal_template_items", "recipes", "recipe_ingredients",
    "nutrition_entry_operations", "body_metrics", "workouts", "workout_sets",
    "coaching_profile_revisions", "readiness_checkin_revisions",
)


def _canonical_health_state(conn):
    return {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in _CANONICAL_TABLES
    }


@pytest.mark.parametrize("state", ["accept", "reject", "keep", "discuss"])
def test_each_decision_state_round_trips_without_side_effects(state):
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    with connect() as conn:
        canonical_before = _canonical_health_state(conn)

    saved = _put_decision(revision_id, _decision_payload(decision=state, reason="Recorded for review."))

    assert saved.status_code == 200
    body = saved.json()
    assert body["decision"]["decision"] == state
    assert body["decision"]["modification"] is None
    assert body["decision"]["reason"] == "Recorded for review."
    assert body["decision"]["source"] == "user"
    assert body["decision"]["supersedes_decision_revision_id"] is None
    assert body["concurrency_head_decision_revision_id"] == body["decision_revision_id"]
    assert _get(revision_id).json()["decision"]["decision"] == state
    # Recording a decision is feedback. It applies nothing, in any state.
    with connect() as conn:
        assert _canonical_health_state(conn) == canonical_before


def test_modify_requires_one_bounded_inert_modification():
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    with connect() as conn:
        before = _decision_count(conn)

    for payload in (
        _decision_payload(decision="modify"),
        _decision_payload(decision="modify", modification={"schema_version": 1, "summary": "   "}),
        _decision_payload(decision="modify", modification={"schema_version": 1, "summary": "x" * 501}),
        _decision_payload(decision="modify", modification={"schema_version": 1}),
        _decision_payload(decision="modify", modification={"summary": "no schema version"}),
        _decision_payload(decision="modify", modification={"schema_version": 2, "summary": "wrong"}),
        # An inert alternative may not smuggle in an executable target.
        _decision_payload(decision="modify", modification={
            "schema_version": 1, "summary": "ok", "template_id": 3,
        }),
        # A bounded alternative belongs only to 'modify'.
        _decision_payload(decision="accept", modification={"schema_version": 1, "summary": "ok"}),
        _decision_payload(decision="keep", modification={"schema_version": 1, "summary": "ok"}),
        _decision_payload(decision="discuss", modification={"schema_version": 1, "summary": "ok"}),
    ):
        assert _put_decision(revision_id, payload).status_code == 422, payload
    with connect() as conn:
        assert _decision_count(conn) == before

    valid = _put_decision(revision_id, _decision_payload(
        decision="modify",
        modification={"schema_version": 1, "summary": "  Keep four sessions; shorten the next to 45 minutes.  "},
    ))
    assert valid.status_code == 200
    assert valid.json()["decision"]["modification"] == {
        "schema_version": 1, "summary": "Keep four sessions; shorten the next to 45 minutes.",
    }


def test_decision_change_appends_and_preserves_history():
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    first = _put_decision(revision_id, _decision_payload(decision="discuss")).json()
    second = _put_decision(revision_id, _decision_payload(
        decision="modify",
        expected_decision_revision_id=first["decision_revision_id"],
        modification={"schema_version": 1, "summary": "Shorten the next session instead."},
    )).json()
    third = _put_decision(revision_id, _decision_payload(
        decision="accept", expected_decision_revision_id=second["decision_revision_id"],
    )).json()

    ids = [row["decision_revision_id"] for row in (first, second, third)]
    assert ids == sorted(ids) and len(set(ids)) == 3
    with connect() as conn:
        history = [
            (row["id"], row["decision"], row["supersedes_decision_revision_id"])
            for row in conn.execute(
                "SELECT id, decision, supersedes_decision_revision_id "
                "FROM recommendation_decision_revisions "
                "WHERE recommendation_revision_id=? ORDER BY id", (revision_id,)
            )
        ]
    assert history == [
        (ids[0], "discuss", None), (ids[1], "modify", ids[0]), (ids[2], "accept", ids[1]),
    ]

    detail = _get(revision_id).json()
    assert detail["decision"]["decision"] == "accept"
    assert detail["decision"]["decision_revision_id"] == ids[2]
    assert detail["concurrency_head_decision_revision_id"] == ids[2]
    # The superseded alternative is history, never the current state.
    assert detail["decision"]["modification"] is None


def test_decision_exact_replay_and_conflicting_key_reuse():
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    other_id = _post(_create_payload()).json()["recommendation_revision_id"]
    payload = _decision_payload(decision="accept", reason="Fits this week.")
    first = _put_decision(revision_id, payload).json()
    with connect() as conn:
        before = _decision_count(conn)

    replay = _put_decision(revision_id, payload)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    assert replay.json()["decision_revision_id"] == first["decision_revision_id"]

    for change, target in (
        ({"decision": "reject"}, revision_id),
        ({"reason": "A different reason entirely."}, revision_id),
        ({"decision": "modify", "modification": {"schema_version": 1, "summary": "Shorter."}}, revision_id),
        # The path id is part of the fingerprint: one key, one recommendation.
        ({}, other_id),
    ):
        assert _put_decision(target, dict(payload, **change)).status_code == 409, change
    with connect() as conn:
        assert _decision_count(conn) == before


def test_old_decision_replay_returns_original_receipt_and_current_head():
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    discuss = _decision_payload(decision="discuss")
    first = _put_decision(revision_id, discuss).json()
    latest = _put_decision(revision_id, _decision_payload(
        decision="accept", expected_decision_revision_id=first["decision_revision_id"],
    )).json()

    replay = _put_decision(revision_id, discuss)

    assert replay.status_code == 200
    body = replay.json()
    assert body["duplicate"] is True
    # The receipt is the original row; the view and anchor are current, so a
    # stale replay can never present an old decision as the live one.
    assert body["decision_revision_id"] == first["decision_revision_id"]
    assert body["decision"]["decision"] == "accept"
    assert body["decision"]["decision_revision_id"] == latest["decision_revision_id"]
    assert body["concurrency_head_decision_revision_id"] == latest["decision_revision_id"]


def test_stale_decision_head_returns_409_without_append():
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    first = _put_decision(revision_id, _decision_payload(decision="discuss")).json()
    latest = _put_decision(revision_id, _decision_payload(
        decision="accept", expected_decision_revision_id=first["decision_revision_id"],
    )).json()
    with connect() as conn:
        before = _decision_count(conn)

    assert _put_decision(revision_id, _decision_payload(
        decision="reject", expected_decision_revision_id=first["decision_revision_id"],
    )).status_code == 409
    # Asserting "no decision yet" against an existing head is equally stale.
    assert _put_decision(revision_id, _decision_payload(decision="reject")).status_code == 409

    with connect() as conn:
        assert _decision_count(conn) == before
    detail = _get(revision_id).json()
    assert detail["decision"]["decision_revision_id"] == latest["decision_revision_id"]
    assert detail["decision"]["decision"] == "accept"


def test_concurrent_decisions_from_one_head_allow_exactly_one_append():
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    head = _put_decision(revision_id, _decision_payload(decision="discuss")).json()["decision_revision_id"]
    with connect() as conn:
        before = _decision_count(conn)
    barrier = threading.Barrier(2)

    def competing(state):
        body = main.RecommendationDecisionRequest(
            **_decision_payload(decision=state, expected_decision_revision_id=head)
        )
        barrier.wait(timeout=5)
        try:
            with connect() as conn:
                return "saved", int(main.save_recommendation_decision_revision(
                    conn, revision_id, body
                )["row"]["id"])
        except HTTPException as exc:
            return "conflict", exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(competing, ("accept", "reject")))

    assert sorted(outcome for outcome, _ in results) == ["conflict", "saved"]
    assert [detail for outcome, detail in results if outcome == "conflict"] == [409]
    with connect() as conn:
        assert _decision_count(conn) == before + 1


def test_recommendation_and_decision_writes_touch_no_canonical_records():
    with connect() as conn:
        before = _canonical_health_state(conn)

    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    accepted = _put_decision(revision_id, _decision_payload(decision="accept"))
    assert accepted.status_code == 200
    assert _post(_create_payload(
        supersedes_recommendation_revision_id=revision_id,
    )).status_code == 200
    assert _put_decision(revision_id, _decision_payload(
        decision="modify",
        expected_decision_revision_id=accepted.json()["decision_revision_id"],
        modification={"schema_version": 1, "summary": "Shorten the next session instead."},
    )).status_code == 200

    with connect() as conn:
        assert _canonical_health_state(conn) == before


def test_no_update_delete_apply_action_outcome_or_evaluation_routes_exist():
    revision_id = _post(_create_payload()).json()["recommendation_revision_id"]
    headers = auth_headers()

    for method, url in (
        ("PATCH", f"{RECOMMENDATIONS_URL}/{revision_id}"),
        ("DELETE", f"{RECOMMENDATIONS_URL}/{revision_id}"),
        ("PUT", f"{RECOMMENDATIONS_URL}/{revision_id}"),
        ("PATCH", RECOMMENDATIONS_URL),
        ("DELETE", RECOMMENDATIONS_URL),
        ("GET", RECOMMENDATIONS_URL),
        ("PATCH", f"{RECOMMENDATIONS_URL}/{revision_id}/decision"),
        ("DELETE", f"{RECOMMENDATIONS_URL}/{revision_id}/decision"),
        ("POST", f"{RECOMMENDATIONS_URL}/{revision_id}/decision"),
    ):
        assert client.request(method, url, headers=headers).status_code == 405, (method, url)

    # Applying, acting on, and evaluating a recommendation are all deferred.
    for path in ("apply", "action", "actions", "outcome", "outcomes", "evaluation", "evaluations"):
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            url = f"{RECOMMENDATIONS_URL}/{revision_id}/{path}"
            assert client.request(method, url, headers=headers).status_code in (404, 405), url


@pytest.mark.parametrize("field, value", [
    # The server owns provenance: a client cannot claim a model or provider
    # produced a recommendation, nor pin its content schema version.
    ("producer_type", "llm_provider"),
    ("content_schema_version", 2),
    ("id", 1),
    ("created_at", "2000-01-01T00:00:00"),
    ("request_key", "recommendation-x"),
])
def test_client_cannot_set_server_owned_recommendation_fields(field, value):
    assert _post(dict(_create_payload(), **{field: value})).status_code == 422


def test_decision_on_unknown_recommendation_is_404_and_appends_nothing():
    with connect() as conn:
        before = _decision_count(conn)
    assert _put_decision(10_000_000, _decision_payload()).status_code == 404
    assert _put_decision(0, _decision_payload()).status_code == 404
    with connect() as conn:
        assert _decision_count(conn) == before


def test_maximum_size_snapshot_is_storable_and_round_trips():
    """Every application bound must sit inside the table's length CHECKs.

    If they ever diverge, a payload the API accepts would fail the insert and
    surface as a 500 instead of a stored recommendation.
    """
    saved = _post(_create_payload(
        observation=_observation(
            summary="x" * 500,
            known=[f"k{'a' * 77}{index:02d}" for index in range(50)],
            unknown=[f"u{'a' * 77}{index:02d}" for index in range(50)],
            conflicts=[f"c{'a' * 77}{index:02d}" for index in range(50)],
        ),
        recommendation=_recommendation(
            code="c" * 80, summary="x" * 500, rationale="x" * 1000,
            tradeoffs=["t" * 300] * 10,
            confidence={"level": "high", "reason": "x" * 300},
        ),
        evidence=[
            _evidence_item(
                signal="s" * 80, unit="u" * 40, derivation="d" * 80, value="v" * 80,
                source_revision_id=9999999999, observed_on=AS_OF,
            )
            for _ in range(50)
        ],
    ))
    assert saved.status_code == 200
    stored = saved.json()["recommendation"]
    assert len(stored["evidence"]) == 50
    assert len(stored["observation"]["known"]) == 50
    assert stored["recommendation"]["rationale"] == "x" * 1000

    revision_id = saved.json()["recommendation_revision_id"]
    assert _get(revision_id).json()["recommendation"] == stored

    modify = _put_decision(revision_id, _decision_payload(
        decision="modify",
        modification={"schema_version": 1, "summary": "y" * 500},
        reason="z" * 500,
    ))
    assert modify.status_code == 200
    assert modify.json()["decision"]["modification"]["summary"] == "y" * 500
