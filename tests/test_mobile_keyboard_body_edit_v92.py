import shutil
import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
INDEX = (STATIC / "index.html").read_text()
APP = (STATIC / "app.js").read_text()
STYLES = (STATIC / "styles.css").read_text()
ASSET_CHECK = Path(__file__).resolve().parent / "assets" / "mobile_keyboard_body_edit_v92_check.mjs"


def _function(name: str) -> str:
    return APP.split(f"function {name}", 1)[1].split("\n    }", 1)[0]


def test_body_entry_card_exposes_recent_metrics_and_edit_location_without_verbose_live_region():
    card = INDEX.split('id="body-metric-entry"', 1)[1].split("</details>", 1)[0]
    assert 'id="body-history"' in card
    assert "Recent body metrics" in card
    assert "Edit a recent measurement here" in card
    assert "aria-live" not in card.split('id="body-history"', 1)[1].split(">", 1)[0]


def test_body_history_renders_discoverable_edit_actions_next_to_recent_metrics():
    render = _function("renderBodyMetricHistory(")
    assert "No recent body metrics yet" in render
    assert 'data-action="edit-body"' in render
    assert "Edit" in render
    assert 'data-action="delete-body"' in render
    assert "data-server-write" in render
    assert "data-online-required" in render
    assert "Delete" in render
    assert "api(`/api/body-metrics/${item.id}`" not in render
    assert "escapeHtml" in render

    history = _function("renderHistory(")
    assert "renderBodyMetricHistory(data.body_metrics || []);" in history
    clear = _function("clearHistoryData(")
    assert "renderBodyMetricHistory([]);" in clear
    assert "$('#body-history').addEventListener('click', handleHistoryAction);" in APP


def test_mobile_bottom_navigation_uses_visual_viewport_keyboard_state_not_focus_alone():
    mobile = STYLES.split("@media (max-width: 680px) {", 1)[1].split("\n}", 1)[0]
    assert "body.software-keyboard-open .tab-nav" in mobile
    hidden = mobile.split("body.software-keyboard-open .tab-nav", 1)[1].split("}", 1)[0]
    assert "display: none" in hidden
    assert ":has(input:focus" not in mobile
    assert "// >>> SOFTWARE_KEYBOARD_NAV" in APP
    assert "window.visualViewport" in APP
    assert "SOFTWARE_KEYBOARD_MIN_OCCLUSION_PX" in APP


def test_mobile_keyboard_and_body_edit_behaviors_execute():
    node = shutil.which("node")
    assert node, "node is required for executable mobile acceptance checks"
    result = subprocess.run(
        [node, str(ASSET_CHECK)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Mobile keyboard and body-edit acceptance checks passed" in result.stdout


def test_current_pwa_shell_preserves_mobile_acceptance_fix():
    assert f"styles.css?v={SHELL_VERSION}" in INDEX
    assert f"app.js?v={SHELL_VERSION}" in INDEX
    worker = (STATIC / "service-worker.js").read_text()
    assert f"personal-health-os-v{SHELL_VERSION}" in worker
    assert "?v=91" not in INDEX
    assert "health-os-v91" not in worker
