"""Static/mobile privacy regressions for the Today readiness check-in."""
import re
import shutil
import subprocess

from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text()
INDEX_SCRIPT = (STATIC / "app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text()
SW = (STATIC / "service-worker.js").read_text()


def _block():
    return INDEX.split("// >>> READINESS", 1)[1].split("// <<< READINESS", 1)[0]


def _fn(signature: str) -> str:
    """One top-level function body from the readiness block, by signature."""
    block = _block()
    assert signature in block, signature
    return block.split(signature, 1)[1].split("\n    }", 1)[0]


def _card():
    matches = re.findall(r'<button\b[^>]*\bid="open-readiness"[^>]*>[\s\S]*?</button>', INDEX_DOCUMENT)
    assert len(matches) == 1
    card = matches[0]
    assert 'data-loop-row="checkin"' in card
    return card


def test_checkin_row_is_before_plan_coach_with_compact_sheet():
    assert INDEX.index('data-loop-row="checkin"') < INDEX.index('id="today-coach"')
    assert INDEX.index('data-loop-row="checkin"') < INDEX.index('id="today-plan"')
    assert 'id="readiness-sheet"' in INDEX
    assert 'id="readiness-form"' in INDEX
    assert 'id="open-readiness"' in INDEX and 'Check in' in INDEX
    assert '.readiness-sheet' in STYLES and 'max-width: 430px' in STYLES
    assert '--tap: 44px;' in STYLES


def test_success_acknowledgment_is_quiet_accessible_and_immediately_after_the_loop():
    rail_end = INDEX.index('</div>', INDEX.index('id="day-loop-rail"'))
    acknowledgment = INDEX.index('id="readiness-completion"')
    sheet = INDEX.index('id="readiness-sheet"')
    assert rail_end < acknowledgment < sheet
    region = INDEX[acknowledgment:sheet]
    assert 'role="status"' in region
    assert 'aria-live="polite"' in region
    assert 'hidden' in region
    assert 'Check-in saved for today.' in region
    assert 'aria-label="Dismiss check-in confirmation"' in region
    assert "$('#dismiss-readiness-completion').addEventListener('click'" in INDEX
    assert 'hideReadinessCompletion(true)' in INDEX


def test_completion_layout_resists_mobile_full_width_button_cascade():
    paragraph_rule = STYLES.split(".readiness-completion p", 1)[1].split("}", 1)[0]
    dismiss_match = re.search(r"\.readiness-completion-dismiss\s*\{([^}]*)\}", STYLES)
    assert dismiss_match
    dismiss_rule = dismiss_match.group(1)
    dismiss_declarations = {
        key.strip(): value.strip()
        for declaration in dismiss_rule.split(";")
        if ":" in declaration
        for key, value in [declaration.split(":", 1)]
    }

    assert "flex: 1 1 auto" in paragraph_rule
    assert "min-width: 0" in paragraph_rule
    assert dismiss_declarations["width"] == "var(--tap)"
    assert "flex: 0 0 auto" in dismiss_rule
    assert 'min-height: var(--tap)' in dismiss_rule
    assert 'min-width: var(--tap)' in dismiss_rule


def test_scale_fields_are_one_tap_accessible_groups_without_preselected_values():
    form = INDEX.split('id="readiness-form"', 1)[1].split('</form>', 1)[0]
    for field in ('sleep-quality', 'energy', 'soreness', 'hunger', 'stress', 'pain-status', 'pain-note', 'available-time', 'intent'):
        assert f'id="readiness-{field}"' in form
    for scale in ('sleep-quality', 'energy', 'soreness', 'hunger', 'stress'):
        group = form.split(f'id="readiness-{scale}"', 1)[1].split('</fieldset>', 1)[0]
        assert 'class="readiness-scale"' in group
        assert '<legend>' in group
        assert 'role="radiogroup"' not in group
        assert group.count('type="button"') == 5
        assert group.count('aria-pressed="false"') == 5
    assert 'Sleep quality: 1 poor, 5 great' in form
    assert 'Energy: 1 very low, 5 very high' in form
    assert 'Soreness: 1 none, 5 severe' in form
    assert 'Hunger: 1 not hungry, 5 extremely hungry' in form
    assert 'Stress: 1 very low, 5 very high' in form
    assert '.readiness-scale button' in STYLES and 'min-height: var(--tap)' in STYLES
    assert 'checked' not in form


def test_dialog_has_reload_review_control_and_accessible_modal_wiring():
    dialog = INDEX.split('id="readiness-sheet"', 1)[1].split('</div>\n        <div id="today-coach"', 1)[0]
    assert 'role="dialog"' in dialog and 'aria-modal="true"' in dialog
    assert 'id="reload-readiness"' in dialog
    block = _block()
    assert 'readinessDirty' in block
    assert 'readinessFormRevisionId' in block
    assert 'readinessFormRequestKey' in block
    assert 'handleReadinessDialogKeydown' in block
    assert "event.key === 'Escape'" in block
    assert "event.key !== 'Tab'" in block
    assert "const focusTarget = opener && opener.isConnected !== false && !openerIsHidden ? opener : $('#open-readiness');" in block
    assert "typeof focusTarget.focus === 'function'" in block and 'focusTarget.focus()' in block


def test_get_failure_is_unavailable_with_retry_not_false_absence():
    assert 'id="retry-readiness"' in INDEX
    block = _block()
    assert "Readiness unavailable." in block
    assert "$('#retry-readiness').classList.remove('hidden')" in block


def test_explicit_submit_only_no_localstorage_or_private_cache():
    block = _block()
    assert block.count("method: 'PUT'") == 1
    assert 'localStorage' not in block and 'sessionStorage' not in block
    assert "$('#readiness-form').addEventListener('submit'" in INDEX
    assert 'event.preventDefault();' in INDEX.split("$('#readiness-form').addEventListener('submit'", 1)[1].split('});', 1)[0]
    assert "url.pathname.startsWith('/api/')" in SW
    assert '/api/readiness' not in SW


def test_race_logout_privacy_and_escaping_guards_are_present():
    block = _block()
    assert 'const requestId = ++readinessRequestId;' in block
    assert 'requestId !== readinessRequestId || generation !== authViewGeneration' in block
    assert 'if (logoutPending)' in block
    assert 'clearReadiness();' in INDEX.split("$('#logout').addEventListener('click'", 1)[1].split('\n    });', 1)[0]
    clear = block.split('function clearReadiness()', 1)[1].split('\n    function', 1)[0]
    assert "'#readiness-pain-note'" in clear
    assert 'innerHTML' not in block
    assert 'textContent' in block


def test_today_loads_exact_visible_date_and_save_refreshes_advice():
    block = _block()
    assert "`/api/readiness?date=${encodeURIComponent(day)}`" in block
    assert 'loadReadiness(authViewGeneration)' in INDEX
    assert 'refreshCoachNoteForVisibleToday();' in block
    assert 'refreshTodayPlanForVisibleToday();' in block


def test_acknowledgment_only_follows_guarded_success_and_has_no_tracking_side_effects():
    block = _block()
    submit = _fn('async function submitReadiness()')
    ownership = _fn('function readinessOperationOwned(')
    success_guard = "if(!readinessOperationOwned(generation, body.date, lifecycleEpoch)) return;"
    assert 'epoch === readinessLifecycleEpoch' in ownership
    assert 'function showReadinessCompletion()' in block
    assert 'function hideReadinessCompletion(' in block
    assert success_guard in submit
    assert 'showReadinessCompletion();' in submit
    assert submit.index(success_guard) < submit.index('showReadinessCompletion();')
    assert submit.count('showReadinessCompletion();') == 1
    for forbidden in ('localStorage', 'sessionStorage', 'navigator.vibrate', 'setTimeout(', '/api/engagement'):
        assert forbidden not in block


def test_acknowledgment_clears_on_reset_date_change_and_before_each_save_attempt():
    assert 'hideReadinessCompletion();' in _fn('function clearReadiness()')
    load = _fn('async function loadReadiness(')
    date_change = load.split('if (readinessLoadedDate !== day)', 1)[1].split('}', 1)[0]
    assert 'hideReadinessCompletion();' in date_change
    submit = _fn('async function submitReadiness()')
    assert submit.index('hideReadinessCompletion();') < submit.index("await api('/api/readiness'")


def test_sheet_waits_for_exact_logical_date_and_visibility_refreshes_readiness():
    block = _block()
    assert 'readinessLoadedDate' in block
    assert 'async function openReadinessSheet' in block
    assert 'await loadReadiness(generation, day)' in block
    assert 'readinessLoadedDate !== day' in block
    visibility = INDEX.split("function handleAppVisibilityChange() {", 1)[1].split("\n    }", 1)[0]
    assert 'loadReadiness(authViewGeneration)' in visibility
    assert "document.addEventListener('visibilitychange', handleAppVisibilityChange);" in INDEX


def test_submit_rechecks_date_and_has_explicit_conflict_recovery():
    block = _block()
    submit = block.split('async function submitReadiness()', 1)[1]
    assert "$('#readiness-date').value !== localDateYmd()" in submit
    assert 'err.status === 409' in submit
    assert "$('#reload-readiness').classList.remove('hidden')" in submit
    assert 'await loadReadiness' in submit


def test_reset_clears_stale_message_and_rehides_pain_note():
    clear = _block().split('function clearReadiness()', 1)[1].split('\n    function', 1)[0]
    assert "setMessage('#readiness-message', '')" in clear
    assert "$('#readiness-pain-note-field').classList.add('hidden')" in clear


def test_card_states_the_pain_answer_without_the_private_note():
    # The Today Plan can pause training guidance because of this exact-date
    # answer, so the compact card must name the answer itself.
    card = _card()
    assert 'id="readiness-pain"' in card
    assert "readiness-pain-note" not in card
    assert INDEX.index('id="readiness-summary"') < INDEX.index('id="readiness-pain"')
    helper = _fn("function setReadinessPainLine(")
    assert "Pain reported" in helper
    assert "No pain reported" in helper
    assert "Pain not answered" in helper
    # Missing versus none: only an explicit "none" may read as no pain, and only
    # an explicit "present" as reported. Anything else stays unanswered.
    assert "=== 'none'" in helper and "=== 'present'" in helper
    assert "unanswered" in helper


def test_pain_line_renders_only_the_answer_and_never_the_note():
    for signature in ("function setReadinessPainLine(", "function renderReadiness("):
        body = _fn(signature)
        assert "pain_note" not in body, signature
        assert "innerHTML" not in body, signature
    assert "setReadinessPainLine(" in _fn("function renderReadiness(")
    # The note stays inside the check-in sheet's own textarea.
    note_readers = [
        line for line in _block().splitlines() if "pain_note" in line or "pain-note" in line
    ]
    assert note_readers
    for line in note_readers:
        assert "readiness-pain-note" in line or "readiness-pain-note-field" in line, line
        assert "readiness-summary" not in line and "#readiness-pain'" not in line


def test_pain_line_language_is_calm_and_non_diagnostic():
    lowered = _fn("function setReadinessPainLine(").lower()
    for word in (
        "severe", "mild", "moderate", "injur", "diagnos", "rehab", "physio", "clinician",
        "avoid", "should", "safe", "cleared", "risk", "skip", "rest today", "see a",
    ):
        assert word not in lowered, word


def test_pain_answer_never_survives_reset_date_change_or_unavailable_state():
    # A stale pain answer from another date, or from before a failed refresh,
    # would be a false statement about the visible day.
    assert "setReadinessPainLine(null, false)" in _fn("function clearReadiness()")
    assert _fn("function renderReadiness(").count("setReadinessPainLine(") == 2
    load = _fn("async function loadReadiness(")
    assert load.count("setReadinessPainLine(null, false)") == 2
    assert "Readiness unavailable." in load


def test_pain_line_is_readable_on_the_today_card_without_overflow():
    assert ".readiness-pain" in STYLES
    rule = STYLES.split(".readiness-pain", 1)[1].split("}", 1)[0]
    assert "var(--ink-3)" in rule
    assert "overflow-wrap: anywhere" in STYLES.split(".day-loop-note", 1)[1].split("}", 1)[0]
    assert '.readiness-pain[data-pain="present"]' in STYLES
    present_rule = STYLES.split('.readiness-pain[data-pain="present"]', 1)[1].split("}", 1)[0]
    assert "var(--ink)" in present_rule
    # The text column must stay shrinkable so a wrapped answer cannot widen the
    # card, and the card must gain no new control.
    card_rule = STYLES.split(".day-loop-row", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: minmax(0, 1fr) auto" in card_rule
    assert 'readiness-pain-note' not in _card()


def test_card_states_the_available_time_the_plan_quotes_back():
    # The Today Plan reads this exact-date answer and repeats the number in its
    # own copy ("fits your recorded N-minute window", and the zero-minute
    # training conflict). A card that omits it makes the plan cite a value the
    # user cannot see or check without reopening the sheet.
    render = _fn("function renderReadiness(")
    assert "available_time_minutes" in render
    assert "min available" in render


def test_zero_available_minutes_is_shown_rather_than_treated_as_absent():
    # 0 is falsy and is also the single most consequential answer here: it is
    # what triggers the plan's zero-minute training conflict. A truthiness test
    # would hide exactly the value the user most needs to confirm or correct.
    render = _fn("function renderReadiness(")
    time_lines = [line for line in render.splitlines() if "available_time_minutes" in line]
    assert time_lines
    for line in time_lines:
        assert "!= null" in line, line
    assert "if(r.available_time_minutes)" not in render.replace(" ", "")


def test_summary_reports_answers_without_interpreting_them():
    # The card states stored answers. It must not grade, score, or advise.
    render = _fn("function renderReadiness(").lower()
    for word in (
        "ready", "recovered", "deload", "should", "avoid", "risk", "poor", "good",
        "low readiness", "overtrain", "skip",
    ):
        assert word not in render, word


def test_pwa_is_coherent_v51():
    assert f'styles.css?v={SHELL_VERSION}' in INDEX
    assert f"personal-health-os-v{SHELL_VERSION}" in SW
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SW
    # Each superseded shell must be gone from both anchors, so an installed PWA
    # cannot keep serving a card that omitted the pain or available-time answer.
    for stale in ('v40', 'v41', 'v42', 'v43'):
        assert f'personal-health-os-{stale}' not in SW
    for stale in ('v=40', 'v=41', 'v=42', 'v=43'):
        assert stale not in SW and stale not in INDEX


def test_readiness_dom_harness_passes():
    node = shutil.which('node')
    assert node
    proc = subprocess.run(
        [node, str(ROOT / 'tests/assets/readiness_dom_check.mjs')],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert 'checks passed' in proc.stdout


def test_v78_to_v79_service_worker_upgrade_harness_passes():
    node = shutil.which('node')
    assert node, 'node runtime required for executable service-worker upgrade check'
    proc = subprocess.run(
        [node, str(ROOT / 'tests/assets/mobile_friction_v80_service_worker_upgrade_check.mjs')],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert 'old-v79 to new-v83 cold/offline service-worker upgrade passed' in proc.stdout
