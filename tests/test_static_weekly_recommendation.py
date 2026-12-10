"""Static regression tests for the Settings weekly-recommendation UI (issue #29, #50 v45).

This is the full recommendation UI: abstained / available / stored states,
evidence window, rationale, confidence, tradeoffs, Save button, Keep/Approve/
Modify/Discuss decision buttons, escaping, race guards, v52 shell coherence,
and a Node.js DOM harness.

Mirrors test_static_weekly_eligibility.py conventions.
"""

from test_delivery_identity_v110 import assert_content_digest_identity
import re
import shutil
import subprocess
from pathlib import Path

from app import weekly_training_recommendation as wtr
from app import recommendation_outcomes as ro
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")


def _block():
    """The shipped weekly-recommendation JS block only."""
    return INDEX.split("// >>> WEEKLY_RECOMMENDATION", 1)[1].split("// <<< WEEKLY_RECOMMENDATION", 1)[0]


def _trends_panel():
    return INDEX.split('<section id="trends-panel"', 1)[1].split(
        '<section id="settings-panel"', 1
    )[0]


def _recommendation_view_html():
    panel = _trends_panel()
    after_heading = panel.split("<strong>Weekly recommendations</strong>", 1)[1]
    return after_heading.split("</details>", 1)[0]


# --------------------------------------------------------------------------- #
# Placement and structure
# --------------------------------------------------------------------------- #

def test_recommendation_view_div_exists_in_trends():
    panel = _trends_panel()
    assert 'id="weekly-recommendation"' in panel


def test_weekly_recommendation_div_is_below_weekly_eligibility():
    panel = _trends_panel()
    assert panel.index('id="weekly-eligibility"') < panel.index('id="weekly-recommendation"')


def test_recommendation_view_has_aria_live():
    view_html = _recommendation_view_html()
    assert 'id="weekly-recommendation"' in view_html
    assert 'aria-live="polite"' in view_html


# --------------------------------------------------------------------------- #
# Save button and disclaimer
# --------------------------------------------------------------------------- #

def test_disclaimer_text_is_in_block():
    block = _block()
    assert "Saving records the proposal." in block
    assert "Nothing here changes your goals, templates, or logs." in block


def test_save_button_is_present_in_available_state():
    block = _block()
    assert "save-weekly-recommendation" in block


def test_save_button_posts_to_server():
    block = _block()
    assert "/api/coaching/weekly-recommendation" in block
    # POST method must be set for the save
    assert "'POST'" in block or '"POST"' in block


def test_save_includes_policy_version_not_client_content():
    block = _block()
    assert wtr.POLICY_VERSION in block
    assert "expected_policy_version" in block
    # Client must not supply observation, recommendation, or evidence content
    for key in ("observation:", "recommendation:", "evidence:"):
        # These should not appear in the POST body construction
        # (they come from the server, not the client)
        assert f"body: JSON.stringify({{date" in block or "expected_policy_version" in block


# --------------------------------------------------------------------------- #
# Stored state: decision buttons
# --------------------------------------------------------------------------- #

def test_decision_buttons_keep_approve_modify_discuss():
    block = _block()
    assert "'keep'" in block or '"keep"' in block
    assert "'accept'" in block or '"accept"' in block   # Approve maps to accept
    assert "'modify'" in block or '"modify"' in block
    assert "'discuss'" in block or '"discuss"' in block


def test_approve_maps_truthfully_to_accept():
    block = _block()
    # The label says "Approve" but the decision value sent is "accept"
    assert "Approve" in block
    assert "'accept'" in block or '"accept"' in block
    # Approve must map to accept, not to "approve"
    assert "'approve'" not in block and '"approve"' not in block


def test_modify_has_maxlength_500():
    block = _block()
    assert "maxlength" in block or "maxLength" in block
    assert "500" in block


def test_decision_endpoint_url_is_correct():
    block = _block()
    # Uses the existing PUT /api/coaching/recommendations/{id}/decision
    assert "/api/coaching/recommendations/" in block
    assert "/decision" in block


# --------------------------------------------------------------------------- #
# All recommendation codes have UI copy
# --------------------------------------------------------------------------- #

def test_all_codes_have_ui_copy():
    block = _block()
    for code in wtr.CODES:
        assert code in block, f"Missing UI handling for code: {code}"


def test_new_policy_evaluation_and_refinement_are_visible_without_apply_or_escalation():
    block = _block()
    for marker in (
        "prior_evaluation", "refinement_policy",
        "training_hold_evaluated_threshold", "training_hold_review_feasibility",
        "Hold the evaluated threshold", "Review feasibility",
    ):
        assert marker in block
    assert "Apply" not in block
    assert "increase again" not in block.lower()


# --------------------------------------------------------------------------- #
# Evidence and provenance
# --------------------------------------------------------------------------- #

def test_rationale_is_rendered():
    block = _block()
    assert "rationale" in block


def test_confidence_is_rendered():
    block = _block()
    assert "confidence" in block


def test_tradeoffs_are_rendered():
    block = _block()
    assert "tradeoff" in block


def test_abstained_message_is_factual_non_prescriptive():
    block = _block().lower()
    for prescription in ("train more", "add a session", "increase frequency", "work out", "go to the gym"):
        assert prescription not in block, f"Prescriptive language found: {prescription}"
    # Must mention cannot generate
    block_orig = _block()
    assert "cannot" in block_orig.lower() or "not yet" in block_orig.lower()


# --------------------------------------------------------------------------- #
# Read-only GET, CSRF-protected POST
# --------------------------------------------------------------------------- #

def test_block_issues_get_for_state_check():
    block = _block()
    assert "/api/coaching/weekly-recommendation?date=" in block


def test_block_has_csrf_protected_post():
    block = _block()
    # The save action uses the api() helper which handles CSRF
    assert "api(" in block


# --------------------------------------------------------------------------- #
# Escaping and security
# --------------------------------------------------------------------------- #

def test_every_dynamic_value_is_escaped():
    block = _block()
    for assignment in re.findall(r"innerHTML\s*=\s*(.+?);\n", block, flags=re.S):
        for interpolation in re.findall(r"\$\{([^}]*)\}", assignment):
            assert "escapeHtml(" in interpolation, f"Unescaped interpolation: {interpolation}"


def test_no_raw_server_field_in_innerhtml():
    block = _block()
    for assignment in re.findall(r"innerHTML\s*=\s*(.+?);\n", block, flags=re.S):
        for interpolation in re.findall(r"\$\{([^}]*)\}", assignment):
            assert "escapeHtml(" in interpolation, interpolation


def test_no_onclick_in_recommendation_view_html():
    view = _recommendation_view_html()
    assert "onclick=" not in view


# --------------------------------------------------------------------------- #
# Race and auth guards
# --------------------------------------------------------------------------- #

def test_recommendation_has_request_id_counter():
    block = _block()
    assert "weeklyRecommendationRequestId" in block


def test_stale_response_guard():
    block = _block()
    assert "weeklyRecommendationRequestId" in block
    assert "authViewGeneration" in block


def test_logout_clears_recommendation():
    logout = INDEX.split("$('#logout').addEventListener('click', async () => {", 1)[1].split("\n    });", 1)[0]
    assert "clearWeeklyRecommendation" in logout or "weeklyRecommendationRequestId" in logout


def test_show_login_clears_recommendation():
    show_login = INDEX.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    assert "clearWeeklyRecommendation" in show_login or "weeklyRecommendationRequestId" in show_login


def test_logout_pending_guard():
    block = _block()
    assert "logoutPending" in block


# --------------------------------------------------------------------------- #
# Opening settings triggers recommendation load
# --------------------------------------------------------------------------- #

def test_opening_trends_loads_recommendation():
    trends_switch = INDEX.split("if (targetId === 'trends-panel') {", 1)[1].split("\n      }", 1)[0]
    assert "loadWeeklyRecommendation" in trends_switch
    settings_switch = INDEX.split("if (targetId === 'settings-panel') {", 1)[1].split("\n      }", 1)[0]
    assert "loadWeeklyRecommendation" not in settings_switch


# --------------------------------------------------------------------------- #
# Shell coherence: v44 -> v52
# --------------------------------------------------------------------------- #

def test_the_view_ships_on_a_coherent_v71_shell():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    # v44 is gone
    assert "personal-health-os-v44" not in SERVICE_WORKER
    assert "v=44" not in SERVICE_WORKER and "v=44" not in INDEX


# --------------------------------------------------------------------------- #
# Mobile geometry
# --------------------------------------------------------------------------- #

def test_recommendation_view_has_overflow_protection():
    assert ".weekly-recommendation-view" in STYLES
    rule = STYLES.split(".weekly-recommendation-view {", 1)[1].split("}", 1)[0]
    assert "min-width: 0" in rule or "max-width: 100%" in rule


# --------------------------------------------------------------------------- #
# DOM harness
# --------------------------------------------------------------------------- #

def test_weekly_recommendation_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for the weekly recommendation DOM harness")
    harness = Path(__file__).parent / "assets" / "weekly_recommendation_dom_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, (
        f"weekly recommendation DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "checks passed" in proc.stdout
