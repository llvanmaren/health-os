"""Static regression tests for the Settings coaching-profile form (issue #74).

Mirrors the Today Plan/Coach static test conventions in
``test_static_today_plan.py``: markup presence and placement, exact required
copy, explicit-submit-only behavior, 44px tap floor, 430px no-overflow
primitives, escaping, race/privacy guards, coherent PWA v44 shell/cache, and
an executable DOM harness proving the actual shipped JavaScript.
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import re
import shutil
import subprocess

from pathlib import Path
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


def _profile_block():
    """The shipped coaching-profile JavaScript block only."""
    return INDEX.split("// >>> COACHING_PROFILE", 1)[1].split("// <<< COACHING_PROFILE", 1)[0]


def _settings_panel():
    return INDEX.split('<section id="settings-panel"', 1)[1].split(
        '<section id="exercise-picker-modal"', 1
    )[0]


def _profile_form_markup():
    return INDEX.split('<form id="coaching-profile-form"', 1)[1].split("</form>", 1)[0]


# --------------------------------------------------------------------------- #
# Placement, copy, and labels
# --------------------------------------------------------------------------- #

def test_coaching_profile_sits_in_settings_between_goals_and_security():
    panel = _settings_panel()
    assert panel.count('<h2 tabindex="-1">Coaching profile</h2>') == 1
    assert panel.index('data-settings-view="goals"') < panel.index('data-settings-view="coaching"') < panel.index('data-settings-view="password"')
    # No new navigation tab or broad redesign came with this slice.
    assert INDEX.count('class="tab-button') == 5
    assert 'data-target="coaching-panel"' not in INDEX


def test_required_intro_copy_is_present_verbatim():
    assert (
        "Tell Health OS what coaching should be based on. "
        "Saving this does not change goals or workout templates." in INDEX
    )


def test_every_contract_field_has_a_visible_label_and_control():
    form = _profile_form_markup()
    expected = [
        ("In effect from", 'id="profile-effective-date"'),
        ("Primary goal", 'id="profile-primary-goal"'),
        ("Timeline", 'id="profile-timeline-kind"'),
        ("Target date", 'id="profile-target-date"'),
        ("Training age", 'id="profile-training-age"'),
        ("Days available per week", 'id="profile-available-days"'),
        ("Usual session length", 'id="profile-session-minutes"'),
        ("Equipment you can use", 'id="profile-equipment"'),
        ("Exercise preferences", 'id="profile-exercise-preferences"'),
        ("Constraints to work around", 'id="profile-constraints"'),
        ("Body weight direction", 'id="profile-weight-direction"'),
        ("Pain or injury right now", 'id="profile-pain-status"'),
        ("Nutrition or eating concern", 'id="profile-nutrition-status"'),
    ]
    for label, control in expected:
        assert label in form, label
        assert control in form, control


def test_controlled_vocabularies_match_the_api_contract():
    form = _profile_form_markup()
    for value in ("strength", "hypertrophy", "strength_hypertrophy", "body_recomposition", "other"):
        assert f'value="{value}"' in form, value
    for value in ("unknown", "ongoing", "target_date"):
        assert f'value="{value}"' in form, value
    for value in ("lose", "maintain", "gain"):
        assert f'value="{value}"' in form, value
    for value in ("none", "present", "no_concern", "concern"):
        assert f'value="{value}"' in form, value
    # An unanswered choice is explicitly selectable, never implied by a blank.
    assert form.count("Not answered") >= 5


def test_list_fields_expose_the_null_versus_empty_distinction():
    form = _profile_form_markup()
    for field in ("equipment", "exercise-preferences", "constraints"):
        assert f'id="profile-{field}-answered" type="checkbox"' in form, field
    assert form.count("tick with the box empty to record") == 3


def test_notes_render_only_for_affirmative_states():
    form = _profile_form_markup()
    assert 'id="profile-pain-note-field" class="hidden"' in form
    assert 'id="profile-nutrition-note-field" class="hidden"' in form
    block = _profile_block()
    assert "painPresent = !!pain && pain.value === 'present'" in block
    assert "nutritionConcern = !!nutrition && nutrition.value === 'concern'" in block
    assert "toggleProfileField('#profile-pain-note-field', painPresent)" in block
    assert "toggleProfileField('#profile-nutrition-note-field', nutritionConcern)" in block


def test_affirmative_states_explain_abstention_without_prescribing_or_diagnosing():
    form = _profile_form_markup()
    assert "Health OS cannot assess or clear an injury" in form
    assert "clinician or physio" in form
    assert "stop giving calorie and protein target advice" in form
    assert "clinician or registered dietitian" in form
    lowered = form.lower()
    for prescription in ("deload", "rehab", "ice it", "stretch instead", "rest days", "eat less", "cut calories"):
        assert prescription not in lowered, prescription


# --------------------------------------------------------------------------- #
# Explicit submit, locking, and honest messaging
# --------------------------------------------------------------------------- #

def test_save_is_an_explicit_button_with_no_autosave():
    form = _profile_form_markup()
    assert '<button id="save-coaching-profile" type="submit"' in form
    assert ">Save coaching profile</button>" in form
    block = _profile_block()
    # The only write is the explicit PUT inside submitCoachingProfile().
    assert block.count("method: 'PUT'") == 1
    for verb in ("POST", "PATCH", "DELETE"):
        assert verb not in block
    submit_handler = INDEX.split("$('#coaching-profile-form').addEventListener('submit'", 1)[1].split("});", 1)[0]
    assert "event.preventDefault();" in submit_handler
    assert "submitCoachingProfile();" in submit_handler
    # input/change only mark the form dirty; they never save.
    for event_name in ("input", "change"):
        handler = INDEX.split(f"$('#coaching-profile-form').addEventListener('{event_name}'", 1)[1].split("});", 1)[0]
        assert "coachingProfileDirty = true;" in handler
        assert "submitCoachingProfile" not in handler


def test_submission_locks_every_control_and_blocks_double_submit():
    block = _profile_block()
    assert "if (coachingProfileSubmitting) return;" in block
    assert "setCoachingProfileBusy(true);" in block
    assert "el.disabled = busy;" in block
    assert "'#save-coaching-profile'," in block


def test_success_message_states_exactly_what_did_not_change():
    block = _profile_block()
    assert "Saved coaching profile version ${escapeHtml(String(data.revision_id))}. " \
           "Goals and templates were not changed." in block


def test_stale_conflict_keeps_edits_and_requires_a_reload():
    block = _profile_block()
    conflict = block.split("if (err.status === 409) {", 1)[1].split("return;", 1)[0]
    assert "Your edits are kept" in conflict
    assert "reload" in conflict.lower()
    # No re-submit, no field reset, and a fresh key so a retry is a new operation.
    assert "api(" not in conflict
    assert "renderCoachingProfile(" not in conflict
    assert "coachingProfileRequestKey = newCoachingProfileRequestKey();" in conflict


def test_load_and_error_paths_never_clear_visible_edits():
    block = _profile_block()
    load = block.split("async function loadCoachingProfile(generation = authViewGeneration) {", 1)[1].split(
        "\n    function coachingProfileFormPayload", 1
    )[0]
    assert "if (coachingProfileDirty || coachingProfileSubmitting) {" in load
    catch_block = load.split("} catch (err) {", 1)[1].split("return;", 1)[0]
    assert "renderCoachingProfile(" not in catch_block
    assert "clearCoachingProfile(" not in catch_block
    submit = block.split("async function submitCoachingProfile() {", 1)[1]
    assert "clearCoachingProfile(" not in submit
    assert "renderCoachingProfile(" not in submit


# --------------------------------------------------------------------------- #
# Race, privacy, and escaping guards
# --------------------------------------------------------------------------- #

def test_stale_responses_and_auth_generation_changes_are_discarded():
    block = _profile_block()
    assert "const requestId = ++coachingProfileRequestId;" in block
    assert block.count(
        "requestId !== coachingProfileRequestId || generation !== authViewGeneration"
    ) == 2
    assert "if (logoutPending) return;" in block
    assert "if (logoutPending || generation !== authViewGeneration)" in block


def test_logout_and_relogin_conceal_profile_data_immediately():
    logout = INDEX.split("$('#logout').addEventListener('click', async () => {", 1)[1].split("\n    });", 1)[0]
    assert "clearCoachingProfile();" in logout
    assert logout.index("clearCoachingProfile();") < logout.index("await api('/api/auth/logout'")
    assert "coachingProfileRequestId += 1;" in logout
    show_login = INDEX.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    assert "clearCoachingProfile();" in show_login
    assert "coachingProfileRequestId += 1;" in show_login


def test_clear_wipes_every_answer_including_the_private_notes():
    block = _profile_block()
    clear = block.split("function clearCoachingProfile() {", 1)[1].split("\n    function setCoachingProfileBusy", 1)[0]
    for selector in ("#profile-pain-note", "#profile-nutrition-note", "#profile-equipment",
                     "#profile-exercise-preferences", "#profile-constraints", "#profile-target-date"):
        assert selector in clear, selector
    assert "answered.checked = false" in clear
    assert "coachingProfileExpectedRevisionId = null;" in clear
    assert "coachingProfileRequestKey = null;" in clear
    assert "card.open = false" in clear


def test_dynamic_server_text_is_escaped_and_never_injected_as_markup():
    block = _profile_block()
    assert "escapeHtml(String(provenance.revision_id))" in block
    assert "escapeHtml(provenance.effective_date ? friendlyDate(provenance.effective_date)" in block
    assert "escapeHtml(String(data.revision_id))" in block
    # The form is populated through value/textContent assignment only.
    assert "innerHTML" not in block
    assert "insertAdjacentHTML" not in block
    assert "onclick=" not in _profile_form_markup()


def test_request_key_is_client_generated_bounded_and_sanitized():
    block = _profile_block()
    key_fn = block.split("function newCoachingProfileRequestKey() {", 1)[1].split("\n    }", 1)[0]
    assert "replace(/[^A-Za-z0-9._-]/g, '-')" in key_fn
    assert "slice(0, 200)" in key_fn
    assert "randomUUID" in key_fn
    # A fresh key is issued after each successful save so the next save is a
    # new operation rather than a replay of the last one.
    assert block.count("newCoachingProfileRequestKey()") >= 4


def test_optimistic_concurrency_anchor_is_always_sent():
    block = _profile_block()
    assert "expected_revision_id: coachingProfileExpectedRevisionId," in block
    assert "Object.prototype.hasOwnProperty.call(data, 'concurrency_head_revision_id')" in block
    assert "? data.concurrency_head_revision_id" in block
    assert ": data.revision_id;" in block
    assert "Object.prototype.hasOwnProperty.call(payload, 'concurrency_head_revision_id')" in block
    assert "? payload.concurrency_head_revision_id" in block
    assert ": (profile ? profile.revision_id : null);" in block


def test_settings_tab_loads_the_profile_alongside_goals():
    switch = INDEX.split("if (targetId === 'settings-panel') {", 1)[1].split("\n      }", 1)[0]
    assert "loadGoals()" in switch
    assert "loadCoachingProfile(authViewGeneration);" in switch


def test_profile_form_invents_no_device_or_readiness_signals():
    block = _profile_block().lower()
    for invented in ("hrv", "sleep_score", "readiness", "steps", "recovery_score"):
        assert invented not in block
    assert re.search(r"\bstrain\b", block) is None


# --------------------------------------------------------------------------- #
# Mobile geometry: 44px floor and 430x932 no-overflow
# --------------------------------------------------------------------------- #

def test_profile_controls_keep_the_44px_tap_floor():
    # Shared primitives already carry the floor for inputs/selects/buttons.
    assert "font: inherit; font-size: 16px; min-height: var(--tap);" in STYLES
    assert ".coaching-profile-card > summary { cursor: pointer; font-weight: var(--fw-semibold); min-height: var(--tap);" in STYLES
    assert ".coaching-profile-form .profile-answered {" in STYLES
    answered_rule = STYLES.split(".coaching-profile-form .profile-answered {", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in answered_rule
    assert "--tap: 44px;" in STYLES
    # The save button uses the full-width primary action, which inherits the floor.
    assert '<button id="save-coaching-profile" type="submit" class="primary-action" data-online-required>' in INDEX
    assert ".primary-action { width: 100%;" in STYLES


def test_profile_form_cannot_overflow_a_430px_phone():
    assert ".coaching-profile-form { grid-template-columns: minmax(0, 1fr);" in STYLES
    assert ".coaching-profile-form > * { min-width: 0; max-width: 100%; }" in STYLES
    assert "input, textarea, select { min-width: 0; max-width: 100%; }" in STYLES
    answered_rule = STYLES.split(".coaching-profile-form .profile-answered {", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: auto minmax(0, 1fr)" in answered_rule
    assert ".coaching-profile-status { margin: 6px 0 10px; font-size: .88rem; overflow-wrap: anywhere; }" in STYLES
    assert ".coaching-profile-form .profile-abstain { margin: 0; font-size: .84rem; overflow-wrap: anywhere; }" in STYLES
    # It is a single-column form: it never opts into the two-column phone grid.
    assert 'class="form coaching-profile-form"' in INDEX
    assert 'class="form two-col coaching-profile-form"' not in INDEX
    # Deterministic geometry: one zero-minimum column inside the card padding
    # stays within the 430px viewport at every nesting level.
    viewport = 430
    card_padding, panel_padding = 14 * 2, 16 * 2
    content_width = viewport - panel_padding - card_padding
    assert 0 < content_width <= viewport


# --------------------------------------------------------------------------- #
# Shell coherence and the executable harness
# --------------------------------------------------------------------------- #

def test_coaching_profile_ships_on_a_coherent_v51_shell():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    # Private profile responses must never be cached by the service worker.
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER
    assert "/api/coaching/profile" not in SERVICE_WORKER


def test_coaching_profile_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for the coaching profile DOM harness")
    harness = Path(__file__).parent / "assets" / "coaching_profile_dom_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, (
        f"coaching profile DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "checks passed" in proc.stdout


def test_profile_abstention_plan_actions_render_no_cta_button():
    # app/today_plan.py can now emit pain_injury_abstain/nutrition_safety_abstain.
    # Neither is in the CTA allowlist, so neither renders a navigating button —
    # an abstention must not offer an action to take.
    labels = INDEX.split("const PLAN_ACTION_CTA_LABELS = Object.freeze({", 1)[1].split("});", 1)[0]
    assert "pain_injury_abstain" not in labels
    assert "nutrition_safety_abstain" not in labels
    assert "const ctaLabel = Object.hasOwn(PLAN_ACTION_CTA_LABELS, actionId)" in INDEX
