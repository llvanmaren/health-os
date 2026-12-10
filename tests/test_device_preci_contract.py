"""Bounded source contracts for the canonical synthetic browser lanes."""
import ast
import mimetypes
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

QUALITY = Path(__file__).parent / "quality"


def test_geometry_native_offline_before_navigation():
    source = (QUALITY / "phase1_nutrient_browser_check.py").read_text()
    tree = ast.parse(source)
    lane = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "offline_sheet_geometry")
    body = ast.get_source_segment(source, lane)
    assert body is not None
    assert 'service_workers="block"' in body
    assert 'context.set_offline(True)' in body
    assert body.index('context.set_offline(True)') < body.index('page.goto(')
    assert 'assert page.evaluate("navigator.onLine") is False' in body
    assert 'context.route("**/*",' in body
    assert 'offline_static_only=True' in body
    assert 'Object.defineProperty(navigator' not in body
    assert "or mode['online']" in body
    assert 'assert not writes, writes' in body
    assert body.count('context.new_cdp_session(page)') == 1
    assert 'session.detach()' not in body
    assert body.index('page.screenshot(') < body.index('finally:') < body.index('context.close()')
    events = []
    context = SimpleNamespace(
        set_offline=lambda value: None, route=lambda *args: None,
        new_page=lambda: object(), new_cdp_session=lambda page: object(),
        close=lambda: events.append('context-close'))
    def fail(session, page):
        events.append('helper-failure')
        raise AssertionError('injected native precondition failure')
    namespace = {'Path': Path, '_route': lambda *a, **kw: None, '_native_page_offline': fail}
    exec(compile(ast.Module(body=[lane], type_ignores=[]), 'lifecycle', 'exec'), namespace)
    with pytest.raises(AssertionError, match='injected native'):
        namespace['offline_sheet_geometry'](SimpleNamespace(new_context=lambda **kw: context), Path('/tmp'))
    assert events == ['helper-failure', 'context-close']


@pytest.mark.parametrize("lane_name", ["offline_sheet_geometry", "diagnose_offline_navigation"])
@pytest.mark.parametrize("close_failure", [None, "context", "browser", "both"])
@pytest.mark.parametrize("primary", [False, True])
def test_owned_cleanup_preserves_primary(lane_name, close_failure, primary, tmp_path, capsys):
    import json
    from contextlib import nullcontext
    tree = ast.parse((QUALITY / "phase1_nutrient_browser_check.py").read_text())
    lane = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == lane_name)
    events = []
    original = AssertionError('private-primary-url')
    def close(owner):
        events.append(owner)
        if close_failure in (owner, 'both'):
            raise RuntimeError('private-cleanup-url')
    page = SimpleNamespace(set_default_timeout=lambda *a: None, add_init_script=lambda *a: None,
                           on=lambda *a: None)
    context = SimpleNamespace(set_offline=lambda *a: None, route=lambda *a: None,
        new_page=lambda: page, new_cdp_session=lambda *a: SimpleNamespace(on=lambda *a: None), close=lambda: close('context'))
    browser = SimpleNamespace(version='synthetic', new_context=lambda **kw: context,
                              close=lambda: close('browser'))
    def bootstrap(*args):
        if primary:
            raise original
        # Exercise the actual ownership finally without fabricating geometry.
        raise StopIteration('successful-owner-body')
    namespace = {'Path': Path, 'json': json, '_route': lambda *a, **kw: None,
        '_native_page_offline': bootstrap, 'HOST': 'slice3.test', 'ROOT': QUALITY.parents[1],
        'sync_playwright': lambda: nullcontext(SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kw: browser)))}
    # For cleanup-only/success cases, execute the actual try/finally with an inert body.
    if not primary:
        owner = next(n for n in ast.walk(lane) if isinstance(n, ast.Try) and n.finalbody and
                     (lane_name == 'offline_sheet_geometry' or any(isinstance(x, ast.Assign) and
                      any(isinstance(t, ast.Name) and t.id == 'browser' for t in x.targets) for x in n.body)) and
                     any(isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and x.func.attr == 'close'
                         for f in n.finalbody for x in ast.walk(f)))
        owner.body = ast.parse('context = owned_context\nbrowser = owned_browser').body if lane_name == 'diagnose_offline_navigation' else [ast.Pass()]
        namespace.update(owned_context=context, owned_browser=browser)
        ast.fix_missing_locations(lane)
        if lane_name == 'offline_sheet_geometry':
            # Keep its scenario setup but omit downstream geometry receipt/assertions.
            lane.body = lane.body[:next(i for i,n in enumerate(lane.body) if isinstance(n, ast.For)) + 1]
    exec(compile(ast.Module(body=[lane], type_ignores=[]), 'owned-cleanup', 'exec'), namespace)
    if lane_name == 'offline_sheet_geometry':
        expected = AssertionError if primary else RuntimeError if close_failure in ('context','both') else None
        if expected:
            with pytest.raises(expected) as caught:
                namespace[lane_name](browser, tmp_path)
            if primary:
                assert caught.value is original
        else:
            namespace[lane_name](browser, tmp_path)
        assert events and set(events) == {'context'}
    else:
        expected = primary or close_failure is not None
        if expected:
            with pytest.raises(SystemExit):
                namespace[lane_name](tmp_path)
        else:
            namespace[lane_name](tmp_path)
        assert events == ['context', 'browser']
        records = json.loads((tmp_path / 'diagnostic.json').read_text())
        failures = [r for r in records if r['phase'] == 'failure']
        if primary:
            assert failures[0]['error_type'] == 'AssertionError'
    stderr = capsys.readouterr().err
    assert 'private-primary-url' not in stderr and 'private-cleanup-url' not in stderr
    if close_failure in ('context', 'both') or (lane_name == 'diagnose_offline_navigation' and close_failure == 'browser'):
        assert 'cleanup-failure' in stderr


@pytest.mark.parametrize("before", [False, True])
def test_geometry_page_native_offline_command_precedes_observation(before):
    source = (QUALITY / "phase1_nutrient_browser_check.py").read_text()
    tree = ast.parse(source)
    helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_native_page_offline"]
    assert helpers, "missing per-page native offline bootstrap"
    events = []
    session = SimpleNamespace(send=lambda command, params: events.append((command, params)),
                              detach=lambda: events.append("detach"))
    context = SimpleNamespace(new_cdp_session=lambda page: session)
    observations = iter([before, False])
    page = SimpleNamespace(evaluate=lambda expression: (events.append(expression), next(observations))[1])
    namespace = {"Page": object}
    exec(compile(ast.Module(body=helpers, type_ignores=[]), "native-offline", "exec"), namespace)
    evidence = namespace["_native_page_offline"](session, page)
    assert events == ["navigator.onLine", ("Network.overrideNetworkState", {
        "offline": True, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1,
    }), "navigator.onLine"]
    assert "detach" not in events, "native session detached before matrix observations"
    assert evidence == {"before_page_override": before, "after_page_override": False}
    lane = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "offline_sheet_geometry")
    body = ast.get_source_segment(source, lane)
    assert body is not None
    assert body.index('page = context.new_page()') < body.index('_native_page_offline(session, page)') < body.index('page.goto(')
    assert body.index('page.goto(') < body.rindex('_native_page_offline(session, page)') < body.index('assert page.evaluate("navigator.onLine") is False')
    assert 'Object.defineProperty' not in source


def test_diagnostic_is_separate_bounded_and_asserts_actual_correction():
    source = (QUALITY / "phase1_nutrient_browser_check.py").read_text()
    tree = ast.parse(source)
    lane = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "diagnose_offline_navigation")
    body = ast.get_source_segment(source, lane)
    assert body is not None
    assert body.count('page.goto(') == 1
    assert 'width": 320' in body
    assert 'offline_static_only=True' in body
    assert 'service_workers="block"' in body
    assert body.index('context.set_offline(True)') < body.index('page.goto(')
    assert 'assert before is False' in body
    assert body.index('snapshot("after-goto"') < body.rindex('_native_page_offline(session, page)')
    assert body.rindex('_native_page_offline(session, page)') < body.index('assert rescued is False')
    assert 'observed_after_goto=after' in body
    assert 'assert baseline,' not in body
    assert 'session.detach()' in body
    assert body.count('context.new_cdp_session(page)') == 1
    assert body.index('assert rescued is False') < body.index('snapshot("before-final-detach"') < body.index('session.detach()') < body.index('emit("after-final-detach"')
    assert 'detached = page.evaluate("navigator.onLine")' in body
    assert 'geometry' not in body.replace('never geometry acceptance', '')
    assert 'flush=True' in body and 'diagnostic.json' in body
    assert 'finally:' in body and 'raise SystemExit(1)' in body
    assert 'str(exc)' not in body
    workflow = (QUALITY.parents[1] / '.github/workflows/nutrition-geometry-diagnostic.yml').read_text()
    assert 'persist-credentials: false' in workflow
    # non-qualifying diagnostic: manual dispatch only, never on every PR
    assert 'workflow_dispatch:' in workflow and 'pull_request:' not in workflow and 'push:' not in workflow
    assert 'timeout -k 5 120' in workflow
    assert 'setup-node' not in workflow and 'Lighthouse' not in workflow
    assert 'contents: read' in workflow and 'secrets.' not in workflow


def test_correction_has_single_dedicated_undo_owner():
    source = (QUALITY / "entry_correction_browser_check.py").read_text()
    assert 'assert diary_undo.count() == 0' in source
    assert 'assert recovery_undo.count() == 1' in source
    assert 'recovery_undo.click()' in source
    assert 'page.locator("#nutrition-entry-recovery").get_by_role(' in source
    assert 'SELECT calories FROM nutrition_entries WHERE id=1' in source
    assert '== 200' in source


@pytest.mark.parametrize("url,method,allowed", [
    ("http://slice3.test/", "GET", True),
    ("http://slice3.test/static/app.js", "GET", True),
    ("http://slice3.test/api/auth/status", "GET", False),
    ("http://slice3.test/api/personal-foods", "POST", False),
    ("http://slice3.test/", "POST", False),
    ("http://slice3.test/missing", "GET", False),
    ("http://other.test/static/app.js", "GET", False),
])
def test_offline_route_denies_everything_except_static(url, method, allowed):
    tree = ast.parse((QUALITY / "phase1_nutrient_browser_check.py").read_text())
    route_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_route")
    namespace = {"urlparse": urlparse, "mimetypes": mimetypes,
                 "HOST": "slice3.test", "ROOT": QUALITY.parents[1]}
    exec(compile(ast.Module(body=[route_node], type_ignores=[]), "offline-route", "exec"), namespace)
    fulfilled, aborted, writes = [], [], []
    route = SimpleNamespace(request=SimpleNamespace(url=url, method=method),
                            fulfill=lambda **payload: fulfilled.append(payload),
                            abort=lambda: aborted.append(True))
    namespace["_route"](writes, offline_static_only=True)(route)
    assert bool(fulfilled) is allowed
    assert bool(aborted) is not allowed
    if allowed:
        path = urlparse(url).path
        file = QUALITY.parents[1] / ("app/static/index.html" if path == "/" else "app" + path)
        assert fulfilled[0]["body"] == file.read_bytes()
    assert bool(writes) is (method != "GET")
