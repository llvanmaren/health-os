"""The weekly coaching suggestion in the shipped shell (issue #29, S13).

The review's one action slot now carries the server's suggestion and the owner's
Approve / Not now. These tests pin the contract that string-free runtime checks
cannot: the review block still writes nothing itself, the single write lives in
its own block and sends only the id the card rendered, every server value is
escaped, the two controls are 44 px rounded rects in the muted palette, and the
optional Claude note (step 2) is a named, empty slot rather than a behaviour.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text()
INDEX_SCRIPT = (STATIC / "app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text()


def review_block() -> str:
    return INDEX.split("// >>> WEEKLY_REVIEW", 1)[1].split("// <<< WEEKLY_REVIEW", 1)[0]


def suggestion_block() -> str:
    return INDEX.split("// >>> COACHING_SUGGESTION", 1)[1].split(
        "// <<< COACHING_SUGGESTION", 1)[0]


def profile_form() -> str:
    return INDEX_DOCUMENT.split('id="coaching-profile-form"', 1)[1].split("</form>", 1)[0]


# --------------------------------------------------------------------------- #
# The review renders the suggestion and still writes nothing itself
# --------------------------------------------------------------------------- #

def test_the_action_slot_renders_the_servers_suggestion_not_its_own():
    source = review_block()
    assert "function cutReviewSuggestionMarkup" in source
    assert "const suggestion = cut.suggestion;" in source
    for field in ("suggestion.headline", "suggestion.detail", "suggestion.suggestion_id",
                  "suggestion.week_start", "suggestion.kind", "suggestion.open",
                  "suggestion.decided", "suggestion.note"):
        assert field in source, field
    # The step size, the target and the verdict are the server's. The view may
    # not hold a calorie constant, a tolerance or a band of its own.
    assert not re.search(r"\b(100|150)\s*(\*|\+|-)?\s*(?:kcal)?\b.*calorie", source)
    assert "MAX_CALORIE" not in source and "calorie_delta_kcal =" not in source
    assert "cut.suggestion" in source


def test_the_review_block_still_issues_nothing_but_its_one_read():
    source = review_block()
    assert "method:" not in source
    assert source.count("/api/coaching/weekly-review?date=") == 1
    assert "/api/coaching/weekly-suggestion" not in source
    # One delegated listener still owns every control on the region.
    assert source.count("addEventListener(") == 1
    assert "decideCoachingSuggestion(decide)" in source
    assert "closest('.cut-review-suggestion-decide')" in source


def test_every_server_value_in_the_suggestion_slot_is_escaped():
    source = review_block()
    # The note has its own markup helper, so the slot under test is that helper
    # plus the card that calls it.
    slot = (source.split("function cutReviewNoteMarkup", 1)[1].split(
        "function cutReviewSuggestionMarkup", 1)[0]
        + source.split("function cutReviewSuggestionMarkup", 1)[1].split(
            "function cutReviewLastDecisionMarkup", 1)[0])
    # Every server field reaching markup is wrapped in escapeHtml, including
    # the two data attributes the decision is read back from.
    for field in ("suggestion.headline", "suggestion.detail",
                  "suggestion.suggestion_id", "suggestion.week_start"):
        assert f"escapeHtml({field})" in slot, field
    # The note reaches markup through its helper's own parameter.
    assert "escapeHtml(note)" in slot
    assert slot.count("escapeHtml(suggestion.suggestion_id)") == 2
    assert slot.count("escapeHtml(suggestion.week_start)") == 2
    assert "escapeHtml(cutReviewDecidedCopy(decided)" in slot
    # Nothing is interpolated into markup without going through it.
    for expr in re.findall(r"\$\{([^}]*)\}", slot):
        assert "escapeHtml" in expr, expr
    last = source.split("function cutReviewLastDecisionMarkup", 1)[1].split("}", 1)[0]
    assert "escapeHtml(last.summary)" in last


def test_a_malformed_or_absent_suggestion_degrades_to_the_shipped_slot():
    source = review_block()
    assert "function cutReviewSuggestionValid" in source
    assert "if (suggestion) return suggestion;" in source
    # The pre-S13 fallback copy is still there for a week that earns nothing.
    assert "escapeHtml(missing[0])" in source
    assert "Inside your goal band this week." in source
    assert "Outside your goal band this week." in source


def test_the_decided_state_quotes_only_the_two_targets_the_server_wrote():
    source = review_block()
    decided = source.split("function cutReviewDecidedCopy", 1)[1].split(
        "function cutReviewSuggestionMarkup", 1)[0]
    assert "decided.applied === true" in decided
    assert "Number.isSafeInteger(decided.from_calorie_target)" in decided
    assert "Number.isSafeInteger(decided.to_calorie_target)" in decided
    assert "Not now" in decided
    # Never the word "Apply": nothing here claims the app acted on its own.
    assert "Apply" not in source


def test_only_a_calorie_change_is_approved_and_the_rest_are_acknowledged():
    """Three of the four kinds propose no change, so nothing is approved."""
    source = review_block()
    kinds = source.split("CUT_REVIEW_ACKNOWLEDGE_KINDS = ", 1)[1].split("]", 1)[0]
    for kind in ("log_more_days", "protein_up", "no_change"):
        assert kind in kinds, kind
    assert "calorie_change" not in kinds
    # The label follows the kind, in one place, for the primary control.
    slot = source.split("function cutReviewSuggestionMarkup", 1)[1].split(
        "function cutReviewLastDecisionMarkup", 1)[0]
    assert "cutReviewAcknowledgeOnly(suggestion.kind) ? 'Got it' : 'Approve'" in slot
    assert "+ accept + '</button>'" in slot
    # Only a calorie change still offers "Not now" against an "Approve".
    assert ">Not now</button>" in slot
    # And the decided state reads as what happened, never as a contradiction.
    decided = source.split("function cutReviewDecidedCopy", 1)[1].split(
        "function cutReviewSuggestionMarkup", 1)[0]
    assert "cutReviewAcknowledgeOnly(decided.kind) ? 'Noted.'" in decided
    assert "nothing to change" not in source


def test_the_own_target_and_goal_weight_are_quoted_from_the_payload():
    source = review_block()
    assert "bands.source === 'target_rate'" in source
    assert "bands.target_rate_kg_per_week" in source
    assert "bands.tolerance_kg_per_week" in source
    assert "Band used: your own target of " in source
    goal = source.split("function cutReviewGoalWeightCopy", 1)[1].split("\n    }", 1)[0]
    assert "goal.goal_weight_kg" in goal
    assert "goal.state === 'reached'" in goal
    assert "goal.state === 'estimated'" in goal
    assert "at this pace" in goal
    # A refused estimate says so instead of printing a number.
    assert "no estimate at this pace" in goal
    assert "Number.isSafeInteger(goal.weeks)" in goal


def test_the_pace_rail_follows_the_unit_the_band_is_written_in():
    """An own target is in kilograms, so the rail is too — and it is readable."""
    source = review_block()
    rail = source.split("function cutReviewPaceRailMarkup", 1)[1].split(
        "// Seven marks", 1)[0]
    assert "bands.source === 'target_rate'" in rail
    assert "bands.on_pace_min_kg" in rail and "bands.on_pace_max_kg" in rail
    assert "cut.change_kg_per_week" in rail
    assert "' kg/wk'" in rail and "' %/wk'" in rail
    # A projected band edge is a long float; the rail rounds what it prints.
    assert "Math.round(Math.abs(value) * 100) / 100" in rail
    assert "toFixed(own ? 2 : 1)" in rail


def test_the_optional_claude_note_is_rendered_labelled_or_not_at_all():
    source = review_block()
    assert "function cutReviewNoteMarkup" in source
    assert "cutReviewNoteMarkup(suggestion.note)" in source
    # No note means no element: no placeholder, no empty paragraph, no label.
    helper = source.split("function cutReviewNoteMarkup", 1)[1].split("\n    }", 1)[0]
    assert "if (typeof note !== 'string' || !note) return '';" in helper
    assert "escapeHtml(note)" in helper
    # Always attributed, in readable text the owner can see, never a tiny caption.
    assert "Note \\u00b7 Claude" in helper
    assert ".cut-review-suggestion-note-label" in STYLES
    assert ".cut-review-suggestion-note { color: var(--ink-2); font-size: var(--fs-label);" in STYLES
    assert "--fs-caption" not in STYLES.split(".cut-review-suggestion-note", 1)[1][:400]
    # The label is distinguished by weight, not by a colour of its own, so it
    # needs no new token and reads the same in light and dark.
    label = STYLES.split(".cut-review-suggestion-note-label {", 1)[1].split("}", 1)[0]
    assert "font-weight: var(--fw-semibold)" in label
    assert "color:" not in label


def test_the_card_is_as_wide_as_the_space_it_has_not_as_wide_as_its_text():
    """The note must not move the two controls when it arrives.

    Measured, not assumed: without an explicit track this grid sizes itself to
    its widest row's max-content, so at 390 the card was 250 px wide with no
    note and 312 px wide with one — which wrapped Approve / Not now onto two
    rows before the note landed and one row after it, under the owner's thumb.
    """
    card = STYLES.split(".cut-review-suggestion {", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: minmax(0, 1fr)" in card
    assert "display: grid" in card


def test_the_review_block_renders_the_note_but_never_asks_for_one():
    source = review_block()
    assert "requestCoachingNote(payload, generation)" in source
    # The request itself is not here, and neither is a prompt, a provider name
    # or a model string anywhere the view could invent one.
    assert "/api/coaching/weekly-note" not in source
    for forbidden in ("note_provider", "anthropic", "prompt", "max_tokens", "system"):
        assert forbidden not in source.lower(), forbidden


def test_the_note_request_lives_in_its_own_block_and_sends_only_what_it_showed():
    source = INDEX.split("// >>> COACHING_NOTE", 1)[1].split("// <<< COACHING_NOTE", 1)[0]
    assert source.count("api(") == 1
    assert "'/api/coaching/weekly-note'" in source
    assert "method: 'POST'" in source
    body = source.split("JSON.stringify({", 1)[1].split("})", 1)[0]
    assert "date: localDateYmd()" in body
    assert "week_start: suggestion.week_start" in body
    assert "suggestion_id: suggestion.suggestion_id" in body
    # No text, no prompt, no model, no number: the server owns all of it.
    for forbidden in ("note:", "prompt", "model", "kcal", "calorie", "text:"):
        assert forbidden not in body.lower(), forbidden
    # It is asked for at most once per reviewed week per session, only when the
    # server says the week could still earn one, and it never blocks a render.
    assert "capability.can_generate !== true" in source
    assert "coachingNoteAsked === asked" in source
    assert "cutReviewSuggestionValid(suggestion)" in source
    # Every failure is silent: no status line, no retry, no re-render.
    assert "setWeeklyReviewStatus" not in source
    assert "loadWeeklyReview" not in source


# --------------------------------------------------------------------------- #
# The one write, in its own block
# --------------------------------------------------------------------------- #

def test_the_single_write_lives_in_its_own_block_and_sends_only_what_it_showed():
    source = suggestion_block()
    assert "async function decideCoachingSuggestion" in source
    assert source.count("api(") == 1
    assert "'/api/coaching/weekly-suggestion/decision'" in source
    assert "method: 'POST'" in source
    for field in ("request_id:", "date: localDateYmd()", "week_start: weekStart",
                  "suggestion_id: suggestionId", "decision: decision"):
        assert field in source, field
    # No number the server owns is ever sent back: the body is these five
    # fields and nothing else.
    body = source.split("body: JSON.stringify({", 1)[1].split("}),", 1)[0]
    assert sorted(re.findall(r"(\w+):", body)) == [
        "date", "decision", "request_id", "suggestion_id", "week_start"]
    for forbidden in ("calorie", "kcal", "delta", "kind"):
        assert forbidden not in body, forbidden
    # No storage, no provider, no second endpoint.
    for forbidden in ("localStorage", "sessionStorage", "http://", "https://", "fetch("):
        assert forbidden not in source, forbidden


def test_the_write_is_race_guarded_and_refuses_what_it_did_not_render():
    source = suggestion_block()
    assert "coachingSuggestionPending" in source
    assert "logoutPending" in source
    assert "authViewGeneration" in source
    assert "generation !== authViewGeneration" in source
    assert "decision !== 'approved' && decision !== 'not_now'" in source
    assert "weeklyReviewIsoDate(weekStart)" in source
    assert "newCoachingSuggestionRequestKey" in source
    # The server contract is [A-Za-z0-9._-]{8,200}; the key is sanitized.
    assert "replace(/[^A-Za-z0-9._-]/g, '-')" in source
    # After the answer, the card and the goals are re-read, never predicted.
    assert "loadWeeklyReview(generation)" in source
    assert "loadGoals()" in source


def test_the_suggestion_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, str(Path(__file__).parent / "assets" / "coaching_suggestion_dom_check.mjs")],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "8 checks passed" in result.stdout


def test_the_note_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, str(Path(__file__).parent / "assets" / "coaching_note_dom_check.mjs")],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "13 checks passed" in result.stdout


# --------------------------------------------------------------------------- #
# Owner style rules
# --------------------------------------------------------------------------- #

def test_the_suggestion_keeps_the_owner_style_rules():
    block = STYLES.split("/* ---------- Weekly coaching suggestion (S13) ----------", 1)[1]
    block = block.split("/* ---------- end weekly coaching suggestion (S13)", 1)[0]
    # Rounded-rect, never a 999px pill, and both controls are 44px targets.
    assert "999px" not in block
    assert "border-radius: 50%" not in block
    rule = block.split(".cut-review-suggestion-decide {", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in rule
    assert "border-radius: var(--radius)" in rule
    # Monochrome ink plus the existing muted tokens; nothing may go red.
    assert "--danger" not in block
    assert "error" not in block
    for token in ("var(--ink-2)", "var(--goal-color)", "var(--fs-label)"):
        assert token in block, token
    # Readable: every text rule in this block is at the label size or larger,
    # never the caption size the owner could not read on a 390 px phone.
    assert "--fs-caption" not in block
    for rule in re.findall(r"font-size: ([^;]+);", block):
        assert rule in ("var(--fs-label)", "1.05rem"), rule
    # No motion at all in the slot the owner has to read and act on.
    assert "animation" not in block
    # Long server copy wraps instead of overflowing a phone.
    assert block.count("overflow-wrap: anywhere") >= 4


def test_last_weeks_outcome_rides_inside_the_card_it_belongs_to():
    source = review_block()
    slot = source.split("function cutReviewSuggestionMarkup", 1)[1].split(
        "function cutReviewLastDecisionMarkup", 1)[0]
    # The card renders the line itself, so it is not a loose paragraph under it.
    assert "cutReviewLastDecisionMarkup(cut)" in slot
    # A week with no card still gets the line, after the fallback slot.
    action = source.split("function cutReviewActionMarkup", 1)[1].split(
        "function cutReviewSummaryMarkup", 1)[0]
    assert "const last = cutReviewLastDecisionMarkup(cut);" in action
    assert action.count("+ last") == 2 and "return last;" in action
    # And the summary no longer appends it a second time.
    summary = source.split("function cutReviewSummaryMarkup", 1)[1]
    assert "cutReviewLastDecisionMarkup" not in summary
    # Inside the card the card's own grid gap spaces it; no negative margin.
    assert ".cut-review-suggestion .cut-review-last-decision { margin: 0; }" in STYLES


def test_the_suggestion_status_line_is_polite_and_hidden_when_empty():
    source = review_block()
    assert 'role="status" aria-live="polite"' in source
    assert ".cut-review-suggestion-status:empty { display: none; }" in STYLES


# --------------------------------------------------------------------------- #
# Settings: the owner's own target
# --------------------------------------------------------------------------- #

def test_settings_offers_the_optional_target_rate_and_goal_weight():
    form = profile_form()
    assert 'id="profile-target-rate"' in form
    assert 'id="profile-goal-weight"' in form
    assert "Target rate (kg per week, optional)" in form
    assert "Goal weight (kg, optional)" in form
    # The bounds the server enforces are the bounds the control offers.
    rate = form.split('id="profile-target-rate"', 1)[1].split("/>", 1)[0]
    assert 'min="-1"' in rate and 'max="0.75"' in rate
    weight = form.split('id="profile-goal-weight"', 1)[1].split("/>", 1)[0]
    assert 'min="20"' in weight and 'max="400"' in weight
    # Optional means optional, and the app says what blank does.
    assert "Leave blank to be judged against the usual band" in form
    assert "never changes it by itself" in form
    assert ".profile-hint" in STYLES


def test_the_profile_form_sends_blank_as_unanswered_and_locks_both_controls():
    block = INDEX.split("// >>> COACHING_PROFILE", 1)[1].split("// <<< COACHING_PROFILE", 1)[0]
    assert "target_rate_kg_per_week: numberOrNull($('#profile-target-rate').value)" in block
    assert "goal_weight_kg: numberOrNull($('#profile-goal-weight').value)" in block
    assert "'#profile-target-rate', '#profile-goal-weight'," in block
    assert "setNumberValue('#profile-target-rate'" in block
    assert "setNumberValue('#profile-goal-weight'" in block
    # The profile editor remains the only PUT and gains no second write.
    assert block.count("method: 'PUT'") == 1
    for verb in ("POST", "PATCH", "DELETE"):
        assert verb not in block


def test_the_shell_advances_for_the_changed_assets():
    from shell_version import assert_hashed_assets_match_disk, shell_version, worker_text

    assert shell_version() == SHELL_VERSION
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in worker_text()
    assert_hashed_assets_match_disk(INDEX_DOCUMENT, where="index.html")
    assert_hashed_assets_match_disk(worker_text(), where="service-worker.js")
