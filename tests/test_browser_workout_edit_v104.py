"""Authenticated Chromium-to-live-app regression for workout editing (#242).

The test starts the shipped FastAPI app under release Python/uvicorn with a unique
SQLite database and loopback port. Chromium signs in through the real login form,
and every later read/write uses the application's unchanged ``api()`` wrapper.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest
from tests.browser_bounds import bounded

pw_api = pytest.importorskip("playwright.sync_api")
sync_playwright = pw_api.sync_playwright

ROOT = Path(__file__).resolve().parents[1]
RELEASE_PYTHON = Path(sys.executable)
PASSWORD = "correct horse battery staple"
PASSWORD_HASH = (
    "pbkdf2_sha256$120000$testsalt$"
    "c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7"
)


def _reserve_loopback_port() -> tuple[socket.socket, int]:
    reservation = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    reservation.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    reservation.bind(("127.0.0.1", 0))
    return reservation, int(reservation.getsockname()[1])


def _wait_until_healthy(origin: str, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"uvicorn exited before health check (status {process.returncode})")
        try:
            with urlopen(f"{origin}/api/health", timeout=0.5) as response:
                if response.status == 200:
                    return
        except (OSError, URLError):
            time.sleep(0.05)
    raise AssertionError("live app did not become healthy within 20 seconds")


def _assert_port_closed(port: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.settimeout(0.1)
        try:
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return
        finally:
            probe.close()
        time.sleep(0.05)
    raise AssertionError(f"loopback port {port} remained open after uvicorn teardown")


@pytest.fixture(scope="module")
def live_app():
    runtime_dir = Path(tempfile.mkdtemp(prefix="workout-edit-v104-"))
    db_path = runtime_dir / "synthetic.db"
    reservation, port = _reserve_loopback_port()
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("HEALTH_OS_") and key not in {"PYTHONHOME", "PYTHONPATH"}
    }
    env.update(
        {
            "HEALTH_OS_DB": str(db_path),
            "HEALTH_OS_ADMIN_USERNAME": "synthetic-owner",
            "HEALTH_OS_ADMIN_PASSWORD_HASH": PASSWORD_HASH,
            "HEALTH_OS_COOKIE_SECURE": "false",
            "TMPDIR": str(runtime_dir),
        }
    )
    process: subprocess.Popen[bytes] | None = None
    try:
        # Hold the chosen address until immediately before uvicorn is spawned.
        reservation.close()
        process = subprocess.Popen(
            [
                str(RELEASE_PYTHON),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
                "--no-access-log",
            ],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        origin = f"http://127.0.0.1:{port}"
        _wait_until_healthy(origin, process)
        yield {"origin": origin, "db_path": db_path}
    finally:
        reservation.close()
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if process is not None:
            assert process.poll() is not None, "uvicorn child was not reaped"
        _assert_port_closed(port)
        shutil.rmtree(runtime_dir)
        assert not runtime_dir.exists(), "synthetic SQLite runtime was not removed"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


def _database_workout(db_path: Path, workout_id: int) -> dict:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        workout = conn.execute(
            "SELECT id, date, title, notes FROM workouts WHERE id = ?", (workout_id,)
        ).fetchone()
        sets = conn.execute(
            """
            SELECT exercise, set_index, reps, weight_kg, rpe, notes
            FROM workout_sets WHERE workout_id = ? ORDER BY set_index, id
            """,
            (workout_id,),
        ).fetchall()
        revision = conn.execute(
            "SELECT revision FROM workout_revisions WHERE workout_id = ?", (workout_id,)
        ).fetchone()
    assert workout is not None and revision is not None
    return {
        **dict(workout),
        "revision": revision[0],
        "sets": [dict(row) for row in sets],
    }


def test_authenticated_historical_edit_round_trips_without_collateral_writes(
    browser, live_app
):
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, service_workers="block"
    )
    page = context.new_page()
    mutations: list[tuple[str, str]] = []
    page.on(
        "request",
        lambda request: mutations.append((request.method, request.url))
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}
        else None,
    )
    facts = [
        {
            "exercise": "Pull-up",
            "set_index": 1,
            "reps": 0,
            "weight_kg": None,
            "rpe": None,
            "notes": "",
        },
        {
            "exercise": "Pull-up",
            "set_index": 2,
            "reps": 5,
            "weight_kg": 0,
            "rpe": 8.5,
            "notes": "Controlled eccentric",
        },
    ]
    try:
        page.goto(live_app["origin"], wait_until="load")
        page.locator("#login-card").wait_for(state="visible")
        page.locator("#username").fill("synthetic-owner")
        page.locator("#password").fill(PASSWORD)
        page.locator("#login-submit").click()
        page.locator("#app-card").wait_for(state="visible", timeout=20_000)
        assert page.evaluate("typeof api === 'function'")

        created = page.evaluate(
            bounded("""facts => api('/api/workouts', {
                method: 'POST',
                body: JSON.stringify({
                    date: '2026-09-14', title: 'Historical facts',
                    notes: 'Saved workout note', sets: facts,
                }),
            })"""),
            facts,
        )
        workout_id = created["id"]
        before = page.evaluate(
            bounded("""async id => {
                const [workout, templates, exercises] = await Promise.all([
                    api(`/api/workouts/${id}`),
                    api('/api/workout-templates'),
                    api('/api/exercises'),
                ]);
                return {workout: workout.workout, templates, exercises};
            }"""),
            workout_id,
        )
        assert before["workout"]["revision"] == 0

        page.locator('.tab-button[data-target="workouts-panel"]').click()
        page.evaluate(bounded("() => loadHistory()"))
        edit_button = page.locator(
            f'#workout-history button[data-action="edit-workout"][data-id="{workout_id}"]'
        )
        detail = page.locator(f'#workout-history details[data-id="{workout_id}"]')
        if not detail.evaluate("element => element.open"):
            detail.locator("summary").click()
        edit_button.wait_for(state="visible", timeout=15_000)
        edit_button.click()
        page.locator("#workout-form").wait_for(state="visible")
        assert page.evaluate("editingWorkoutId") == workout_id
        assert (page.locator("#workout-editor-mode").text_content() or "").startswith(
            "Editing completed workout"
        )

        # This prefilled row is intentionally left unchecked. Saving through the
        # real form must omit it while preserving all completed historical facts.
        page.locator('.exercise-block[data-exercise="Pull-up"] .add-set-wide').click()
        rows = page.locator('.exercise-block[data-exercise="Pull-up"] .set-row')
        assert rows.count() == 3
        assert "set-done" not in (rows.nth(2).get_attribute("class") or "")
        placeholder = page.evaluate(
            """() => {
                const row = document.querySelectorAll('[data-exercise="Pull-up"] .set-row')[2];
                row.querySelector('.set-rpe').value = '9';
                row.querySelector('.set-notes').value = 'UNCHECKED_PLACEHOLDER';
                return workoutSets()[2];
            }"""
        )
        assert placeholder["done"] is False

        page.locator("#save-workout").click()
        pw_api.expect(page.locator("#workout-message")).to_have_text(
            "Workout changes saved. Template unchanged.", timeout=20_000
        )
        assert page.locator("#workout-form").is_hidden()

        persisted = page.evaluate(
            bounded("id => api(`/api/workouts/${id}`).then(data => data.workout)"), workout_id
        )
        assert persisted == {**before["workout"], "revision": 1}
        assert persisted["sets"] == facts
        assert all(item["notes"] != "UNCHECKED_PLACEHOLDER" for item in persisted["sets"])

        after = page.evaluate(
            bounded("""async () => {
                const [templates, exercises] = await Promise.all([
                    api('/api/workout-templates'), api('/api/exercises')
                ]);
                return {templates, exercises};
            }""")
        )
        assert after["templates"] == before["templates"]
        assert after["exercises"] == before["exercises"]

        database = _database_workout(live_app["db_path"], workout_id)
        assert database == {
            "id": workout_id,
            "date": "2026-09-14",
            "title": "Historical facts",
            "notes": "Saved workout note",
            "revision": 1,
            "sets": facts,
        }
        assert not any(
            method in {"PUT", "PATCH", "DELETE"}
            and (url.endswith("/api/workout-templates") or "/api/exercises" in url)
            for method, url in mutations
        )

        # A genuine competing update advances the server head. The stale form PUT
        # must fail without closing the editor or discarding its in-memory/local draft.
        page.evaluate(bounded("() => loadHistory()"))
        detail = page.locator(f'#workout-history details[data-id="{workout_id}"]')
        if not detail.evaluate("element => element.open"):
            detail.locator("summary").click()
        edit_button.wait_for(state="visible", timeout=15_000)
        edit_button.click()
        page.locator("#workout-form").wait_for(state="visible")
        assert page.evaluate("editingWorkoutId") == workout_id
        first_done = page.locator(
            '.exercise-block[data-exercise="Pull-up"] .set-row'
        ).nth(0).locator(".done-set")
        first_done.click()
        assert page.evaluate("workoutSets()[0].done") is False
        concurrent = page.evaluate(
            bounded("""({id, body}) => api(
                `/api/workouts/${id}?expected_revision=1&idempotency_key=concurrent-edit-242`,
                {method: 'PUT', body: JSON.stringify(body)}
            )"""),
            {
                "id": workout_id,
                "body": {
                    "date": "2026-09-14",
                    "title": "Concurrent server head",
                    "notes": "Saved workout note",
                    "sets": facts,
                },
            },
        )
        assert concurrent["revision"] == 2
        page.locator("#save-workout").click()
        pw_api.expect(page.locator("#workout-message")).to_contain_text(
            "changed", ignore_case=True, timeout=15_000
        )
        assert page.locator("#workout-form").is_visible()
        retained = page.evaluate(
            """() => ({
                editingId: editingWorkoutId,
                revision: editingWorkoutRevision,
                active: workoutActive,
                firstDone: workoutSets()[0].done,
                draft: JSON.parse(localStorage.getItem(workoutDraftKey)),
            })"""
        )
        assert retained["editingId"] == workout_id
        assert retained["revision"] == 1
        assert retained["active"] is True
        assert retained["firstDone"] is False
        assert retained["draft"]["editingWorkoutId"] == workout_id
        assert retained["draft"]["editingWorkoutRevision"] == 1
        assert retained["draft"]["sets"][0]["done"] is False
        server_head = page.evaluate(
            bounded("id => api(`/api/workouts/${id}`).then(data => data.workout)"), workout_id
        )
        assert server_head["revision"] == 2
        assert server_head["title"] == "Concurrent server head"
    finally:
        context.close()


def test_save_as_template_key_fits_the_api_and_the_live_save_succeeds(browser, live_app):
    """DESIGN-REVIEW-S35-S36 item 2: the client key was `session-` + a UUID
    (44 chars) against the API's 32, so every save failed with a red
    "Key: String should have at most 32 characters." Through the real app."""
    context = browser.new_context(
        viewport={"width": 1440, "height": 900}, service_workers="block"
    )
    page = context.new_page()
    try:
        page.goto(live_app["origin"], wait_until="load")
        page.locator("#login-card").wait_for(state="visible")
        page.locator("#username").fill("synthetic-owner")
        page.locator("#password").fill(PASSWORD)
        page.locator("#login-submit").click()
        page.locator("#app-card").wait_for(state="visible", timeout=20_000)
        before = page.evaluate(bounded("() => api('/api/workout-templates')"))
        page.locator('.tab-button[data-target="workouts-panel"]').click()
        page.locator("#start-workout").click()
        page.evaluate("addExerciseGroup('Synthetic template press', 2)")
        page.once("dialog", lambda dialog: dialog.accept("Synthetic reusable day"))
        page.locator("#save-workout-template").click()
        pw_api.expect(page.locator("#workout-message")).to_contain_text(
            "Template “Synthetic reusable day” saved.", timeout=20_000
        )
        after = page.evaluate(bounded("() => api('/api/workout-templates')"))
        templates = after["templates"] if isinstance(after, dict) else after
        saved = [t for t in templates if t["title"] == "Synthetic reusable day"]
        assert len(saved) == 1, after
        key = saved[0]["key"]
        assert 1 <= len(key) <= 32 and re.fullmatch(r"[a-z0-9_-]+", key), key
        # Start workout opens on a default template; the added lift rides along.
        assert {"name": "Synthetic template press", "sets": 2} in saved[0]["exercises"]
        prior = before["templates"] if isinstance(before, dict) else before
        assert len(templates) == len(prior) + 1
        # A second save gets its own key.
        page.once("dialog", lambda dialog: dialog.accept("Synthetic second day"))
        page.locator("#save-workout-template").click()
        pw_api.expect(page.locator("#workout-message")).to_contain_text(
            "Template “Synthetic second day” saved.", timeout=20_000
        )
        keys = [t["key"] for t in page.evaluate(bounded("() => api('/api/workout-templates')"))["templates"]]
        assert len(keys) == len(set(keys)) and all(len(k) <= 32 for k in keys), keys
    finally:
        context.close()
