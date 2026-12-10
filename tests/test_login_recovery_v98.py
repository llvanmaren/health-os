from __future__ import annotations

import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
NODE_CHECKS = {
    "login_outcomes_v98_check.mjs": "login outcomes: 6/6 classifications passed",
    "login_attempt_owner_v98_check.mjs": "login owner: 9/9 static ownership and pending contracts passed",
    "login_offline_owner_v98_check.mjs": "login offline ownership: 2/2 contracts passed",
    "login_runtime_v98_check.mjs": "login runtime: 14/14 behavior cells passed",
    "login_recovery_v97_service_worker_upgrade_check.mjs": "v97 to v98 upgrade: 12 shell assets passed",
}


def _run_node(name: str) -> str:
    result = subprocess.run(
        ["node", str(ROOT / "tests" / "assets" / name)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def test_v98_login_runtime_contracts() -> None:
    for name, marker in NODE_CHECKS.items():
        assert marker in _run_node(name)


def test_current_shell_is_coherent_and_immediate_v98_is_absent() -> None:
    index = (STATIC / "index.html").read_text()
    worker = (STATIC / "service-worker.js").read_text()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in worker
    for asset in (
        "styles.css",
        "label-capture.js",
        "meal-photo.js",
        "four-week-training-proposal.js",
        "vision-review.js",
        "shared-primitives.js",
        "app.js",
    ):
        assert f"/static/{asset}?v={SHELL_VERSION}" in index
        assert f"'/static/{asset}?v={SHELL_VERSION}" in worker
    assert "personal-health-os-v98" not in worker
    assert "?v=98" not in index
    assert "url.pathname.startsWith('/api/')" in worker


def test_login_form_accessibility_contract() -> None:
    index = (STATIC / "index.html").read_text()
    assert 'id="login-form" class="form" aria-describedby="login-progress login-error"' in index
    assert 'id="login-progress" class="message" role="status" aria-live="polite" tabindex="-1"' in index
    assert 'id="login-error" class="error" role="alert"' in index
    assert 'id="login-submit" type="submit"' in index
    assert 'id="login-submit" type="submit" data-online-required' not in index
