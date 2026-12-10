"""Workout state-honesty regression tests (issue #41, #50 Release 1).

The Workouts tab must not present active-workout chrome before a workout is
explicitly started, must expose exactly one accessible "Manage templates"
disclosure whose tap target meets the 44px minimum, and must offer a saved
workout as an explicit Resume vs Discard choice on the clean idle screen rather
than silently reopening (and mis-timing) an old session. The grounded Coach's
Pre-workout target release changes inline app code and the stylesheet. Later
releases keep advancing the coupled shell; the current Today Plan shell is v46.
That forces
an installed PWA to cache the new root shell instead of retaining the prior
shell. These are static (string-level) assertions over the
shipped shell so the honest idle state cannot silently regress; behavioural
focus targeting is additionally covered by
tests/assets/today_focus_date_check.mjs and the Resume/Discard summary math by
tests/assets/today_snapshot_check.mjs.
"""

import re
import shutil
import subprocess

from pathlib import Path
from shell_version import shell_version

ROOT = Path(__file__).resolve().parents[1]
INDEX_DOCUMENT = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (ROOT / "app/static/styles.css").read_text(encoding="utf-8")
SERVICE_WORKER = (ROOT / "app/static/service-worker.js").read_text(encoding="utf-8")


def _topbar_block() -> str:
    """The active-workout topbar markup, up to the rail heading that follows it.

    S36 (declared): the strip moved from the top of the card to the top of the
    session rail, so it ends at the rail's "Session" heading now rather than
    at the workout head.
    """
    start = INDEX.index('class="strong-topbar')
    end = INDEX.index('<h3>Session</h3>', start)
    return INDEX[start:end]


def test_active_workout_topbar_starts_hidden():
    # The elapsed timer / Finish / Cancel chrome must be hidden until Start.
    assert '<div class="strong-topbar hidden">' in INDEX


def test_topbar_actually_contains_the_active_only_controls():
    """The active-session chrome, and the invariant that it is hidden when idle.

    Ledger slice 3 moves one thing: Finish & save is now the one action in the
    sticky session bar rather than the fourth stacked button in the session
    rail. What this test exists to guard is unchanged and still asserted
    below: every control that only makes sense during a live session is
    inside something the idle state hides. `.strong-topbar` carries `.hidden`
    until Start (test_active_workout_topbar_starts_hidden and
    test_set_workout_active_toggles_topbar_with_state), and the rest band
    carries its own `.hidden`, toggled by updateRestDisplay on
    `!workoutActive`.
    """
    block = _topbar_block()
    assert 'id="cancel-workout-top"' in block
    assert 'id="finish-workout"' in block
    # S36 (declared): the elapsed time is the session header's caption
    # ("24:18 elapsed · 2 of 12 sets", DESIGN-SPEC §3.3). The guard is the
    # same: it sits in a line that starts hidden and that syncWorkoutEditorMode
    # shows on exactly the strip's condition.
    head = INDEX.split('class="strong-workout-head"', 1)[1].split('</div>', 1)[0]
    meta = head.split('id="workout-session-meta"', 1)[1].split('</p>', 1)[0]
    assert 'class="session-meta hidden"' in meta
    assert 'id="workout-elapsed"' in meta
    assert ("$('#workout-session-meta')?.classList.toggle('hidden', !workoutActive || editing);"
            in INDEX)
    # S36: the rest band is part of the one dock -- inside the strip, beside
    # Finish -- and the strip is the session rail's first child, so the band
    # is still in the rail. It is hidden by default and updateRestDisplay
    # toggles that on `!workoutActive`.
    assert '<div class="rest-pill card rest ledger-hero hidden">' in INDEX
    assert 'class="rest-pill card rest ledger-hero hidden"' in block
    rail = INDEX.split('<aside id="workout-session-sheet"', 1)[1]
    assert 'class="rest-pill card rest ledger-hero hidden"' in rail.split('</aside>', 1)[0]
    assert rail.lstrip().split('>', 1)[1].lstrip().startswith('<div class="strong-topbar hidden">')
    assert "pill.classList.toggle('hidden', !workoutActive" in INDEX
    # The three remaining session actions keep their ids and their place
    # inside the form, so Save still submits it.
    form = INDEX.split('<form id="workout-form"', 1)[1].split('</form>', 1)[0]
    for control in ('id="save-workout"', 'id="save-workout-template"', 'id="cancel-workout"'):
        assert control in form, control


def test_set_workout_active_toggles_topbar_with_state():
    # Timer/Finish/Cancel appear only while a live session, not a historical
    # edit, is genuinely active.
    assert (
        "document.querySelector('.strong-topbar').classList.toggle('hidden', !workoutActive || editing);"
        in INDEX
    )


def test_idle_start_affordances_are_visible_by_default():
    # The idle path (pick a template, then Start) is the visible default; only
    # the active form/topbar are hidden until Start.
    assert '<section id="workout-start-panel" class="workout-start-panel">' in INDEX
    assert '<button id="start-workout"' in INDEX
    # Start panel is hidden precisely when the workout becomes active.
    assert "$('#workout-start-panel').classList.toggle('hidden', active);" in INDEX


def test_exactly_one_edit_template_affordance():
    # Previously both a head button (#template-menu) and the <details> summary
    # said "Manage templates". Collapse to the single disclosure affordance.
    assert INDEX.count("Manage templates") == 1
    assert "<summary>Manage templates</summary>" in INDEX
    assert 'class="template-editor-card"' in INDEX


def test_no_orphaned_template_menu_button_or_listener():
    assert 'id="template-menu"' not in INDEX
    assert "$('#template-menu')" not in INDEX


SHELL_VERSION = shell_version()


def _int_after(pattern: str, text: str) -> int:
    match = re.search(pattern, text)
    assert match, f"expected {pattern!r} to be present"
    return int(match.group(1))


def test_shell_cache_bumped_to_v52_coherently():
    # The historical worker cache stays v110; current delivery adds content identity.
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    # Delivery identity is independent of the preserved legacy cache generation.
    from test_delivery_identity_v110 import assert_content_digest_identity
    assert_content_digest_identity()
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    # Cache, HTML, and service worker must agree on the release version.
    cache_v = _int_after(r"personal-health-os-v(\d+)", SERVICE_WORKER)
    sw_css_v = _int_after(r"styles\.css\?v=(\d+)", SERVICE_WORKER)
    index_css_v = _int_after(r"styles\.css\?v=(\d+)", INDEX)
    assert cache_v == sw_css_v == index_css_v == SHELL_VERSION
    assert "v34" not in SERVICE_WORKER
    assert "v=34" not in SERVICE_WORKER
    assert "v=34" not in INDEX


def test_workout_number_fields_suppress_ios_native_keyboard_and_restore_viewport():
    # iOS can reserve a native-keyboard visual viewport for an editable focused
    # input even when inputmode="none". That lifts the fixed bottom nav into the
    # middle of the workout. The custom keypad owns numeric entry, so both cells
    # must be readonly while remaining focusable and linked to that keypad.
    weight = re.search(r'<input class="set-weight workout-number"[^>]+>', INDEX)
    reps = re.search(r'<input class="set-reps workout-number"[^>]+>', INDEX)
    assert weight and reps
    for field in (weight.group(0), reps.group(0)):
        assert 'inputmode="none"' in field
        assert " readonly" in field
        assert 'aria-controls="workout-keypad"' in field

    # Dismissing the custom keypad must also release focus so a previously
    # shrunken/stale iOS visual viewport can settle immediately.
    dismiss_block = INDEX[
        INDEX.index("function dismissWorkoutKeypad()"):
        INDEX.index("// <<< WORKOUT_VIEWPORT_LIFECYCLE_HELPERS")
    ]
    assert "activeWorkoutInput?.blur?.();" in dismiss_block
    assert dismiss_block.index("activeWorkoutInput?.blur?.();") < dismiss_block.index("activeWorkoutInput = null;")
    hide_block = INDEX[
        INDEX.index("function hideWorkoutKeypadIfOutside"):
        INDEX.index("// >>> WORKOUT_FOCUS_HELPERS")
    ]
    assert "dismissWorkoutKeypad();" in hide_block


def test_offline_shell_upgrade_contract_preserved():
    # The upgrade/offline mechanism the version bump relies on must stay intact:
    # (1) "/" (the app shell) is precached so the PWA still opens offline,
    assert "'/'," in SERVICE_WORKER
    assert "cache.addAll(APP_SHELL)" in SERVICE_WORKER
    # (2) activate evicts every cache whose key != CACHE_NAME, so a bumped
    #     version actually purges the stale shell instead of shadowing it,
    assert (
        "keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key))"
        in SERVICE_WORKER
    )
    # (3) fetch stays network-first with a cache fallback (fresh when online,
    #     still works offline) — behaviour unchanged by this slice,
    assert "fetch(request).catch(() => caches.match(request))" in SERVICE_WORKER
    # (4) private /api/ responses are never cached.
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER


def test_edit_template_is_single_accessible_native_disclosure():
    # The lone "Manage templates" trigger must be a native <details>/<summary>
    # disclosure — keyboard-operable and ARIA-exposed by the browser for free —
    # not a bespoke button needing manual a11y wiring.
    assert INDEX.count("<summary>Manage templates</summary>") == 1
    assert re.search(
        r'<details class="template-editor-card">\s*<summary>Manage templates</summary>',
        INDEX,
    ), "Manage templates must be the <summary> of the template-editor-card <details>"
    # No leftover non-native affordance (the removed #template-menu head button).
    assert 'id="template-menu"' not in INDEX


def _resolve_px(value: str) -> int:
    value = value.strip()
    var_match = re.fullmatch(r"var\((--[\w-]+)\)", value)
    if var_match:
        decl = re.search(rf"{re.escape(var_match.group(1))}:\s*(\d+)px", STYLES)
        assert decl, f"CSS variable {var_match.group(1)} must resolve to a px value"
        return int(decl.group(1))
    px_match = re.fullmatch(r"(\d+)px", value)
    assert px_match, f"unsupported min-height value: {value!r}"
    return int(px_match.group(1))


def test_edit_template_summary_meets_44px_tap_target():
    # With the duplicate head button gone, this disclosure is the sole way to
    # open the template editor, so its hit area must meet the 44px touch minimum
    # (regressed up from 32px). Resolve the actual value so a shrink is caught.
    rule = re.search(r"\.template-editor-card summary\s*\{([^}]*)\}", STYLES)
    assert rule, ".template-editor-card summary rule must exist"
    min_height = re.search(r"min-height:\s*([^;]+);", rule.group(1))
    assert min_height, "summary must declare an explicit min-height"
    assert _resolve_px(min_height.group(1)) >= 44
    # Floor the shared token the summary reuses (matches .all-stats-card summary).
    assert _resolve_px("var(--tap)") >= 44


def test_saved_draft_decision_precedes_network_and_guards_start():
    switch_block = INDEX[INDEX.index("function switchTab"):INDEX.index("function renderList")]
    prompt_pos = switch_block.index("maybePromptWorkoutResume();")
    load_pos = switch_block.index("loadWorkoutTabData();")
    assert prompt_pos < load_pos
    start_block = INDEX[INDEX.index("$('#start-workout').addEventListener"):INDEX.index("$('#resume-workout').addEventListener")]
    assert "if (maybePromptWorkoutResume())" in start_block
    assert "$('#resume-workout').focus()" in start_block
    prompt_block = INDEX[INDEX.index("function maybePromptWorkoutResume"):INDEX.index("function restoreWorkoutDraft")]
    assert "if (workoutActive) { hideWorkoutResumePrompt(); return false; }" in prompt_block


def test_resume_failure_preserves_draft_and_discard_is_verified():
    restore_block = INDEX[INDEX.index("function restoreWorkoutDraft"):INDEX.index("function workoutTemplateShapeFromSets")]
    assert "Array.isArray(draft.sets)" in restore_block
    assert "const grouped = new Map();" in restore_block
    assert "clearWorkoutDraft()" not in restore_block
    resume_block = INDEX[INDEX.index("$('#resume-workout').addEventListener"):INDEX.index("$('#discard-workout-draft').addEventListener")]
    assert "if (!restoreWorkoutDraft())" in resume_block
    assert "could not be restored" in resume_block
    discard_block = INDEX[INDEX.index("$('#discard-workout-draft').addEventListener"):INDEX.index("$('#template-builder').addEventListener")]
    # S42 re-point: the confirm is a template so a pending save can add its sentence.
    assert "window.confirm(`Discard this saved workout? The on-device draft will be deleted." in discard_block
    assert "if (!clearWorkoutDraft())" in discard_block
    assert "Nothing was discarded" in discard_block


def test_resume_prompt_is_labeled_and_blocks_unrelated_build_controls():
    assert 'role="region" aria-labelledby="workout-resume-heading"' in INDEX
    assert 'id="workout-resume-heading"' in INDEX
    assert "$('#template-strip').setAttribute('inert', '');" in INDEX
    assert "document.querySelector('.template-editor-card').setAttribute('inert', '');" in INDEX
    assert "$('#template-strip')?.removeAttribute('inert');" in INDEX


# >>> WORKOUT_KEYPAD_FIRST_KEY (issue #50 report-only UI audit follow-up)
#
# A prefilled kg/reps field already shows a full visual selection on focus
# (selectWorkoutInput), but the custom keypad's handleWorkoutKeypad always
# appended regardless, so replacing 100x10 with 90x8 cost a clear-then-retype.
# These tests assert the selection-aware replace state exists in source and
# that the executable harness proves the reduced tap path, not just claims it.


def test_workout_keypad_tracks_full_selection_state():
    assert "let workoutInputFullySelected = false;" in INDEX
    select_block = INDEX[INDEX.index("function selectWorkoutInput(input) {"):INDEX.index("function showWorkoutKeypad(input) {")]
    assert "workoutInputFullySelected = true;" in select_block


def test_workout_keypad_first_key_replaces_selected_value():
    keypad_block = INDEX[INDEX.index("function handleWorkoutKeypad(key) {"):INDEX.index("function updateExerciseNameInDom")]
    # Digits/decimal must consult the armed flag rather than unconditionally
    # appending to the stale value, and must disarm after the first key.
    assert "workoutInputFullySelected" in keypad_block
    assert "workoutInputFullySelected = false;" in keypad_block


def test_workout_keypad_backspace_clears_full_selection_then_deletes_chars():
    keypad_block = INDEX[INDEX.index("function handleWorkoutKeypad(key) {"):INDEX.index("function updateExerciseNameInDom")]
    backspace_block = keypad_block[keypad_block.index("if (key === 'backspace')"):]
    assert "workoutInputFullySelected" in backspace_block[:backspace_block.index("return;")]


def test_workout_keypad_plus_minus_are_not_reinterpreted_as_replacement_digits():
    keypad_block = INDEX[INDEX.index("function handleWorkoutKeypad(key) {"):INDEX.index("function updateExerciseNameInDom")]
    plus_pos = keypad_block.index("key === 'plus'")
    minus_pos = keypad_block.index("key === 'minus'")
    flag_pos = keypad_block.index("workoutInputFullySelected", keypad_block.index("if (key === 'backspace')"))
    # plus/minus must be handled (and return) before the replace/append branch
    # that reads the armed flag, so they can never be consumed as a digit.
    assert plus_pos < flag_pos
    assert minus_pos < flag_pos


def test_workout_keypad_first_key_replace_executable_dom_harness_passes():
    node = shutil.which("node")
    assert node, "node runtime required for the workout keypad first-key DOM harness"
    harness = Path(__file__).parent / "assets" / "workout_keypad_first_key_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=Path(__file__).parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Workout keypad first-key DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_workout_keypad_app_resume_viewport_harness_passes():
    node = shutil.which("node")
    assert node, "node runtime required for the workout keypad resume lifecycle harness"
    harness = Path(__file__).parent / "assets" / "workout_keypad_resume_viewport_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=Path(__file__).parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Workout keypad resume lifecycle harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
# <<< WORKOUT_KEYPAD_FIRST_KEY
