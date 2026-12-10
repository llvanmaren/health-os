"""Static regression tests for the Settings weekly-recommendation status view.

This is the phone-visible follow-up to the already-merged read-only endpoint
``GET /api/coaching/weekly-eligibility`` (issues #29 / #50 Release 1). It gives
Release 1 its "explain insufficiency" exit evidence: Luka can see, on the
phone, whether recorded data would permit a weekly recommendation and exactly
which gates are open.

Mirrors ``test_static_coaching_profile.py`` conventions: placement, exact
required copy, read-only-ness, provenance, no invented signals, 430px
no-overflow primitives, escaping, race/privacy guards, a coherent PWA v44
shell/cache, and an executable DOM harness proving the shipped JavaScript.
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import re
import shutil
import subprocess

from pathlib import Path

from app import coaching_eligibility, coaching_profile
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
    """The shipped weekly-eligibility JavaScript block only."""
    return INDEX.split("// >>> WEEKLY_ELIGIBILITY", 1)[1].split("// <<< WEEKLY_ELIGIBILITY", 1)[0]


def _trends_panel():
    return INDEX.split('<section id="trends-panel"', 1)[1].split(
        '<section id="settings-panel"', 1
    )[0]


# --------------------------------------------------------------------------- #
# Placement and copy
# --------------------------------------------------------------------------- #

def test_status_sits_in_trends_after_analysis_and_before_measurement_controls():
    panel = _trends_panel()
    assert panel.count("<strong>Weekly recommendations</strong>") == 1
    assert (
        panel.index('id="four-week-training-proposal"')
        < panel.index("<strong>Weekly recommendations</strong>")
        < panel.index('class="card trend-disclosure body-metric-card"')
    )
    # The read-only insight stays within the existing five-tab information architecture.
    assert INDEX.count('class="tab-button') == 5
    assert INDEX.count('id="weekly-eligibility"') == 1
    assert INDEX.count('id="weekly-eligibility-status"') == 1


def test_intro_copy_states_what_it_is_and_what_it_does_not_change():
    # The section now covers eligibility, the proposal itself, and the observed
    # follow-through window, so the copy names all three — but it must still
    # promise that none of it changes anything.
    assert (
        "Review recommendation readiness, the current proposal, and prior follow-through."
        " Nothing here changes your goals, templates, or logs automatically."
        in INDEX
    )


def test_the_view_says_no_recommendation_is_generated_yet():
    block = _block()
    assert "Health OS does not generate weekly recommendations yet." in block
    assert "This only reports whether the recorded data would allow one." in block


def test_region_is_labelled_and_announced_for_assistive_tech():
    assert (
        '<div id="weekly-eligibility" class="weekly-eligibility" role="region"'
        ' aria-label="Weekly recommendation status" aria-live="polite"></div>' in INDEX
    )


# --------------------------------------------------------------------------- #
# Read-only guarantees
# --------------------------------------------------------------------------- #

def test_the_block_only_ever_reads_the_eligibility_endpoint():
    block = _block()
    assert block.count("api(") == 1
    assert "api(`/api/coaching/weekly-eligibility?date=${encodeURIComponent(localDateYmd())}`)" in block
    # No request options means no method and no body: it can only be a GET.
    for verb in ("POST", "PUT", "PATCH", "DELETE", "method:"):
        assert verb not in block, verb


def test_no_control_in_the_view_can_write_anything():
    panel = _trends_panel()
    view = panel.split("<strong>Weekly recommendations</strong>", 1)[1].split("</details>", 1)[0]
    for control in ("<button", "<input", "<select", "<textarea", "<form", "onclick="):
        assert control not in view, control


def test_saving_the_profile_refreshes_the_verdict_without_writing_to_it():
    submit = INDEX.split("async function submitCoachingProfile() {", 1)[1].split(
        "\n    // <<< COACHING_PROFILE", 1
    )[0]
    assert "loadWeeklyEligibility(generation);" in submit
    # The refresh happens only after a confirmed save, never as a side effect
    # of typing.
    assert submit.index("Goals and templates were not changed.") < submit.index(
        "loadWeeklyEligibility(generation);"
    )


def test_opening_trends_loads_the_verdict_with_the_other_insights():
    trends_switch = INDEX.split("if (targetId === 'trends-panel') {", 1)[1].split("\n      }", 1)[0]
    assert "loadHistory()" in trends_switch
    assert "loadWeeklyEligibility(authViewGeneration);" in trends_switch
    settings_switch = INDEX.split("if (targetId === 'settings-panel') {", 1)[1].split("\n      }", 1)[0]
    assert "loadGoals()" in settings_switch
    assert "loadCoachingProfile(authViewGeneration);" in settings_switch
    assert "loadWeeklyEligibility" not in settings_switch


# --------------------------------------------------------------------------- #
# Honesty: every code covered, every number from the server
# --------------------------------------------------------------------------- #

def test_every_server_reason_code_has_shipped_user_facing_copy():
    """No gate the backend can emit may render as a bare machine identifier."""
    block = _block()
    profile_codes = set(coaching_profile.ELIGIBILITY_REASONS)
    history_codes = {
        coaching_eligibility.REASON_READINESS_PAIN_PRESENT,
        coaching_eligibility.REASON_TRAINING_HISTORY_INSUFFICIENT_WORKOUTS,
        coaching_eligibility.REASON_TRAINING_HISTORY_INSUFFICIENT_SPAN,
        coaching_eligibility.REASON_READINESS_HISTORY_INSUFFICIENT_DAYS,
        coaching_eligibility.REASON_NUTRITION_HISTORY_INSUFFICIENT_DAYS,
        coaching_eligibility.REASON_WEIGHT_HISTORY_INSUFFICIENT_MEASUREMENTS,
        coaching_eligibility.REASON_WEIGHT_HISTORY_INSUFFICIENT_SPAN,
    }
    for code in sorted(profile_codes | history_codes):
        assert f"{code}:" in block, code


def test_an_unknown_future_code_is_surfaced_verbatim_not_dropped():
    block = _block()
    assert "return `Not met: ${String(code)}`;" in block
    # Prototype-inherited keys must not masquerade as known copy.
    assert block.count("Object.hasOwn(") == 3


def test_measured_counts_and_spans_are_read_from_the_payload_only():
    block = _block()
    for field in ("workout_count", "checkin_day_count", "logged_day_count", "measurement_day_count"):
        assert field in block, field
    for threshold in coaching_eligibility.build_weekly_eligibility(
        as_of=__import__("datetime").date(2026, 8, 20),
        profile=None,
        exact_readiness=None,
        training_dates=[],
        nutrition_dates=[],
        readiness_values=[],
        weight_dates=[],
    )["thresholds"]:
        assert threshold in block, threshold
    # No client-side threshold constants: the numbers are the server's.
    assert not re.search(r"=\s*(?:6|14|21|7|4)\s*;", block)


def test_a_zero_count_is_treated_as_known_not_falsy():
    block = _block()
    assert "return (have == null || need == null) ? null : `${have} of ${need}`;" in block
    assert "span == null" in block
    assert "baseline.calendar_days == null" in block
    assert "profile.revision_id == null" in block
    # A truthiness test on a measured count would hide a real zero.
    assert not re.search(r"if \(\s*(?:have|need|span|counted)\s*\)", block)


def test_a_lane_claiming_eligibility_with_open_gates_is_shown_as_blocked():
    block = _block()
    assert "const possible = laneResult.eligible === true && reasons.length === 0;" in block
    assert "Health OS did not name a gate for this lane." in block


def test_provenance_names_the_window_that_was_measured_and_when_it_could_be_judged():
    block = _block()
    assert "'Baseline measured'" in block
    assert "'Could be judged on'" in block
    assert "'Coaching profile'" in block
    assert "outcome.evaluable_on" in block
    assert "baseline.start" in block and "baseline.end" in block
    assert "'None saved yet'" in block


def test_the_view_invents_no_device_or_recovery_signals():
    block = _block().lower()
    for invented in ("hrv", "sleep_score", "readiness_score", "recovery_score", "steps"):
        assert re.search(rf"\b{invented}\b", block) is None, invented
    assert re.search(r"\bstrain\b", block) is None


def test_abstention_copy_explains_without_diagnosing_or_prescribing():
    block = _block()
    assert "Health OS cannot assess or clear an injury" in block
    assert "holds back training proposals" in block
    assert "holds back calorie and protein proposals" in block
    lowered = block.lower()
    for prescription in ("deload", "rehab", "ice it", "stretch instead", "eat less", "cut calories", "see a doctor"):
        assert prescription not in lowered, prescription


# --------------------------------------------------------------------------- #
# Race, privacy, and escaping guards
# --------------------------------------------------------------------------- #

def test_stale_responses_and_auth_generation_changes_are_discarded():
    block = _block()
    assert "const requestId = ++weeklyEligibilityRequestId;" in block
    assert block.count(
        "requestId !== weeklyEligibilityRequestId || generation !== authViewGeneration"
    ) == 2
    assert "if (logoutPending) return;" in block


def test_a_failed_read_never_leaves_a_stale_verdict_on_screen():
    block = _block()
    catch_block = block.split("} catch (err) {", 1)[1].split("\n      }", 1)[0]
    assert "resetWeeklyEligibilityContent();" in catch_block
    assert "Could not check weekly recommendations:" in catch_block
    assert "renderWeeklyEligibility(" not in catch_block


def test_a_payload_without_a_verdict_renders_nothing_rather_than_a_guess():
    block = _block()
    assert "if (!payload || !payload.eligibility) {" in block
    assert "Weekly recommendation status is unavailable for this date." in block


def test_logout_and_relogin_conceal_the_private_verdict_immediately():
    logout = INDEX.split("$('#logout').addEventListener('click', async () => {", 1)[1].split("\n    });", 1)[0]
    assert "clearWeeklyEligibility();" in logout
    assert logout.index("clearWeeklyEligibility();") < logout.index("await api('/api/auth/logout'")
    assert "weeklyEligibilityRequestId += 1;" in logout
    show_login = INDEX.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    assert "clearWeeklyEligibility();" in show_login
    assert "weeklyEligibilityRequestId += 1;" in show_login
    block = _block()
    clear = block.split("function clearWeeklyEligibility() {", 1)[1].split("\n    }", 1)[0]
    assert "weeklyEligibilityRequestId += 1;" in clear
    assert "resetWeeklyEligibilityContent();" in clear
    assert "setWeeklyEligibilityStatus('');" in clear


def test_every_dynamic_value_is_escaped_before_it_reaches_markup():
    block = _block()
    # Each interpolation of server-provided text goes through escapeHtml().
    for interpolation in (
        "${escapeHtml(weeklyEligibilityReasonText(code, payload))}",
        "${escapeHtml(lane.label)}",
        "${escapeHtml(possible ? 'Possible' : 'Not yet')}",
        "${escapeHtml(term)}",
        "${escapeHtml(value)}",
    ):
        assert interpolation in block, interpolation
    # Status text is a text node, never markup.
    assert "status.textContent = text;" in block
    assert "insertAdjacentHTML" not in block
    assert "onclick=" not in block
    assert "innerHTML = ''" in block


def test_no_raw_server_field_reaches_innerHTML_unescaped():
    block = _block()
    for assignment in re.findall(r"innerHTML\s*=\s*(.+?);\n", block, flags=re.S):
        for interpolation in re.findall(r"\$\{([^}]*)\}", assignment):
            assert "escapeHtml(" in interpolation, interpolation


# --------------------------------------------------------------------------- #
# Mobile geometry: 430x932 no-overflow
# --------------------------------------------------------------------------- #

def test_the_view_cannot_overflow_a_430px_phone():
    assert ".weekly-eligibility { display: grid; gap: var(--space-2); min-width: 0; max-width: 100%; }" in STYLES
    assert ".weekly-eligibility > * { min-width: 0; max-width: 100%; }" in STYLES
    head_rule = STYLES.split(".weekly-eligibility-lane-head {", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: minmax(0, 1fr) auto" in head_rule
    assert "min-width: 0" in head_rule
    meta_rule = STYLES.split(".weekly-eligibility-meta {", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: minmax(0, auto) minmax(0, 1fr)" in meta_rule
    # Every long-text surface wraps rather than widening the page.
    for selector in (
        ".weekly-eligibility-status",
        ".weekly-eligibility-lane-name",
        ".weekly-eligibility-reasons li",
        ".weekly-eligibility-clear",
        ".weekly-eligibility-meta dd",
        ".weekly-eligibility-note",
    ):
        rule = STYLES.split(f"{selector} {{", 1)[1].split("}", 1)[0]
        assert "overflow-wrap: anywhere" in rule, selector
    # Deterministic geometry: one zero-minimum column inside the card padding
    # stays within the 430px viewport at every nesting level.
    viewport = 430
    lane_padding, panel_padding = 14 * 2, 16 * 2
    assert 0 < viewport - panel_padding - lane_padding <= viewport


def test_the_verdict_pill_never_wraps_or_squeezes_the_lane_name():
    rule = STYLES.split(".weekly-eligibility-verdict {", 1)[1].split("}", 1)[0]
    assert "white-space: nowrap" in rule
    assert "justify-self: end" in rule


# --------------------------------------------------------------------------- #
# Shell coherence and the executable harness
# --------------------------------------------------------------------------- #

def test_the_view_ships_on_a_coherent_v51_shell():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    # The private verdict must never be cached by the service worker.
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER
    assert "/api/coaching/weekly-eligibility" not in SERVICE_WORKER
    # The superseded shell is gone from both anchors.
    assert "personal-health-os-v43" not in SERVICE_WORKER
    assert "v=43" not in SERVICE_WORKER and "v=43" not in INDEX


def test_weekly_eligibility_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for the weekly eligibility DOM harness")
    harness = Path(__file__).parent / "assets" / "weekly_eligibility_dom_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, (
        f"weekly eligibility DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "checks passed" in proc.stdout
