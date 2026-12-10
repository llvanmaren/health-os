"""Focused contract and executable checks for v99 readiness drafts."""

from pathlib import Path
import shutil
import subprocess
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


def test_v99_readiness_copy_and_shell_contract() -> None:
    app = (STATIC / "app.js").read_text()
    html = (STATIC / "index.html").read_text()
    worker = (STATIC / "service-worker.js").read_text()

    assert "Unsaved check-in restored. It has not been saved." in app
    assert "Unsaved changes are kept while this app remains open." in html
    assert 'id="discard-readiness-draft"' in html
    assert "Discard unsaved changes" in html
    assert "Close and keep unsaved check-in" in app
    assert "open the check-in and discard the unsaved changes" in app
    assert f"personal-health-os-v{SHELL_VERSION}" in worker
    assert "personal-health-os-v98" not in worker
    assert "/api/" in worker


def test_v99_readiness_runtime_and_immutable_upgrade() -> None:
    node = shutil.which("node")
    assert node, "node runtime required for readiness v99 harnesses"
    for name, marker in (
        ("readiness_v98_regression_evidence.mjs", "exact v98 RED evidence: close/reopen loss, Escape/reopen loss, request replacement, and dirty Update now discard reproduced"),
        ("readiness_dom_check.mjs", "readiness DOM anchor/modal/scale/pain/error/privacy/race/lock/unknown/refresh checks passed"),
    ):
        proc = subprocess.run(
            [node, str(ROOT / "tests" / "assets" / name)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert marker in proc.stdout