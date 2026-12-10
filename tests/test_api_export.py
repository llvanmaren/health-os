"""One tap, one file: the owner's whole record out of Health OS (S14).

Health OS is a single-owner app, so an export is the whole database minus the
few tables that are not the owner's own record. These tests hold the two
promises that make such a file trustworthy:

* **Nothing is silently missing.** The exported table list is re-derived here
  from the live schema, not written down, so a table a later slice adds either
  shows up in the export or fails this file.
* **Nothing is in it that should not be.** Session material, the provider spend
  ledgers and credential-shaped settings are absent, and the envelope itself
  says which tables it leaves out and why.

Every database here is pytest's own temporary file; the seeded rows are
synthetic.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from app import db, export
from app.db import init_db
from test_api import auth_headers, client

EXPORT = "/api/export"


@pytest.fixture()
def fresh_db(monkeypatch, tmp_path):
    """An isolated, freshly initialized synthetic database for one test."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "export.db")
    init_db()
    return tmp_path / "export.db"


def live_tables(path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    finally:
        conn.close()
    return {name for (name,) in rows}


def seed_owner_data(headers: dict[str, str]) -> None:
    """A little of everything the owner actually logs."""
    assert client.put("/api/nutrition/2026-10-05", json={
        "date": "2026-10-05", "calories": 2410, "protein_g": 181.0, "carbs_g": 250.0,
        "fat_g": 70.0, "fiber_g": 35.0, "notes": "S14 synthetic export day",
    }, headers=headers).status_code == 200
    assert client.post("/api/body-metrics", json={
        "date": "2026-10-05", "weight_kg": 81.9, "body_fat_pct": 14.2,
        "idempotency_key": "s14-export-body-01",
    }, headers=headers).status_code == 200
    assert client.post("/api/workouts", json={
        "date": "2026-10-05", "title": "S14 synthetic session",
        "sets": [{"exercise": "Back Squat", "set_index": 1, "weight_kg": 100.0, "reps": 5}],
        "idempotency_key": "s14-export-workout-01",
    }, headers=headers).status_code == 200
    assert client.put("/api/goals", json={
        "calorie_target": 2600, "protein_target_g": 180.0, "notes": "S14 synthetic goal",
    }, headers=headers).status_code == 200


def test_export_requires_a_session():
    """Logged out is 401 — the same guard every other private read uses."""
    client.cookies.clear()
    response = client.get(EXPORT)
    assert response.status_code == 401
    assert response.json()["detail"] == "Authentication required"
    assert response.headers["Cache-Control"] == "no-store, private"


def test_export_is_a_dated_json_attachment():
    auth_headers()
    response = client.get(EXPORT)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["content-disposition"] == (
        f'attachment; filename="{export.export_filename()}"'
    )
    assert response.headers["Cache-Control"] == "no-store, private"


def test_export_filename_is_the_owners_calendar_day():
    from datetime import date

    assert export.export_filename(date(2026, 10, 5)) == "health-os-export-2026-10-05.json"


def test_export_envelope_carries_its_version_and_time():
    auth_headers()
    payload = client.get(EXPORT).json()
    assert payload["app"] == "personal-health-os"
    assert payload["schema_version"] == export.SCHEMA_VERSION
    # A real timestamp, not a placeholder: parseable and zone-aware.
    from datetime import datetime

    assert datetime.fromisoformat(payload["exported_at"]).tzinfo is not None


def test_export_contains_every_table_it_does_not_exclude():
    """Derived from the schema, so a new table cannot be silently missed."""
    auth_headers()
    payload = client.get(EXPORT).json()
    tables = live_tables(db.DB_PATH)
    assert set(export.EXCLUDED_TABLES) <= tables, "a stale exclusion names no live table"
    assert set(payload["tables"]) == tables - set(export.EXCLUDED_TABLES)
    # The owner's own record, named explicitly, so a refactor cannot quietly
    # reclassify any of it as something the export may skip.
    for table in ("nutrition_days", "nutrition_entries", "workouts", "workout_sets",
                  "body_metrics", "app_settings", "pantry_items", "shopping_list_items",
                  "personal_food_versions", "foods", "recipes", "meal_templates",
                  "coaching_profile_revisions", "coaching_suggestion_decisions",
                  "readiness_checkin_revisions"):
        assert table in payload["tables"], table


def test_export_omits_sessions_spend_ledgers_and_shared_reference_data():
    auth_headers()
    payload = client.get(EXPORT).json()
    for table in ("auth_sessions", "vision_spend_reservations", "coaching_note_generations",
                  "cnf_reference_foods", "cnf_reference_aliases",
                  "cnf_reference_portions", "cnf_reference_imports"):
        assert table not in payload["tables"], table
        # The file says what it leaves out, and why.
        assert len(payload["excluded_tables"][table]) > 40
    assert set(payload["excluded_tables"]) == set(export.EXCLUDED_TABLES)
    assert "sqlite_sequence" not in payload["tables"]


def test_export_withholds_the_admin_password_hash():
    auth_headers()
    payload = client.get(EXPORT).json()
    keys = {row["key"] for row in payload["tables"]["app_settings"]}
    assert "admin_password_hash" not in keys
    assert "admin_password_hash" not in json.dumps(payload)
    # Withholding one key must not cost the owner the rest of their settings.
    assert export.CREDENTIAL_SETTING_KEY.search("admin_password_hash")
    assert not export.CREDENTIAL_SETTING_KEY.search("goals")
    assert not export.CREDENTIAL_SETTING_KEY.search("workout_templates")


def test_seeded_database_round_trips_through_json_loads(fresh_db):
    """Everything the owner logged comes back out of a re-parsed file."""
    client.cookies.clear()
    headers = auth_headers()
    seed_owner_data(headers)
    response = client.get(EXPORT)
    assert response.status_code == 200
    payload = json.loads(response.text)
    assert json.loads(json.dumps(payload)) == payload

    days = payload["tables"]["nutrition_days"]
    assert [row["date"] for row in days] == ["2026-10-05"]
    assert days[0]["calories"] == 2410 and days[0]["notes"] == "S14 synthetic export day"
    assert [row["weight_kg"] for row in payload["tables"]["body_metrics"]] == [81.9]
    assert [row["title"] for row in payload["tables"]["workouts"]] == ["S14 synthetic session"]
    assert [row["exercise"] for row in payload["tables"]["workout_sets"]] == ["Back Squat"]
    goals = [row for row in payload["tables"]["app_settings"] if row["key"] == "goals"]
    assert json.loads(goals[0]["value"])["calorie_target"] == 2600
    # The derived history a correction leaves behind travels with the record.
    assert payload["tables"]["nutrition_day_revisions"], "revision history exported"
    assert payload["tables"]["workout_revisions"], "revision history exported"


def test_export_writes_nothing(fresh_db):
    client.cookies.clear()
    headers = auth_headers()
    seed_owner_data(headers)
    before = fresh_db.read_bytes()
    assert client.get(EXPORT).status_code == 200
    assert client.get(EXPORT).status_code == 200
    assert fresh_db.read_bytes() == before


def test_every_exclusion_states_a_reason():
    for table, reason in export.EXCLUDED_TABLES.items():
        assert isinstance(reason, str) and len(reason) > 40, table
