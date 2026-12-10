"""The one weekly-suggestion decision write (issue #29, S13).

``POST /api/coaching/weekly-suggestion/decision`` is the only path in Health OS
from a review's suggestion to a saved goal, and it only runs because the owner
pressed Approve. These tests prove it:

* needs a session and a CSRF token, and is never cacheable;
* recomputes the suggestion server-side and refuses an id, week or date that
  does not match, so a client can never choose a calorie step;
* records exactly one append-only audit row per reviewed week, naming from -> to;
* writes the calorie target only for an approved calorie change, through the
  same goals row the Settings editor writes;
* replays the same request key without writing twice, and refuses a second
  decision for the same week;
* closes the week in the next review and restates it the week after, with the
  observed pace beside it and no causal claim.

Every database here is a fresh synthetic temporary file.
"""

import json
import sqlite3
import uuid
from datetime import date, timedelta

import pytest

from app import coaching_suggestion as cs
from app import db, main
from app import weekly_review as wr
from app.db import connect, init_db
from test_api import auth_headers, client

DECIDE = "/api/coaching/weekly-suggestion/decision"
REVIEW = "/api/coaching/weekly-review"

# A Saturday, so the reviewed week is the complete week before it.
AS_OF = date(2026, 10, 31)
WEEK = wr.week_windows(AS_OF)["current_week"]
PREVIOUS = wr.week_windows(AS_OF)["comparison_week"]
WEEK_START = date.fromisoformat(WEEK["start"])


@pytest.fixture()
def fresh_db(monkeypatch, tmp_path):
    """One synthetic database per test; the shared client reads DB_PATH live."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "suggestion.db")
    init_db()
    return tmp_path


def _request_id() -> str:
    return f"suggestion-{uuid.uuid4().hex}"


def _profile(effective_date, *, direction="gain", target_rate=0.2, goal_weight=75.0):
    with connect() as conn:
        conn.execute(
            "INSERT INTO coaching_profile_revisions"
            "(request_id, effective_date, weight_direction, target_rate_kg_per_week, "
            "goal_weight_kg, pain_injury_status, nutrition_safety_status, source) "
            "VALUES (?, ?, ?, ?, ?, 'none', 'no_concern', 'user')",
            (f"profile-{uuid.uuid4().hex}", str(effective_date), direction,
             target_rate, goal_weight),
        )
        conn.commit()


def _weigh(on_date, weight):
    with connect() as conn:
        conn.execute("INSERT INTO body_metrics(date, weight_kg, notes) VALUES (?, ?, '')",
                     (str(on_date), weight))
        conn.commit()


def _eat(on_date, calories=3400, protein=180):
    with connect() as conn:
        conn.execute(
            "INSERT INTO nutrition_entries(date, meal, food_name, serving, calories, "
            "protein_g, carbs_g, fat_g, fiber_g, source) "
            "VALUES (?, 'lunch', 'Food', '1', ?, ?, 0, 0, 0, 'user')",
            (str(on_date), calories, protein),
        )
        conn.commit()


def _goals(**fields):
    response = client.put("/api/goals", headers=auth_headers(),
                          json={"calorie_target": 3000, "protein_target_g": 160, **fields})
    assert response.status_code == 200, response.text


def _gaining_fast_week(start=WEEK_START, *, calorie_target=3000):
    """Six food days, four weigh-ins, +1.05 kg/week against a +0.2 target."""
    _profile(start - timedelta(days=30))
    _goals(calorie_target=calorie_target)
    for offset, weight in ((0, 71.0), (2, 71.3), (4, 71.6), (6, 71.9)):
        _weigh(start + timedelta(days=offset), weight)
    for offset in range(6):
        _eat(start + timedelta(days=offset))


def _review(as_of=AS_OF):
    response = client.get(REVIEW, params={"date": str(as_of)}, headers=auth_headers())
    assert response.status_code == 200, response.text
    return response.json()


def _decide(*, suggestion_id, decision="approved", week_start=WEEK["start"],
            as_of=AS_OF, request_id=None, headers=None):
    body = {
        "request_id": request_id or _request_id(),
        "date": str(as_of),
        "week_start": week_start,
        "suggestion_id": suggestion_id,
        "decision": decision,
    }
    return client.post(DECIDE, json=body,
                       headers=auth_headers() if headers is None else headers)


def _rows():
    with connect() as conn:
        return [dict(row) for row in conn.execute(
            f"SELECT {main.COACHING_SUGGESTION_DECISION_COLUMNS} "
            "FROM coaching_suggestion_decisions ORDER BY id"
        ).fetchall()]


# --------------------------------------------------------------------------- #
# The review publishes the suggestion
# --------------------------------------------------------------------------- #

def test_the_review_publishes_one_open_suggestion_with_the_owners_own_band(fresh_db):
    _gaining_fast_week()
    cut = _review()["cut_review"]
    assert cut["verdict"] == "Faster than your target pace"
    assert cut["bands"]["source"] == "target_rate"
    assert cut["target_rate_kg_per_week"] == 0.2
    assert cut["goal_weight"]["goal_weight_kg"] == 75.0
    suggestion = cut["suggestion"]
    assert suggestion["kind"] == "calorie_change"
    assert (suggestion["from_calorie_target"], suggestion["to_calorie_target"]) == (3000, 2850)
    assert suggestion["calorie_delta_kcal"] == -150
    assert suggestion["open"] is True and suggestion["decided"] is None
    assert suggestion["note"] is None and suggestion["note_provider"] == "off"
    assert suggestion["week_start"] == WEEK["start"]
    assert cut["last_decision"] is None
    # Additive: every field the frontend and the demo already read survives.
    assert {"food_days", "missing", "change_kg_per_week", "change_pct_per_week",
            "verdict", "verdict_status", "goal", "goal_title", "bands",
            "has_reviewed_week", "key_lifts", "weight_chart"} <= cut.keys()


def test_reading_the_review_writes_no_decision(fresh_db):
    _gaining_fast_week()
    _review()
    assert _rows() == []


def test_a_database_without_the_table_reads_as_nothing_decided(fresh_db):
    _gaining_fast_week()
    with connect() as conn:
        conn.executescript(
            "DROP TRIGGER trg_coaching_suggestion_decisions_no_update;"
            "DROP TRIGGER trg_coaching_suggestion_decisions_no_delete;"
            "DROP TABLE coaching_suggestion_decisions;"
        )
        conn.commit()
    cut = _review()["cut_review"]
    assert cut["suggestion"]["open"] is True
    assert cut["suggestion"]["decided"] is None
    assert cut["last_decision"] is None


# --------------------------------------------------------------------------- #
# Auth, CSRF and caching
# --------------------------------------------------------------------------- #

def test_the_decision_needs_a_session(fresh_db):
    _gaining_fast_week()
    suggestion_id = _review()["cut_review"]["suggestion"]["suggestion_id"]
    client.cookies.clear()
    response = client.post(DECIDE, json={
        "request_id": _request_id(), "date": str(AS_OF), "week_start": WEEK["start"],
        "suggestion_id": suggestion_id, "decision": "approved"})
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store, private"
    assert _rows() == []


def test_the_decision_needs_the_csrf_token(fresh_db):
    _gaining_fast_week()
    suggestion_id = _review()["cut_review"]["suggestion"]["suggestion_id"]
    auth_headers()
    response = _decide(suggestion_id=suggestion_id, headers={})
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store, private"
    assert _rows() == []


def test_a_recorded_decision_is_never_cacheable(fresh_db):
    _gaining_fast_week()
    suggestion_id = _review()["cut_review"]["suggestion"]["suggestion_id"]
    response = _decide(suggestion_id=suggestion_id)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"


# --------------------------------------------------------------------------- #
# The server owns every number
# --------------------------------------------------------------------------- #

def test_an_unrecognised_suggestion_id_is_refused_and_writes_nothing(fresh_db):
    _gaining_fast_week()
    response = _decide(suggestion_id="0" * 16)
    assert response.status_code == 409
    assert "no longer the one this week produces" in response.json()["detail"]
    assert _rows() == []
    assert client.get("/api/goals", headers=auth_headers()).json()["goals"]["calorie_target"] == 3000


def test_a_week_the_browser_date_does_not_resolve_to_is_refused(fresh_db):
    _gaining_fast_week()
    suggestion_id = _review()["cut_review"]["suggestion"]["suggestion_id"]
    response = _decide(suggestion_id=suggestion_id, week_start=PREVIOUS["start"])
    assert response.status_code == 409
    assert _rows() == []


def test_a_week_start_that_is_not_a_monday_is_refused(fresh_db):
    _gaining_fast_week()
    suggestion_id = _review()["cut_review"]["suggestion"]["suggestion_id"]
    response = _decide(suggestion_id=suggestion_id,
                       week_start=(WEEK_START + timedelta(days=1)).isoformat())
    assert response.status_code == 422
    assert _rows() == []


def test_a_week_with_no_open_suggestion_is_refused(fresh_db):
    # No profile and no own rate: no band, so the rules offer nothing at all.
    _goals()
    _weigh(WEEK_START, 71.0)
    _weigh(WEEK_START + timedelta(days=6), 71.9)
    for offset in range(6):
        _eat(WEEK_START + timedelta(days=offset))
    assert _review()["cut_review"]["suggestion"] is None
    response = _decide(suggestion_id="a" * 16)
    assert response.status_code == 409
    assert "No weekly suggestion is open" in response.json()["detail"]
    assert _rows() == []


@pytest.mark.parametrize("field,value", [
    ("decision", "approve"),
    ("decision", "applied"),
    ("suggestion_id", "NOTHEX"),
    ("suggestion_id", "a" * 15),
    ("request_id", "short"),
    ("week_start", "not-a-date"),
])
def test_a_malformed_body_is_rejected_before_any_write(fresh_db, field, value):
    _gaining_fast_week()
    suggestion_id = _review()["cut_review"]["suggestion"]["suggestion_id"]
    body = {"request_id": _request_id(), "date": str(AS_OF), "week_start": WEEK["start"],
            "suggestion_id": suggestion_id, "decision": "approved", field: value}
    response = client.post(DECIDE, json=body, headers=auth_headers())
    assert response.status_code == 422
    assert _rows() == []


def test_the_client_cannot_smuggle_extra_fields(fresh_db):
    _gaining_fast_week()
    suggestion_id = _review()["cut_review"]["suggestion"]["suggestion_id"]
    response = client.post(DECIDE, headers=auth_headers(), json={
        "request_id": _request_id(), "date": str(AS_OF), "week_start": WEEK["start"],
        "suggestion_id": suggestion_id, "decision": "approved",
        "to_calorie_target": 1000})
    assert response.status_code == 422
    assert _rows() == []


# --------------------------------------------------------------------------- #
# Approve writes the target and the audit row together
# --------------------------------------------------------------------------- #

def test_approving_a_calorie_change_writes_the_target_and_names_what_it_replaced(fresh_db):
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    response = _decide(suggestion_id=suggestion["suggestion_id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["duplicate"] is False
    assert body["goals"]["calorie_target"] == 2850
    # Every other saved goal is untouched by an approved calorie change.
    assert body["goals"]["protein_target_g"] == 160
    assert client.get("/api/goals", headers=auth_headers()).json()["goals"] == body["goals"]
    rows = _rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["week_start"] == WEEK["start"] and row["week_end"] == WEEK["end"]
    assert row["suggestion_id"] == suggestion["suggestion_id"]
    assert (row["kind"], row["decision"], row["applied"]) == ("calorie_change", "approved", 1)
    assert (row["from_calorie_target"], row["to_calorie_target"]) == (3000, 2850)
    assert row["policy_id"] == cs.POLICY_ID
    assert row["policy_version"] == cs.POLICY_VERSION
    assert row["source"] == "user"
    assert row["decided_at"]
    # The audit keeps the numbers the rules actually read.
    evidence = json.loads(row["evidence_json"])
    assert evidence["observed_rate"] == suggestion["evidence"]["observed_rate"]
    assert evidence["calorie_target"] == 3000


def test_the_saved_goals_row_matches_what_the_settings_editor_writes(fresh_db):
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    assert _decide(suggestion_id=suggestion["suggestion_id"]).status_code == 200
    with connect() as conn:
        approved = json.loads(conn.execute(
            "SELECT value FROM app_settings WHERE key = 'goals'").fetchone()["value"])
    _goals(calorie_target=2850)
    with connect() as conn:
        edited = json.loads(conn.execute(
            "SELECT value FROM app_settings WHERE key = 'goals'").fetchone()["value"])
    assert approved.keys() == edited.keys()
    assert approved["calorie_target"] == edited["calorie_target"] == 2850
    assert "effective_date" in approved


def test_declining_records_the_answer_and_changes_no_goal(fresh_db):
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    response = _decide(suggestion_id=suggestion["suggestion_id"], decision="not_now")
    assert response.status_code == 200, response.text
    assert response.json()["goals"]["calorie_target"] == 3000
    row = _rows()[0]
    assert (row["decision"], row["applied"]) == ("not_now", 0)
    assert row["from_calorie_target"] is None and row["to_calorie_target"] is None
    assert client.get("/api/goals", headers=auth_headers()).json()["goals"]["calorie_target"] == 3000


def test_approving_a_suggestion_that_changes_nothing_writes_no_goal(fresh_db):
    """"Log more days first" is recordable, but it has no number to write."""
    _profile(WEEK_START - timedelta(days=30))
    _goals()
    _weigh(WEEK_START, 71.0)
    _weigh(WEEK_START + timedelta(days=6), 71.9)
    for offset in range(4):
        _eat(WEEK_START + timedelta(days=offset))
    suggestion = _review()["cut_review"]["suggestion"]
    assert suggestion["kind"] == "log_more_days"
    assert suggestion["changes_calorie_target"] is False
    assert _decide(suggestion_id=suggestion["suggestion_id"]).status_code == 200
    row = _rows()[0]
    assert (row["kind"], row["decision"], row["applied"]) == ("log_more_days", "approved", 0)
    assert row["to_calorie_target"] is None
    assert client.get("/api/goals", headers=auth_headers()).json()["goals"]["calorie_target"] == 3000


# --------------------------------------------------------------------------- #
# One decision per week, idempotent per request key
# --------------------------------------------------------------------------- #

def test_the_same_request_key_replays_without_writing_twice(fresh_db):
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    key = _request_id()
    first = _decide(suggestion_id=suggestion["suggestion_id"], request_id=key)
    assert first.status_code == 200 and first.json()["duplicate"] is False
    second = _decide(suggestion_id=suggestion["suggestion_id"], request_id=key)
    assert second.status_code == 200 and second.json()["duplicate"] is True
    assert second.json()["decision"] == first.json()["decision"]
    assert len(_rows()) == 1


def test_the_same_request_key_with_a_different_answer_is_a_conflict(fresh_db):
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    key = _request_id()
    assert _decide(suggestion_id=suggestion["suggestion_id"], request_id=key).status_code == 200
    clash = _decide(suggestion_id=suggestion["suggestion_id"], request_id=key,
                    decision="not_now")
    assert clash.status_code == 409
    assert "already used for a different" in clash.json()["detail"]
    assert len(_rows()) == 1
    assert _rows()[0]["decision"] == "approved"


def test_a_decided_week_is_never_offered_or_decided_again(fresh_db):
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    assert _decide(suggestion_id=suggestion["suggestion_id"]).status_code == 200
    again = _decide(suggestion_id=suggestion["suggestion_id"])
    assert again.status_code == 409
    assert "already been decided" in again.json()["detail"]
    assert len(_rows()) == 1
    # The review still shows what was decided, with no controls open.
    cut = _review()["cut_review"]
    assert cut["suggestion"]["open"] is False
    assert cut["suggestion"]["decided"]["decision"] == "approved"
    assert cut["suggestion"]["decided"]["to_calorie_target"] == 2850
    assert cut["suggestion"]["decided"]["applied"] is True


def test_the_audit_row_is_append_only_in_storage(fresh_db):
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    assert _decide(suggestion_id=suggestion["suggestion_id"]).status_code == 200
    with connect() as conn:
        for statement in (
            "UPDATE coaching_suggestion_decisions SET decision = 'not_now'",
            "DELETE FROM coaching_suggestion_decisions",
        ):
            with pytest.raises(sqlite3.IntegrityError) as error:
                conn.execute(statement)
            assert "append-only" in str(error.value)
    assert len(_rows()) == 1


def test_storage_refuses_a_second_decision_for_one_week_even_by_direct_sql(fresh_db):
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    assert _decide(suggestion_id=suggestion["suggestion_id"]).status_code == 200
    with connect() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO coaching_suggestion_decisions"
            "(request_id, week_start, week_end, suggestion_id, kind, decision, "
            "policy_id, policy_version, evidence_json) "
            "VALUES ('direct-abcdefgh', ?, ?, 'aaaaaaaaaaaaaaaa', 'no_change', "
            "'not_now', 'p', '1', '{}')",
            (WEEK["start"], WEEK["end"]),
        )


def test_storage_refuses_an_applied_row_that_names_no_targets(fresh_db):
    with connect() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO coaching_suggestion_decisions"
            "(request_id, week_start, week_end, suggestion_id, kind, decision, "
            "applied, policy_id, policy_version, evidence_json) "
            "VALUES ('direct-abcdefgh', ?, ?, 'aaaaaaaaaaaaaaaa', 'calorie_change', "
            "'approved', 1, 'p', '1', '{}')",
            (WEEK["start"], WEEK["end"]),
        )


# --------------------------------------------------------------------------- #
# Next week's review restates the decision, and claims nothing about it
# --------------------------------------------------------------------------- #

def test_next_weeks_review_restates_the_decision_beside_the_observed_pace(fresh_db):
    """The decision is about one week; the pace quoted is the following week's."""
    later = AS_OF + timedelta(days=7)
    reviewed = date.fromisoformat(wr.week_windows(later)["current_week"]["start"])
    assert reviewed == WEEK_START + timedelta(days=7)
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    assert _decide(suggestion_id=suggestion["suggestion_id"]).status_code == 200
    # The week after. S53: its weigh-ins average 72.005 kg against 71.45 kg the
    # week before, so the pace is +0.555 kg/week (first-to-last said +0.198).
    for offset, weight in ((0, 71.9), (3, 72.0), (5, 72.05), (6, 72.07)):
        _weigh(reviewed + timedelta(days=offset), weight)
    for offset in range(6):
        _eat(reviewed + timedelta(days=offset), calories=3000)
    cut = _review(later)["cut_review"]
    last = cut["last_decision"]
    assert last["week_start"] == WEEK["start"]
    assert last["decision"] == "approved" and last["applied"] is True
    assert last["action"] == "−150 kcal"
    assert last["pace_kg_per_week"] == pytest.approx(cut["change_kg_per_week"])
    assert last["summary"].startswith("Last week: −150 kcal → pace ")
    # Two recorded facts side by side; nothing scores the decision.
    lowered = last["summary"].lower()
    for banned in ("worked", "failed", "caused", "because", "helped", "success"):
        assert banned not in lowered, banned
    # The newly reviewed week has its own open suggestion again.
    assert cut["suggestion"]["week_start"] == reviewed.isoformat()
    assert cut["suggestion"]["open"] is True


def test_the_decision_adds_exactly_one_route_and_no_second_write_path(fresh_db):
    paths = [route.path for route in main.app.routes
             if getattr(route, "path", "").startswith("/api/coaching/weekly-suggestion")]
    assert paths == [DECIDE]
    route = next(item for item in main.app.routes if getattr(item, "path", None) == DECIDE)
    assert sorted(route.methods) == ["POST"]
