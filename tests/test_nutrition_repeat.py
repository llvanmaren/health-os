"""Tests for the reviewed "Repeat" reuse of a logged diary entry.

Repeat skips the finder/search but must NOT append on the first tap: it opens a
review sheet built from the entry's exact stored snapshot, and only an explicit,
authenticated + CSRF-protected confirm appends an independent copy. The confirm
carries a client-generated idempotency key so an ambiguous retry, double-submit,
or replay returns the original row instead of duplicating it.

Invariants exercised here:
  * preview writes nothing and returns the exact stored snapshot (never the
    current catalog), with the default target = source date + source meal;
  * confirm copies the full immutable snapshot and never mutates the original;
  * catalog edits made after the original log never change a repeat;
  * target date/meal are reviewable and applied when supplied;
  * a stale/deleted source surfaces as 404 and records no operation;
  * idempotency: same key => same row, no duplicate (incl. the concurrent race);
  * auth + CSRF are required; nothing is appended when they are missing.
"""

import os
import tempfile

TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEST_DB.close()
os.environ.setdefault("HEALTH_OS_DB", TEST_DB.name)
os.environ.setdefault("HEALTH_OS_ADMIN_USERNAME", "owner")
os.environ.setdefault(
    "HEALTH_OS_ADMIN_PASSWORD_HASH",
    "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7",
)
os.environ.setdefault("HEALTH_OS_COOKIE_SECURE", "false")

import pathlib
import shutil
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

from app.main import app
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

client = TestClient(app)
REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# A valid key mirrors the client's `repeat-<uuid>` shape and the server's
# `[A-Za-z0-9._-]{8,200}` contract.
def key(suffix: str) -> str:
    return f"repeat-0000-{suffix}"


def auth_headers() -> dict[str, str]:
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def clear_catalog():
    from app.db import connect

    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods")
        conn.execute("DELETE FROM nutrition_entry_operations")


def operation_count() -> int:
    from app.db import connect

    with connect() as conn:
        return conn.execute("SELECT count(*) FROM nutrition_entry_operations").fetchone()[0]


def entries_on(date: str) -> list[dict]:
    return client.get(f"/api/nutrition/{date}/entries").json()["entries"]


def _manual_entry(date: str, headers, **overrides) -> dict:
    payload = {
        "date": date,
        "meal": "Lunch",
        "food_name": "Greek yogurt",
        "serving": "170 g",
        "calories": 100,
        "protein_g": 17.0,
        "carbs_g": 6.0,
        "fat_g": 0.5,
        "fiber_g": 0.0,
        "sugar_g": 5.0,
        "saturated_fat_g": 0.3,
        "sodium_mg": 60.0,
        "notes": "plain, 2%",
    }
    payload.update(overrides)
    response = client.post(f"/api/nutrition/{date}/entries", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# --------------------------------------------------------------------------
# Preview — reads the stored snapshot, writes nothing.
# --------------------------------------------------------------------------

def test_preview_returns_stored_snapshot_and_writes_nothing():
    headers = auth_headers()
    clear_catalog()
    created = _manual_entry("2026-07-10", headers)
    entry_id = created["id"]

    response = client.get(f"/api/nutrition/entries/{entry_id}/repeat/preview")
    assert response.status_code == 200, response.text
    preview = response.json()["preview"]

    assert preview["source_entry_id"] == entry_id
    assert preview["food_name"] == "Greek yogurt"
    assert preview["serving"] == "170 g"
    assert preview["source"] == "manual"
    # Default target = the source entry's own date + meal (never hidden).
    assert preview["default_date"] == "2026-07-10"
    assert preview["default_meal"] == "Lunch"
    assert preview["meals"] == ["Breakfast", "Lunch", "Dinner", "Snacks"]
    # Totals are the exact stored per-entry snapshot.
    assert preview["totals"]["calories"] == 100
    assert preview["totals"]["protein_g"] == 17.0
    assert preview["totals"]["sodium_mg"] == 60.0

    # Nothing was appended and no operation was recorded by previewing.
    assert len(entries_on("2026-07-10")) == 1
    assert operation_count() == 0


def test_preview_requires_authentication():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-10", headers)["id"]
    client.cookies.clear()
    assert client.get(f"/api/nutrition/entries/{entry_id}/repeat/preview").status_code == 401


def test_preview_missing_source_returns_404():
    auth_headers()
    clear_catalog()
    assert client.get("/api/nutrition/entries/999999/repeat/preview").status_code == 404


# --------------------------------------------------------------------------
# Confirm — appends the full immutable snapshot on explicit review.
# --------------------------------------------------------------------------

def test_confirm_appends_full_immutable_snapshot_copy():
    headers = auth_headers()
    clear_catalog()
    created = _manual_entry("2026-07-10", headers)
    original_id = created["id"]

    response = client.post(
        f"/api/nutrition/entries/{original_id}/repeat",
        json={"idempotency_key": key("snap")},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["duplicate"] is False
    diary = body["diary"]

    lunch = diary["meals"]["Lunch"]["entries"]
    assert len(lunch) == 2
    new_id = body["id"]
    assert new_id != original_id
    assert diary["totals"]["calories"] == 200
    assert diary["totals"]["protein_g"] == 34.0

    original = next(e for e in lunch if e["id"] == original_id)
    copy = next(e for e in lunch if e["id"] == new_id)
    # Every snapshot column is copied verbatim, including the extended nutrients,
    # provenance, notes, meal, and date.
    for field in (
        "meal", "food_name", "serving", "calories", "protein_g", "carbs_g",
        "fat_g", "fiber_g", "sugar_g", "saturated_fat_g", "sodium_mg",
        "food_id", "source", "notes", "date",
    ):
        assert copy[field] == original[field], field
    # A same-day repeat adds no "copied from" marker.
    assert copy["notes"] == "plain, 2%"
    assert "copied from" not in (copy["notes"] or "")


def test_confirm_does_not_mutate_the_original_entry():
    headers = auth_headers()
    clear_catalog()
    original_id = _manual_entry("2026-07-11", headers, calories=250)["id"]

    client.post(
        f"/api/nutrition/entries/{original_id}/repeat",
        json={"idempotency_key": key("immut")},
        headers=headers,
    )

    original = next(e for e in entries_on("2026-07-11") if e["id"] == original_id)
    assert original["calories"] == 250
    assert original["notes"] == "plain, 2%"


def test_confirm_requires_auth_and_csrf():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-13", headers)["id"]
    body = {"idempotency_key": key("authcsrf")}

    # Authenticated session but no CSRF token -> 403, nothing appended.
    assert client.post(f"/api/nutrition/entries/{entry_id}/repeat", json=body).status_code == 403
    # No session at all -> 401.
    client.cookies.clear()
    assert client.post(f"/api/nutrition/entries/{entry_id}/repeat", json=body).status_code == 401

    auth_headers()
    assert len(entries_on("2026-07-13")) == 1
    assert operation_count() == 0


def test_confirm_requires_valid_idempotency_key():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-13", headers)["id"]

    for bad in ({}, {"idempotency_key": "short"}, {"idempotency_key": "bad key with spaces"}):
        assert client.post(
            f"/api/nutrition/entries/{entry_id}/repeat", json=bad, headers=headers
        ).status_code == 422

    # Nothing appended by the rejected requests.
    assert len(entries_on("2026-07-13")) == 1
    assert operation_count() == 0


# --------------------------------------------------------------------------
# Idempotency & duplicate-submit safety.
# --------------------------------------------------------------------------

def test_confirm_is_idempotent_on_replay():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-14", headers)["id"]
    replay_key = key("replay")

    first = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": replay_key}, headers=headers,
    ).json()
    second = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": replay_key}, headers=headers,
    ).json()

    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert first["id"] == second["id"]
    # Original + exactly one copy — the replay appended nothing.
    assert len(entries_on("2026-07-14")) == 2
    assert operation_count() == 1


@pytest.mark.parametrize(
    ("changed_payload", "label"),
    [
        ({"target_date": "2026-07-16", "target_meal": "Lunch"}, "date"),
        ({"target_date": "2026-07-15", "target_meal": "Dinner"}, "meal"),
    ],
)
def test_same_key_rejects_changed_target_without_writing(changed_payload, label):
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-14", headers)["id"]
    replay_key = key(f"conflict-{label}")
    first_payload = {
        "idempotency_key": replay_key,
        "target_date": "2026-07-15",
        "target_meal": "Lunch",
    }
    first = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat", json=first_payload, headers=headers
    )
    assert first.status_code == 200
    before_target = len(entries_on("2026-07-15"))
    before_changed = len(entries_on(changed_payload["target_date"]))

    conflict = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": replay_key, **changed_payload},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert "different reviewed content" in conflict.json()["detail"]
    assert len(entries_on("2026-07-15")) == before_target
    assert len(entries_on(changed_payload["target_date"])) == before_changed
    assert operation_count() == 1


def test_same_key_rejects_omitted_targets_when_original_used_overrides():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-14", headers)["id"]
    replay_key = key("conflict-defaults")
    first = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": replay_key, "target_date": "2026-07-15", "target_meal": "Dinner"},
        headers=headers,
    )
    assert first.status_code == 200
    before = len(entries_on("2026-07-14")) + len(entries_on("2026-07-15"))
    conflict = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": replay_key}, headers=headers,
    )
    assert conflict.status_code == 409
    assert len(entries_on("2026-07-14")) + len(entries_on("2026-07-15")) == before


def test_same_key_rejects_different_source_without_writing():
    headers = auth_headers()
    clear_catalog()
    first_id = _manual_entry("2026-07-14", headers)["id"]
    second_id = _manual_entry("2026-07-14", headers, food_name="Cottage cheese")["id"]
    replay_key = key("conflict-source")
    first = client.post(
        f"/api/nutrition/entries/{first_id}/repeat",
        json={"idempotency_key": replay_key}, headers=headers,
    )
    assert first.status_code == 200
    before = len(entries_on("2026-07-14"))

    conflict = client.post(
        f"/api/nutrition/entries/{second_id}/repeat",
        json={"idempotency_key": replay_key}, headers=headers,
    )
    assert conflict.status_code == 409
    assert len(entries_on("2026-07-14")) == before
    assert operation_count() == 1


def test_same_key_rejects_different_operation_kind():
    from app.db import connect

    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-14", headers)["id"]
    replay_key = key("conflict-operation")
    with connect() as conn:
        conn.execute(
            "INSERT INTO nutrition_entry_operations("
            "idempotency_key, operation, source_entry_id, result_entry_id, target_date, target_meal) "
            "VALUES (?, 'other', ?, ?, ?, ?)",
            (replay_key, entry_id, entry_id, "2026-07-14", "Lunch"),
        )
    before = len(entries_on("2026-07-14"))
    conflict = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": replay_key}, headers=headers,
    )
    assert conflict.status_code == 409
    assert len(entries_on("2026-07-14")) == before
    assert operation_count() == 1


def test_distinct_keys_append_distinct_rows():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-14", headers)["id"]

    client.post(f"/api/nutrition/entries/{entry_id}/repeat",
                json={"idempotency_key": key("one")}, headers=headers)
    client.post(f"/api/nutrition/entries/{entry_id}/repeat",
                json={"idempotency_key": key("two")}, headers=headers)

    # Two deliberate repeats => three rows total.
    assert len(entries_on("2026-07-14")) == 3
    assert operation_count() == 2


def test_operations_table_enforces_unique_idempotency_key():
    """The concurrency guard is backed by a real UNIQUE (PRIMARY KEY) constraint."""
    from app.db import connect

    auth_headers()
    clear_catalog()
    with connect() as conn:
        conn.execute(
            "INSERT INTO nutrition_entry_operations(idempotency_key, operation, result_entry_id) "
            "VALUES (?, 'repeat', 1)",
            (key("unique"),),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO nutrition_entry_operations(idempotency_key, operation, result_entry_id) "
                "VALUES (?, 'repeat', 2)",
                (key("unique"),),
            )


def test_confirm_race_rolls_back_the_duplicate_insert(monkeypatch):
    """Simulate the fast-path lookup missing a key that is committed at INSERT time.

    This deterministically drives the concurrent double-submit branch: the second
    confirm re-inserts, trips the PRIMARY KEY, rolls its insert back, and returns
    the winning row instead of a duplicate.
    """
    import app.main as main

    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-15", headers)["id"]
    race_key = key("race")

    winner = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": race_key}, headers=headers,
    ).json()
    assert winner["duplicate"] is False
    before = len(entries_on("2026-07-15"))

    # Force only the replay fast-path to miss even though the key is stored; the
    # race-recovery lookup must still see and validate the committed winner.
    real_find = main._find_repeat_operation
    calls = 0

    def miss_once(conn, lookup_key):
        nonlocal calls
        calls += 1
        return None if calls == 1 else real_find(conn, lookup_key)

    monkeypatch.setattr(main, "_find_repeat_operation", miss_once)
    raced = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": race_key}, headers=headers,
    ).json()

    assert raced["duplicate"] is True
    assert raced["id"] == winner["id"]
    # The rolled-back insert left no extra row.
    assert len(entries_on("2026-07-15")) == before
    assert operation_count() == 1


# --------------------------------------------------------------------------
# Snapshot fidelity vs. the live catalog.
# --------------------------------------------------------------------------

def test_repeat_of_catalog_food_bumps_usage_and_preserves_provenance():
    from app.db import connect

    headers = auth_headers()
    clear_catalog()
    food = client.post(
        "/api/foods",
        json={"name": "Chicken breast", "calories_kcal": 165, "protein_g": 31},
        headers=headers,
    ).json()["food"]
    logged = client.post(
        "/api/nutrition/2026-07-12/log-food",
        json={"meal": "Dinner", "quantity": 200, "unit": "g", "food_id": food["id"]},
        headers=headers,
    ).json()
    entry_id = logged["diary"]["meals"]["Dinner"]["entries"][0]["id"]

    with connect() as conn:
        before = conn.execute("SELECT use_count FROM foods WHERE id = ?", (food["id"],)).fetchone()["use_count"]

    response = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": key("catalog")}, headers=headers,
    )
    assert response.status_code == 200

    with connect() as conn:
        after = conn.execute("SELECT use_count FROM foods WHERE id = ?", (food["id"],)).fetchone()["use_count"]
    assert after == before + 1

    copies = response.json()["diary"]["meals"]["Dinner"]["entries"]
    assert len(copies) == 2
    assert all(e["food_id"] == food["id"] for e in copies)
    assert all(e["source"] == "user" for e in copies)


def test_catalog_edit_after_original_log_does_not_change_repeat():
    """A repeat copies the stored diary snapshot, never the (possibly edited) catalog."""
    headers = auth_headers()
    clear_catalog()
    food = client.post(
        "/api/foods",
        json={"name": "Oats", "calories_kcal": 380, "protein_g": 13},
        headers=headers,
    ).json()["food"]
    logged = client.post(
        "/api/nutrition/2026-07-12/log-food",
        json={"meal": "Breakfast", "quantity": 100, "unit": "g", "food_id": food["id"]},
        headers=headers,
    ).json()
    entry = logged["diary"]["meals"]["Breakfast"]["entries"][0]
    entry_id = entry["id"]
    stored_calories = entry["calories"]
    assert stored_calories == 380

    # Someone corrects the catalog food to very different numbers after logging.
    client.put(
        f"/api/foods/{food['id']}",
        json={"name": "Oats", "calories_kcal": 999, "protein_g": 1},
        headers=headers,
    )

    # The preview must still show the ORIGINAL stored snapshot, not 999.
    preview = client.get(f"/api/nutrition/entries/{entry_id}/repeat/preview").json()["preview"]
    assert preview["totals"]["calories"] == stored_calories

    repeated = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": key("stalecatalog")}, headers=headers,
    ).json()
    copies = repeated["diary"]["meals"]["Breakfast"]["entries"]
    assert len(copies) == 2
    assert all(e["calories"] == stored_calories for e in copies)


# --------------------------------------------------------------------------
# Target date/meal semantics.
# --------------------------------------------------------------------------

def test_default_target_is_source_date_and_meal():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-16", headers, meal="Dinner")["id"]

    result = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": key("default")}, headers=headers,
    ).json()

    assert result["date"] == "2026-07-16"
    copy = next(e for e in result["diary"]["meals"]["Dinner"]["entries"] if e["id"] == result["id"])
    assert copy["meal"] == "Dinner"


def test_target_date_and_meal_are_applied_when_reviewed():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-16", headers, meal="Lunch")["id"]

    result = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": key("retarget"), "target_date": "2026-07-18", "target_meal": "Dinner"},
        headers=headers,
    ).json()

    assert result["date"] == "2026-07-18"
    # Source day keeps only its original entry; the copy lands on the new target.
    assert len(entries_on("2026-07-16")) == 1
    target_day = entries_on("2026-07-18")
    assert len(target_day) == 1
    assert target_day[0]["meal"] == "Dinner"
    assert target_day[0]["date"] == "2026-07-18"


def test_invalid_target_meal_is_rejected():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-16", headers)["id"]
    assert client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": key("badmeal"), "target_meal": "Brunch"},
        headers=headers,
    ).status_code == 422
    assert len(entries_on("2026-07-16")) == 1


# --------------------------------------------------------------------------
# Stale source & failure/retry.
# --------------------------------------------------------------------------

def test_stale_source_between_preview_and_confirm_returns_404():
    headers = auth_headers()
    clear_catalog()
    entry_id = _manual_entry("2026-07-19", headers)["id"]

    # Preview succeeds...
    assert client.get(f"/api/nutrition/entries/{entry_id}/repeat/preview").status_code == 200
    # ...then the source is deleted (e.g. in another tab) before confirm.
    entry = client.get(f"/api/nutrition/entries/{entry_id}/edit").json()
    body = dict(action='delete', expected_revision=entry['revision'], date=entry['date'], meal=entry['meal'], notes=entry['notes'])
    review = client.post(f"/api/nutrition/entries/{entry_id}/correction-review", json=body, headers=headers).json()
    result = client.post(f"/api/nutrition/entries/{entry_id}/correction", json=dict(**body, review_fingerprint=review['review_fingerprint'], idempotency_key='delete-repeat-source'), headers=headers)
    assert result.status_code == 200

    stale = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": key("stale")}, headers=headers,
    )
    assert stale.status_code == 404
    # A failed (pre-write) confirm records no operation, so the key is not poisoned.
    assert operation_count() == 0


def test_failed_confirm_leaves_key_reusable():
    headers = auth_headers()
    clear_catalog()
    retry_key = key("retry")

    # First attempt targets a missing source and 404s without recording anything.
    assert client.post(
        f"/api/nutrition/entries/424242/repeat",
        json={"idempotency_key": retry_key}, headers=headers,
    ).status_code == 404
    assert operation_count() == 0

    # The same key can then be used for a genuine confirm on a real entry.
    entry_id = _manual_entry("2026-07-20", headers)["id"]
    ok = client.post(
        f"/api/nutrition/entries/{entry_id}/repeat",
        json={"idempotency_key": retry_key}, headers=headers,
    )
    assert ok.status_code == 200
    assert ok.json()["duplicate"] is False
    assert operation_count() == 1


# --------------------------------------------------------------------------
# Phone UI wiring, escaping, focus hooks, and PWA cache coherence.
# --------------------------------------------------------------------------

def test_repeat_review_ui_is_wired_and_safe():
    html = client.get("/").text + "\n" + client.get("/static/app.js").text

    # Repeat opens a review sheet — it must NOT append on the first tap.
    assert 'data-action="repeat-nutrition-entry"' in html
    assert "openRepeatReview(" in html
    # The confirm hits preview (read-only) then the CSRF-protected POST with a key.
    assert "/api/nutrition/entries/${entryId}/repeat/preview" in html
    assert "/api/nutrition/entries/${activeReview.sourceId}/repeat" in html
    assert "idempotency_key: activeReview.key" in html
    assert "newIdempotencyKey(" in html and "crypto.randomUUID" in html

    # Accessible dialog with a labelled title.
    assert 'id="repeat-review-modal"' in html
    assert 'role="dialog"' in html and 'aria-modal="true"' in html
    assert 'aria-labelledby="repeat-review-title"' in html

    # Serving is read-only: there is no quantity/unit input in the repeat sheet.
    assert "repeat-review-quantity" not in html
    assert "repeat-review-unit" not in html

    # Target is always visible before confirmation.
    assert 'id="repeat-review-target"' in html and "Adds to" in html

    # XSS-safe: name/serving go through textContent; totals escape the serving.
    assert "$('#repeat-review-name').textContent" in html
    assert "$('#repeat-review-serving').textContent" in html
    assert "escapeHtml(serving" in html

    # Disable-while-submitting single-flight guard also blocks dismissal and
    # changing the operation fingerprint mid-request.
    assert "setRepeatSubmitting(" in html
    assert "'#close-repeat-review'" in html
    assert "'#repeat-review-meal'" in html and "'#repeat-review-date'" in html
    assert "if (repeatReview?.submitting && !force) return false" in html
    assert "closeRepeatReview({ restoreFocus: false, force: true })" in html
    assert "if (repeatReview !== activeReview) return" in html

    # Focus lifecycle: trap inside the modal, inert the background, focus into
    # the dialog on open, and restore/follow focus on cancel/success/error.
    assert "function trapRepeatFocus(event)" in html
    assert "setRepeatBackgroundInert(true)" in html
    assert "setRepeatBackgroundInert(false)" in html
    assert "setAttribute('inert', '')" in html
    assert "removeAttribute('inert')" in html
    assert "$('#repeat-review-add').focus()" in html
    assert "opener.focus()" in html
    # S7 removed the redundant Refresh button this fallback used to target;
    # the fallback now lands on the surviving primary capture entry.
    assert "$('#refresh-nutrition-diary')" not in html
    assert "else $('#open-food-search')?.focus();" in html
    assert "(landed || $('#open-food-search'))?.focus();" in html

    # New high-frequency controls meet the project's 44px mobile target.
    styles = (REPO_ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    assert ".mini-actions button" in styles and "min-height: var(--tap)" in styles
    assert ".sheet-close, .sheet-link" in styles and ".sheet-close { width: var(--tap); min-width: var(--tap)" in styles

    # PWA shell/cache coherence includes the changed stylesheet.
    assert f"/static/styles.css?v={SHELL_VERSION}" in html
    sw = client.get("/service-worker.js").text
    assert f"personal-health-os-v{SHELL_VERSION}" in sw
    assert f"/static/styles.css?v={SHELL_VERSION}" in sw


def test_client_idempotency_key_matches_server_contract():
    """The client's generated key always satisfies the server's key validator."""
    node = shutil.which("node")
    if not node:  # pragma: no cover - environment without node
        pytest.skip("node runtime not available for idempotency-key assertion")
    harness = pathlib.Path(__file__).parent / "assets" / "repeat_idempotency_key_check.mjs"
    proc = subprocess.run(
        [node, str(harness)], cwd=REPO_ROOT, capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, f"idempotency-key harness failed: {proc.stderr}"
    assert "repeat_idempotency_key_check: OK" in proc.stdout
