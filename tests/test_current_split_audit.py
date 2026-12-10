"""Pure Current split audit v1 contract."""
from datetime import date, datetime, timezone
import json
import math
import pytest
from pydantic import ValidationError

from app import current_split_audit as audit
from app.main import WorkoutTemplatesPayload


def test_three_complete_weeks_exclude_running_week():
    assert audit.evidence_window(date(2026, 8, 29)) == {
        "kind": "three_complete_monday_sunday_weeks",
        "start": "2026-08-03", "end": "2026-08-23",
        "weeks": [
            {"start": "2026-08-03", "end": "2026-08-09"},
            {"start": "2026-08-10", "end": "2026-08-16"},
            {"start": "2026-08-17", "end": "2026-08-23"},
        ],
    }


def test_date_must_be_within_one_utc_day_and_underflow_fails_closed():
    assert audit.resolve_date("2026-08-28", server_today=date(2026, 8, 29)) == date(2026, 8, 28)
    assert audit.resolve_date("2026-08-30", server_today=date(2026, 8, 29)) == date(2026, 8, 30)
    with pytest.raises(ValueError): audit.resolve_date("2026-08-27", server_today=date(2026, 8, 29))
    with pytest.raises(ValueError): audit.resolve_date(None, server_today=date(2026, 8, 29))
    with pytest.raises((ValueError, OverflowError)): audit.evidence_window(date.min)


def test_server_today_is_explicitly_utc(monkeypatch):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return cls(2026, 1, 15, 23, 59, tzinfo=tz)

    monkeypatch.setattr(audit, "datetime", FrozenDateTime)
    assert audit.server_utc_today() == date(2026, 1, 15)


def test_snapshot_states_never_substitute_defaults():
    assert audit.parse_template_snapshot(None)["status"] == "not_saved"
    assert audit.parse_template_snapshot({"value": "not json", "updated_at": "x"})["status"] == "invalid"
    assert audit.parse_template_snapshot({"value": "[]", "updated_at": "x"})["status"] == "invalid"
    assert audit.parse_template_snapshot({"value": b"\xff"})["status"] == "invalid"
    valid = audit.parse_template_snapshot({"value": '{"templates":[{"key":"push","title":"Push","exercises":[{"name":" Bench ","sets":3}]}]}', "updated_at": "now"})
    assert valid["status"] == "known"
    assert valid["templates"][0]["title"] == "Push"
    assert valid["template_count"] == 1


def test_snapshot_uses_the_real_key_title_schema_and_rejects_lookalikes():
    real = audit.parse_template_snapshot({
        "value": '{"templates":[{"key":"push","title":"Push day","exercises":[{"name":"Bench","sets":3}]}]}',
        "updated_at": "now",
    })
    assert real["status"] == "known"
    assert real["templates"] == [{
        "key": "push", "title": "Push day",
        "exercises": [{"name": "Bench", "sets": 3}],
    }]
    lookalike = audit.parse_template_snapshot({
        "value": '{"templates":[{"name":"Push day","exercises":[]}]}',
        "updated_at": "now",
    })
    assert lookalike["status"] == "invalid"
    assert audit.parse_template_snapshot({
        "value": '{"templates":[]}', "updated_at": "now"
    })["status"] == "invalid"


@pytest.mark.parametrize(
    "template",
    [
        {"key": "a", "title": f" {'x' * 48} ", "exercises": []},
        {
            "key": "a",
            "title": "A",
            "exercises": [{"name": f" {'x' * 80} ", "sets": 3}],
        },
    ],
)
def test_snapshot_rejects_raw_padded_overlength_before_trimming(template):
    snapshot = audit.parse_template_snapshot({
        "value": json.dumps({"templates": [template]})
    })
    assert snapshot["status"] == "invalid"


@pytest.mark.parametrize(
    "payload",
    [
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": "A", "sets": "3"}]}]},
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": "A", "sets": 3.0}]}]},
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": "A", "sets": True}]}]},
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": "A"}]}]},
        {"templates": [{"key": "a", "title": "A"}]},
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": "A", "sets": 0}]}]},
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": "A", "sets": 13}]}]},
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": "A", "sets": 2.5}]}]},
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": "A", "sets": "bad"}]}]},
        {"templates": []},
        {"templates": [{"key": str(i), "title": "A"} for i in range(9)]},
        {"templates": [{"key": "a", "title": "A", "exercises": [{"name": str(i)} for i in range(31)]}]},
    ],
)
def test_snapshot_parser_matches_canonical_template_model(payload):
    try:
        canonical = WorkoutTemplatesPayload.model_validate(payload).model_dump(mode="json")
    except ValidationError:
        canonical = None
    snapshot = audit.parse_template_snapshot({"value": json.dumps(payload)})
    if canonical is None:
        assert snapshot["status"] == "invalid"
    else:
        assert snapshot["status"] == "known"
        assert snapshot["templates"] == canonical["templates"]


def test_exact_identity_coverage_sessions_and_progression_lanes():
    snapshot = audit.parse_template_snapshot({"value": '{"templates":[{"key":"a","title":"A","exercises":[{"name":" Bench ","sets":3},{"name":"Pull-up","sets":2}]},{"key":"b","title":"B","exercises":[{"name":"bench","sets":2}]}]}', "updated_at": "now"})
    sessions = [
        {"id": 1, "date": "2026-08-04", "sets": [
            {"exercise": "BENCH", "reps": 5, "weight_kg": 100},
            {"exercise": "Bench", "reps": 0, "weight_kg": 120},
            {"exercise": "Dip", "reps": 10, "weight_kg": 0},
        ]},
        {"id": 2, "date": "2026-08-04", "sets": [{"exercise": " bench ", "reps": 6, "weight_kg": 100}]},
        {"id": 3, "date": "2026-08-18", "sets": [
            {"exercise": "Bench", "reps": 6, "weight_kg": 105},
            {"exercise": "Dip", "reps": 12, "weight_kg": None},
        ]},
        {"id": 4, "date": "2026-08-25", "sets": [{"exercise": "Bench", "reps": 99, "weight_kg": 999}]},
    ]
    result = audit.build_audit(as_of=date(2026, 8, 29), template_snapshot=snapshot, sessions=sessions, safety={"state":"clear","reason_codes":[]})
    assert result["observed"]["completed_sessions"] == 3
    assert result["observed"]["days_with_session"] == 2
    assert result["observed"]["performed_sets"] == 5
    rows = {row["display_name"]: row for row in result["coverage"]["exercises"]}
    assert rows["Bench"]["coverage_state"] == "template_and_observed"
    assert rows["Bench"]["template_sets_per_rotation"] == 5
    assert rows["Bench"]["template_occurrences"] == 2
    assert rows["Bench"]["planned_weekly_frequency"] is None
    assert rows["Pull-up"]["coverage_state"] == "template_only"
    assert rows["Dip"]["coverage_state"] == "observed_only"
    assert rows["Bench"]["progression"]["external_load_e1rm"]["relation"] == "up"
    assert rows["Bench"]["progression"]["bodyweight_reps"]["relation"] == "insufficient"
    assert rows["Dip"]["progression"]["bodyweight_reps"]["relation"] == "up"
    assert rows["Bench"]["declared_progression_method"] is None
    serialized = str(result).lower()
    for forbidden in ("plateau", "recommend", "efficacy", "muscle_coverage"):
        assert forbidden not in serialized


def test_ties_are_same_one_exposure_insufficient_and_nonfinite_dropped():
    lane = audit.progression_lane([
        {"date":"2026-08-01", "session_id":1, "reps":5, "weight_kg":100},
        {"date":"2026-08-02", "session_id":2, "reps":5, "weight_kg":100},
        {"date":"2026-08-03", "session_id":3, "reps":5, "weight_kg":math.inf},
    ], loaded=True)
    assert lane["compatible_exposures"] == 2
    assert lane["relation"] == "same"
    assert audit.progression_lane([{"date":"2026-08-01","session_id":1,"reps":10,"weight_kg":0}], loaded=False)["relation"] == "insufficient"


def test_finite_inputs_that_overflow_e1rm_are_dropped():
    lane = audit.progression_lane([
        {"date": "2026-08-01", "session_id": 1, "reps": 1e308, "weight_kg": 1e308},
    ], loaded=True)
    assert lane == {
        "compatible_exposures": 0,
        "earliest_top_set": None,
        "latest_top_set": None,
        "relation": "insufficient",
    }


def test_unknowns_are_explicit_and_names_are_deterministic():
    result = audit.build_audit(as_of=date(2026,8,29), template_snapshot=audit.parse_template_snapshot(None), sessions=[], safety={"state":"unknown","reason_codes":[]})
    assert result["state"] == "partial"
    assert result["unknowns"] == [
        "planned_weekly_schedule", "planned_weekly_frequency", "planned_weekly_sets",
        "declared_progression_method", "muscle_groups", "movement_patterns",
        "direct_indirect_sets", "rir", "tempo", "range_of_motion", "technique",
        "current_safety_unknown",
    ]


def test_known_templates_do_not_make_unknown_current_safety_ready():
    snapshot = audit.parse_template_snapshot({
        "value": '{"templates":[{"key":"a","title":"A","exercises":[]}]}',
        "updated_at": "now",
    })
    result = audit.build_audit(
        as_of=date(2026, 8, 29), template_snapshot=snapshot, sessions=[],
        safety={"state": "unknown", "reason_codes": ["current_profile_safety_unknown"]},
    )
    assert result["state"] == "partial"
    assert "current_safety_unknown" in result["unknowns"]
