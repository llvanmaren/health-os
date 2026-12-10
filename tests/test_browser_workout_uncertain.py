"""Synthetic authenticated browser regressions: a lost workout reply never stores twice.

S42 re-point. The intent is unchanged -- "a lost response never creates a
second workout" -- but the mechanism moved from a lock to a key. Before S42 a
lost reply locked Save, Finish, Discard and Cancel behind "may have been
saved". Now every create carries the session's own key, the exact request is
kept in the draft as `pendingSave`, and a retry sends it again byte for byte;
the server stores one workout per key. These tests therefore assert on the
database and on the bodies that left, not on a lock message.
"""
import json
import sqlite3

import pytest

from tests.test_browser_workout_edit_v104 import PASSWORD, browser, live_app  # noqa: F401
from tests.test_browser_workout_finish_cold_start import DRAFT_KEY, _finish, _start_one_set
from tests.browser_bounds import bounded


def _count(db):
    with sqlite3.connect(db) as conn:
        return conn.execute('SELECT COUNT(*) FROM workouts').fetchone()[0]


@pytest.mark.parametrize('committed', [False, True])
def test_lost_response_stores_one_workout_even_after_reload(browser, live_app, committed):
    """Re-pointed: the retries (and a reload) send the same key; one row results."""
    context = browser.new_context(service_workers='block')
    page = context.new_page()
    writes = []
    page.on('request', lambda r: writes.append(r) if r.method == 'POST' and r.url.endswith('/api/workouts') else None)
    try:
        _start_one_set(page, live_app['origin'])
        prior = json.loads(page.evaluate('key => localStorage.getItem(key)', DRAFT_KEY))
        assert prior['createKey'].startswith('workout-create-')
        count_before = _count(live_app['db_path'])

        def lose(route):
            pending = page.evaluate('key => JSON.parse(localStorage.getItem(key)).pendingSave', DRAFT_KEY)
            body = json.loads(pending['body'])
            assert body['idempotency_key'] == prior['createKey']
            assert body['sets'][0]['reps'] == 8
            if committed:
                assert route.fetch().status == 200
            route.abort()
        page.route('**/api/workouts', lose)
        _finish(page)
        page.locator('#workout-save-retry').wait_for(state='visible', timeout=20_000)
        assert 'may have been saved' not in page.locator('#workout-message').inner_text()
        assert _count(live_app['db_path']) == count_before + int(committed)
        draft = json.loads(page.evaluate('key => localStorage.getItem(key)', DRAFT_KEY))
        assert draft['sets'] == prior['sets']
        assert draft['pendingSave']['body'] == writes[0].post_data
        # Reload while the retries are still losing: the draft keeps the request.
        page.reload()
        page.locator('#app-card').wait_for(state='visible')
        page.locator('[data-target="workouts-panel"]').click()
        page.locator('#workout-resume-prompt').wait_for(state='visible')
        page.unroute('**/api/workouts', lose)
        page.locator('#workout-save-retry').click()
        page.get_by_text('Finished and saved 1 performed set', exact=False).wait_for(timeout=20_000)
        assert page.evaluate('key => localStorage.getItem(key)', DRAFT_KEY) is None
        assert {w.post_data for w in writes} == {draft['pendingSave']['body']}
        assert _count(live_app['db_path']) == count_before + 1
        history = page.evaluate(bounded("() => api('/api/history')"))
        assert len(history['workouts']) == count_before + 1
    finally:
        context.close()


def test_storage_failure_blocks_post_and_preserves_draft(browser, live_app):
    """Unchanged intent: a request that cannot be kept on the device is not sent."""
    context = browser.new_context(service_workers='block')
    page = context.new_page()
    writes = []
    page.on('request', lambda r: writes.append(r) if r.method == 'POST' and r.url.endswith('/api/workouts') else None)
    try:
        _start_one_set(page, live_app['origin'])
        count_before = _count(live_app['db_path'])
        page.evaluate('''key => {
            const original = Storage.prototype.setItem;
            Storage.prototype.setItem = function(k, v) {
                if (k === key && JSON.parse(v).pendingSave) throw new Error('synthetic quota');
                return original.call(this, k, v);
            };
        }''', DRAFT_KEY)
        _finish(page)
        assert 'could not be saved on this device' in page.locator('#workout-message').inner_text()
        assert len(writes) == 0
        assert page.locator('#workout-form').is_visible()
        assert _count(live_app['db_path']) == count_before
    finally:
        context.close()


def test_422_unlocks_for_corrected_request(browser, live_app):
    context = browser.new_context(service_workers='block')
    page = context.new_page()
    writes = []
    page.on('request', lambda r: writes.append(r) if r.method == 'POST' and r.url.endswith('/api/workouts') else None)
    try:
        _start_one_set(page, live_app['origin'])
        count_before = _count(live_app['db_path'])
        def reject(route):
            route.fulfill(status=422, content_type='application/json', body=json.dumps({'detail': [{'msg': 'Correct the date'}]}))
        page.route('**/api/workouts', reject)
        _finish(page)
        page.get_by_text('Correct the date', exact=False).wait_for()
        assert json.loads(page.evaluate('key => localStorage.getItem(key)', DRAFT_KEY)).get('pendingSave') is None
        page.unroute('**/api/workouts', reject)
        _finish(page)
        page.get_by_text('Finished and saved 1 performed set', exact=False).wait_for()
        assert len(writes) == 2
        assert _count(live_app['db_path']) == count_before + 1
    finally:
        context.close()


def test_double_tap_while_pending_and_edit_keeps_exact_request(browser, live_app):
    """Re-pointed: taps while pending resend the frozen request, never a new one."""
    context = browser.new_context(service_workers='block')
    page = context.new_page()
    writes = []
    page.on('request', lambda r: writes.append(r) if r.method == 'POST' and r.url.endswith('/api/workouts') else None)
    try:
        _start_one_set(page, live_app['origin'])
        page.evaluate('''() => {
            const realFetch = window.fetch;
            window.sentWorkoutBodies = [];
            window.fetch = (url, options) => {
                if (String(url) === '/api/workouts' && options?.method === 'POST') {
                    window.sentWorkoutBodies.push(options.body);
                    return new Promise((resolve, reject) => { window.pendingWorkoutFetch = {resolve, reject}; });
                }
                return realFetch(url, options);
            };
        }''')
        _finish(page)
        page.wait_for_function('Boolean(window.pendingWorkoutFetch)')
        pending = page.evaluate('key => JSON.parse(localStorage.getItem(key)).pendingSave', DRAFT_KEY)
        assert json.loads(pending['body'])['sets'][0]['reps'] == 8
        page.locator('#finish-workout').dispatch_event('click')
        page.locator('#save-workout').dispatch_event('click')
        assert page.evaluate('window.sentWorkoutBodies.length') == 1
        assert page.evaluate('key => JSON.parse(localStorage.getItem(key)).pendingSave', DRAFT_KEY) == pending
        page.evaluate("() => window.pendingWorkoutFetch.reject(new TypeError('lost'))")
        page.locator('#workout-save-retry').wait_for(state='visible')
        page.evaluate("() => { const input = document.querySelector('.set-reps'); input.value = '9'; input.dispatchEvent(new Event('input', {bubbles:true})); }")
        assert page.evaluate('key => JSON.parse(localStorage.getItem(key)).pendingSave', DRAFT_KEY) == pending
        page.locator('#save-workout').click()
        page.wait_for_function('window.sentWorkoutBodies.length >= 2')
        assert set(page.evaluate('window.sentWorkoutBodies')) == {pending['body']}
        assert len(writes) == 0  # the stub answered every create; none reached the server
    finally:
        context.close()


def test_confirmed_success_but_local_clear_failure_replays_to_the_same_workout(browser, live_app):
    """Re-pointed: a draft that could not be cleared replays its key, storing nothing new."""
    context = browser.new_context(service_workers='block')
    page = context.new_page()
    writes = []
    page.on('request', lambda r: writes.append(r) if r.method == 'POST' and r.url.endswith('/api/workouts') else None)
    try:
        _start_one_set(page, live_app['origin'])
        count_before = _count(live_app['db_path'])
        page.evaluate('''key => {
            const original = Storage.prototype.removeItem;
            Storage.prototype.removeItem = function(k) {
                if (k === key) throw new Error('synthetic clear failure');
                return original.call(this, k);
            };
        }''', DRAFT_KEY)
        _finish(page)
        page.get_by_text('on-device draft could not be deleted', exact=False).wait_for()
        assert len(writes) == 1
        assert page.evaluate('key => Boolean(JSON.parse(localStorage.getItem(key)).pendingSave)', DRAFT_KEY)
        page.reload()
        page.locator('#app-card').wait_for(state='visible')
        page.get_by_text('Finished and saved 1 performed set', exact=False).wait_for(timeout=20_000)
        assert len(writes) == 2
        assert writes[1].post_data == writes[0].post_data
        assert _count(live_app['db_path']) == count_before + 1
        assert page.evaluate('key => localStorage.getItem(key)', DRAFT_KEY) is None
    finally:
        context.close()


def test_save_without_finish_resumes_as_an_edit_of_the_one_stored_workout(browser, live_app):
    """Re-pointed: the receipt write failing leaves the request pending; its replay names the same id."""
    context = browser.new_context(service_workers='block')
    page = context.new_page()
    writes = []
    page.on('request', lambda r: writes.append(r) if r.method == 'POST' and r.url.endswith('/api/workouts') else None)
    try:
        _start_one_set(page, live_app['origin'])
        page.evaluate('''key => {
            const original = Storage.prototype.setItem;
            Storage.prototype.setItem = function(k, v) {
                if (k === key && JSON.parse(v).editingWorkoutId) throw new Error('synthetic quota at receipt transition');
                return original.call(this, k, v);
            };
        }''', DRAFT_KEY)
        count_before = _count(live_app['db_path'])
        page.locator('#save-workout').click()
        page.get_by_text('Saved current workout', exact=False).wait_for()
        draft = json.loads(page.evaluate('key => localStorage.getItem(key)', DRAFT_KEY))
        assert draft.get('pendingSave')
        assert draft.get('editingWorkoutId') is None
        assert len(writes) == 1
        saved_id = writes[0].response().json()['id']
        assert _count(live_app['db_path']) == count_before + 1
        page.reload()
        page.locator('#app-card').wait_for(state='visible')
        page.wait_for_function('key => !JSON.parse(localStorage.getItem(key)).pendingSave', arg=DRAFT_KEY, timeout=20_000)
        assert len(writes) == 2
        assert writes[1].post_data == writes[0].post_data
        assert json.loads(page.evaluate('key => localStorage.getItem(key)', DRAFT_KEY))['editingWorkoutId'] == saved_id
        assert _count(live_app['db_path']) == count_before + 1
    finally:
        context.close()
