"""Offline source identity and artifact-boundary tests; no browser claims."""
import importlib.util
from pathlib import Path
import sys
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import hosted_prototype as h


def test_countdown_rule_outweighs_rest_paragraph_copy():
    import re
    css = (h.ROOT / 'styles.css').read_text()
    # The prior .rest-panel p beat .rest-clock: 11px text with -3px tracking.
    rules = re.findall(r'([^{}]+)\{([^{}]+)\}', css)
    timers = [body for selector, body in rules if selector.strip() == '.rest-panel .rest-clock']
    assert timers, 'countdown needs a selector stronger than .rest-panel p'
    assert 'font-size:52px' in timers[0]
    assert 'line-height:1.1' in timers[0]
    assert 'letter-spacing:-1px' in timers[0]


def test_exact_four_file_identity():
    assert set(h.verify_source()) == set(h.FILES)


def test_runtime_source_has_no_external_connections():
    import re
    for name in h.FILES:
        text = (h.ROOT / name).read_text()
        assert not re.search(r'https?://(?!www.w3.org/2000/svg)|fetch\s*\(|XMLHttpRequest|WebSocket|sendBeacon|BEGIN .*PRIVATE KEY|gh[pous]_[A-Za-z0-9]|sk-[A-Za-z0-9]{16}', text)


def test_size_allowlist(tmp_path, monkeypatch):
    monkeypatch.setattr(h, 'OUT', tmp_path)
    p = tmp_path / 'result.json'
    p.write_text('{}')
    h.validate_artifacts()
    p.write_bytes(b'x' * (1024 * 1024 + 1))
    with pytest.raises(AssertionError):
        h.validate_artifacts()
    p.write_text('{}')
    (tmp_path / 'profile').write_text('forbidden')
    with pytest.raises(AssertionError):
        h.validate_artifacts()
