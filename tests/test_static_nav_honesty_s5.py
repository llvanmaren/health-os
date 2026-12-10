"""Static regression tests for the S5 navigation-honesty slice.

Five real bottom tabs (Today, Nutrition, Workouts, Trends, Settings) replace
the prior six-tab shell. Trends merges the former standalone Body and
History panels; Settings becomes a true peer tab instead of a
same-panel-different-active-tab illusion opened only via the Today gear.
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import re
import shutil
import subprocess

from pathlib import Path
from shell_version import shell_version


STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")

SHELL_VERSION = shell_version()


def _region(start_marker, end_marker):
    return INDEX.split(start_marker, 1)[1].split(end_marker, 1)[0]


def test_exactly_five_tabs_in_order_with_no_body_or_history_tab():
    nav = _region('<nav class="tab-nav"', "</nav>")
    targets = re.findall(r'data-target="([a-z-]+)"', nav)
    assert targets == [
        "overview-panel",
        "nutrition-panel",
        "workouts-panel",
        "trends-panel",
        "settings-panel",
    ]
    labels = re.findall(r'<span class="tab-label"[^>]*>([^<]+)</span>', nav)
    assert labels == ["Today", "Nutrition", "Workouts", "Trends", "Settings"]
    assert "Body" not in labels
    assert "History" not in labels


def test_no_standalone_body_or_history_panel_ids_remain():
    assert 'id="body-panel"' not in INDEX
    assert 'id="history-panel"' not in INDEX
    assert len(re.findall(r'class="[^"]*\btab-panel\b[^"]*"', INDEX)) == 5


def test_trends_panel_contains_body_logging_and_history():
    # S6 (issue #41) adds a truthful, first-party SVG/DOM chart overview above
    # Recent logs, so this no longer bans the word "chart" outright — it only
    # bans a <canvas> element or a third-party charting library, which the S6
    # slice is required to avoid.
    trends = _region('<section id="trends-panel"', '<section id="settings-panel"')
    assert 'id="body-form"' in trends
    assert 'id="history-lists"' in trends
    # S7 removed the largely-redundant manual Refresh button: switching to
    # the Trends tab already calls loadHistory() via switchTab().
    assert 'id="refresh-history"' not in trends
    assert "<canvas" not in trends


def test_settings_panel_is_a_true_peer_tab_reached_via_the_nav():
    nav = _region('<nav class="tab-nav"', "</nav>")
    assert 'data-target="settings-panel"' in nav
    assert '<section id="settings-panel"' in INDEX


def test_switch_tab_derives_aria_current_from_a_single_visible_target():
    fn = _region("function switchTab(targetId) {", "\n    }\n")
    assert "activeTargetId" not in fn
    assert "button.dataset.target === targetId" in fn


def test_today_gear_and_goals_shortcut_select_settings_truthfully():
    # No caller may pass a second "stay active" target now that switchTab()
    # only takes one argument — that argument would silently do nothing,
    # which is exactly the kind of dishonest-looking call this slice removes.
    assert "switchTab('settings-panel', 'overview-panel')" not in INDEX
    assert "switchTab('settings-panel')" in INDEX
    assert INDEX.count("switchTab('settings-panel')") >= 2


def test_reweigh_and_body_edit_route_to_trends_not_a_removed_body_tab():
    assert "switchTab('body-panel')" not in INDEX
    reweigh = _region("function planActionLogReweigh() {", "\n    }")
    assert "resetBodyMetricForm();" in reweigh
    assert "openBodyMetricEntry();" in _region("function resetBodyMetricForm(", "\n    }")
    edit_body = _region("function applyBodyToForm(item) {", "\n    }")
    assert "openBodyMetricEntry();" in edit_body


def test_history_refresh_checks_target_trends_panel_not_removed_history_panel():
    assert "$('#history-panel')" not in INDEX
    assert INDEX.count("$('#trends-panel').classList.contains('hidden')") >= 3


def test_v51_shell_cache_is_coherent():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "personal-health-os-v49" not in SERVICE_WORKER
    assert "styles.css?v=49" not in INDEX


def test_empty_weigh_state_copy_points_to_trends_not_removed_body_tab():
    assert "Open Body" not in INDEX
    # S9: the empty weight row logs directly instead of pointing elsewhere.
    assert "'No weigh-in today'" in INDEX
    assert "today-log-weigh" in INDEX


def test_static_nav_honesty_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for nav-honesty DOM harness")
    harness = Path(__file__).parent / "assets" / "nav_honesty_s5_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"nav-honesty DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
