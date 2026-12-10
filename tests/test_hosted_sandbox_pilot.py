"""Pure evidence tests: never launch a browser on the local host."""
import importlib.util
import json
from pathlib import Path
import pytest

PATH = Path(__file__).parents[1] / 'scripts/hosted_sandbox_pilot.py'


def load():
    assert PATH.exists(), 'sandbox pilot evidence validator must exist'
    spec = importlib.util.spec_from_file_location('pilot', PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def valid():
    return dict.fromkeys(load().CHECKS, True)


def test_positive_sandbox_evidence_required():
    assert load().validate_evidence(valid()) is True


@pytest.mark.parametrize('field', sorted(load().CHECKS))
@pytest.mark.parametrize('bad', [False, None, 1, 'Yes'])
def test_rejects_non_boolean_or_negative_evidence(field, bad):
    evidence = valid()
    evidence[field] = bad
    assert load().validate_evidence(evidence) is False


@pytest.mark.parametrize('field', sorted(load().CHECKS))
def test_rejects_missing_evidence(field):
    evidence = valid()
    del evidence[field]
    assert load().validate_evidence(evidence) is False


def test_rejects_extra_potentially_sensitive_fields():
    evidence = valid()
    evidence['environment'] = 'must not retain'
    assert load().validate_evidence(evidence) is False


@pytest.mark.parametrize('flag', ['--no-sandbox', '--no-sandbox=true',
    '--disable-setuid-sandbox', '--disable-namespace-sandbox',
    '--disable-seccomp-filter-sandbox', '--single-process', '--in-process-gpu',
    '--disable-gpu-sandbox', '--no-zygote'])
def test_rejects_unsafe_launch_flags(flag):
    assert load().flags_safe(['chromium', flag]) is False


def test_accepts_safe_launch_flags():
    assert load().flags_safe(['chromium', '--headless', '--enable-automation'])
    assert not load().flags_safe([])


def test_hosted_workflow_isolates_focused_pytest():
    workflow = (PATH.parents[1] / '.github/workflows/hosted-sandbox-browser-pilot.yml').read_text()
    commands = [line.strip().removeprefix('run: ') for line in workflow.splitlines()
                if 'python -m pytest' in line]
    assert commands == [
        'PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest --noconftest '
        '-p no:cacheprovider -q tests/test_hosted_sandbox_pilot.py',
        'PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest --noconftest '
        '-p no:cacheprovider -q tests/test_hosted_prototype.py'
    ]


def test_exception_is_sanitized(tmp_path, monkeypatch):
    module = load()
    def fail(state):
        state['stage'] = 'sandbox_navigation'
        state['checks']['launch_flags_safe'] = True
        raise RuntimeError('SECRET unsafe environment or profile')
    monkeypatch.setattr(module, 'run', fail)
    output = tmp_path / 'diagnostic.json'
    assert module.main(output) == 1
    text = output.read_text()
    assert 'SECRET' not in text
    result = json.loads(text)
    assert result['passed'] is False
    assert result['network_denied_acceptance'] is False
    assert result['checks'] == {'launch_flags_safe': True}
    assert result['stage'] == 'sandbox_navigation'
    assert result['exception_class'] == 'RuntimeError'
    assert result['error_category'] == 'runtime'


def test_renderer_proc_evidence(monkeypatch):
    module = load()
    monkeypatch.setattr(module.Path, 'read_text', lambda self: 'Seccomp:\t2\nNoNewPrivs:\t1\n')
    monkeypatch.setattr(module.os, 'readlink', lambda p: 'pid:[1]' if 'self' in p else 'pid:[2]')
    assert all(module.process_evidence(123).values())
    monkeypatch.setattr(module.Path, 'read_text', lambda self: 'Seccomp:\t0\nNoNewPrivs:\t0\n')
    monkeypatch.setattr(module.os, 'readlink', lambda p: 'pid:[1]')
    assert not any(module.process_evidence(123).values())


def test_rejected_result_exits_nonzero(tmp_path, monkeypatch):
    module = load()
    evidence = valid()
    evidence['renderer_namespace_isolated'] = False
    monkeypatch.setattr(module, 'run', lambda state: state['checks'].update(evidence))
    output = tmp_path / 'result.json'
    assert module.main(output) == 1
    assert json.loads(output.read_text())['passed'] is False


@pytest.mark.parametrize('stage,operation,expected', [
    ('browser_launch', 'launch', {}),
    ('browser_cdp', 'cdp', {}),
    ('browser_process_info', 'processes', {}),
    ('sandbox_navigation', 'goto', {'launch_flags_safe': True}),
    ('sandbox_status', 'text', {'launch_flags_safe': True}),
    ('renderer_proc', 'proc', {'launch_flags_safe': True,
        'namespace_sandbox': True, 'seccomp_sandbox': True, 'synthetic_render': True}),
])
def test_real_run_stages_preserve_partial_checks(tmp_path, monkeypatch, stage, operation, expected):
    import sys
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    module = load()
    manager = MagicMock()
    playwright = manager.__enter__.return_value
    browser = playwright.chromium.launch.return_value
    cdp = browser.new_browser_cdp_session.return_value
    cdp.send.return_value = {'processInfo': [
        {'type': 'browser', 'id': 10}, {'type': 'renderer', 'id': 11}]}
    page = browser.new_context.return_value.new_page.return_value
    page.locator.return_value.evaluate_all.return_value = source_rows()
    page.evaluate.return_value = True
    monkeypatch.setitem(sys.modules, 'playwright.sync_api', SimpleNamespace(sync_playwright=lambda: manager))
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('RUNNER_OS', 'Linux')
    monkeypatch.setattr(module.Path, 'read_bytes', lambda self: b'chromium\0--headless\0')
    proc = MagicMock(return_value=dict.fromkeys([
        'renderer_seccomp', 'renderer_no_new_privs', 'renderer_namespace_isolated'], True))
    monkeypatch.setattr(module, 'process_evidence', proc)
    targets = {'launch': playwright.chromium.launch, 'cdp': browser.new_browser_cdp_session,
        'processes': cdp.send, 'goto': page.goto, 'text': page.locator.return_value.evaluate_all,
        'proc': proc}
    targets[operation].side_effect = RuntimeError('SECRET commandline environment')
    # Exact launch contract: full Chromium new headless, sandbox enabled, no extra args.
    # Even a launch failure must have used this distribution and safe configuration.
    if operation == 'proc':
        browser.close.side_effect = ValueError('SECRET cleanup must not replace original')
    output = tmp_path / 'result.json'
    assert module.main(output) == 1
    playwright.chromium.launch.assert_called_once_with(
        channel='chromium', headless=True, chromium_sandbox=True, timeout=30000)
    result = json.loads(output.read_text())
    assert result['stage'] == stage
    assert result['checks'] == expected
    assert result['exception_class'] == 'RuntimeError'
    assert 'SECRET' not in output.read_text()
    if operation not in {'launch', 'cdp'}:
        browser.new_browser_cdp_session.assert_called_once_with()
        assert cdp.send.call_args_list[0].args == ('SystemInfo.getProcessInfo',)


def test_untrusted_diagnostics_are_allowlisted(tmp_path, monkeypatch):
    module = load()
    class SECRET(Exception):
        pass
    def fail(state):
        state['stage'] = 'SECRET'
        state['checks'].update({'SECRET': True, 'synthetic_render': 'SECRET'})
        raise SECRET('SECRET')
    monkeypatch.setattr(module, 'run', fail)
    output = tmp_path / 'result.json'
    assert module.main(output) == 1
    result = json.loads(output.read_text())
    assert result['checks'] == {}
    assert result['stage'] == 'unknown'
    assert result['exception_class'] == 'Other'
    assert result['error_category'] == 'other'
    assert 'SECRET' not in output.read_text()


def test_local_runtime_guard_without_browser(monkeypatch):
    module = load()
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    with pytest.raises(RuntimeError, match='hosted Linux runner required'):
        module.run()


def source_rows():
    from html.parser import HTMLParser
    class Rows(HTMLParser):
        def __init__(self):
            super().__init__()
            self.rows, self.row, self.cell = [], None, None
        def handle_starttag(self, tag, attrs):
            if tag == 'tr': self.row = []
            if tag == 'td': self.cell = ''
        def handle_data(self, data):
            if self.cell is not None: self.cell += data
        def handle_endtag(self, tag):
            if tag == 'td':
                self.row.append(self.cell.strip())
                self.cell = None
            if tag == 'tr': self.rows.append(self.row)
    parser = Rows()
    parser.feed((PATH.parents[1] / 'tests/fixtures/chromium147-sandbox.html').read_text())
    return parser.rows


def test_actual_chromium_source_markup():
    module = load()
    assert all(module.sandbox_status(source_rows()).values())
    assert set(module.sandbox_diagnostic(source_rows()).values()) == {'yes'}
    assert ['Layer 1 Sandbox', 'Namespace'] in source_rows()
    assert ['Seccomp-BPF sandbox supports TSYNC', 'Yes'] in source_rows()


@pytest.mark.parametrize('label', list(load().EXPECTED_ROWS))
@pytest.mark.parametrize('mutation', ['missing', 'duplicate', 'contradiction',
    'negative', 'unknown', 'extra_cell', 'empty', 'suffix', 'lowercase'])
def test_actual_rows_fail_closed(label, mutation):
    module = load()
    rows = source_rows()
    row = next(r for r in rows if r[0] == label)
    if mutation == 'missing': rows.remove(row)
    elif mutation == 'duplicate': rows.append(row.copy())
    elif mutation == 'contradiction': rows.append([label, 'No'])
    elif mutation == 'extra_cell': row.append('No')
    else: row[1] = {'negative': 'No', 'unknown': 'SECRET', 'empty': '',
        'suffix': row[1] + '-ish', 'lowercase': row[1].lower()}[mutation]
    assert not all(module.sandbox_status(rows).values())
    diagnostic = module.sandbox_diagnostic(rows)
    assert set(diagnostic) == set(module.EXPECTED_ROWS)
    assert set(diagnostic.values()) <= module.STATUS_VALUES
    assert 'SECRET' not in json.dumps(diagnostic)


def test_sanitized_status_readback(tmp_path, monkeypatch):
    module = load()
    def fail(state):
        state['sandbox_status'] = {'SECRET': 'SECRET', 'Layer 1 Sandbox': 'SECRET'}
        raise RuntimeError('SECRET')
    monkeypatch.setattr(module, 'run', fail)
    output = tmp_path / 'result.json'
    assert module.main(output) == 1
    result = json.loads(output.read_text())
    assert result['sandbox_status'] == dict.fromkeys(module.EXPECTED_ROWS, 'unknown')
    assert 'SECRET' not in output.read_text()
