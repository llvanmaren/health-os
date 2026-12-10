from test_delivery_identity_v110 import assert_content_digest_identity
import re
import shutil
import subprocess
import sys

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
PROPOSAL_JS = (ROOT / "app/static/four-week-training-proposal.js").read_text()


def test_proposal_card_follows_audit_and_precedes_recent_logs_without_mutation_controls():
    trends = HTML[HTML.index('<section id="trends-panel"'):HTML.index('<section id="settings-panel"')]
    assert trends.index("Your training split") < trends.index("Your next four weeks") < trends.index("Recent logs")
    card = trends[trends.index("Your next four weeks"):trends.index("Recent logs")]
    assert 'id="four-week-training-proposal-status"' in card
    assert 'id="four-week-training-proposal"' in card
    assert 'aria-label="Your next four weeks"' in card
    assert "Keep your current saved workout templates unchanged for the next 28 days." not in card
    assert "Health OS will show a read-only 28-day instruction only when the required evidence is sufficient." in card
    assert "Keep your current saved workout templates unchanged for the next 28 days." in PROPOSAL_JS
    for forbidden in ("<form", "Apply", "Approve", "Save proposal"):
        assert forbidden not in card


def test_loader_is_get_only_private_lifecycle_and_logout_clear():
    block = PROPOSAL_JS
    assert "api(`/api/coaching/four-week-training-proposal?date=${requestDate}`)" in block
    assert "method:" not in block
    assert "root.hidden = true" in block
    assert "fourWeekTrainingProposalSignature" in block
    assert "localDateYmd() !== requestDate" in block
    assert "requestId !== fourWeekTrainingProposalRequestId" in block
    assert "clearFourWeekTrainingProposal();" in HTML
    assert "loadFourWeekTrainingProposal(authViewGeneration);" in HTML
    assert "escapeHtml" in block


def test_weeks_are_default_closed_native_disclosures_with_touch_targets():
    block = PROPOSAL_JS
    assert '<details class="four-week-proposal-week">' in block
    assert '<summary class="four-week-proposal-week-head">' in block
    assert '<details class="four-week-proposal-week" open' not in block
    rule = re.search(r"\.four-week-proposal-week-head\s*\{([^}]*)\}", CSS, re.S)
    assert rule and "min-height: 44px" in rule.group(1)
    assert ".four-week-proposal-week[open]" in CSS


def test_shell_advances_coherently_to_v71_and_keeps_api_bypass():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SW
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SW
    assert f'src="/static/four-week-training-proposal.js?v={SHELL_VERSION}"' in HTML
    assert f"'/static/four-week-training-proposal.js?v={SHELL_VERSION}'" in SW
    assert "url.pathname.startsWith('/api/')" in SW
    assert "personal-health-os-v62" not in SW


def test_executable_dom_lifecycle_harness_passes():
    node = shutil.which("node")
    assert node, "node runtime required for four-week proposal DOM harness"
    harness = Path(__file__).parent / "assets" / "four_week_training_proposal_dom_check.mjs"
    proc = subprocess.run(
        [node, str(harness)], text=True, capture_output=True, check=False
    )
    assert proc.returncode == 0, (
        f"four-week proposal DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "11 checks passed" in proc.stdout


def test_old_worker_upgrades_from_v65_to_v71_and_serves_proposal_offline():
    node = shutil.which("node")
    assert node, "node runtime required for service-worker upgrade harness"
    harness = Path(__file__).parent / "assets" / "four_week_service_worker_upgrade_check.mjs"
    proc = subprocess.run(
        [node, str(harness)], text=True, capture_output=True, check=False
    )
    assert proc.returncode == 0, (
        f"service-worker upgrade harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "old-v65 to new-v83 offline service-worker upgrade passed" in proc.stdout


def test_max_length_template_facts_do_not_overflow_320_or_430():
    harness = Path(__file__).parent / "quality" / "four_week_proposal_overflow_check.py"
    proc = subprocess.run(
        [sys.executable, str(harness)], text=True, capture_output=True, check=False
    )
    assert proc.returncode == 0, (
        f"proposal overflow harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "Your next four weeks 320/430 light/dark comprehension and overflow check passed" in proc.stdout
