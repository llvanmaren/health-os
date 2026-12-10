"""Focused real-shell Chromium state coverage for workout editing (issue #242)."""

from __future__ import annotations

import pytest

from tests.test_browser_session_expiry_v70 import browser, shell_server, _signed_in_page
from tests.browser_bounds import bounded


WORKOUT = {
    "id": 41,
    "revision": 7,
    "date": "2026-09-01",
    "title": "Historical zeroes",
    "notes": "session note",
    "sets": [
        {
            "exercise": "Pull-up",
            "set_index": 1,
            "reps": 0,
            "weight_kg": None,
            "rpe": 0,
            "notes": "kept exactly",
        },
        {
            "exercise": "Pull-up",
            "set_index": 2,
            "reps": 8,
            "weight_kg": 0,
            "rpe": None,
            "notes": "",
        },
    ],
}


def _open_historical(page, workout=WORKOUT):
    page.evaluate("workout => applyWorkoutToForm(workout)", workout)


def _install_mutation_recorder(page, *, held=False):
    page.evaluate(
        """held => {
            window.__writes = [];
            window.__releaseWrite = null;
            const originalFetch = window.fetch.bind(window);
            window.fetch = (path, init = {}) => {
                const method = init.method || 'GET';
                if (!['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
                    return originalFetch(path, init);
                }
                window.__writes.push({ path: String(path), method, body: init.body || null });
                if (held) return new Promise(resolve => { window.__releaseWrite = resolve; });
                return Promise.resolve(new Response(JSON.stringify({ id: 41 }), {
                    status: 200,
                    headers: { 'Content-Type': 'application/json' },
                }));
            };
        }""",
        held,
    )


def test_historical_sets_hydrate_done_and_preserve_zero_null_rpe_and_notes(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        _open_historical(page)
        assert page.evaluate("workoutSets()") == [
            {**WORKOUT["sets"][0], "done": True},
            {**WORKOUT["sets"][1], "done": True},
        ]
        assert page.locator(".set-row.set-done").count() == 2
        assert page.evaluate("historicalWorkoutEdit && editingWorkoutId === 41")
    finally:
        page.close()


def test_save_serializes_persisted_and_explicitly_checked_rows_without_fallback(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        _open_historical(page)
        page.evaluate(
            """() => {
                const group = document.querySelector('.exercise-block');
                addSetToGroup(group, 'Pull-up', { set_index: 3, reps: 9, weight_kg: 10, rpe: 8, notes: 'unchecked' });
                addSetToGroup(group, 'Pull-up', { set_index: 4, reps: 10, weight_kg: 12.5, rpe: 9, notes: 'checked', done: true });
            }"""
        )
        _install_mutation_recorder(page)
        page.evaluate(bounded("() => saveWorkout()"))
        page.wait_for_function("window.__writes.length === 1")
        write = page.evaluate("window.__writes[0]")
        payload = page.evaluate("JSON.parse(window.__writes[0].body)")
        assert write["method"] == "PUT"
        assert write["path"].startswith("/api/workouts/41?expected_revision=7&idempotency_key=")
        assert [item["set_index"] for item in payload["sets"]] == [1, 2, 4]
        assert payload["sets"][0]["weight_kg"] is None
        assert payload["sets"][0]["reps"] == 0
        assert payload["sets"][0]["rpe"] == 0
        assert payload["sets"][0]["notes"] == "kept exactly"
        assert all("done" not in item for item in payload["sets"])
        assert not any(item["path"] == "/api/workouts" for item in page.evaluate("window.__writes"))
        assert not any("workout-templates" in item["path"] for item in page.evaluate("window.__writes"))
    finally:
        page.close()


def test_stale_edit_load_cannot_replace_a_newer_workout_draft(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            """workout => {
                window.__releaseEditLoad = null;
                window.__editLoadSettled = false;
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, init = {}) => {
                    if (String(path) === '/api/workouts/41' && (init.method || 'GET') === 'GET') {
                        return new Promise(resolve => { window.__releaseEditLoad = () => resolve(
                            new Response(JSON.stringify({ workout }), {
                                status: 200,
                                headers: { 'Content-Type': 'application/json' },
                            })
                        ); });
                    }
                    return originalFetch(path, init);
                };
                const button = document.createElement('button');
                button.dataset.action = 'edit-workout';
                button.dataset.id = '41';
                void handleHistoryAction({ target: button }).finally(() => {
                    window.__editLoadSettled = true;
                });
            }""",
            WORKOUT,
        )
        page.wait_for_function("typeof window.__releaseEditLoad === 'function'")
        page.evaluate(
            """() => {
                setWorkoutActive(true);
                document.getElementById('workout-title').value = 'New live workout';
                saveWorkoutDraft();
            }"""
        )
        draft_before = page.evaluate("localStorage.getItem(workoutDraftKey)")

        page.evaluate("window.__releaseEditLoad()")
        page.wait_for_function("window.__editLoadSettled")

        assert page.locator("#workout-title").input_value() == "New live workout"
        assert page.evaluate("localStorage.getItem(workoutDraftKey)") == draft_before
        assert page.evaluate("workoutActive && !historicalWorkoutEdit && editingWorkoutId === null")
    finally:
        page.close()


def test_out_of_order_edit_loads_keep_the_newest_target(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        newer = {**WORKOUT, "id": 42, "revision": 8, "title": "Newer target"}
        page.evaluate(
            """() => {
                window.__editLoads = new Map();
                window.__settledEditLoads = 0;
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, init = {}) => {
                    const match = String(path).match(/^[/]api[/]workouts[/](41|42)$/);
                    if (match && (init.method || 'GET') === 'GET') {
                        return new Promise(resolve => window.__editLoads.set(match[1], resolve));
                    }
                    return originalFetch(path, init);
                };
                for (const id of ['41', '42']) {
                    const button = document.createElement('button');
                    button.dataset.action = 'edit-workout';
                    button.dataset.id = id;
                    void handleHistoryAction({ target: button }).finally(() => {
                        window.__settledEditLoads += 1;
                    });
                }
            }"""
        )
        page.wait_for_function("window.__editLoads.size === 2")
        page.evaluate(
            """workout => window.__editLoads.get('42')(
                new Response(JSON.stringify({ workout }), {
                    status: 200,
                    headers: { 'Content-Type': 'application/json' },
                })
            )""",
            newer,
        )
        page.wait_for_function("window.__settledEditLoads === 1")
        page.evaluate(
            """workout => window.__editLoads.get('41')(
                new Response(JSON.stringify({ workout }), {
                    status: 200,
                    headers: { 'Content-Type': 'application/json' },
                })
            )""",
            WORKOUT,
        )
        page.wait_for_function("window.__settledEditLoads === 2")

        assert page.evaluate(
            """() => ({
                id: editingWorkoutId,
                revision: editingWorkoutRevision,
                title: document.querySelector('#workout-title').value,
            })"""
        ) == {"id": 42, "revision": 8, "title": "Newer target"}
    finally:
        page.close()


@pytest.mark.parametrize("blocker", ["active", "resumable"])
def test_edit_is_blocked_without_request_and_preserves_draft_bytes(browser, shell_server, blocker):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        draft = '{"active":true,"title":"BYTE EXACT","sets":[],"sentinel":"\\u0000"}'
        page.evaluate(
            """({ blocker, draft }) => {
                localStorage.setItem(workoutDraftKey, draft);
                setWorkoutActive(blocker === 'active');
                window.__editGets = 0;
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, init) => {
                    if (String(path).startsWith('/api/workouts/99')) window.__editGets += 1;
                    return originalFetch(path, init);
                };
                const button = document.createElement('button');
                button.dataset.action = 'edit-workout';
                button.dataset.id = '99';
                handleHistoryAction({ target: button });
            }""",
            {"blocker": blocker, "draft": draft},
        )
        page.wait_for_timeout(20)
        assert page.evaluate("window.__editGets") == 0
        assert page.evaluate("localStorage.getItem(workoutDraftKey)") == draft
        message = page.inner_text("#workout-message")
        assert ("Finish or cancel" if blocker == "active" else "Resume or discard") in message
    finally:
        page.close()


def test_pending_put_suppresses_save_cancel_and_locks_editor_surface(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        _open_historical(page)
        page.evaluate("showWorkoutKeypad(document.querySelector('.set-weight'))")
        _install_mutation_recorder(page, held=True)
        page.evaluate("() => { void saveWorkout(); }")
        page.wait_for_function("window.__writes.length === 1 && typeof window.__releaseWrite === 'function'")
        before = page.evaluate("JSON.stringify(serializeWorkoutDraft())")
        state = page.evaluate(
            """() => {
                saveWorkout();
                cancelActiveWorkout();
                const oldUnit = workoutWeightUnit;
                const oldValue = document.querySelector('.set-weight').value;
                activeWorkoutInput = document.querySelector('.set-weight');
                handleWorkoutKeypad('9');
                return {
                    writes: window.__writes.length,
                    draft: JSON.stringify(serializeWorkoutDraft()),
                    unitChanged: setWorkoutWeightUnit(oldUnit === 'kg' ? 'lb' : 'kg'),
                    valueChanged: document.querySelector('.set-weight').value !== oldValue,
                    formBusy: document.querySelector('#workout-form').getAttribute('aria-busy'),
                    formInert: document.querySelector('#workout-form').inert,
                    panelInert: document.querySelector('#workouts-panel').inert,
                    keypadHidden: document.querySelector('#workout-keypad').classList.contains('hidden'),
                    controlsDisabled: ['#save-workout', '#cancel-workout', '#cancel-workout-top', '#finish-workout']
                        .every(selector => document.querySelector(selector).disabled),
                };
            }"""
        )
        assert state == {
            "writes": 1,
            "draft": before,
            "unitChanged": False,
            "valueChanged": False,
            "formBusy": "true",
            "formInert": True,
            "panelInert": True,
            "keypadHidden": True,
            "controlsDisabled": True,
        }
        page.evaluate(
            "window.__releaseWrite(new Response(JSON.stringify({id: 41}), {status: 200, headers: {'Content-Type': 'application/json'}}))"
        )
    finally:
        page.close()


@pytest.mark.parametrize("status", [200, 500])
def test_stale_save_result_cannot_tear_down_newer_editor(browser, shell_server, status):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        _open_historical(page)
        _install_mutation_recorder(page, held=True)
        page.evaluate("() => { void saveWorkout().catch(() => null); }")
        page.wait_for_function("typeof window.__releaseWrite === 'function'")
        newer = {**WORKOUT, "id": 42, "revision": 8, "title": "Newer editor"}
        page.evaluate(
            """workout => {
                invalidateWorkoutSaveOperation();
                applyWorkoutToForm(workout);
            }""",
            newer,
        )
        page.evaluate(
            """status => window.__releaseWrite(new Response(
                JSON.stringify(status < 400 ? { id: 41 } : { detail: 'stale failure' }),
                { status, headers: { 'Content-Type': 'application/json' } }
            ))""",
            status,
        )
        page.wait_for_timeout(30)
        assert page.evaluate(
            """() => ({
                id: editingWorkoutId,
                revision: editingWorkoutRevision,
                historical: historicalWorkoutEdit,
                active: workoutActive,
                title: document.querySelector('#workout-title').value,
                setCount: document.querySelectorAll('.set-row').length,
            })"""
        ) == {
            "id": 42,
            "revision": 8,
            "historical": True,
            "active": True,
            "title": "Newer editor",
            "setCount": 2,
        }
    finally:
        page.close()


def test_ambiguous_retry_reuses_request_and_mutation_rotates_key(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        _open_historical(page)
        page.evaluate(
            """() => {
                window.__attempts = [];
                window.fetch = (path, init = {}) => {
                    if (init.method !== 'PUT' || !String(path).startsWith('/api/workouts/41?')) {
                        return Promise.resolve(new Response('{}', {status: 200, headers: {'Content-Type': 'application/json'}}));
                    }
                    window.__attempts.push({ path: String(path), body: init.body });
                    return Promise.reject(new TypeError('synthetic ambiguous transport'));
                };
            }"""
        )
        page.evaluate(bounded("() => saveWorkout().catch(() => null)"))
        page.wait_for_function("window.__attempts.length === 1 && workoutSaveOperation === null")
        page.evaluate(bounded("() => saveWorkout().catch(() => null)"))
        page.wait_for_function("window.__attempts.length === 2 && workoutSaveOperation === null")
        page.evaluate(
            """() => {
                const reps = document.querySelector('.set-reps');
                reps.value = '1';
                reps.dispatchEvent(new Event('input', { bubbles: true }));
                saveWorkout().catch(() => null);
            }"""
        )
        page.wait_for_function("window.__attempts.length === 3")
        attempts = page.evaluate("window.__attempts")
        assert attempts[1] == attempts[0]
        assert attempts[2]["path"] != attempts[0]["path"]
        assert attempts[2]["body"] != attempts[0]["body"]
        assert attempts[2]["path"].split("?", 1)[0] == attempts[0]["path"].split("?", 1)[0]
    finally:
        page.close()


def test_auth_teardown_clears_historical_draft_and_invalidates_stale_save(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        _open_historical(page)
        _install_mutation_recorder(page, held=True)
        page.evaluate("() => { void saveWorkout().catch(() => null); }")
        page.wait_for_function("typeof window.__releaseWrite === 'function'")
        assert page.evaluate("localStorage.getItem(workoutDraftKey) !== null")
        page.evaluate("showLogin('Session ended. Please sign in again.')")
        assert page.evaluate("localStorage.getItem(workoutDraftKey)") is None
        assert page.evaluate("workoutSaveOperation") is None
        page.evaluate(
            "window.__releaseWrite(new Response(JSON.stringify({id: 41}), {status: 200, headers: {'Content-Type': 'application/json'}}))"
        )
        page.wait_for_timeout(30)
        assert page.is_visible("#login-card")
        assert not page.is_visible("#app-card")
        assert page.evaluate(
            """() => ({
                id: editingWorkoutId,
                historical: historicalWorkoutEdit,
                active: workoutActive,
                draft: localStorage.getItem(workoutDraftKey),
                operation: workoutSaveOperation,
            })"""
        ) == {"id": None, "historical": False, "active": False, "draft": None, "operation": None}
    finally:
        page.close()
