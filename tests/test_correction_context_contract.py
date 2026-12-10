"""Truth contract for the dashboard contexts returned by entry corrections."""

import sqlite3
import hashlib
import pytest
from pathlib import Path


from app import entry_corrections as edits
from app import nutrition_knowledge as knowledge
from app.db_schema import SCHEMA
from test_entry_corrections import domain, save, request


def test_reviewed_move_and_lost_response_retry_retain_both_context_envelopes(domain):
    edits, conn, entry_id = domain
    destination = "2026-09-09"
    result, body = save(domain, dict(request(), date=destination), key="synthetic-context-loss-0001")
    from app.routers.nutrition_history import nutrition_entries_payload
    for day in ("2026-09-08", destination):
        context = result["contexts"][day]
        diary = nutrition_entries_payload(conn, day)
        expected = knowledge.round_like_diary(diary["nutrient_knowledge"]) if diary["entries"] else knowledge.empty()
        assert context["summary"]["nutrient_knowledge"] == expected
        # Canonical summary API shape: unchanged numeric totals plus knowledge.
        assert set(expected) == set(knowledge.NUTRIENT_KEYS)
        assert context["goals"] == {}
    with conn:
        retried = edits.commit_change(conn, entry_id, body)
    assert retried["duplicate"] is True
    assert retried["contexts"] == result["contexts"]
    assert conn.execute("SELECT count(*) FROM nutrition_entry_corrections").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM nutrition_entries").fetchone()[0] == 1



def connection():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def add_entry(conn, day, calories, protein):
    cursor = conn.execute(
        """INSERT INTO nutrition_entries
        (date,meal,food_name,serving,calories,protein_g,carbs_g,fat_g,fiber_g,
         sugar_g,saturated_fat_g,sodium_mg)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (day, "Lunch", "Synthetic", "one", calories, protein, 0, 0, 0, 0, 0, 0),
    )
    return cursor.lastrowid


def test_entry_context_uses_canonical_aggregate_after_rounding_and_beats_summary():
    conn = connection()
    day = "2026-09-08"
    first = add_entry(conn, day, 0, 0.04)
    second = add_entry(conn, day, 1, 0.04)
    third = add_entry(conn, day, 2, 0)
    conn.execute("INSERT INTO nutrition_days(date,calories,protein_g) VALUES (?,?,?)", (day, 999, 999))

    known_zero = knowledge.from_explicit_values({key: 0 for key in knowledge.NUTRIENT_KEYS})
    first_truth = knowledge.from_explicit_values({key: 0 for key in knowledge.NUTRIENT_KEYS})
    first_truth["protein_g"].update(known_total=0.04, value=0.04)
    unknown = knowledge.from_explicit_values({})
    unverified = knowledge.unverified()
    knowledge.store(conn, "entry", first, first_truth)
    knowledge.store(conn, "entry", second, unknown)
    knowledge.store(conn, "entry", third, unverified)

    context = edits.date_context(conn, day)
    summary = context["summary"]
    expected = knowledge.round_like_diary(knowledge.aggregate((first_truth, unknown, unverified)))
    assert summary["source"] == "entries"
    assert summary["calories"] == 3
    assert summary["protein_g"] == 0.1
    assert summary["nutrient_knowledge"] == expected
    assert summary["nutrient_knowledge"]["calories"] == {
        "known_total": 0.0,
        "known_count": 1,
        "unknown_count": 1,
        "unverified_count": 1,
        "value": None,
    }
    assert known_zero["calories"]["value"] == 0.0
    conn.close()


def test_summary_and_empty_contexts_fail_closed_without_fabricating_zero():
    conn = connection()
    valid_day, absent_day, malformed_day, empty_day = (
        "2026-09-09", "2026-09-10", "2026-09-11", "2026-09-12"
    )
    for day in (valid_day, absent_day, malformed_day):
        conn.execute("INSERT INTO nutrition_days(date,calories) VALUES (?,?)", (day, 0))
    valid = knowledge.from_explicit_values({key: 0 for key in knowledge.NUTRIENT_KEYS})
    knowledge.store(conn, "day_summary", valid_day, valid)
    conn.execute(
        "INSERT INTO nutrition_knowledge(entity_kind,entity_key,knowledge_json) VALUES ('day_summary',?,'{}')",
        (malformed_day,),
    )

    assert edits.date_context(conn, valid_day)["summary"]["nutrient_knowledge"] == valid
    for day in (absent_day, malformed_day):
        facts = edits.date_context(conn, day)["summary"]["nutrient_knowledge"]
        assert all(fact["unverified_count"] == 1 and fact["value"] is None for fact in facts.values())
    empty = edits.date_context(conn, empty_day)["summary"]
    assert empty["source"] == "empty"
    assert empty["nutrient_knowledge"] == knowledge.empty()
    conn.close()


def test_fractional_known_values_round_only_after_aggregation():
    conn = connection()
    day = "2026-09-13"
    ids = [add_entry(conn, day, 0, 0.04), add_entry(conn, day, 0, 0.04)]
    for entry_id in ids:
        truth = knowledge.from_explicit_values({key: 0 for key in knowledge.NUTRIENT_KEYS})
        truth["protein_g"].update(known_total=0.04, value=0.04)
        knowledge.store(conn, "entry", entry_id, truth)
    fact = edits.date_context(conn, day)["summary"]["nutrient_knowledge"]["protein_g"]
    assert sum(knowledge.round_like_diary(knowledge.load(conn, "entry", entry_id))["protein_g"]["value"] for entry_id in ids) == 0.0
    assert fact["known_count"] == 2
    assert fact["known_total"] == 0.1
    assert fact["value"] == 0.1
    conn.close()


@pytest.fixture
def isolated_context_auth(monkeypatch, tmp_path):
    """Own DB and credentials for this case; MonkeyPatch restores every binding."""
    from app import db, auth
    path = tmp_path / "context.db"
    password = "synthetic-test-password"
    digest = "pbkdf2_sha256$120000$testsalt$" + hashlib.pbkdf2_hmac(
        "sha256", password.encode(), b"testsalt", 120000
    ).hex()
    monkeypatch.setenv("HEALTH_OS_DB", str(path))
    monkeypatch.setenv("HEALTH_OS_ADMIN_USERNAME", "synthetic-context-user")
    monkeypatch.setenv("HEALTH_OS_ADMIN_PASSWORD_HASH", digest)
    monkeypatch.setenv("HEALTH_OS_COOKIE_SECURE", "false")
    monkeypatch.setattr(db, "DB_PATH", Path(path))
    db.init_db()
    # Stored credentials take precedence, so explicitly bind them too.
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO app_settings(key,value) VALUES ('admin_password_hash',?)", (digest,))
    conn.close()
    assert auth.configured_password_hash() == digest
    assert auth.verify_password(password, digest)
    yield password


def test_authenticated_move_context_matches_actual_canonical_status_on_both_dates(isolated_context_auth):
    from datetime import date
    import os
    from fastapi import Request, Response
    from app import auth, main as api
    response = Response()
    req = Request({'type':'http','method':'POST','path':'/api/auth/login','headers':[],'client':('synthetic',1)})
    login = auth.login(auth.LoginRequest(username=os.environ['HEALTH_OS_ADMIN_USERNAME'], password=isolated_context_auth), response, req)
    token = response.headers['set-cookie'].split('=',1)[1].split(';',1)[0]
    user = auth.require_user(token)
    req = Request({'type':'http','method':'POST','path':'/api/nutrition','headers':[]})
    assert auth.require_csrf(req, user, login['csrf_token']) == user
    origin, destination = date(2026,9,14), date(2026,9,15)
    api.upsert_nutrition(origin, api.NutritionDay(date=origin, calories=700, protein_g=70, carbs_g=60, fat_g=20), user)
    created = api.create_nutrition_entry(origin, api.NutritionEntry(date=origin, meal='Lunch', food_name='Synthetic API entry', serving='one', calories=101, protein_g=10.04), user)
    body = edits.ChangeRequest(action='edit', expected_revision=0, date=destination, meal='Lunch', notes='', multiplier=1)
    review = api.review_logged_entry(created['id'], body, user)
    commit = edits.CommitChange(**body.model_dump(), review_fingerprint=review['review_fingerprint'], idempotency_key='synthetic-api-context-0001')
    result = api.correct_logged_entry(created['id'], commit, user)
    for day in (origin, destination):
        canonical = api.status(user, day)
        assert result['contexts'][day.isoformat()]['summary']['nutrient_knowledge'] == canonical['nutrition']['nutrient_knowledge']
    retried = api.correct_logged_entry(created['id'], commit, user)
    assert retried['duplicate'] is True
    assert retried['contexts'] == result['contexts']
