"""Static regression tests for the truthful Trends charts (issue #41).

S6 (PRs #99-#103) added a compact body-weight sparkline and a training-bars
view built only from GET /api/history's latest-8 records. Luka's real-iPhone
v51 feedback ("no axes... values just crowd up... [training] showing as if I
train every day") is a corrective v52 slice on top of that: the body-weight
chart now has explicit x/y axes and per-point value labels with a
deterministic collision-safe strategy, its visible caption is a concise trend
summary rather than an exhaustive prose dump (the exhaustive per-point list
moves to a screen-reader-only accessible equivalent), and the training bars
are replaced entirely by a 12-week calendar/heatmap sourced from the new
narrowly bounded GET /api/activity-calendar endpoint (see
app/activity_calendar.py for why that is a separate contract from the
Recent-logs limit=8 cap).
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import shutil
import subprocess

from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")

CDN_HOSTS = ("unpkg.com", "jsdelivr.net", "cdnjs", "cloudflare", "googleapis", "://cdn")


def _region(start_marker, end_marker):
    return INDEX.split(start_marker, 1)[1].split(end_marker, 1)[0]


def _trends_panel():
    return _region('<section id="trends-panel"', '<section id="settings-panel"')


def test_trends_panel_has_body_weight_and_training_activity_chart_containers():
    trends = _trends_panel()
    assert 'id="weight-trend-chart"' in trends
    assert 'id="weight-trend-caption"' in trends
    assert 'id="workout-activity-chart"' in trends
    assert 'id="workout-activity-caption"' in trends
    # Chart overview sits above Recent logs, not after it.
    assert trends.index('id="weight-trend-chart"') < trends.index('id="history-lists"')


def test_trends_panel_has_screen_reader_accessible_detail_equivalents():
    trends = _trends_panel()
    assert 'id="weight-trend-detail"' in trends
    assert 'id="workout-activity-detail"' in trends
    weight_detail = trends.split('id="weight-trend-detail"', 1)[1].split(">", 1)[0]
    assert "sr-only" in weight_detail
    activity_detail = trends.split('id="workout-activity-detail"', 1)[1].split(">", 1)[0]
    assert "sr-only" in activity_detail
    assert 'role="group" aria-labelledby="weight-trend-heading" aria-describedby="weight-trend-caption weight-trend-detail"' in trends
    assert 'role="group" aria-labelledby="workout-activity-heading" aria-describedby="workout-activity-caption workout-activity-detail"' in trends


def test_no_third_party_chart_library_canvas_or_cdn_in_trends_panel():
    trends = _trends_panel()
    assert "<canvas" not in trends
    lowered = trends.lower()
    for host in CDN_HOSTS:
        assert host not in lowered


def test_chart_visuals_are_decorative_and_captions_are_the_authoritative_summary():
    trends = _trends_panel()
    # The visual (SVG/calendar) must be ignored by, or correctly labeled for,
    # screen readers; the adjacent caption paragraph is the concise visible
    # summary, and the sr-only paragraph is the exhaustive accessible detail.
    # The training calendar stays decorative with its accessible caption/detail.
    # Measured weight now has an interactive labeled explorer and visible status
    # plus a read-only list, rather than a decorative hidden legacy chart.
    assert 'id="workout-activity-chart" class="activity-chart" aria-hidden="true"' in trends
    assert 'id="workout-activity-caption" class="trend-caption" role="status"' in trends
    assert 'id="weight-explorer" aria-labelledby="weight-explorer-heading"' in trends
    assert 'id="weight-explorer-summary" role="status"' in trends
    assert 'id="weight-explorer-selection" role="status"' in trends
    assert 'aria-label="Recorded history"' in trends
    assert '<h3>History</h3><ol id="weight-explorer-list"></ol>' in trends
    assert 'id="weight-explorer-list"' in trends
    assert 'id="weight-legacy-compatibility" hidden aria-hidden="true"' in trends
    assert 'Weight and 12-week training detail' not in trends
    assert 'View training calendar' in trends


def test_body_fat_and_waist_are_not_mixed_onto_the_weight_axis():
    # Scope explicitly forbids sharing a misleading numeric axis with kg;
    # simplest honest compliance for this slice is to omit them entirely.
    trends = _trends_panel()
    chart_region = trends.split('id="weight-trend-chart"', 1)[1].split("</div>", 1)[0]
    assert "body_fat_pct" not in chart_region
    assert "waist_cm" not in chart_region


def test_trends_history_marker_block_present():
    assert "// >>> TRENDS_HISTORY" in INDEX
    assert "// <<< TRENDS_HISTORY" in INDEX
    block = _region("// >>> TRENDS_HISTORY", "// <<< TRENDS_HISTORY")
    for fn in (
        "function buildWeightTrend(",
        "function renderWeightTrendChart(",
        "function buildActivityCalendarView(",
        "function renderActivityCalendarChart(",
        "function renderTrendsCharts(",
        "function clearHistory(",
        "async function loadHistory(",
    ):
        assert fn in block, f"{fn} missing from TRENDS_HISTORY block"


def test_load_history_fetches_history_and_activity_calendar_together():
    block = _region("// >>> TRENDS_HISTORY", "// <<< TRENDS_HISTORY")
    load_history = block.split("async function loadHistory() {", 1)[1].split("\n    }", 1)[0]
    assert "logoutPending" in load_history
    assert "historyRequestId" in load_history
    assert "authViewGeneration" in load_history
    assert "/api/history?limit=8" in load_history
    assert "/api/activity-calendar" in load_history


def test_clear_history_invalidates_in_flight_requests_and_wipes_charts():
    block = _region("// >>> TRENDS_HISTORY", "// <<< TRENDS_HISTORY")
    clear_history = block.split("function clearHistory() {", 1)[1].split("\n    }", 1)[0]
    clear_data = block.split("function clearHistoryData() {", 1)[1].split("\n    }", 1)[0]
    clear_calendar = block.split("function clearActivityCalendar() {", 1)[1].split("\n    }", 1)[0]
    assert "historyRequestId += 1" in clear_history
    assert "clearHistoryData();" in clear_history
    assert "clearActivityCalendar();" in clear_history
    assert "weight-trend-caption" in clear_data
    assert "weight-trend-detail" in clear_data
    assert "workout-activity-caption" in clear_calendar
    assert "workout-activity-detail" in clear_calendar


def test_logout_and_show_login_clear_trends_history():
    assert INDEX.count("clearHistory();") >= 2


def test_activity_calendar_render_never_reflects_a_raw_date_string():
    # The calendar render function only ever emits fixed weekday/month label
    # constants and validated non-negative session counts into markup -- it
    # never interpolates a day's raw date string, so there is no injection
    # surface to defend even if a crafted date slipped past validation
    # upstream (defense in depth).
    block = _region("// >>> TRENDS_HISTORY", "// <<< TRENDS_HISTORY")
    render_fn = block.split("function renderActivityCalendarChart(view) {", 1)[1].split("\n    }", 1)[0]
    assert ".date" not in render_fn


def test_weight_trend_chart_render_escapes_before_interpolating_a_date_label():
    block = _region("// >>> TRENDS_HISTORY", "// <<< TRENDS_HISTORY")
    render_fn = block.split("function renderWeightTrendChart(trend) {", 1)[1].split("\n    }", 1)[0]
    assert "escapeHtml(" in render_fn


def test_no_third_party_chart_library_referenced_anywhere_in_shell():
    for path in (INDEX, SERVICE_WORKER):
        lowered = path.lower()
        for lib in ("chart.js", "d3.js", "highcharts", "plotly", "chartjs"):
            assert lib not in lowered


def test_new_chart_css_uses_semantic_tokens_and_stays_within_the_viewport():
    for token in (
        ".trend-svg", ".trend-line", ".trend-dot", ".trend-axis-label", ".trend-gridline",
        ".trend-point-label", ".calendar-grid", ".calendar-cell", ".calendar-week-col",
        ".calendar-legend", ".sr-only",
    ):
        assert token in STYLES, f"{token} rule missing from styles.css"
    assert "max-width: 100%" in STYLES.split(".trend-svg", 1)[1].split("}", 1)[0]


def test_calendar_css_has_no_horizontal_overflow_escape_hatch():
    # The calendar grid must fit the 430px iPhone viewport by construction
    # (fixed small cells), not by permitting horizontal scroll.
    calendar_rule = STYLES.split(".calendar-grid", 1)[1].split("}", 1)[0]
    assert "overflow-x" not in calendar_rule


def test_v52_shell_cache_is_coherent():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "personal-health-os-v51" not in SERVICE_WORKER
    assert "styles.css?v=51" not in INDEX


def _run_node_harness(name):
    node = shutil.which("node")
    if not node:
        raise AssertionError(f"node runtime required for {name}")
    harness = Path(__file__).parent / "assets" / name
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"{name} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return proc.stdout


def test_trends_chart_data_helpers_harness_passes():
    out = _run_node_harness("trends_chart_data_check.mjs")
    assert "all assertions passed" in out


def test_trends_history_dom_harness_passes():
    out = _run_node_harness("trends_history_dom_check.mjs")
    assert "13 checks passed" in out
