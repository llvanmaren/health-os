"""The optional weekly note, end to end (issue #29, S13 step 2).

Off by default, generated out of band, cached once per reviewed week, and never
shown unless the server itself accepted the text. These tests prove it:

* the review GET renders exactly as it did before whenever the gate is closed,
  and never generates, reserves, or calls anything;
* every disabled, over-cap, refused, timed-out and invented-number path ends in
  no note and no second attempt;
* one reviewed week costs at most one model call, whatever happens;
* the prompt carries no free text, no dates and no ids;
* the spend is recorded and reported, under the shared ceiling;
* the payload stays additive.

The transport is always a function returning a synthetic envelope. Nothing in
this file can reach api.anthropic.com.
"""

import json
import uuid
from datetime import date, timedelta

import pytest

from app import anthropic_note, coaching_note
from app import coaching_note_ledger as ledger
from app import db, main
from app import openai_vision as shared
from app import weekly_review as wr
from app.db import connect, init_db
from test_api import auth_headers, client

NOTE = "/api/coaching/weekly-note"
REVIEW = "/api/coaching/weekly-review"

AS_OF = date(2026, 10, 31)
WEEK = wr.week_windows(AS_OF)["current_week"]
WEEK_START = date.fromisoformat(WEEK["start"])

ACCEPTED = "Six logged days is solid work. Easing to 2850 kcal should steady the pace."


@pytest.fixture()
def fresh_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "note.db")
    init_db()
    return tmp_path


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-anthropic-key")
    monkeypatch.setenv("HEALTH_OS_ANTHROPIC_NOTE_ENABLED", "true")
    monkeypatch.setenv("HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS", "50")
    monkeypatch.delenv("HEALTH_OS_ANTHROPIC_NOTE_MODEL", raising=False)
    monkeypatch.delenv("HEALTH_OS_ANTHROPIC_NOTE_KILL_SWITCH", raising=False)


class Transport:
    """One synthetic provider. Records every request it is handed."""

    def __init__(self, response=None, error=None):
        self.requests = []
        self.response = response
        self.error = error

    def __call__(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return self.response

    @property
    def calls(self):
        return len(self.requests)

    def body(self, index=0):
        return json.loads(self.requests[index].body)


def envelope(text=ACCEPTED, **overrides):
    value = {"model": anthropic_note.DEFAULT_MODEL, "stop_reason": "end_turn",
             "content": [{"type": "text", "text": text}],
             "usage": {"input_tokens": 390, "output_tokens": 28}}
    value.update(overrides)
    return shared.ProviderResponse(200, json.dumps(value).encode())


def transport(monkeypatch, response=None, error=None):
    fake = Transport(response=response, error=error)
    monkeypatch.setattr("app.main.NOTE_TRANSPORT", fake, raising=False)
    return fake


# --------------------------------------------------------------------------- #
# A week worth a suggestion
# --------------------------------------------------------------------------- #

def _profile(effective_date):
    with connect() as conn:
        conn.execute(
            "INSERT INTO coaching_profile_revisions"
            "(request_id, effective_date, weight_direction, target_rate_kg_per_week, "
            "goal_weight_kg, pain_injury_status, nutrition_safety_status, source) "
            "VALUES (?, ?, 'gain', 0.2, 75.0, 'none', 'no_concern', 'user')",
            (f"profile-{uuid.uuid4().hex}", str(effective_date)),
        )
        conn.commit()


def _gaining_fast_week(start=WEEK_START):
    _profile(start - timedelta(days=30))
    assert client.put("/api/goals", headers=auth_headers(), json={
        "calorie_target": 3000, "protein_target_g": 160}).status_code == 200
    with connect() as conn:
        for offset, weight in ((0, 71.0), (2, 71.3), (4, 71.6), (6, 71.9)):
            conn.execute("INSERT INTO body_metrics(date, weight_kg, notes) VALUES (?, ?, '')",
                         (str(start + timedelta(days=offset)), weight))
        for offset in range(6):
            conn.execute(
                "INSERT INTO nutrition_entries(date, meal, food_name, serving, calories, "
                "protein_g, carbs_g, fat_g, fiber_g, source) "
                "VALUES (?, 'lunch', 'Food', '1', 3400, 180, 0, 0, 0, 'user')",
                (str(start + timedelta(days=offset)),),
            )
        conn.commit()


def _review(as_of=AS_OF):
    response = client.get(REVIEW, params={"date": str(as_of)}, headers=auth_headers())
    assert response.status_code == 200, response.text
    return response.json()


def _ask(*, suggestion_id=None, week_start=None, as_of=AS_OF, headers=None):
    if suggestion_id is None:
        suggestion = _review(as_of)["cut_review"]["suggestion"]
        suggestion_id = suggestion["suggestion_id"]
        week_start = week_start or suggestion["week_start"]
    body = {"date": str(as_of), "week_start": week_start or WEEK["start"],
            "suggestion_id": suggestion_id}
    return client.post(NOTE, json=body,
                       headers=auth_headers() if headers is None else headers)


def _rows():
    with connect() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM coaching_note_generations ORDER BY id").fetchall()]


# --------------------------------------------------------------------------- #
# Off by default
# --------------------------------------------------------------------------- #

def test_the_review_shows_no_note_and_calls_nothing_while_the_gate_is_closed(
        fresh_db, monkeypatch):
    fake = transport(monkeypatch)
    _gaining_fast_week()
    cut = _review()["cut_review"]
    assert cut["suggestion"]["note"] is None
    assert cut["suggestion"]["note_provider"] == "off"
    assert fake.calls == 0
    assert _rows() == []


def test_the_capability_block_reports_the_closed_gate_without_a_credential(
        fresh_db, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-anthropic-key")
    _gaining_fast_week()
    capability = _review()["coaching_note"]
    assert capability["state"] == "disabled"
    assert capability["reason"] == "not_enabled"
    assert capability["can_generate"] is False
    assert capability["spend"]["spent_cents"] == 0
    assert "synthetic-anthropic-key" not in json.dumps(capability)
    assert "api_key_present" not in capability


def test_asking_for_a_note_with_the_gate_closed_writes_nothing(fresh_db, monkeypatch):
    fake = transport(monkeypatch)
    _gaining_fast_week()
    response = _ask()
    assert response.status_code == 200
    assert response.json() == {"ok": True, "note": None, "reason": "not_enabled"}
    assert fake.calls == 0
    assert _rows() == []


@pytest.mark.parametrize("variable,value,reason", [
    ("HEALTH_OS_ANTHROPIC_NOTE_ENABLED", "false", "not_enabled"),
    ("HEALTH_OS_ANTHROPIC_NOTE_KILL_SWITCH", "true", "kill_switch_engaged"),
    ("ANTHROPIC_API_KEY", "", "missing_api_key"),
    ("HEALTH_OS_ANTHROPIC_NOTE_MODEL", "claude-other", "model_not_allowlisted"),
    ("HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS", "0", "cap_not_configured"),
])
def test_every_closed_gate_ends_in_no_note_and_no_call(
        fresh_db, enabled, monkeypatch, variable, value, reason):
    monkeypatch.setenv(variable, value)
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    response = _ask()
    assert response.status_code == 200
    assert response.json()["note"] is None
    assert response.json()["reason"] == reason
    assert fake.calls == 0
    assert _rows() == []
    assert _review()["cut_review"]["suggestion"]["note"] is None


# --------------------------------------------------------------------------- #
# The happy path
# --------------------------------------------------------------------------- #

def test_one_accepted_note_is_generated_stored_and_then_read_from_the_cache(
        fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    assert _review()["cut_review"]["suggestion"]["note"] is None
    response = _ask()
    assert response.status_code == 200
    assert response.json() == {"ok": True, "note": ACCEPTED, "reason": "ok"}
    assert fake.calls == 1
    # Later views read the cache: the review now carries the note, and asking
    # again neither calls the provider nor writes a second row.
    assert _review()["cut_review"]["suggestion"]["note"] == ACCEPTED
    assert _review()["cut_review"]["suggestion"]["note_provider"] == "anthropic"
    again = _ask()
    assert again.json() == {"ok": True, "note": ACCEPTED, "reason": "cached"}
    assert fake.calls == 1
    rows = _rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "ok" and rows[0]["note"] == ACCEPTED
    assert rows[0]["week_start"] == WEEK["start"]
    assert rows[0]["model"] == anthropic_note.DEFAULT_MODEL
    assert rows[0]["reserved_cents"] == anthropic_note.RESERVATION_CENTS


def test_the_prompt_carries_only_numbers_and_the_fixed_instruction(
        fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    _ask()
    body = fake.body()
    assert body["system"] == coaching_note.system_prompt()
    assert body["model"] == anthropic_note.DEFAULT_MODEL
    # Thinking off, explicitly, in the form this model accepts: without it the
    # provider spends the whole ceiling reasoning and the week gets no note.
    assert body["thinking"] == anthropic_note.THINKING_OFF[anthropic_note.DEFAULT_MODEL]
    sent = body["messages"][0]["content"][0]["text"]
    block = json.loads(sent)
    assert set(block) == {"goal", "pace", "food", "training", "suggestion", "last_week"}
    assert block["pace"]["weight_direction"] in ("gaining", "losing", "flat")
    for forbidden in ("Food", "lunch", WEEK["start"], WEEK["end"], "2026", "owner",
                      "suggestion_id", "evidence", "policy"):
        assert forbidden not in sent, forbidden


def test_the_spend_is_recorded_and_reported_under_the_shared_ceiling(
        fresh_db, enabled, monkeypatch):
    transport(monkeypatch, envelope())
    _gaining_fast_week()
    _ask()
    capability = _review()["coaching_note"]
    assert capability["state"] == "enabled"
    assert capability["spend"]["spent_cents"] == anthropic_note.RESERVATION_CENTS
    assert capability["spend"]["cap_cents"] == 50
    assert capability["spend"]["notes"] == 1
    assert capability["spend"]["shared_cap_cents"] == ledger.SHARED_HARD_CAP_CENTS
    assert capability["spend"]["usage_month"] == ledger.utc_month()
    assert capability["can_generate"] is False  # this week is already generated


# --------------------------------------------------------------------------- #
# Everything that can go wrong ends in no note
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("text,reason", [
    ("Great week. Try 2750 kcal a day instead.", "invented_number"),
    ("This will treat the plateau.", "banned_word"),
    # Three sentences are trimmed to two, and the two that are kept are then
    # judged like any other note: "Two" is a number the input never contained.
    ("One. Two. Three.", "invented_number"),
    ("   ", "empty"),
    ("**Bold** week.", "unsupported_characters"),
])
def test_an_answer_the_guard_refuses_is_never_shown_or_stored(
        fresh_db, enabled, monkeypatch, text, reason):
    fake = transport(monkeypatch, envelope(text))
    _gaining_fast_week()
    response = _ask()
    assert response.status_code == 200
    assert response.json() == {"ok": True, "note": None, "reason": reason}
    rows = _rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "rejected" and rows[0]["outcome"] == reason
    assert rows[0]["note"] == ""
    assert _review()["cut_review"]["suggestion"]["note"] is None
    # The week has had its one call: a refused answer is not retried.
    assert _ask().json()["reason"] == "already_generated"
    assert fake.calls == 1


RAMBLING = ("Solid work this week and the pace is sitting above the band you asked for "
            * 5).strip() + "."
"""One sentence, far past the card. Nothing in it can be trimmed to fit."""


def test_an_answer_with_no_sentence_short_enough_is_refused_and_never_stored(
        fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope(RAMBLING))
    _gaining_fast_week()
    assert _ask().json() == {"ok": True, "note": None, "reason": "too_long"}
    rows = _rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "rejected" and rows[0]["outcome"] == "too_long"
    assert rows[0]["note"] == ""
    assert _review()["cut_review"]["suggestion"]["note"] is None
    assert fake.calls == 1


def test_an_over_long_answer_is_trimmed_to_the_sentence_that_fits(
        fresh_db, enabled, monkeypatch):
    kept = "Six logged days is solid work."
    transport(monkeypatch, envelope(f"{kept} {RAMBLING}"))
    _gaining_fast_week()
    assert _ask().json() == {"ok": True, "note": kept, "reason": "ok"}
    rows = _rows()
    assert len(rows) == 1 and rows[0]["status"] == "ok"
    # Only the text the card shows is stored; the dropped tail leaves no trace.
    assert rows[0]["note"] == kept
    assert _review()["cut_review"]["suggestion"]["note"] == kept


THREE_SENTENCES = ("Six logged days is solid work. The pace is above the band. "
                   "Keep weighing in.")
"""Well inside the card, and one sentence past what it may show."""


def test_a_short_answer_of_three_sentences_is_trimmed_to_two_and_shown(
        fresh_db, enabled, monkeypatch):
    # The live week 2026-10-26: 78 output tokens, under the card's width, and
    # shown nothing at all because it was three sentences instead of two.
    assert len(THREE_SENTENCES) <= coaching_note.MAX_NOTE_CHARS
    kept = "Six logged days is solid work. The pace is above the band."
    fake = transport(monkeypatch, envelope(THREE_SENTENCES))
    _gaining_fast_week()
    assert _ask().json() == {"ok": True, "note": kept, "reason": "ok"}
    assert fake.calls == 1
    rows = _rows()
    assert len(rows) == 1 and rows[0]["status"] == "ok"
    assert rows[0]["note"] == kept
    assert rows[0]["reserved_cents"] == anthropic_note.RESERVATION_CENTS
    assert _review()["cut_review"]["suggestion"]["note"] == kept


def test_a_week_spent_on_an_older_prompt_version_gets_one_more_attempt(
        fresh_db, enabled, monkeypatch):
    # Both attempts used up against the prompt of the day, refused for the
    # answer's shape. Correcting the prompt is what reopens the week — once.
    fake = transport(monkeypatch, envelope(RAMBLING))
    _gaining_fast_week()
    assert _ask().json()["reason"] == "too_long"
    assert _ask().json()["reason"] == "too_long"
    assert _ask().json()["reason"] == "already_generated"
    assert fake.calls == ledger.MAX_ATTEMPTS
    assert _review()["coaching_note"]["can_generate"] is False

    monkeypatch.setattr(ledger, "PROMPT_VERSION", "99")
    assert _review()["coaching_note"]["week_generated"] is False
    assert _review()["coaching_note"]["can_generate"] is True
    third = transport(monkeypatch, envelope(ACCEPTED))
    assert _ask().json() == {"ok": True, "note": ACCEPTED, "reason": "ok"}
    assert third.calls == 1
    rows = _rows()
    assert len(rows) == 1 and rows[0]["note"] == ACCEPTED
    assert rows[0]["prompt_version"] == "99"
    # Three attempts, three cents: the reopened call is counted, not free.
    assert rows[0]["reserved_cents"] == 3 * anthropic_note.RESERVATION_CENTS
    assert _review()["coaching_note"]["can_generate"] is False


def test_a_week_whose_only_failure_was_length_gets_one_more_chance(
        fresh_db, enabled, monkeypatch):
    first = transport(monkeypatch, envelope(RAMBLING))
    _gaining_fast_week()
    assert _ask().json()["reason"] == "too_long"
    assert first.calls == 1
    # The owner would otherwise never see a note for this week at all.
    assert _review()["coaching_note"]["week_generated"] is False
    assert _review()["coaching_note"]["can_generate"] is True

    second = transport(monkeypatch, envelope(ACCEPTED))
    assert _ask().json() == {"ok": True, "note": ACCEPTED, "reason": "ok"}
    assert second.calls == 1
    rows = _rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "ok" and rows[0]["note"] == ACCEPTED
    # Two attempts, two cents: the regeneration is counted, not free.
    assert rows[0]["reserved_cents"] == 2 * anthropic_note.RESERVATION_CENTS
    assert _review()["cut_review"]["suggestion"]["note"] == ACCEPTED
    assert _review()["coaching_note"]["can_generate"] is False
    assert _review()["coaching_note"]["spend"]["spent_cents"] == 2


def test_a_second_length_failure_ends_the_week(fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope(RAMBLING))
    _gaining_fast_week()
    assert _ask().json()["reason"] == "too_long"
    assert _ask().json()["reason"] == "too_long"
    assert fake.calls == 2
    # Bounded: the third ask costs nothing and asks nobody.
    assert _ask().json() == {"ok": True, "note": None, "reason": "already_generated"}
    assert fake.calls == 2
    assert _rows()[0]["reserved_cents"] == 2 * anthropic_note.RESERVATION_CENTS
    assert _review()["coaching_note"]["can_generate"] is False


def test_a_regeneration_that_would_pass_the_monthly_cap_is_refused(
        fresh_db, enabled, monkeypatch):
    monkeypatch.setenv("HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS",
                       str(anthropic_note.RESERVATION_CENTS))
    fake = transport(monkeypatch, envelope(RAMBLING))
    _gaining_fast_week()
    assert _ask().json()["reason"] == "too_long"
    assert _ask().json() == {"ok": True, "note": None, "reason": "monthly_cap_reached"}
    assert fake.calls == 1
    assert _rows()[0]["reserved_cents"] == anthropic_note.RESERVATION_CENTS


@pytest.mark.parametrize("error,reason", [
    (shared.ProviderTimeout("slow"), "provider_timeout"),
    (shared.ProviderUnreachable("down"), "provider_unreachable"),
])
def test_a_timeout_or_a_network_failure_leaves_the_card_exactly_as_it_was(
        fresh_db, enabled, monkeypatch, error, reason):
    fake = transport(monkeypatch, error=error)
    _gaining_fast_week()
    before = _review()["cut_review"]
    response = _ask()
    assert response.status_code == 200
    assert response.json() == {"ok": True, "note": None, "reason": reason}
    after = _review()["cut_review"]
    assert after["suggestion"]["note"] is None
    assert {k: v for k, v in after.items() if k != "suggestion"} == {
        k: v for k, v in before.items() if k != "suggestion"}
    assert _rows()[0]["status"] == "failed"
    assert fake.calls == 1


@pytest.mark.parametrize("overrides,reason", [
    ({"stop_reason": "max_tokens",
      "content": [{"type": "thinking", "thinking": "", "signature": "sig"}]},
     "provider_output_incomplete"),
    ({"content": [{"type": "thinking", "thinking": "", "signature": "sig"}]},
     "provider_output_invalid"),
])
def test_an_answer_that_is_nothing_but_thinking_stores_no_note(
        fresh_db, enabled, monkeypatch, overrides, reason):
    # The live failure: one real week came back as a single empty thinking block.
    fake = transport(monkeypatch, envelope(**overrides))
    _gaining_fast_week()
    response = _ask()
    assert response.status_code == 200
    assert response.json() == {"ok": True, "note": None, "reason": reason}
    assert _rows()[0]["status"] == "failed" and _rows()[0]["outcome"] == reason
    assert _review()["cut_review"]["suggestion"]["note"] is None
    assert fake.calls == 1


def test_a_note_written_beside_a_reasoning_block_is_still_shown(
        fresh_db, enabled, monkeypatch):
    transport(monkeypatch, envelope(content=[
        {"type": "thinking", "thinking": "weighing it up", "signature": "sig"},
        {"type": "text", "text": ACCEPTED},
    ]))
    _gaining_fast_week()
    assert _ask().json() == {"ok": True, "note": ACCEPTED, "reason": "ok"}
    assert _review()["cut_review"]["suggestion"]["note"] == ACCEPTED


def test_a_provider_error_response_is_recorded_as_one_failed_attempt(
        fresh_db, enabled, monkeypatch):
    transport(monkeypatch, shared.ProviderResponse(500, b"{}"))
    _gaining_fast_week()
    assert _ask().json()["reason"] == "provider_unavailable"
    assert _rows()[0]["status"] == "failed"


def test_a_month_over_its_cap_asks_for_nothing(fresh_db, enabled, monkeypatch):
    monkeypatch.setenv("HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS", "1")
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    month = ledger.utc_month()
    with connect() as conn:
        ledger.reserve(conn, week_start="2026-10-05", week_end="2026-10-11",
                       suggestion_id="other", input_fingerprint="b" * 64,
                       usage_month=month, cap_cents=1,
                       model=anthropic_note.DEFAULT_MODEL)
    response = _ask()
    assert response.json() == {"ok": True, "note": None, "reason": "monthly_cap_reached"}
    assert fake.calls == 0
    assert _review()["cut_review"]["suggestion"]["note"] is None
    assert _review()["coaching_note"]["can_generate"] is False


def test_a_week_with_no_suggestion_asks_for_nothing(fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    # No profile, no goals, no logging: the review earns no suggestion at all.
    response = _ask(suggestion_id="0" * 16, week_start=WEEK["start"])
    assert response.status_code == 409
    assert fake.calls == 0
    assert _rows() == []


def test_a_suggestion_id_the_server_did_not_produce_is_refused(
        fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    response = _ask(suggestion_id="f" * 16, week_start=WEEK["start"])
    assert response.status_code == 409
    assert fake.calls == 0
    assert _rows() == []


def test_a_week_the_client_did_not_render_is_refused(fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    suggestion = _review()["cut_review"]["suggestion"]
    response = _ask(suggestion_id=suggestion["suggestion_id"], week_start="2026-10-05")
    assert response.status_code == 409
    assert fake.calls == 0
    assert _rows() == []


def test_a_cached_note_is_withheld_once_the_weeks_numbers_move(
        fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    assert _ask().json()["note"] == ACCEPTED
    assert _review()["cut_review"]["suggestion"]["note"] == ACCEPTED
    # One more logged day changes the numbers the note was written from.
    with connect() as conn:
        conn.execute(
            "INSERT INTO nutrition_entries(date, meal, food_name, serving, calories, "
            "protein_g, carbs_g, fat_g, fiber_g, source) "
            "VALUES (?, 'dinner', 'Food', '1', 3400, 180, 0, 0, 0, 'user')",
            (str(WEEK_START + timedelta(days=6)),),
        )
        conn.commit()
    assert _review()["cut_review"]["suggestion"]["note"] is None
    # And the week is not regenerated: it already had its one call.
    assert _ask().json()["reason"] == "already_generated"
    assert fake.calls == 1


# --------------------------------------------------------------------------- #
# The endpoint boundary
# --------------------------------------------------------------------------- #

def test_the_note_endpoint_needs_a_session(fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    client.cookies.clear()
    response = client.post(NOTE, json={"date": str(AS_OF), "week_start": WEEK["start"],
                                       "suggestion_id": "0" * 16})
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store, private"
    assert fake.calls == 0
    assert _rows() == []


def test_the_note_endpoint_needs_the_csrf_token(fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    auth_headers()
    response = _ask(suggestion_id="0" * 16, headers={})
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store, private"
    assert fake.calls == 0
    assert _rows() == []


def test_the_note_response_is_never_cacheable(fresh_db, enabled, monkeypatch):
    transport(monkeypatch, envelope())
    _gaining_fast_week()
    response = _ask()
    assert response.headers["Cache-Control"] == "no-store, private"


def test_a_malformed_date_is_refused_before_anything_is_read(
        fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    response = client.post(NOTE, headers=auth_headers(), json={
        "date": "not-a-date", "week_start": WEEK["start"], "suggestion_id": "0" * 16})
    assert response.status_code == 422
    assert fake.calls == 0


def test_the_review_payload_stays_additive(fresh_db, enabled, monkeypatch):
    transport(monkeypatch, envelope())
    _gaining_fast_week()
    payload = _review()
    cut = payload["cut_review"]
    assert {"food_days", "missing", "change_kg_per_week", "verdict", "verdict_status",
            "goal", "bands", "has_reviewed_week", "key_lifts", "weight_chart",
            "suggestion", "last_decision"} <= cut.keys()
    assert {"note", "note_provider"} <= cut["suggestion"].keys()
    assert "coaching_note" in payload


def test_an_older_database_without_the_table_renders_the_review_unchanged(
        fresh_db, enabled, monkeypatch):
    transport(monkeypatch, envelope())
    _gaining_fast_week()
    with connect() as conn:
        conn.executescript("DROP TABLE coaching_note_generations;")
        conn.commit()
    cut = _review()["cut_review"]
    assert cut["suggestion"]["note"] is None
    assert cut["suggestion"]["kind"] == "calorie_change"
    assert _review()["coaching_note"]["spend"]["spent_cents"] == 0


def test_reading_the_review_never_generates_a_note(fresh_db, enabled, monkeypatch):
    fake = transport(monkeypatch, envelope())
    _gaining_fast_week()
    for _ in range(3):
        _review()
    assert fake.calls == 0
    assert _rows() == []


def test_the_real_transport_is_never_the_default_in_tests():
    assert main.NOTE_TRANSPORT is None
    assert main._note_transport() is anthropic_note.urllib_transport
