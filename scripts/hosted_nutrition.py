"""Real Nutrition UI -> HTTP -> SQLite on disposable synthetic data.

Hosted full Chromium comes exclusively from the unchanged sandbox pilot. No
production data/providers, mocked success responses, traces or raw diagnostics.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

from hosted_sandbox_pilot import (run as sandbox_run, validate_evidence, CHECKS,
                                  sandbox_diagnostic, EXPECTED_ROWS, ERRORS,
                                  STAGES as SANDBOX_STAGES)

ROOT = Path(__file__).resolve().parents[1]
OUT = Path('nutrition-artifact')
DATE = '2026-10-14'
ZERO_DATE = '2026-10-11'
UNKNOWN_DATE = '2026-10-12'
FOOD = 'Synthetic integration oats'
USER = 'synthetic-nutrition'
PASSWORD = 'disposable synthetic nutrition fixture'
CAPTURES = tuple(f'{name}-{width}.png' for width in (390, 1440)
                 for name in ('nutrition', 'disclosure', 'review', 'persisted'))
SOURCES = ('app/static/app.js', 'app/static/index.html', 'app/static/styles.css',
           'app/static/service-worker.js', 'scripts/hosted_nutrition.py',
           'scripts/nutrition_fixture_server.py')
STAGES = frozenset(('start', 'fixture', 'sandbox', 'login', 'overview', 'disclosure',
                    'review', 'correction', 'add', 'reload', 'undo', 'auth', 'complete'))
VIEW_CHECKS = frozenset(('login', 'stylesheet', 'overview', 'disclosure', 'edit_separate_from_add',
                         'add_sqlite_api', 'reload_persistence', 'unknown_zero', 'auth_teardown',
                         'geometry', 'no_page_errors', 'retry_idempotency', 'undo_persistence'))



def overview_geometry(page):
    """Read actual nested details and document coordinates, without fixture changes."""
    return page.evaluate("""() => {
      const box = e => { const r=e.getBoundingClientRect(); return {x:r.x, y:r.y+scrollY, width:r.width, height:r.height, bottom:r.bottom+scrollY}; };
      const card=document.querySelector('#nutrition-panel > .nutrition-primary-card');
      const dashboard=document.querySelector('#nutrition-dashboard');
      const details=dashboard.querySelector('.nutrition-day-details');
      const summary=details.querySelector(':scope > summary');
      const style=getComputedStyle(details);
      return {card:box(card), dashboard:box(dashboard), details:box(details), summary:box(summary),
        totals:box(dashboard.querySelector('.nutrition-calories')),
        diary:box(document.querySelector('.nutrition-diary-card')),
        padding:parseFloat(getComputedStyle(card).paddingBottom),
        position:getComputedStyle(summary).position, overflow:style.overflowY,
        maxHeight:style.maxHeight, opened:details.open,
        emptyMessageHidden:getComputedStyle(document.querySelector('#nutrition-message')).display==='none'};
    }""")


def assert_overview_geometry(closed, expanded=None):
    assert not closed['opened'] and closed['emptyMessageHidden']
    # The footer contains only card padding, not an empty status track plus grid gap.
    assert abs(closed['card']['bottom'] - closed['summary']['bottom'] - closed['padding'] - 1) <= 2
    for state in (closed,) if expanded is None else (closed, expanded):
        assert state['position'] == 'static'
        assert state['overflow'] == 'visible' and state['maxHeight'] == 'none'
        assert abs(state['details']['width'] - state['dashboard']['width']) <= 2
    if expanded is not None:
        assert expanded['opened']
        growth = expanded['details']['height'] - closed['details']['height']
        assert growth > 44
        assert abs(expanded['diary']['y'] - closed['diary']['y'] - growth) <= 2
        assert abs(expanded['totals']['y'] - closed['totals']['y']) <= 1
        assert abs(expanded['totals']['height'] - closed['totals']['height']) <= 1


def client(base):
    import httpx
    return httpx.Client(base_url=base, timeout=10, trust_env=False)


def server_environment(directory):
    directory = Path(directory)
    salt = 'synthetic-nutrition-only'
    digest = hashlib.pbkdf2_hmac('sha256', PASSWORD.encode(), salt.encode(), 120000).hex()
    return {'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8',
            'HOME': str(directory / 'home'), 'TMPDIR': str(directory),
            'PYTHONDONTWRITEBYTECODE': '1', 'HEALTH_OS_DB': str(directory / 'synthetic.db'),
            'HEALTH_OS_ADMIN_USERNAME': USER,
            'HEALTH_OS_ADMIN_PASSWORD_HASH': f'pbkdf2_sha256$120000${salt}${digest}',
            'HEALTH_OS_COOKIE_SECURE': 'false', 'HEALTH_OS_OPENAI_VISION_ENABLED': 'false',
            'HEALTH_OS_OPENAI_VISION_KILL_SWITCH': 'false'}


class SyntheticApp:
    """Own setup failure cleanup as well as normal teardown; no app imports here."""
    def __init__(self, scratch):
        self.scratch = Path(scratch)
        self.process = None
        self.api = None
        self.temp = None

    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix='nutrition-', dir=self.scratch)
        directory = Path(self.temp.name)
        self.db_path = directory / 'synthetic.db'
        try:
            env = server_environment(directory)
            Path(env['HOME']).mkdir(mode=0o700)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            self.base = f'http://127.0.0.1:{port}'
            self.process = subprocess.Popen(
                [sys.executable, str(ROOT / 'scripts/nutrition_fixture_server.py'), str(port)],
                cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
            self.api = client(self.base)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError('fixture startup failed')
                try:
                    if self.api.get('/api/nutrition/' + DATE + '/entries').status_code == 401:
                        break
                except (OSError, __import__('httpx').TransportError):
                    pass
                time.sleep(.05)
            else:
                raise TimeoutError('fixture startup timeout')
            login = self.api.post('/api/auth/login', json={'username': USER, 'password': PASSWORD})
            assert login.status_code == 200
            self.headers = {'X-CSRF-Token': login.json()['csrf_token']}
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def __exit__(self, *args):
        # Reap our detached session before deleting SQLite, even if closing the
        # client fails. Two one-second waits fit inside the workflow TERM grace.
        cleanup_error = None
        try:
            if self.process is not None and self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    self.process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    os.killpg(self.process.pid, signal.SIGKILL)
                    self.process.wait(timeout=1)
        except Exception as exc:
            cleanup_error = exc
        try:
            if self.api is not None:
                self.api.close()
        except Exception as exc:
            cleanup_error = cleanup_error or exc
        finally:
            try:
                if self.temp is not None:
                    self.temp.cleanup()
            except Exception as exc:
                cleanup_error = cleanup_error or exc
        # A secondary teardown failure must not replace the primary stage/category.
        if cleanup_error is not None and not (args and args[0] is not None):
            raise cleanup_error

    def seed(self):
        assert self.api is not None
        response = self.api.put('/api/goals', headers=self.headers,
                               json={'calorie_target': 2400, 'protein_target_g': 150})
        assert response.status_code == 200
        foods = [
            (DATE, 'Breakfast', FOOD, {'calories_kcal': 400, 'protein_g': 30,
                                     'carbs_g': 50, 'fat_g': 10, 'fiber_g': 8,
                                     'sugar_g': 2, 'saturated_fat_g': 1, 'sodium_mg': 40}),
            (DATE, 'Lunch', 'Synthetic unknown bowl', {'calories_kcal': 200, 'protein_g': 10,
                                                     'carbs_g': None, 'fat_g': None}),
            (ZERO_DATE, 'Lunch', 'Synthetic known zero water',
             {k: 0 for k in ('calories_kcal','protein_g','carbs_g','fat_g','fiber_g','sugar_g',
                             'saturated_fat_g','sodium_mg')}),
            (UNKNOWN_DATE, 'Lunch', 'Synthetic unknown water',
             {k: None for k in ('calories_kcal','protein_g','carbs_g','fat_g')}),
        ]
        for date, meal, name, nutrients in foods:
            response = self.api.post('/api/nutrition/' + date + '/log-food', headers=self.headers,
                                     json={'meal': meal, 'quantity': 100, 'unit': 'g', 'food': {
                                         'name': name, 'serving_quantity_g': 100,
                                         'serving_label': '100 g', **nutrients}})
            assert response.status_code == 200
        return {'food_id': self.rows(DATE)[0]['food_id']}

    def rows(self, date):
        with closing(sqlite3.connect(self.db_path.as_uri() + '?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(
                'SELECT * FROM nutrition_entries WHERE date=? ORDER BY id', (date,))]

    def portion(self, entry_id):
        with closing(sqlite3.connect(self.db_path.as_uri() + '?mode=ro', uri=True)) as conn:
            return json.loads(conn.execute(
                'SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?',
                (entry_id,)).fetchone()[0])


def initial_result():
    return {'schema': 1, 'scope': 'real-nutrition-synthetic-fixtures', 'passed': False,
            'network_denied_acceptance': False, 'production_acceptance': False,
            'candidate_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT,
                                                     text=True).strip(),
            'source_sha256': {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in SOURCES},
            'stage': 'start', 'sandbox_stage': 'host_guard',
            'error_category': 'none', 'checks': {}, 'sandbox_status': {},
            'viewports': []}


def validate_result(result):
    assert set(result) == {'schema','scope','passed','network_denied_acceptance',
                           'production_acceptance','candidate_sha','source_sha256','stage',
                           'sandbox_stage','error_category','checks','sandbox_status','viewports'}
    assert result['schema'] == 1 and result['scope'] == 'real-nutrition-synthetic-fixtures'
    assert type(result['passed']) is bool
    assert result['network_denied_acceptance'] is False and result['production_acceptance'] is False
    assert re.fullmatch('[0-9a-f]{40}', result['candidate_sha'])
    assert set(result['source_sha256']) == set(SOURCES)
    assert all(re.fullmatch('[0-9a-f]{64}', v) for v in result['source_sha256'].values())
    assert result['stage'] in STAGES
    assert result['sandbox_stage'] in SANDBOX_STAGES
    assert result['error_category'] in {*ERRORS.values(), 'none', 'other', 'evidence_rejected'}
    assert set(result['checks']) <= CHECKS
    assert all(type(v) is bool for v in result['checks'].values())
    assert set(result['sandbox_status']) <= set(EXPECTED_ROWS)
    assert all(v in {'yes','no','unknown','missing','duplicate'} for v in result['sandbox_status'].values())
    assert len(result['viewports']) <= 2
    assert len({r['width'] for r in result['viewports']}) == len(result['viewports'])
    for record in result['viewports']:
        assert set(record) <= {'width', 'passed', *VIEW_CHECKS}
        assert record['width'] in (390, 1440)
        assert all(type(v) is bool for k, v in record.items() if k != 'width')
    if result['passed']:
        assert validate_evidence(result['checks']) and result['stage'] == 'complete'
        assert {r['width'] for r in result['viewports']} == {390, 1440}
        assert all(set(r) == {'width','passed',*VIEW_CHECKS} and all(v is True for k,v in r.items()
                                                                  if k != 'width')
                   for r in result['viewports'])


def validate_artifacts(output=OUT):
    output = Path(output)
    assert not output.is_symlink()
    paths = list(output.iterdir())
    assert all(p.name in (*CAPTURES, 'result.json') and p.is_file() and not p.is_symlink() for p in paths)
    assert sum(p.stat().st_size for p in paths) <= 8 * 1024 * 1024
    assert all(p.stat().st_size <= 1024 * 1024 for p in paths)
    result = json.loads((output / 'result.json').read_text())
    validate_result(result)
    if result['passed']:
        assert {p.name for p in paths} == {*CAPTURES, 'result.json'}
    for p in paths:
        if p.suffix == '.png':
            with p.open('rb') as f:
                assert f.read(8) == b'\x89PNG\r\n\x1a\n'


def hosted_run(result, output):
    # Guard before allocating or starting the real app; never retry local sandbox.
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_OS') != 'Linux':
        raise RuntimeError('hosted only')
    from playwright.sync_api import expect
    state = {'checks': {}}
    contexts = []
    try:
        result['stage'] = 'fixture'
        with tempfile.TemporaryDirectory(prefix='nutrition-hosted-') as scratch:
            # Fresh DB per viewport keeps persistence/count assertions independent.
            def exercise(browser):
                for width, height in ((390, 852), (1440, 1000)):
                    record = {'width': width, 'passed': False}
                    result['viewports'].append(record)
                    with SyntheticApp(scratch) as app:
                        assert app.api is not None
                        app.seed()
                        ctx = browser.new_context(viewport={'width': width, 'height': height},
                                                  reduced_motion='reduce', service_workers='block')
                        contexts.append(ctx)  # Retain actual app renderers for shared /proc checks.
                        ctx.route('**/*', lambda route: route.continue_()
                                  if route.request.url.startswith(app.base + '/') else route.abort())
                        page = ctx.new_page()
                        page.set_default_timeout(12000)
                        errors = []
                        page.on('pageerror', lambda _: errors.append(True))

                        def geometry():
                            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                            assert page.locator('#food-review-modal').evaluate(
                                'e => !e.getClientRects().length || e.scrollWidth <= e.clientWidth')

                        def capture(name):
                            geometry()
                            page.screenshot(path=str(output / f'{name}-{width}.png'), full_page=False)

                        def select(date):
                            page.locator('#nutrition-date').fill(date)
                            page.locator('#nutrition-date').dispatch_event('change')
                            expect(page.locator('#nutrition-diary .meal-group')).to_have_count(4)
                            expect(page.locator('#nutrition-selected-heading')).to_contain_text(date)

                        result['stage'] = 'login'
                        with page.expect_response(lambda r: '/static/styles.css?' in r.url) as delivery:
                            assert page.goto(app.base).status == 200
                        css = delivery.value
                        assert css.status == 200 and 'text/css' in css.headers['content-type']
                        assert hashlib.sha256(css.body()).hexdigest() == result['source_sha256']['app/static/styles.css']
                        assert page.locator('link[href*="/static/styles.css"]').evaluate(
                            'e => !!e.sheet && e.sheet.cssRules.length > 0')
                        record['stylesheet'] = True
                        page.locator('#username').fill(USER)
                        page.locator('#password').fill(PASSWORD)
                        page.locator('#login-submit').click()
                        expect(page.locator('#app-card')).to_be_visible()
                        page.locator('[data-target="nutrition-panel"]').click()
                        select(DATE)
                        record['login'] = True
                        result['stage'] = 'overview'
                        dashboard = page.locator('#nutrition-dashboard')
                        expect(dashboard.locator('.nutrition-calories strong')).to_have_text('600 kcal')
                        expect(dashboard.locator('[role="progressbar"]')).to_have_attribute('aria-valuenow', '600')
                        expect(dashboard.locator('.nutrition-macro-protein strong')).to_have_text('40 g')
                        expect(dashboard.locator('.nutrition-macro-carbs strong')).to_have_text('50 g known · incomplete')
                        expect(dashboard.locator('.nutrition-macro-fat strong')).to_have_text('10 g known · incomplete')
                        expect(dashboard.locator('.nutrition-uncertainty')).to_be_visible()
                        record['overview'] = True
                        closed_geometry = overview_geometry(page)
                        assert_overview_geometry(closed_geometry)
                        capture('nutrition')
                        result['stage'] = 'disclosure'
                        lunch = page.locator('[data-meal-key="Lunch"]')
                        # Every populated desktop meal starts open; phone meals start closed.
                        # Verify that contract, then exercise native keyboard collapse/open.
                        assert lunch.evaluate('e => e.open') == (width >= 1024)
                        summary = lunch.locator(':scope > summary')
                        if width >= 1024:
                            summary.focus()
                            page.keyboard.press('Enter')
                        assert not lunch.evaluate('e => e.open')
                        summary.focus()
                        page.keyboard.press('Enter')
                        expect(lunch).to_have_attribute('open', '')
                        expect(lunch).to_contain_text('Synthetic unknown bowl')
                        page.locator('.nutrition-day-details > summary').click()
                        expect(page.locator('.nutrition-day-details')).to_have_attribute('open', '')
                        record['disclosure'] = True
                        capture('disclosure')
                        result['stage'] = 'review'
                        assert_overview_geometry(closed_geometry, overview_geometry(page))
                        page.get_by_role('button', name='Add food', exact=True).click()
                        page.get_by_role('searchbox', name='Search foods').fill(FOOD)
                        page.locator('#food-search-results .food-result').filter(has_text=FOOD).first.click()
                        expect(page.locator('#review-message')).to_contain_text('Ready to Add')
                        notes = page.locator('#review-notes-details')
                        assert not notes.evaluate('e => e.open')
                        notes.locator('summary').focus()
                        page.keyboard.press('Enter')
                        page.locator('#review-notes-input').fill('Synthetic disclosure integration')
                        page.locator('#review-quantity').fill('125')
                        page.locator('#review-unit').select_option('g')
                        page.locator('#review-meal').select_option('Dinner')
                        expect(page.locator('#review-message')).to_contain_text('Ready to Add')
                        before = app.rows(DATE)
                        fields = lambda: page.evaluate("""() => ['review-quantity','review-unit','review-date',
                          'review-meal','review-notes-input'].map(id=>document.getElementById(id).value)""")
                        draft = fields()
                        result['stage'] = 'correction'
                        page.get_by_role('button', name='Edit food', exact=True).click()
                        page.get_by_role('button', name='Cancel', exact=True).click()
                        assert fields() == draft
                        page.get_by_role('button', name='Edit food', exact=True).click()
                        page.get_by_role('button', name='Save correction', exact=True).click()
                        expect(page.locator('#review-message')).to_contain_text('Ready to Add')
                        assert fields() == draft and app.rows(DATE) == before
                        record['edit_separate_from_add'] = True
                        capture('review')
                        result['stage'] = 'add'
                        submissions = []
                        def lose_first_delivery(route):
                            submissions.append(route.request.post_data)
                            if len(submissions) == 1:
                                # Commit via the actual handler, lose only delivery.
                                # No fabricated HTTP status/body or success payload.
                                actual = route.fetch()
                                assert actual.status == 200
                                route.abort()
                            else:
                                route.continue_()
                        ctx.route(app.base + '/api/nutrition/' + DATE + '/batch', lose_first_delivery)
                        page.get_by_role('button', name='Add to diary', exact=True).click()
                        expect(page.locator('#review-message')).to_contain_text('result is not confirmed')
                        expect(page.locator('#review-add-button')).to_be_enabled()
                        committed = app.rows(DATE)
                        assert len(committed) == len(before) + 1
                        assert page.locator('#review-quantity').is_disabled()
                        page.locator('#review-add-button').click()
                        expect(page.locator('#food-review-modal')).to_be_hidden()
                        assert len(submissions) == 2 and submissions[0] == submissions[1]
                        assert app.rows(DATE) == committed
                        record['retry_idempotency'] = True
                        rows = app.rows(DATE)
                        assert len(rows) == len(before) + 1
                        added = rows[-1]
                        assert added['food_name'] == FOOD and added['meal'] == 'Dinner'
                        assert added['serving'] == '125 g' and added['calories'] == 500
                        assert added['protein_g'] == 37.5 and added['carbs_g'] == 62.5 and added['fat_g'] == 12.5
                        assert added['notes'] == 'Synthetic disclosure integration'
                        portion = app.portion(added['id'])
                        assert portion['quantity'] == 125 and portion['unit'] == 'g'
                        remote = app.api.get('/api/nutrition/' + DATE + '/entries').json()['entries']
                        assert [e['id'] for e in remote] == [r['id'] for r in rows]
                        assert remote[-1]['notes'] == added['notes']
                        record['add_sqlite_api'] = True
                        result['stage'] = 'reload'
                        page.reload()
                        page.locator('[data-target="nutrition-panel"]').click()
                        select(DATE)
                        dinner = page.locator('[data-meal-key="Dinner"]')
                        assert dinner.evaluate('e => e.open') == (width >= 1024)
                        if width >= 1024:
                            dinner.locator(':scope > summary').focus()
                            page.keyboard.press('Enter')
                        assert not dinner.evaluate('e => e.open')
                        dinner.locator(':scope > summary').click()
                        expect(dinner).to_have_attribute('open', '')
                        expect(dinner.locator('.food-entry')).to_contain_text('Synthetic disclosure integration')
                        assert app.rows(DATE) == rows
                        record['reload_persistence'] = True
                        capture('persisted')
                        result['stage'] = 'undo'
                        dinner.locator(f'[data-action="delete-nutrition-entry"][data-id="{added["id"]}"]').click()
                        expect(page.locator('#entry-correction-modal')).to_be_visible()
                        page.locator('#entry-correction-review').click()
                        expect(page.locator('#entry-correction-save')).to_be_enabled()
                        page.locator('#entry-correction-save').click()
                        expect(page.locator('#entry-correction-modal')).to_be_hidden()
                        assert len(app.rows(DATE)) == len(before)
                        page.locator(f'#nutrition-entry-recovery [data-action="undo-nutrition-entry"][data-id="{added["id"]}"]').click()
                        expect(page.locator('#entry-correction-modal')).to_be_visible()
                        page.locator('#entry-correction-review').click()
                        expect(page.locator('#entry-correction-save')).to_be_enabled()
                        page.locator('#entry-correction-save').click()
                        expect(page.locator('#entry-correction-modal')).to_be_hidden()
                        assert app.rows(DATE) == rows and app.portion(added['id']) == portion
                        record['undo_persistence'] = True
                        select(ZERO_DATE)
                        expect(dashboard.locator('.nutrition-calories strong')).to_have_text('0 kcal')
                        select(UNKNOWN_DATE)
                        expect(dashboard.locator('.nutrition-calories strong')).to_contain_text('Unknown')
                        expect(dashboard.locator('[role="progressbar"]')).to_have_count(0)
                        record['unknown_zero'] = True
                        result['stage'] = 'auth'
                        page.locator('[data-target="settings-panel"]').click()
                        page.locator('#logout').click()
                        expect(page.locator('#login-card')).to_be_visible()
                        expect(page.locator('#food-review-modal')).to_be_hidden()
                        page.locator('#username').fill(USER)
                        page.locator('#password').fill(PASSWORD)
                        page.locator('#login-submit').click()
                        expect(page.locator('#app-card')).to_be_visible()
                        page.locator('[data-target="nutrition-panel"]').click()
                        select(DATE)
                        assert app.rows(DATE) == rows
                        record['auth_teardown'] = True
                        geometry()
                        assert not errors
                        record.update(geometry=True, no_page_errors=True, passed=True)
            result['stage'] = 'sandbox'
            sandbox_run(state, exercise)
            result['passed'] = validate_evidence(state['checks']) and all(r['passed'] for r in result['viewports'])
            result['stage'] = 'complete' if result['passed'] else 'sandbox'
    finally:
        result['sandbox_stage'] = state.get('stage', 'host_guard')
        result['checks'] = {k:v for k,v in state['checks'].items() if k in CHECKS and type(v) is bool}
        result['sandbox_status'] = state.get('sandbox_status', sandbox_diagnostic([]))


def main(output=OUT):
    # GNU timeout sends TERM, not a Python exception. Unwind resource contexts
    # once, and ignore repeated TERM while reaping/disposal/evidence completes.
    previous = signal.getsignal(signal.SIGTERM)
    def terminate(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise TimeoutError('hosted integration terminated')
    signal.signal(signal.SIGTERM, terminate)
    try:
        return _main(output)
    finally:
        signal.signal(signal.SIGTERM, previous)


def _main(output=OUT):
    output = Path(output)
    assert not output.is_symlink()
    output.mkdir(exist_ok=True)
    assert not any(output.iterdir()), 'Refuse stale output; use a fresh artifact directory'
    result = initial_result()
    try:
        hosted_run(result, output)
        if not result['passed']:
            result['error_category'] = 'evidence_rejected'
    except Exception as exc:
        result['error_category'] = ERRORS.get(type(exc).__name__, 'other')
    validate_result(result)
    (output / 'result.json').write_text(json.dumps(result, sort_keys=True) + '\n')
    validate_artifacts(output)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
