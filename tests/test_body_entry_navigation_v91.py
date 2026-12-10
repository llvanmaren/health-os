import shutil
import subprocess
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
INDEX = (STATIC / "index.html").read_text()
APP = (STATIC / "app.js").read_text()
STYLES = (STATIC / "styles.css").read_text()


def _function(name: str) -> str:
    return APP.split(f"function {name}", 1)[1].split("\n    }", 1)[0]


def test_trends_exposes_a_stable_body_entry_shortcut_and_target():
    assert 'id="body-entry-shortcut"' in INDEX
    assert 'href="#body-metric-entry"' in INDEX
    assert '>Log weight</a>' in INDEX
    assert '<details id="body-metric-entry"' in INDEX
    assert ".body-metric-card {" in STYLES
    assert "scroll-margin-top" in STYLES.split(".body-metric-card {", 1)[1].split("}", 1)[0]


def test_body_entry_router_expands_scrolls_and_focuses_the_real_form():
    block = _function("openBodyMetricEntry(")
    assert "switchTab('trends-panel');" in block
    assert "entry.open = true;" in block
    assert "entry.scrollIntoView" in block
    assert "$('#weight-kg')?.focus" in block
    assert "replaceState" in block
    assert "api(" not in block


def test_summary_reweigh_and_history_edit_share_the_body_entry_router():
    reweigh = _function("planActionLogReweigh(")
    edit = _function("applyBodyToForm(")
    assert "resetBodyMetricForm();" in reweigh
    assert "openBodyMetricEntry();" in _function("resetBodyMetricForm(")
    assert "openBodyMetricEntry();" in edit
    assert "switchTab('trends-panel');" not in reweigh
    assert "switchTab('trends-panel');" not in edit
    assert "$('#weight-kg')?.focus();" not in reweigh


def test_body_entry_hash_is_honoured_after_hydration_and_on_hash_change():
    hash_router = _function("openBodyMetricEntryFromHash(")
    assert "location.hash !== '#body-metric-entry'" in hash_router
    assert "logoutPending" in hash_router
    assert "is-initial-hydrating" in hash_router
    assert "openBodyMetricEntry({ updateHash: false })" in hash_router
    show_app = _function("showApp(")
    assert "openBodyMetricEntryFromHash" not in show_app
    load_status = _function("loadStatus(")
    hydration_completion = load_status.split("finishAppInitialHydration();", 1)[1]
    assert "openBodyMetricEntryFromHash();" in hydration_completion
    assert "window.addEventListener('hashchange', openBodyMetricEntryFromHash);" in APP


def test_body_entry_navigation_executable_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for body-entry navigation harness")
    harness = Path(__file__).parent / "assets" / "body_entry_navigation_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Body-entry navigation harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
