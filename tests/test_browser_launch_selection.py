"""Inert execution of the actual fixture launch expression; never import the app."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

SOURCE = Path(__file__).with_name('test_browser_personal_food_first_use.py')

def launch(monkeypatch, override=None):
    monkeypatch.delenv('HEALTH_OS_TEST_CHROMIUM_EXECUTABLE', raising=False)
    if override is not None:
        monkeypatch.setenv('HEALTH_OS_TEST_CHROMIUM_EXECUTABLE', override)
    tree = ast.parse(SOURCE.read_text())
    calls = []
    pw = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kwargs: calls.append(kwargs)))
    namespace = {'os': os, 'Path': Path, 'pw': pw}
    # Execute only the launch-policy function/constants and fixture launch expression.
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == 'chromium_launch_options':
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), 'exec'), namespace)
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'CHROME' for t in node.targets):
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), 'exec'), namespace)
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'launch')
    eval(compile(ast.Expression(call), str(SOURCE), 'eval'), namespace)
    return calls

def test_default_uses_playwright_installed_chromium(monkeypatch):
    assert launch(monkeypatch) == [{'headless': True}]

def test_explicit_qualified_executable(monkeypatch, tmp_path):
    executable = tmp_path / 'inert-chromium'
    executable.write_text('inert: never executed')
    executable.chmod(0o700)
    assert launch(monkeypatch, str(executable)) == [{'headless': True, 'executable_path': str(executable)}]

@pytest.mark.parametrize('override', ['', 'relative/chrome', '/nonexistent/qualified/chrome'])
def test_unqualified_override_fails_closed(monkeypatch, override):
    with pytest.raises(ValueError, match='absolute executable file'):
        launch(monkeypatch, override)

def test_nonexecutable_override_fails_closed(monkeypatch, tmp_path):
    executable = tmp_path / 'not-executable'
    executable.write_text('inert')
    with pytest.raises(ValueError, match='absolute executable file'):
        launch(monkeypatch, str(executable))
