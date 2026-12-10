from __future__ import annotations

import re
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/styles.css").read_text(encoding="utf-8")
WORKER = (ROOT / "app/static/service-worker.js").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", CSS)
    assert match, selector
    return match.group(1)


def test_today_quick_action_cards_use_aligned_internal_rows() -> None:
    card_rule = _rule(".day-loop-action-button")
    assert "grid-template-rows: minmax(0, 1fr) auto" in card_rule
    assert "align-items: start" in card_rule
    assert "align-content: stretch" in card_rule

    action_rule = _rule(".day-loop-action-button .day-loop-action")
    assert "align-self: end" in action_rule


def test_v81_shell_is_coherent_for_installed_pwa() -> None:
    assert f"personal-health-os-v{SHELL_VERSION}" in WORKER
    for asset in (
        "styles.css",
        "label-capture.js",
        "meal-photo.js",
        "four-week-training-proposal.js",
        "vision-review.js",
        "app.js",
    ):
        assert f'/static/{asset}?v={SHELL_VERSION}' in WORKER
        assert f'/static/{asset}?v={SHELL_VERSION}' in INDEX
    assert "personal-health-os-v80" not in WORKER
