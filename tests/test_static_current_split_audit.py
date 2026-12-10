import re
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]
HTML_DOCUMENT = (ROOT / "app/static/index.html").read_text()
HTML_SCRIPT = (ROOT / "app/static/app.js").read_text()
HTML = HTML_DOCUMENT + "\n" + HTML_SCRIPT
CSS = (ROOT / "app/static/styles.css").read_text()
SW = (ROOT / "app/static/service-worker.js").read_text()


def test_current_split_card_is_read_only_in_trends_before_recent_history():
    trends = HTML[HTML.index('<section id="trends-panel"'):HTML.index('<section id="settings-panel"')]
    card = trends.index('id="current-split-audit"')
    assert trends.index('id="weight-explorer-heading"') < trends.index('Coaching details') < card < trends.index('<strong>Recent logs</strong>')
    block = trends[trends.rfind('<details class="card trend-disclosure"', 0, card):trends.index('</details>', card)]
    assert "Your training split" in block
    loader = HTML.split('// >>> CURRENT_SPLIT_AUDIT', 1)[1].split('// <<< CURRENT_SPLIT_AUDIT', 1)[0]
    assert "Unknowns and limits" in loader
    for forbidden in ("<form", "<input", "<textarea", "Keep", "Approve", "Modify", "Discuss"):
        assert forbidden not in block


def test_loader_is_get_only_private_lifecycle_wired():
    block = HTML.split('// >>> CURRENT_SPLIT_AUDIT', 1)[1].split('// <<< CURRENT_SPLIT_AUDIT', 1)[0]
    assert "api(`/api/coaching/current-split-audit?date=${requestDate}`)" in block
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert f"method: '{method}'" not in block
    assert "clearCurrentSplitAudit()" in block
    assert "escapeHtml" in block
    assert "localDateYmd() !== requestDate" in block
    assert "currentSplitAuditRequestId" in HTML
    switch_tab = HTML[HTML.index("function switchTab(targetId) {"):HTML.index("function renderList")]
    trends_branch = switch_tab[switch_tab.index("if (targetId === 'trends-panel')"):switch_tab.index("if (targetId === 'workouts-panel')")]
    assert "loadCurrentSplitAudit(authViewGeneration)" in trends_branch
    settings_branch = switch_tab[switch_tab.index("if (targetId === 'settings-panel')"):]
    assert "loadCurrentSplitAudit(authViewGeneration)" not in settings_branch


def test_exercise_evidence_uses_collapsed_native_disclosures():
    loader = HTML.split('// >>> CURRENT_SPLIT_AUDIT', 1)[1].split('// <<< CURRENT_SPLIT_AUDIT', 1)[0]
    assert "<details class=\"current-split-exercise\">" in loader
    assert "<summary class=\"current-split-exercise-head\">" in loader
    assert "<article class=\"current-split-exercise\">" not in loader
    head_rule = re.search(r"\.current-split-exercise-head \{([^}]*)\}", CSS)
    assert head_rule
    assert "min-height: 44px" in head_rule.group(1)
    assert "content: '⌄'" not in CSS


def test_mobile_accessible_styles_and_coherent_v71_shell():
    assert ".current-split-audit-view" in CSS
    assert "min-height: 44px" in CSS
    assert "@media (max-width: 430px)" in CSS
    assert f"styles.css?v={SHELL_VERSION}" in HTML
    assert f"personal-health-os-v{SHELL_VERSION}" in SW
    assert f"/static/styles.css?v={SHELL_VERSION}" in SW
    assert "personal-health-os-v60" not in SW
