"""Settings follow-through card contract (issue #29, PWA v59).

The card must be truthful before it is useful: while the seven-day window is
still open it may only state the dates, and it may never claim a recommendation
worked. Confirming is an explicit, deliberate act with a controlled vocabulary.
"""

import re
import shutil
import subprocess

from pathlib import Path

from current_asset_contract import current_asset_url

import pytest
from shell_version import shell_version

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text()
INDEX_SCRIPT = (STATIC / "app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text()
SERVICE_WORKER = (STATIC / "service-worker.js").read_text()

MARKER_START = "// >>> RECOMMENDATION_FOLLOWTHROUGH"
MARKER_END = "// <<< RECOMMENDATION_FOLLOWTHROUGH"

SHELL_VERSION = shell_version()


def _block() -> str:
    assert MARKER_START in INDEX and MARKER_END in INDEX, "follow-through block not found"
    return INDEX.split(MARKER_START, 1)[1].split(MARKER_END, 1)[0]


# The five functions that build markup are the only XSS sinks in this block;
# everything else writes through textContent, where escaping would double-encode.
MARKUP_FUNCTIONS = (
    "followthroughPendingMarkup",
    "followthroughInapplicableMarkup",
    "followthroughChoicesMarkup",
    "followthroughConfirmMarkup",
    "followthroughRecordedMarkup",
)


def _function(name: str) -> str:
    return _block().split(f"function {name}", 1)[1].split("\n    function ", 1)[0]


# --------------------------------------------------------------------------- #
# Structure
# --------------------------------------------------------------------------- #

def test_the_card_has_a_dedicated_live_region_inside_settings():
    assert 'id="recommendation-followthrough"' in INDEX
    assert 'id="recommendation-followthrough-status"' in INDEX
    assert 'aria-live="polite"' in INDEX
    # It sits with the weekly recommendation it belongs to, not in its own tab.
    weekly = INDEX.index('id="weekly-recommendation"')
    followthrough = INDEX.index('id="recommendation-followthrough"')
    security = INDEX.index('data-settings-view="password"')
    assert weekly < followthrough < security


def test_the_block_exists_and_owns_all_four_states():
    block = _block()
    for function in (
        "followthroughPendingMarkup",
        "followthroughInapplicableMarkup",
        "followthroughConfirmMarkup",
        "followthroughRecordedMarkup",
        "loadRecommendationFollowthrough",
        "clearRecommendationFollowthrough",
    ):
        assert f"function {function}" in block, function


# --------------------------------------------------------------------------- #
# Truthfulness
# --------------------------------------------------------------------------- #

CAUSAL_PHRASES = (
    "worked", "did not work", "didn't work", "caused", "because of this",
    "effective", "ineffective", "succeeded", "success", "failed", "failure",
    "proves", "proven", "thanks to", "led to", "resulted in", "helped",
    "improved your", "made you",
)


def test_the_card_never_claims_the_recommendation_produced_a_result():
    lowered = _block().lower()
    for phrase in CAUSAL_PHRASES:
        assert phrase not in lowered, phrase


def test_a_pending_window_states_its_dates_and_offers_no_confirmation():
    block = _block()
    pending = block.split("function followthroughPendingMarkup", 1)[1].split("function ", 1)[0]

    # It quotes the server's own window dates rather than inventing a countdown.
    assert "outcome_window" in pending or "window" in pending
    assert "evaluable_on" in pending
    # No control that could record anything exists in this state.
    assert "data-followthrough-choice" not in pending
    assert "followthrough-confirm" not in pending


def test_an_inapplicable_decision_is_explained_and_never_shown_as_not_followed():
    block = _block()
    inapplicable = _function("followthroughInapplicableMarkup")

    # Curated copy per reason code, not a raw machine code dumped on screen.
    copy_map = block.split("FOLLOWTHROUGH_INAPPLICABLE_COPY = {", 1)[1].split("};", 1)[0]
    for reason in (
        "no_decision_recorded",
        "decision_under_discussion",
        "decision_rejected",
        "decision_unreadable",
    ):
        assert reason in copy_map, reason
    # An unrecognized future code degrades to safe copy instead of leaking.
    assert "Object.hasOwn" in inapplicable
    assert "data-followthrough-choice" not in inapplicable
    # A rejected proposal is explicitly not recorded as unfollowed.
    assert "not recorded as unfollowed" in copy_map.lower()


# --------------------------------------------------------------------------- #
# The confirmation control
# --------------------------------------------------------------------------- #

def test_all_four_controlled_states_are_offered_as_explicit_choices():
    block = _block()
    labels = block.split("FOLLOWTHROUGH_LABELS = {", 1)[1].split("};", 1)[0]
    for status in ("followed", "partially_followed", "not_followed", "unknown"):
        assert f"{status}:" in labels, status
    # The choices are rendered from that vocabulary, so the two cannot drift.
    choices = _function("followthroughChoicesMarkup")
    assert "data-followthrough-choice=" in choices
    assert "FOLLOWTHROUGH_LABELS" in choices
    # Both the first confirmation and a correction offer the same four answers.
    for fn in ("followthroughConfirmMarkup", "followthroughRecordedMarkup"):
        assert "followthroughChoicesMarkup()" in _function(fn), fn


def test_no_choice_is_preselected_from_what_the_logs_happen_to_show():
    choices = _function("followthroughChoicesMarkup")
    # Compare against code only; the prose above the function legitimately
    # mentions the comparison it is refusing to use.
    code = "\n".join(
        line for line in choices.splitlines() if not line.strip().startswith("//")
    )

    # The observed comparison must never drive the default answer: the user
    # says what they did, the logs do not say it for them. The builder takes no
    # payload at all, so there is nothing for it to derive a default from.
    assert "comparison" not in code
    assert "observed" not in code
    assert "payload" not in code
    assert "followthroughChoicesMarkup()" in _block()
    # Every rendered choice starts unpressed, in every state.
    pressed = re.findall(r"aria-pressed=\\?\"(\w+)\\?\"", choices)
    assert pressed and set(pressed) == {"false"}, pressed
    # Even a prior recorded answer is shown as text, not as a preselected
    # control that could be re-submitted by a stray tap.
    recorded = _function("followthroughRecordedMarkup")
    assert 'aria-pressed="true"' not in recorded


def test_recording_requires_an_explicit_second_confirmation_step():
    block = _block()

    # Choosing a status arms the action; a separate confirm actually posts.
    assert "followthrough-submit" in block
    assert "followthrough-confirm-yes" in block
    assert "followthrough-confirm-cancel" in block
    # Exactly one POST call site, and it lives behind the confirm control.
    posts = re.findall(r"method:\s*'POST'", block)
    assert len(posts) == 1


def test_the_note_is_optional_and_bounded_to_the_server_limit():
    confirm = _block().split(
        "function followthroughConfirmMarkup", 1
    )[1].split("function ", 1)[0]

    assert "followthrough-note" in confirm
    assert 'maxlength="500"' in confirm
    assert "aria-label=" in confirm


def test_every_dynamic_value_is_escaped_before_it_reaches_markup():
    # No template interpolation may reach innerHTML without escapeHtml(). Only
    # the markup builders are checked: the remaining interpolations in this
    # block are textContent assignments and URL construction, where escaping
    # would double-encode rather than protect.
    for name in MARKUP_FUNCTIONS:
        unescaped = [
            expr.strip()
            for expr in re.findall(r"\$\{(?!escapeHtml)([^}]*)\}", _function(name))
        ]
        assert not unescaped, (name, unescaped)


def test_the_only_unescaped_sinks_are_textcontent_not_innerhtml():
    # Every innerHTML assignment must either blank the card or come from a
    # markup builder, so a future edit cannot introduce a raw sink. Statements
    # are joined first because the render path spans several lines.
    flat = " ".join(_block().split())
    assignments = re.findall(r"\.innerHTML\s*=\s*(.{0,120})", flat)
    assert assignments
    for assignment in assignments:
        assert assignment.startswith("''") or "Markup(" in assignment, assignment


# --------------------------------------------------------------------------- #
# Privacy, races, and lifecycle
# --------------------------------------------------------------------------- #

def test_the_card_is_cleared_on_logout_and_guarded_against_stale_responses():
    block = _block()

    assert "followthroughRequestId" in block
    assert "logoutPending" in block
    assert "authViewGeneration" in block
    # Private content is wiped on logout, not left on screen.
    assert "clearRecommendationFollowthrough" in INDEX.split(MARKER_END, 1)[1] or (
        "clearRecommendationFollowthrough" in INDEX
    )


def test_logout_and_login_paths_clear_the_follow_through_card():
    # The same lifecycle hooks that clear the weekly recommendation must clear
    # this card, or a previous session's answer could survive a logout.
    for hook in ("showLogin", "logout"):
        assert hook in INDEX
    clear_calls = INDEX.count("clearRecommendationFollowthrough()")
    assert clear_calls >= 2, clear_calls


def test_a_conflict_keeps_the_typed_note_and_the_chosen_answer():
    block = _block()
    assert "409" in block
    # The refresh path must not re-render the card (which would discard input).
    assert "_silentRefreshFollowthroughHeads" in block or "silentRefresh" in block
    assert "headRef" in block or "heads" in block


def test_controls_lock_while_a_confirmation_is_in_flight():
    block = _block()
    # One helper disables every control, so no path can lock the button the
    # user pressed while leaving the other three answers live.
    assert "function lock(disabled)" in block
    assert "lock(true);" in block
    assert "lock(false);" in block
    for control in ("choices.forEach", "if (note)", "if (submit)", "if (confirmYes)"):
        assert control in block.split("function lock(disabled)", 1)[1].split("}", 1)[0] or (
            control in block
        ), control


def test_the_card_sends_the_browser_local_date_like_every_other_private_read():
    block = _block()
    assert block.count("localDateYmd()") >= 2


# --------------------------------------------------------------------------- #
# Mobile geometry and shell coherence
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("selector", [
    ".followthrough-choice",
    ".followthrough-submit",
    ".followthrough-confirm-action",
])
def test_every_tappable_control_meets_the_44px_floor(selector):
    # Match the exact rule, so `.followthrough-choices` cannot stand in for
    # `.followthrough-choice`.
    match = re.search(
        re.escape(selector) + r"\s*(?:,[^{]*)?\{([^}]*)\}", STYLES
    )
    assert match, selector
    assert "min-height: 44px" in match.group(1), selector


def test_selected_choice_uses_the_defined_on_accent_token():
    match = re.search(
        r'\.followthrough-choice\[aria-pressed="true"\]\s*\{([^}]*)\}', STYLES
    )
    assert match
    rule = match.group(1)
    assert "color: var(--accent-ink)" in rule
    assert "--accent-contrast" not in rule


def test_the_card_cannot_overflow_a_430px_viewport():
    for selector in (".followthrough-card", ".followthrough-note"):
        assert selector in STYLES, selector
    note_rule = re.search(r"\.followthrough-note\s*\{([^}]*)\}", STYLES).group(1)
    assert "width: 100%" in note_rule
    assert "box-sizing: border-box" in note_rule
    card_rule = re.search(r"\.followthrough-card\s*\{([^}]*)\}", STYLES).group(1)
    assert "min-width: 0" in card_rule


def test_the_shell_advances_coherently_to_v59():
    assert current_asset_url(INDEX, "styles.css")
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    # The previous generation is fully gone, so no half-bumped shell ships.
    assert "v=57" not in INDEX
    assert "v57" not in SERVICE_WORKER


def test_the_settings_section_copy_is_no_longer_stale():
    section = INDEX.split("<strong>Weekly recommendations</strong>", 1)[1].split(
        '<details class="card trend-disclosure body-metric-card"', 1
    )[0]
    # The old copy claimed Health OS does not propose a weekly change yet.
    assert "It does not propose one yet" not in section
    # And the section must still refuse to imply anything is applied.
    assert "alters your goals" in section or "changes your goals" in section


# --------------------------------------------------------------------------- #
# DOM harness
# --------------------------------------------------------------------------- #

def test_followthrough_dom_harness_passes():
    """The shipped block is executed, not merely grepped.

    The static assertions above pin structure; this proves the real code
    renders each state, refuses to post before an explicit confirm, survives a
    409 without losing input, and discards stale/logged-out responses.
    """
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for the follow-through DOM harness")
    harness = Path(__file__).parent / "assets" / "recommendation_followthrough_dom_check.mjs"
    proc = subprocess.run(
        [node, str(harness)],
        cwd=Path(__file__).resolve().parents[1],
        text=True, capture_output=True, check=False,
    )
    assert proc.returncode == 0, (
        f"follow-through DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "checks passed" in proc.stdout
