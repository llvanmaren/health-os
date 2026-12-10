"""Shipped full-page races: only hold/drop genuine FastAPI responses.

Synthetic USDA provider seam and isolated SQLite come from the shared first-use
fixture. No page API response bodies are fabricated or rewritten.
"""
import json
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect
from app import db
import test_browser_personal_food_first_use as shared
from test_browser_personal_food_first_use import fullpage, lane, remote, edit, save
from test_personal_foods import prepare, request as personal_request, save as backend_save

EVIDENCE = Path(__file__).resolve().parents[2] / 'race-acceptance-evidence'
pytestmark = pytest.mark.parametrize('width', [393])


@pytest.fixture(autouse=True)
def race_evidence(monkeypatch):
    EVIDENCE.mkdir(exist_ok=True)
    monkeypatch.setattr(shared, 'EVIDENCE', EVIDENCE)


class Held:
    """Fetch first, preserve entire actual response, release later unchanged."""
    def __init__(self, page, path, method='POST', drop=False):
        self.page, self.path, self.method, self.drop = page, path, method, drop
        self.pending = []
        self.receipts = []
        page.route('**' + path, self.handle)

    def handle(self, route):
        if route.request.method != self.method:
            route.continue_()
            return
        response = route.fetch()
        self.receipts.append({'path': self.path, 'method': self.method,
                              'request_bytes': route.request.post_data,
                              'status': response.status, 'response': response.json()})
        if self.drop:
            route.abort('failed')
        else:
            self.pending.append((route, response))

    def ready(self, count=1):
        # Pump Playwright events until the genuine fetch completes, not a fixed
        # scheduling guess. Preserve the actual response body/status unchanged.
        import time
        deadline = time.monotonic() + 5
        while len(self.receipts) < count and time.monotonic() < deadline:
            self.page.wait_for_timeout(25)
        assert len(self.receipts) >= count, 'Genuine response was not fetched'

    def release(self):
        for route, response in self.pending:
            route.fulfill(response=response)
        self.pending.clear()
        self.page.wait_for_timeout(250)

    def evidence(self, name):
        (EVIDENCE / (name + '.json')).write_text(json.dumps(self.receipts, indent=2))


def counts():
    with db.connect() as conn:
        return {table: conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                for table in ('personal_food_revisions', 'personal_food_save_operations', 'nutrition_entries')}


def headers(client):
    login = client.post('/api/auth/login', json={'username': 'owner', 'password': 'correct horse battery staple'})
    assert login.status_code == 200
    return {'X-CSRF-Token': login.json()['csrf_token']}


def reviewed(page):
    page.fill('#review-name-input', 'Race potatoes')
    page.fill('#review-protein-input', '23')
    page.click('#review-save-edit')
    expect(page.locator('#review-save-edit')).to_have_text('Save my version')


def stage_hold(page, stage):
    remote(page, 'Synthetic potatoes')
    if stage == 'prepare':
        details = page.locator('#review-catalog-details')
        if details.is_visible() and not details.get_attribute('open'):
            details.locator('summary').click()
        held = Held(page, '/api/foods/usda/prepare')
        page.click('#review-edit-food')
    else:
        edit(page)
        if stage == 'review':
            held = Held(page, '/api/foods/usda/123/personal-version/review')
            page.fill('#review-name-input', 'Race potatoes')
        else:
            reviewed(page)
            held = Held(page, '/api/foods/usda/123/personal-version')
        page.click('#review-save-edit')
    held.ready()
    assert held.receipts[0]['status'] == 200
    return held


@pytest.mark.parametrize('stage', ['prepare', 'review', 'save'])
def test_pending_close_escape_blockers(fullpage, width, stage):
    page, client, calls, errors = fullpage
    held = stage_hold(page, stage)
    expect(page.locator('#close-food-review')).to_be_disabled()
    expect(page.locator('#review-cancel-edit')).to_be_disabled()
    expect(page.locator('#review-name-input')).to_be_disabled()
    page.keyboard.press('Escape')
    expect(page.locator('#food-review-modal')).not_to_have_class(re.compile('.*hidden.*'))
    # Dispatch the Close event despite disabled HTML to qualify handler guard too.
    page.locator('#close-food-review').dispatch_event('click')
    expect(page.locator('#food-review-modal')).not_to_have_class(re.compile('.*hidden.*'))
    held.release()
    held.evidence('pending-' + stage)
    if stage == 'save':
        expect(page.locator('#personal-food-save-confirmation')).to_contain_text('Saved my version')
    else:
        expect(page.locator('#close-food-review')).to_be_enabled()
    assert counts()['nutrition_entries'] == 0
    assert not errors, errors


def test_accepted_save_drop_exact_retry_no_duplicate(fullpage, width):
    page, client, calls, errors = fullpage
    remote(page, 'Synthetic potatoes'); edit(page); reviewed(page)
    held = Held(page, '/api/foods/usda/123/personal-version', drop=True)
    page.click('#review-save-edit')
    expect(page.locator('#review-save-edit')).to_have_text('Retry unchanged Save')
    held.ready()
    assert held.receipts[0]['status'] == 200
    assert counts() == {'personal_food_revisions': 1, 'personal_food_save_operations': 1, 'nutrition_entries': 0}
    expect(page.locator('#review-name-input')).to_be_disabled()
    expect(page.locator('#close-food-review')).to_be_disabled()
    page.keyboard.press('Escape')
    expect(page.locator('#food-review-modal')).not_to_have_class(re.compile('.*hidden.*'))
    held.drop = False
    page.click('#review-save-edit'); held.ready(count=2)
    assert len(held.receipts) == 2
    assert held.receipts[0]['request_bytes'] == held.receipts[1]['request_bytes']
    assert held.receipts[0]['response']['accepted'] == held.receipts[1]['response']['accepted']
    held.release()
    expect(page.locator('#personal-food-save-confirmation')).to_contain_text('Saved my version. Not added to diary.')
    assert counts() == {'personal_food_revisions': 1, 'personal_food_save_operations': 1, 'nutrition_entries': 0}
    with db.connect() as conn:
        assert conn.execute('SELECT coalesce(sum(use_count),0) FROM foods').fetchone()[0] == 0
    held.evidence('accepted-drop-exact-retry')
    assert not errors, errors


@pytest.mark.parametrize('stage', ['prepare', 'review', 'save'])
def test_held_response_inert_after_logout_relogin(fullpage, width, stage):
    page, client, calls, errors = fullpage
    held = stage_hold(page, stage)
    # Modal inertness makes outside pointer logout inaccessible. Dispatch the
    # actual shipped logout button event; login uses visible full-page controls.
    page.locator('#logout').dispatch_event('click')
    page.wait_for_selector('#login-card:not(.hidden)')
    page.fill('#username', 'owner'); page.fill('#password', 'correct horse battery staple')
    page.click('#login-submit')
    page.wait_for_selector('#app-card:not(.hidden)')
    held.release()
    expect(page.locator('#food-review-modal')).to_have_class(re.compile('.*hidden.*'))
    assert page.locator('#review-name-input').input_value() == ''
    assert page.locator('#personal-food-source').inner_text() == ''
    assert page.locator('#personal-food-changes').inner_text() == ''
    assert page.locator('#personal-food-save-confirmation').inner_text() == ''
    assert counts() == {'personal_food_revisions': int(stage == 'save'), 'personal_food_save_operations': int(stage == 'save'), 'nutrition_entries': 0}
    held.evidence('auth-generation-' + stage)
    assert not errors, errors


@pytest.mark.parametrize('action', ['local', 'close', 'escape', 'logout'])
def test_saved_usda_get_cannot_replace_newer_local_selection(fullpage, width, action):
    page, client, calls, errors = fullpage
    h = headers(client)
    backend_save(client, h, personal_request(prepare(client, h), 'Saved potatoes'), 'food-version-race-seed')
    cached = client.post('/api/foods/usda/cache', json={'fdc_id':456}, headers=h)
    assert cached.status_code == 200
    held = Held(page, '/api/foods/usda/123/personal-version', method='GET')
    page.click('#open-food-search'); page.fill('#food-search-input', 'Synthetic potatoes')
    page.click('#usda-search-btn')
    page.locator('#usda-fallback button').filter(has_text='Synthetic potatoes').first.click()
    held.ready()
    if action == 'local':
        page.fill('#food-search-input', 'Synthetic beef')
        page.locator('#food-search-results button').filter(has_text='Synthetic beef').first.click()
        page.wait_for_selector('#food-review-modal:not(.hidden)')
        expect(page.locator('#review-totals')).to_contain_text('Reviewed portion:')
        before = page.locator('#food-review-modal').inner_text()
        assert 'Synthetic beef' in before
    elif action == 'close':
        page.click('#close-food-finder')
    elif action == 'escape':
        page.keyboard.press('Escape')
    else:
        page.locator('#logout').dispatch_event('click')
        page.wait_for_selector('#login-card:not(.hidden)')
        page.fill('#username', 'owner'); page.fill('#password', 'correct horse battery staple')
        page.click('#login-submit'); page.wait_for_selector('#app-card:not(.hidden)')
    held.release()
    if action == 'local':
        assert page.locator('#food-review-modal').inner_text() == before
        assert 'Saved potatoes' not in page.locator('#food-review-modal').inner_text()
    else:
        expect(page.locator('#food-review-modal')).to_have_class(re.compile('.*hidden.*'))
    assert counts()['nutrition_entries'] == 0
    held.evidence('saved-get-after-' + action)
    assert not errors, errors


def test_two_tab_stale_save_no_history_change(fullpage, width):
    page, client, calls, errors = fullpage
    remote(page, 'Synthetic potatoes'); edit(page); reviewed(page)
    second_context = page.context.browser.new_context(viewport=page.viewport_size, service_workers='block')
    second_context.add_cookies(page.context.cookies())
    second = second_context.new_page()
    second.goto(page.url)
    second.wait_for_selector('#app-card:not(.hidden)')
    second.click('[data-target="nutrition-panel"]')
    remote(second, 'Synthetic potatoes'); edit(second); save(second, 'Other tab potatoes', 42)
    before = counts()
    with db.connect() as conn:
        revisions = [tuple(r) for r in conn.execute('SELECT * FROM personal_food_revisions')]
        operations = [tuple(r) for r in conn.execute('SELECT * FROM personal_food_save_operations')]
    held = Held(page, '/api/foods/usda/123/personal-version')
    page.click('#review-save-edit'); held.ready()
    assert held.receipts[0]['status'] == 409
    held.release()
    expect(page.locator('#review-message')).to_contain_text('Close and select the food again')
    expect(page.locator('#review-save-edit')).to_be_disabled()
    expect(page.locator('#close-food-review')).to_be_enabled()
    assert counts() == before
    with db.connect() as conn:
        assert [tuple(r) for r in conn.execute('SELECT * FROM personal_food_revisions')] == revisions
        assert [tuple(r) for r in conn.execute('SELECT * FROM personal_food_save_operations')] == operations
    assert before == {'personal_food_revisions': 1, 'personal_food_save_operations': 1, 'nutrition_entries': 0}
    held.evidence('two-tab-stale-save')
    second_context.close()
    assert not errors, errors


def test_cached_only_ordinary_usda_reselection(fullpage, width):
    page, client, calls, errors = fullpage
    h = headers(client)
    cached = client.post('/api/foods/usda/cache', json={'fdc_id':123}, headers=h)
    assert cached.status_code == 200
    assert client.get('/api/foods/usda/123/personal-version').status_code == 404
    requests = []
    page.on('request', lambda r: requests.append(urlparse(r.url).path))
    remote(page, 'Synthetic potatoes')
    assert '/api/foods/usda/123/personal-version' not in requests
    assert '/api/foods/' + str(cached.json()['food']['id']) in requests
    assert sum('/food/123' in call for call in calls) == 1, calls
    assert counts() == {'personal_food_revisions': 0, 'personal_food_save_operations': 0, 'nutrition_entries': 0}
    expect(page.locator('#review-add-button')).to_be_enabled()
    page.fill('#review-quantity', '100')
    page.click('#review-add-button')
    page.wait_for_selector('#food-review-modal.hidden', state='attached')
    assert counts() == {'personal_food_revisions': 0, 'personal_food_save_operations': 0, 'nutrition_entries': 1}
    with db.connect() as conn:
        entry = conn.execute('SELECT * FROM nutrition_entries').fetchone()
        assert entry['protein_g'] == 2 and entry['calories'] == 100
        assert entry['food_id'] == cached.json()['food']['id']
    assert client.get('/api/foods/usda/123/personal-version').status_code == 404
    assert not errors, errors
