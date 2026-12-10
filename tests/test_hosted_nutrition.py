"""Credential-free isolated HTTP fixture + hosted evidence boundary tests.

Run with --noconftest: importing this module never imports the application.
"""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))


def harness():
    spec = importlib.util.spec_from_file_location('hosted_nutrition', ROOT / 'scripts/hosted_nutrition.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_real_http_fixture_auth_csrf_truth_and_persistence(tmp_path):
    h = harness()
    with h.SyntheticApp(tmp_path) as app:
        with h.client(app.base) as anonymous:
            assert anonymous.get('/api/nutrition/2026-10-14/entries').status_code == 401
        api = app.api
        assert api.put('/api/goals', json={'calorie_target': 2400}).status_code == 403
        assert app.seed()['food_id'] > 0
        summary = api.get('/api/status?date=' + h.DATE).json()
        assert summary['goals']['calorie_target'] == 2400
        assert summary['goals']['protein_target_g'] == 150
        rows = app.rows(h.DATE)
        assert len(rows) == 2
        assert rows[0]['food_name'] == h.FOOD
        assert rows[0]['calories'] == 400 and rows[0]['protein_g'] == 30
        assert rows[1]['food_name'] == 'Synthetic unknown bowl'
        # Legacy flattened columns use zero; the immutable portion and canonical
        # nutrient knowledge, NOT those columns, distinguish unknown from zero.
        unknown = app.portion(rows[1]['id'])['food']
        assert unknown['carbs_g'] is None and unknown['fat_g'] is None
        zero = app.portion(app.rows(h.ZERO_DATE)[0]['id'])['food']
        assert zero['calories_kcal'] == 0
        assert app.portion(app.rows(h.UNKNOWN_DATE)[0]['id'])['food']['calories_kcal'] is None
        # Server endpoint and independent SQLite read must describe the same rows.
        entries = api.get('/api/nutrition/' + h.DATE + '/entries').json()['entries']
        assert [r['id'] for r in entries] == [r['id'] for r in rows]
        fact = entries[1]['nutrient_knowledge']['carbs_g']
        assert fact['value'] is None and fact['unknown_count'] == 1
        # Same real batch-review/Add protocol as the browser. A replay must not
        # duplicate the SQLite insertion, including its immutable portion.
        food = api.get('/api/foods/' + str(rows[0]['food_id'])).json()['food']
        payload = {'meal': 'Dinner', 'items': [{'food_id': food['id'], 'quantity': 125,
                   'unit': 'g', 'notes': 'Synthetic HTTP persistence',
                   'catalog_fingerprint': food['review_fingerprint']}]}
        reviewed = api.post('/api/nutrition/' + h.DATE + '/batch-review',
                            headers=app.headers, json=payload)
        assert reviewed.status_code == 200
        payload.update(idempotency_key='synthetic-integration-http-01',
                       review_fingerprint=reviewed.json()['review_fingerprint'])
        first = api.post('/api/nutrition/' + h.DATE + '/batch', headers=app.headers, json=payload)
        assert first.status_code == 200
        replay = api.post('/api/nutrition/' + h.DATE + '/batch', headers=app.headers, json=payload)
        assert replay.status_code == 200 and replay.json()['duplicate'] is True
        assert first.json()['ids'] == replay.json()['ids']
        added = app.rows(h.DATE)[-1]
        assert len(app.rows(h.DATE)) == 3 and added['calories'] == 500
        assert added['protein_g'] == 37.5 and added['notes'] == 'Synthetic HTTP persistence'
        assert app.portion(added['id'])['quantity'] == 125
        pid = app.process.pid
    assert app.process.poll() is not None, pid
    assert not app.db_path.exists()


def test_server_environment_is_replacement_not_inherited(tmp_path, monkeypatch):
    h = harness()
    monkeypatch.setenv('HEALTH_OS_DB', '/do-not-open/private.db')
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-must-not-inherit')
    monkeypatch.setenv('HEALTH_OS_USDA_API_KEY', 'synthetic-must-not-inherit')
    env = h.server_environment(tmp_path)
    assert env['HEALTH_OS_DB'] == str(tmp_path / 'synthetic.db')
    assert not any(k in env for k in ('OPENAI_API_KEY', 'HEALTH_OS_USDA_API_KEY'))
    assert env['HEALTH_OS_OPENAI_VISION_ENABLED'] == 'false'
    assert env['TMPDIR'] == str(tmp_path)
    assert 'PYTHONPATH' not in env


@pytest.mark.parametrize('kind', ['unexpected', 'symlink', 'large'])
def test_artifact_boundary_rejects_unsafe_output(tmp_path, kind):
    h = harness()
    if kind == 'unexpected':
        (tmp_path / 'synthetic.db').touch()
    elif kind == 'symlink':
        (tmp_path / 'result.json').symlink_to(ROOT / 'pyproject.toml')
    else:
        with (tmp_path / 'nutrition-390.png').open('wb') as f:
            f.truncate(1024 * 1024 + 1)
    with pytest.raises((AssertionError, ValueError)):
        h.validate_artifacts(tmp_path)


def test_artifact_allowlist_accepts_partial_sanitized_failure(tmp_path):
    h = harness()
    (tmp_path / 'result.json').write_text(json.dumps(h.initial_result()))
    h.validate_artifacts(tmp_path)
    assert set(h.CAPTURES) == {f'{name}-{w}.png' for w in (390, 1440)
                              for name in ('nutrition', 'disclosure', 'review', 'persisted')}


def test_hosted_workflow_has_narrow_trigger_and_no_private_uploads():
    source = (ROOT / '.github/workflows/hosted-nutrition-integration.yml').read_text()
    assert 'branches: [candidate/nutrition-visual-02]' in source
    assert "github.ref == 'refs/heads/candidate/nutrition-visual-02'" in source
    assert 'retention-days: 1' in source and 'persist-credentials: false' in source
    assert 'chromium' in source and 'playwright==1.59.0' in source
    assert '--noconftest' in source and 'PYTEST_DISABLE_PLUGIN_AUTOLOAD=1' in source
    for unsafe in ('path: .', '*.db', 'trace.zip', '--no-sandbox', 'pull_request:'):
        assert unsafe not in source
    assert 'validate_artifacts()' in source


def test_failure_result_has_no_exception_messages_or_runtime_secrets(tmp_path, monkeypatch):
    h = harness()
    def fail(*args):
        raise RuntimeError('synthetic-private-detail-must-not-escape')
    monkeypatch.setattr(h, 'hosted_run', fail)
    assert h.main(tmp_path) == 1
    result = json.loads((tmp_path / 'result.json').read_text())
    assert result['passed'] is False
    assert result['error_category'] == 'runtime'
    assert 'synthetic-private' not in json.dumps(result)
    assert result['network_denied_acceptance'] is False
    assert result['production_acceptance'] is False


def test_login_setup_failure_reaps_server_and_disposes_database(tmp_path, monkeypatch):
    h = harness()
    original_client = h.client
    def failing_client(base):
        api = original_client(base)
        def fail(*args, **kwargs):
            raise RuntimeError('synthetic login delivery failure')
        monkeypatch.setattr(api, 'post', fail)
        return api
    monkeypatch.setattr(h, 'client', failing_client)
    app = h.SyntheticApp(tmp_path)
    with pytest.raises(RuntimeError, match='synthetic login delivery failure'):
        with app:
            pytest.fail('setup should fail before yielding')
    assert app.process.poll() is not None
    assert app.api.is_closed
    assert not app.db_path.exists()
    assert not list(tmp_path.iterdir())


def test_prelaunch_setup_failure_disposes_owned_directory(tmp_path, monkeypatch):
    h = harness()
    def fail(*args):
        raise RuntimeError('synthetic environment setup failure')
    monkeypatch.setattr(h, 'server_environment', fail)
    app = h.SyntheticApp(tmp_path)
    with pytest.raises(RuntimeError):
        with app:
            pytest.fail('must not yield')
    assert app.process is None and not list(tmp_path.iterdir())


@pytest.mark.parametrize('field,value', [('stage','raw private detail'),
                                       ('checks',{'raw-secret': True}),
                                       ('sandbox_status',{'Layer 1 Sandbox': 'raw detail'}),
                                       ('viewports',[{'width':390,'console':'raw detail'}])])
def test_result_schema_rejects_unsanitized_values(field, value):
    h = harness()
    result = h.initial_result()
    result[field] = value
    with pytest.raises(AssertionError):
        h.validate_result(result)


def test_hosted_driver_cannot_launch_a_separate_unqualified_browser():
    source = (ROOT / 'scripts/hosted_nutrition.py').read_text()
    assert 'sandbox_run(state, exercise)' in source
    assert 'def exercise(browser):' in source and 'browser.new_context(' in source
    assert 'contexts.append(ctx)' in source
    assert '.launch(' not in source and 'route.fulfill(' not in source
    assert 'ctx.close(' not in source and 'page.close(' not in source
    assert 'route.fetch()' in source and 'route.abort()' in source
    helper = (ROOT / 'scripts/hosted_sandbox_pilot.py').read_text()
    assert "channel='chromium'" in helper and 'chromium_sandbox=True' in helper


def test_checkout_retains_required_predecessor():
    source = (ROOT / '.github/workflows/hosted-nutrition-integration.yml').read_text()
    checkout = source.split('- uses: actions/checkout@', 1)[1].split('- uses:', 1)[0]
    assert 'fetch-depth: 0' in checkout
    for name in ('app.js', 'index.html', 'styles.css'):
        assert subprocess.check_output([
            'git', 'show', '449307d814ed281836973e893e9808bef6b621c0:app/static/' + name],
            cwd=ROOT)


@pytest.mark.parametrize('stopped', [False, True])
def test_process_term_unwinds_live_fixture_and_scratch_without_browser(tmp_path, stopped):
    h = harness()
    ready = tmp_path / 'ready.json'
    output = tmp_path / 'evidence'
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    # Actual driver main + detached real-app fixture; only browser work is replaced.
    code = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hosted_nutrition as h
def workload(result, output):
    result['stage'] = 'add'
    with h.SyntheticApp(sys.argv[2]) as app:
        Path(sys.argv[3]).write_text(json.dumps({'pid': app.process.pid,
                                                'directory': app.temp.name}))
        while True:
            time.sleep(.05)
h.hosted_run = workload
raise SystemExit(h.main(sys.argv[4]))
"""
    env = h.server_environment(tmp_path)
    Path(env['HOME']).mkdir()
    process = subprocess.Popen([sys.executable, '-c', code, str(ROOT / 'scripts'),
                                str(scratch), str(ready), str(output)],
                               cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    fixture_pid = None
    try:
        deadline = time.monotonic() + 25
        while not ready.exists() and time.monotonic() < deadline:
            assert process.poll() is None, 'driver exited before fixture readiness'
            time.sleep(.02)
        assert ready.exists(), 'fixture readiness timeout'
        owned = json.loads(ready.read_text())
        fixture_pid = owned['pid']
        assert os.getsid(fixture_pid) == fixture_pid
        assert Path(owned['directory']).is_dir()
        if stopped:
            # A stopped fixture cannot handle TERM: bounded KILL is mandatory.
            os.kill(fixture_pid, signal.SIGSTOP)
        started = time.monotonic()
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=8) == 1
        assert time.monotonic() - started < 8
        assert not Path('/proc', str(fixture_pid)).exists()
        assert not Path(owned['directory']).exists()
        assert not list(scratch.iterdir())
        h.validate_artifacts(output)
        result = json.loads((output / 'result.json').read_text())
        assert result['passed'] is False and result['stage'] == 'add'
        assert result['error_category'] == 'timeout'
        assert set(p.name for p in output.iterdir()) == {'result.json'}
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        # Baseline RED must not leak the fixture whose cleanup is tested.
        if fixture_pid is not None:
            try:
                os.kill(fixture_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_cleanup_error_preserves_primary_sanitized_failure(tmp_path, monkeypatch):
    h = harness()
    class BadClient:
        def close(self):
            raise RuntimeError('synthetic cleanup detail must not escape')
    def workload(result, output):
        result['stage'] = 'add'
        app = h.SyntheticApp(tmp_path)
        app.api = BadClient()
        try:
            raise TimeoutError('synthetic primary detail must not escape')
        except TimeoutError:
            app.__exit__(*sys.exc_info())
            raise
    monkeypatch.setattr(h, 'hosted_run', workload)
    assert h.main(tmp_path) == 1
    result = json.loads((tmp_path / 'result.json').read_text())
    assert result['error_category'] == 'timeout'
    assert result['stage'] == 'add' and result['passed'] is False
    assert 'detail' not in json.dumps(result)


def test_geometry_samples_rendered_diary_not_boxless_mobile_workspace():
    h = harness()
    class Page:
        def evaluate(self, expression):
            # A display:contents wrapper has no box on phone. Sample the actual
            # downstream card on both viewports, not a fabricated zero rectangle.
            assert "diary:box(document.querySelector('.nutrition-diary-card'))" in expression
            assert "diary:box(document.querySelector('.nutrition-workspace'))" not in expression
            return {'synthetic': True}
    assert h.overview_geometry(Page()) == {'synthetic': True}
    css = (ROOT / 'app/static/styles.css').read_text()
    assert '.nutrition-workspace,\n.nutrition-secondary-tools { display: contents; }' in css
    html = (ROOT / 'app/static/index.html').read_text()
    assert '<section class="card nutrition-diary-card">' in html


def test_geometry_assertions_reject_reserved_footer_and_fixed_expansion():
    # Unit data only: actual rendering is exclusively the hosted Chromium gate.
    import copy
    h = harness()
    closed = dict(opened=False, emptyMessageHidden=True, padding=24,
                  card={'bottom':225}, summary={'bottom':200},
                  details={'width':1000, 'height':44}, dashboard={'width':1000},
                  totals={'y':100,'height':80}, diary={'y':240},
                  position='static', overflow='visible', maxHeight='none')
    opened = copy.deepcopy(closed)
    opened.update(opened=True, details={'width':1000,'height':344}, diary={'y':540})
    h.assert_overview_geometry(closed, opened)
    for field, value in [('card',{'bottom':260}), ('emptyMessageHidden',False),
                         ('position','sticky'), ('overflow','auto'),
                         ('maxHeight','400px'), ('details',{'width':500,'height':44})]:
        broken=copy.deepcopy(closed); broken[field]=value
        with pytest.raises(AssertionError): h.assert_overview_geometry(broken, opened)
    for field, value in [('diary',{'y':240}), ('totals',{'y':120,'height':80}),
                         ('details',{'width':1000,'height':44})]:
        broken=copy.deepcopy(opened); broken[field]=value
        with pytest.raises(AssertionError): h.assert_overview_geometry(closed, broken)
