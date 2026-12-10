from __future__ import annotations

from test_delivery_identity_v110 import assert_content_digest_identity
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text()
CSS = (ROOT / "app/static/styles.css").read_text()
WORKER = (ROOT / "app/static/service-worker.js").read_text()
FOUR_WEEK = (ROOT / "app/static/four-week-training-proposal.js").read_text()


def test_v81_shell_and_acceptance_remediation_contract() -> None:
    assert f"personal-health-os-v{SHELL_VERSION}" in WORKER
    assert_content_digest_identity()
    assert_content_digest_identity()
    assert f"/static/styles.css?v={SHELL_VERSION}" in WORKER
    assert f"/static/app.js?v={SHELL_VERSION}" in WORKER


def test_today_and_nutrition_have_distinct_action_treatments() -> None:
    assert "day-loop-action-button" in INDEX
    assert ".day-loop-action-button" in CSS
    assert ".nutrition-primary-card .capture-action" in CSS
    nutrition_rule = CSS.rsplit(".nutrition-primary-card .capture-action {", 1)[1].split("}", 1)[0]
    assert "background: var(--accent)" in nutrition_rule
    assert "color: var(--accent-ink)" in nutrition_rule


def test_workout_mobile_grid_reserves_more_space_for_weight_than_reps() -> None:
    remediation_css = CSS.split("PWA v81 real-iPhone acceptance remediation", 1)[1]
    assert "--workout-weight-column:" in remediation_css
    assert "--workout-reps-column:" in remediation_css
    assert "var(--workout-weight-column) var(--workout-reps-column)" in remediation_css
    assert ".exercise-head .mini-actions" in remediation_css
    assert ".workout-resume-prompt .button-row" in remediation_css


def test_trends_defaults_to_progressive_disclosure_without_losing_status_nodes() -> None:
    assert INDEX.count('data-trends-disclosure="true"') >= 6
    assert 'class="trend-snapshot"' in INDEX
    assert 'class="trend-disclosure-summary"' in INDEX
    assert 'class="trend-disclosure-body"' in INDEX
    for element_id in (
        "weight-trend-caption",
        "workout-activity-caption",
        "current-split-audit-status",
        "four-week-training-proposal-status",
        "weekly-review-status",
        "weekly-eligibility-status",
        "weekly-recommendation-status",
        "recommendation-followthrough-status",
        "trends-history-state",
    ):
        assert INDEX.count(f'id="{element_id}"') == 1
    assert ".trend-disclosure-summary" in CSS
    assert ".trend-disclosure-body" in CSS


def test_closed_trends_summary_keeps_action_and_safety_reason_visible() -> None:
    assert "Keep current saved templates unchanged for 28 days." in FOUR_WEEK
    assert "FOUR_WEEK_PROPOSAL_REASON_COPY[payload.reason_codes[0]]" in FOUR_WEEK
