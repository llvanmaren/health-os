"""Static regression tests for the Today Plan card (issue #63).

Mirrors the Coach's note static test conventions in ``test_static_today.py``:
markup presence/hidden-by-default, escaping of server-provided text, no
invented device signals, race/privacy/live-region guards (stale response
discard + logout invalidation), mobile 44px/no-overflow primitives, and an
executable DOM harness proving the actual shipped JS.
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import shutil
import subprocess

from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")


def _plan_block():
    """The Today Plan render/load functions only (through the next declaration)."""
    return INDEX.split("function hideTodayPlan() {", 1)[1].split("    function currentWorkoutDraftIsResumable", 1)[0]


def test_today_plan_card_present_and_hidden_by_default():
    assert INDEX.count('id="today-plan"') == 1
    assert 'id="today-plan" class="today-plan today-plan-secondary hidden" role="region" aria-label="Also today" aria-live="polite" hidden' in INDEX
    # S3 promotes action[0] into Now; secondary plan evidence sits after the
    # hidden Coach anchor and before the read-only weekly strip.
    assert INDEX.index('id="today-coach"') < INDEX.index('id="today-plan"') < INDEX.index('id="weekly-today-strip"')
    assert ".today-plan {" in STYLES
    assert 'id="today-now"' in INDEX


def test_today_plan_consumes_read_only_plan_endpoint():
    assert "async function loadTodayPlan(contextDate, generation = authViewGeneration)" in INDEX
    assert "`/api/today/plan?date=${encodeURIComponent(contextDate)}`" in INDEX
    load = INDEX.split("async function loadStatus({ focusAfterRefresh = false, skipNutrition = false } = {}) {", 1)[1].split("\n    function ", 1)[0]
    assert "loadTodayPlan(contextDate, authViewGeneration);" in load
    # A plan-fetch failure hides the card; Today must never bounce to an error.
    assert "hideTodayPlan();" in load


def test_today_plan_never_persists_accept_edit_defer_reject_state():
    # This slice is strictly read-only presentation: no client-side write of
    # accept/edit/defer/reject decisions, and no mutating call from the plan.
    block = _plan_block()
    assert "localStorage" not in block
    assert "sessionStorage" not in block
    for verb in ("POST", "PUT", "PATCH", "DELETE"):
        assert verb not in block


def test_today_plan_caps_at_four_and_escapes_every_contract_field():
    block = _plan_block()
    assert "const list = Array.isArray(actions) ? actions.slice(0, 4) : [];" in block
    assert "escapeHtml(friendlyTodayText(item && item.action || ''))" in block
    assert "escapeHtml(friendlyTodayText(item && item.why || ''))" in block
    assert "escapeHtml(planFreshnessLabel(freshness))" in block
    assert "escapeHtml(confidence.level || 'unknown')" in block
    assert "escapeHtml(friendlyTodayText(confidence.reason || ''))" in block
    assert "escapeHtml(friendlyTodayText(item && item.tradeoff || ''))" in block
    assert "escapeHtml(friendlyTodayText(item && item.next_feedback || ''))" in block
    # Every action discloses its full contract: freshness, confidence,
    # tradeoff, and the next requested feedback question. The label is
    # honestly non-interactive — no feedback is persisted by this slice.
    assert "Freshness" in block and "Confidence" in block and "Trade-off" in block
    assert "Next check-in" in block
    assert "Tell the coach" not in block


def test_today_plan_hides_when_no_actions():
    block = _plan_block()
    assert "if (!list.length)" in block
    assert "todayPlanAdviceState = 'fallback';" in block
    assert "reconcileTodayAdvice();" in block


def test_today_plan_invents_no_device_signals():
    block = _plan_block()
    for invented in ("hrv", "strain", "sleep_score", "steps", "injury"):
        assert invented not in block.lower()


def test_today_plan_race_privacy_and_live_region_guards():
    block = _plan_block()
    assert "const requestId = ++planRequestId" in block
    assert "requestId !== planRequestId || generation !== authViewGeneration" in block
    assert "signature === renderedPlanSignature" in block
    show_login = INDEX.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    assert "hideTodayPlan();" in show_login and "planRequestId += 1" in show_login
    logout = INDEX.split("$('#logout').addEventListener('click', async () => {", 1)[1].split("\n    });", 1)[0]
    assert logout.index("hideTodayPlan();") < logout.index("await api('/api/auth/logout'")
    assert "planRequestId += 1;" in logout
    assert "refreshTodayPlanForVisibleToday();" in INDEX
    assert "document.addEventListener('visibilitychange', handleAppVisibilityChange);" in INDEX
    visibility_handler = INDEX.split("function handleAppVisibilityChange() {", 1)[1].split("\n    }", 1)[0]
    assert "refreshTodayPlanForVisibleToday();" in visibility_handler
    overview_switch = INDEX.split("if (targetId === 'overview-panel') {", 1)[1].split("\n      }", 1)[0]
    assert "refreshTodayPlanForVisibleToday();" in overview_switch
    assert "if (logoutPending) return;" in block
    assert "todayPlanAdviceState = 'pending';" in block
    assert "todayPlanAdviceState = 'shown';" in block
    assert "concealCoachNote();" in block


def test_today_plan_freshness_label_is_honest_about_signal_date():
    # "current" (see TRAINING_FRESH_DAYS in app/today_plan.py) covers a signal
    # from one day ago, not only today. The label must name the real date
    # instead of always claiming "from today".
    block = _plan_block()
    label_fn = block.split("function planFreshnessLabel(freshness) {", 1)[1].split("\n    }", 1)[0]
    assert "signalDate !== asOf" in label_fn
    assert "'Current — from today'" in label_fn
    assert "`Current — from ${friendlyDate(signalDate)}`" in label_fn


def test_today_plan_conceals_stale_plan_synchronously_before_refresh():
    # A date/visibility refresh must conceal the previously rendered plan
    # (hidden/class state) before the new request goes out, so a slow/hung
    # response can never leave yesterday's advice visible on screen. Unlike
    # hideTodayPlan(), this must NOT clear the markup/signature here — that
    # would defeat the same-signature optimization for an unchanged refresh
    # and force an unnecessary aria-live rewrite.
    block = _plan_block()
    load = block.split(
        "async function loadTodayPlan(contextDate, generation = authViewGeneration) {", 1
    )[1]
    pre_request = load.split("try {", 1)[0]
    assert "todayPlanAdviceState = 'pending';" in pre_request
    assert "concealTodayPlan();" in pre_request
    assert "concealCoachNote();" in pre_request
    assert pre_request.index("concealTodayPlan();") < pre_request.index("concealCoachNote();")
    # The full-clear hideTodayPlan() must only run on the failure path, not
    # synchronously before every request.
    assert "hideTodayPlan();" not in pre_request


def test_today_plan_conceal_preserves_markup_and_signature():
    # concealTodayPlan() must hide visually without discarding the markup or
    # renderedPlanSignature it preserves for the unchanged-refresh fast path;
    # only hideTodayPlan() (failure/logout/privacy paths) fully clears both.
    block = _plan_block()
    conceal = block.split("function concealTodayPlan() {", 1)[1].split("\n    }", 1)[0]
    assert "el.classList.add('hidden')" in conceal
    assert "el.setAttribute('hidden', '')" in conceal
    assert "innerHTML = ''" not in conceal
    assert "renderedPlanSignature = ''" not in conceal


def test_today_plan_unchanged_refresh_restores_shown_state():
    # A refresh that resolves with the exact same actions already concealed
    # (or on screen) must still transition todayPlanAdviceState back to
    # 'shown' instead of leaving it stuck on 'pending', and must reveal the
    # element without rewriting its innerHTML.
    block = _plan_block()
    render = block.split("function renderTodayPlan(actions) {", 1)[1].split(
        "\n    async function loadTodayPlan", 1
    )[0]
    early_return = render.split(
        "if (signature === renderedPlanSignature) {", 1
    )[1].split("}", 1)[0]
    assert "el.removeAttribute('hidden');" in early_return
    assert "el.classList.remove('hidden');" in early_return
    assert "todayPlanAdviceState = 'shown';" in early_return
    assert "el.innerHTML" not in early_return


def _cta_block():
    """The Today Plan CTA route handlers/allowlist/guard/wiring block only."""
    return INDEX.split("// >>> PLAN_ACTION_CTAS", 1)[1].split("// <<< PLAN_ACTION_CTAS", 1)[0]


def test_today_plan_cta_markup_uses_an_explicit_allowlist():
    # planActionMarkup only knows how to render a CTA for these four ids, via
    # a plain data map — never an interpolated/evaluated handler string.
    assert "const PLAN_ACTION_CTA_LABELS = Object.freeze({" in INDEX
    labels_block = INDEX.split("const PLAN_ACTION_CTA_LABELS = Object.freeze({", 1)[1].split("});", 1)[0]
    assert "nutrition_gap: 'Log food'," in labels_block
    assert "nutrition_conflict_caution: 'Log food'," in labels_block
    assert "training_gap: 'Choose workout'," in labels_block
    assert "weight_data_caution: 'Log weight'," in labels_block
    assert (
        '<button type="button" class="today-plan-cta" data-plan-action="${escapeHtml(actionId)}">'
        '${escapeHtml(ctaLabel)}</button>`' in INDEX
    )
    # No CTA markup renders for an id without a label — the ternary is the
    # only gate, so an unsupported id (e.g. a future action) is silently
    # skipped rather than guessed at.
    assert "const ctaMarkup = ctaLabel" in INDEX
    assert "? `<button type=\"button\" class=\"today-plan-cta\"" in INDEX
    assert "        : '';" in INDEX
    assert "onclick=" not in INDEX
    # The label lookup is gated by own-property membership so an id that
    # collides with an inherited Object.prototype member (constructor,
    # toString, __proto__, …) can never render a button off an inherited value.
    assert (
        "const ctaLabel = Object.hasOwn(PLAN_ACTION_CTA_LABELS, actionId) "
        "? PLAN_ACTION_CTA_LABELS[actionId] : undefined;" in INDEX
    )


def test_today_plan_cta_markup_block_is_isolated_for_the_dom_harness():
    assert "// >>> PLAN_ACTION_CTA_MARKUP" in INDEX
    assert "// <<< PLAN_ACTION_CTA_MARKUP" in INDEX
    markup_block = INDEX.split("// >>> PLAN_ACTION_CTA_MARKUP", 1)[1].split("// <<< PLAN_ACTION_CTA_MARKUP", 1)[0]
    assert "function planActionMarkup(item) {" in markup_block
    assert "const PLAN_ACTION_CTA_LABELS = Object.freeze({" in markup_block


def test_today_plan_cta_handler_map_matches_the_markup_allowlist_exactly():
    block = _cta_block()
    assert "const PLAN_ACTION_HANDLERS = Object.freeze({" in block
    handlers_block = block.split("const PLAN_ACTION_HANDLERS = Object.freeze({", 1)[1].split("});", 1)[0]
    assert "nutrition_gap: planActionLogFood," in handlers_block
    assert "nutrition_conflict_caution: planActionLogFood," in handlers_block
    assert "training_gap: planActionChooseWorkout," in handlers_block
    assert "weight_data_caution: planActionLogReweigh," in handlers_block
    # Exactly the same four ids as the markup label map — kept in sync.
    labels_block = INDEX.split("const PLAN_ACTION_CTA_LABELS = Object.freeze({", 1)[1].split("});", 1)[0]
    label_ids = {line.split(":", 1)[0].strip() for line in labels_block.strip().splitlines() if line.strip()}
    handler_ids = {line.split(":", 1)[0].strip() for line in handlers_block.strip().splitlines() if line.strip()}
    assert label_ids == handler_ids == {
        "nutrition_gap", "nutrition_conflict_caution", "training_gap", "weight_data_caution",
    }


def test_today_plan_cta_click_is_delegated_and_gated():
    block = _cta_block()
    # One delegated handler is attached to both the Now card and demoted plan
    # list, resolving the button via a fixed attribute selector, then an
    # explicit map lookup — never eval/Function.
    assert "function handleTodayPlanCta(event) {" in block
    assert "$('#today-now').addEventListener('click', handleTodayPlanCta);" in block
    assert "$('#today-plan').addEventListener('click', handleTodayPlanCta);" in block
    assert "event.target.closest('[data-plan-action]')" in block
    # Same own-property guard as the markup label lookup: an id that only
    # exists via inheritance (constructor, toString, __proto__, …) must
    # resolve to undefined here, never to an inherited Object.prototype value.
    assert "const actionId = button.dataset.planAction;" in block
    assert (
        "const handler = Object.hasOwn(PLAN_ACTION_HANDLERS, actionId) "
        "? PLAN_ACTION_HANDLERS[actionId] : undefined;" in block
    )
    assert "if (!handler) return;" in block
    assert "eval(" not in block and "new Function(" not in block
    # Logout and a superseded auth generation each veto a tap. The primary Now
    # CTA stays active even when there are no secondary plan items.
    guard = block.split("function todayPlanCtaAllowed() {", 1)[1].split("\n    }", 1)[0]
    assert "if (logoutPending) return false;" in guard
    assert "renderedPlanGeneration !== authViewGeneration" in guard
    assert "!todayPlanCtaAllowed()" in block


def test_today_plan_cta_generation_tracked_only_on_a_validated_render():
    # renderTodayPlan() only reaches this line after loadTodayPlan() already
    # checked generation === authViewGeneration, so it is safe to stamp here;
    # hideTodayPlan() (failure/logout/privacy paths) must clear it again so a
    # concealed-but-stale plan can never validate a later tap.
    assert "renderedPlanGeneration = authViewGeneration;" in INDEX
    hide = INDEX.split("function hideTodayPlan() {", 1)[1].split("\n    }", 1)[0]
    assert "renderedPlanGeneration = null;" in hide


def test_today_plan_cta_routes_reuse_existing_flows_without_mutation():
    block = _cta_block()
    log_food = block.split("function planActionLogFood(trigger) {", 1)[1].split("\n    }", 1)[0]
    assert "updateTodayActionLabels();" in log_food
    assert "setValue('#nutrition-date', localDateYmd());" in log_food
    assert "openFoodFinder('search', trigger || null);" in log_food
    choose_workout = block.split("async function planActionChooseWorkout() {", 1)[1].split("\n    }", 1)[0]
    assert "const ready = switchTab('workouts-panel');" in choose_workout
    assert "focusWorkoutEntryPoint();" in choose_workout
    assert "await ready.catch(() => null);" in choose_workout
    log_reweigh = block.split("function planActionLogReweigh() {", 1)[1].split("\n    }", 1)[0]
    assert "resetBodyMetricForm();" in log_reweigh
    log_reweigh = INDEX.split("function resetBodyMetricForm(", 1)[1].split("\n    }", 1)[0]
    assert "editingBodyMetricId = null;" in log_reweigh
    assert "setValue('#body-date', localDateYmd());" in log_reweigh
    assert "openBodyMetricEntry();" in log_reweigh
    assert "switchTab('trends-panel');" not in log_reweigh
    # Every field applyBodyToForm() can populate, plus its edit-status
    # message, must be reset — otherwise a re-weigh tap after opening an
    # existing body-metric edit would carry over stale weight/body-fat/
    # waist/notes/status into what must look like a fresh entry.
    assert "setNumberValue('#weight-kg', null);" in log_reweigh
    assert "setNumberValue('#body-fat-pct', null);" in log_reweigh
    assert "setNumberValue('#waist-cm', null);" in log_reweigh
    assert "setValue('#body-notes', '');" in log_reweigh
    assert "setMessage('#body-message', '');" in log_reweigh
    # None of the three routes ever call api() or a mutating HTTP verb.
    for handler_body in (log_food, choose_workout, log_reweigh):
        assert "api(" not in handler_body
        for verb in ("POST", "PUT", "PATCH", "DELETE"):
            assert verb not in handler_body


def test_today_plan_disclosure_has_a_visible_chevron_with_native_semantics():
    # display:flex on <summary> already drops the native marker in most
    # engines; the shipped rule must add its own accessible chevron cue that
    # flips with [open], while keeping the native <details>/<summary> element
    # (so keyboard Enter/Space toggling and default a11y semantics survive)
    # plus the 44px floor and a visible focus style.
    assert "<details class=\"today-plan-details\">" in INDEX
    assert "<summary>Why &amp; tradeoffs</summary>" in INDEX
    summary_rule = STYLES.split(".today-plan-details summary", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in summary_rule
    assert ".today-plan-details summary::after {" in STYLES
    chevron_rule = STYLES.split(".today-plan-details summary::after {", 1)[1].split("}", 1)[0]
    assert "transform: rotate(-45deg)" in chevron_rule
    assert ".today-plan-details[open] summary::after {" in STYLES
    open_rule = STYLES.split(".today-plan-details[open] summary::after {", 1)[1].split("}", 1)[0]
    assert "rotate(45deg)" in open_rule
    assert ".today-plan-details summary:focus-visible {" in STYLES
    focus_rule = STYLES.split(".today-plan-details summary:focus-visible {", 1)[1].split("}", 1)[0]
    assert "outline" in focus_rule


def test_today_plan_cta_button_meets_the_44px_tap_floor():
    assert ".today-plan-cta {" in STYLES
    cta_rule = STYLES.split(".today-plan-cta {", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in cta_rule


def test_today_plan_next_check_in_label_is_honest_and_non_persisting():
    # "Tell the coach" implied two-way feedback that was never sent anywhere;
    # this slice renames the label without adding any persistence.
    assert "<dt>Next check-in</dt>" in INDEX
    block = _plan_block()
    assert "localStorage" not in block and "sessionStorage" not in block


def test_today_plan_cta_executable_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for Today Plan CTA DOM harness")
    harness = Path(__file__).parent / "assets" / "today_plan_cta_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Today Plan CTA DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_today_plan_meets_mobile_touch_and_overflow_primitives():
    assert ".today-plan-details summary" in STYLES
    assert "min-height: var(--tap)" in STYLES.split(".today-plan-details summary", 1)[1].split("}", 1)[0]
    assert ".today-plan {" in STYLES and "min-width: 0" in STYLES.split(".today-plan {", 1)[1].split("}", 1)[0]
    assert ".today-plan-item {" in STYLES and "overflow-wrap" not in STYLES.split(".today-plan-item {", 1)[1].split("}", 1)[0]
    assert "overflow-wrap: anywhere" in STYLES.split(".today-plan-action {", 1)[1].split("}", 1)[0]
    assert "overflow-wrap: anywhere" in STYLES.split(".today-plan-why {", 1)[1].split("}", 1)[0]


def test_today_plan_shell_cache_matches_v51_release():
    assert_content_digest_identity()
    assert f"personal-health-os-v{SHELL_VERSION}" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER


def test_today_plan_executable_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for Today Plan DOM harness")
    harness = Path(__file__).parent / "assets" / "today_plan_dom_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Today Plan DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
