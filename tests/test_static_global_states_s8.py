"""Static regression tests for UI overhaul S8 — deliberate global states and
accessibility resilience (issue #41).

Covers, without any backend/schema/auth change:

* a global connectivity/recovery banner that is hidden when online/healthy,
  becomes honest when the browser reports offline, announces restored
  connectivity, never claims private data is available offline, and never
  calls any API (it only reacts to `online`/`offline` browser events);
* one coherent shared loading/empty/error/retry primitive (`.tab-state`)
  reused by Today, Nutrition, Workouts, Trends, and Settings, with every
  retry a real 44px button wired to the existing GET reload path;
* an explicit camera permission-denied state in the scanner flow that keeps
  manual barcode entry as the permanent fallback;
* focused Dynamic Type / larger-text resilience rules for the banner,
  primary navigation, day-loop rail, Trends captions, and sheet action rows;
* the coherent PWA shell advancing v55 -> v56.
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import re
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


def _region(start_marker, end_marker, text=INDEX):
    return text.split(start_marker, 1)[1].split(end_marker, 1)[0]


def _rule(selector, css=STYLES):
    idx = css.index(selector + " {")
    return css[idx : css.index("}", idx) + 1]


# --------------------------------------------------------------------------
# 1. Global connectivity/recovery banner
# --------------------------------------------------------------------------

def test_connectivity_banner_markup_lives_in_the_authenticated_shell():
    app_card = _region('<section id="app-card"', '<nav class="tab-nav"')
    assert 'id="connectivity-banner"' in app_card
    assert 'role="status"' in app_card


def test_connectivity_banner_js_reacts_only_to_browser_online_offline_events():
    block = _region("// >>> CONNECTIVITY_BANNER", "// <<< CONNECTIVITY_BANNER")
    assert "addEventListener('offline'" in block
    assert "addEventListener('online'" in block
    assert "navigator.onLine" in block
    # Never fetches/calls the API — purely reacts to the browser's own signal.
    assert "fetch(" not in block
    assert "api(" not in block
    assert "initConnectivityBanner();" in INDEX


def test_connectivity_banner_copy_never_implies_offline_data_access():
    block = _region("// >>> CONNECTIVITY_BANNER", "// <<< CONNECTIVITY_BANNER")
    # Only the executable code/strings matter here — explanatory `//` comment
    # lines are allowed to describe the *constraint* itself (e.g. "must never
    # claim private data is available offline") without tripping the check.
    code_only = "\n".join(line for line in block.splitlines() if not line.strip().startswith("//"))
    lowered = code_only.lower()
    for claim in ("cached data", "offline data", "saved offline", "available offline"):
        assert claim not in lowered


def test_connectivity_banner_restored_state_is_announced_then_auto_collapses():
    block = _region("// >>> CONNECTIVITY_BANNER", "// <<< CONNECTIVITY_BANNER")
    assert "setTimeout(" in block
    assert "setConnectivityBanner('')" in block


def test_connectivity_banner_collapses_honestly_without_clipping_at_larger_text():
    # A fixed max-height/overflow:hidden collapse can clip the banner text at
    # larger Dynamic-Type sizes, which would defeat the resilience this slice
    # is adding — and is a worse a11y signal than an honestly empty region.
    # The base rule must render at full, unclipped height whenever it has
    # content; it only collapses via :empty (matching .tab-state), which is
    # true both visually and in the accessibility tree: empty really is
    # nothing to announce, not a same-height-but-clipped illusion.
    rule = _rule(".connectivity-banner")
    assert "display: none" not in rule
    assert "overflow: hidden" not in rule
    assert "max-height" not in rule
    empty_rule = _rule(".connectivity-banner:empty")
    assert "display: none" in empty_rule


# --------------------------------------------------------------------------
# 2. Shared tab-level loading/empty/error/retry primitive
# --------------------------------------------------------------------------

def test_shared_tab_state_css_primitive_exists_with_a_real_tap_sized_retry():
    assert ".tab-state {" in STYLES
    assert ".tab-state-error {" in STYLES
    retry = _rule(".tab-state-retry")
    assert "min-height: var(--tap)" in retry


def test_shared_tab_state_js_helpers_exist():
    block = _region("// >>> TAB_STATE", "// <<< TAB_STATE")
    assert "function renderTabState(" in block
    assert "function clearTabState(" in block
    assert "role" in block
    assert "Promise.resolve(onRetry()).catch(() => null)" in block


def test_nutrition_diary_load_uses_shared_state_with_real_retry_to_the_existing_get():
    fn = _region("async function loadNutritionDiary() {", "\n    }\n")
    assert "renderTabState('#nutrition-diary-state'" in fn
    assert "'error'" in fn
    assert "retryId:" in fn
    assert "onRetry:" in fn
    assert "loadNutritionDiary()" in fn  # retry re-invokes the same GET path
    assert 'id="nutrition-diary-state"' in INDEX


def test_workout_tab_load_uses_shared_state_with_real_retry_to_the_existing_get():
    fn = _region("async function loadWorkoutTabData() {", "\n    }\n")
    assert "renderTabState('#workout-tab-state'" in fn
    assert "retryId:" in fn
    assert "loadWorkoutTabData()" in fn
    assert 'id="workout-tab-state"' in INDEX


def test_trends_history_load_uses_shared_state_with_real_retry_to_the_existing_get():
    fn = _region("async function loadHistory() {", "\n    // <<< TRENDS_HISTORY")
    assert "renderTabState('#trends-history-state'" in fn
    assert "retryId:" in fn
    assert "loadHistory()" in fn
    assert 'id="trends-history-state"' in INDEX


def test_settings_goals_load_uses_shared_state_with_real_retry_to_the_existing_get():
    fn = _region("async function loadGoals() {", "\n    }\n")
    assert "renderTabState('#settings-tab-state'" in fn
    assert "retryId:" in fn
    assert "loadGoals()" in fn
    assert 'id="settings-tab-state"' in INDEX


def test_tab_state_regions_placed_ahead_of_their_tab_content():
    nutrition = _region('<section id="nutrition-panel"', '<section id="trends-panel"')
    assert nutrition.index('id="nutrition-diary-state"') < nutrition.index('id="nutrition-diary"')
    workouts = _region('<section id="workouts-panel"', '<section id="nutrition-panel"')
    assert workouts.index('id="workout-tab-state"') < workouts.index('id="template-strip"')
    trends = _region('<section id="trends-panel"', '<section id="settings-panel"')
    assert trends.index('id="trends-history-state"') < trends.index('id="history-lists"')
    settings = _region('<section id="settings-panel"', '<section id="exercise-picker-modal"')
    assert settings.index('id="settings-tab-state"') < settings.index("<h2>Goals</h2>")


def test_trends_switch_tab_no_longer_dumps_a_dead_error_paragraph():
    switch_tab = _region("function switchTab(targetId) {", "function renderList")
    # The old dead-end raw error paragraph (no retry) must be gone from the
    # tab-entry path now that loadHistory() owns its own honest state.
    assert "historyLists.innerHTML = `<p class=\"error\">" not in switch_tab
    trends_switch = _region("if (targetId === 'trends-panel')", "if (targetId === 'workouts-panel')", switch_tab)
    assert "loadHistory().catch" in trends_switch


def test_history_clear_also_clears_the_trends_tab_state_on_logout():
    fn = _region("function clearHistoryData() {", "\n    }\n")
    assert "clearTabState('#trends-history-state')" in fn


def test_login_privacy_reset_clears_every_shared_tab_state():
    fn = _region("function showLogin(message = '') {", "\n    }\n")
    for selector in (
        "#nutrition-diary-state",
        "#workout-tab-state",
        "#settings-tab-state",
    ):
        assert f"clearTabState('{selector}')" in fn
    assert "renderNutritionDiary({ meals: {}, totals: {} })" in fn
    assert "renderGoals({})" in fn
    assert "workoutTemplates = []" in fn
    assert "renderTemplateChips()" in fn


def test_new_state_wrapped_private_loaders_have_latest_auth_logout_guards():
    nutrition = _region("async function loadNutritionDiary() {", "\n    }\n")
    goals = _region("async function loadGoals() {", "\n    }\n")
    templates = _region("async function loadWorkoutTemplates() {", "\n    }\n")
    for block, counter in (
        (nutrition, "nutritionDiaryRequestId"),
        (goals, "goalsRequestId"),
        (templates, "workoutTemplatesRequestId"),
    ):
        assert "if (logoutPending) return" in block
        assert f"++{counter}" in block
        assert "const generation = authViewGeneration" in block
        assert ("generation !== authViewGeneration" in block or "generation === authViewGeneration" in block)
        assert "logoutPending" in block


def test_private_content_is_concealed_before_current_loads_complete():
    nutrition = _region("async function loadNutritionDiary() {", "\n    }\n")
    goals = _region("async function loadGoals() {", "\n    }\n")
    templates = _region("async function loadWorkoutTemplates() {", "\n    }\n")
    assert "$('#nutrition-diary').innerHTML = ''" in nutrition
    assert "$('#nutrition-dashboard').innerHTML = ''" in nutrition
    assert "renderGoals({})" in goals
    assert "$('#template-strip').innerHTML = ''" in templates
    assert "$('#start-workout').disabled = true" in templates


def test_template_refresh_preserves_active_workout_comparison_context():
    templates = _region("async function loadWorkoutTemplates() {", "\n    }\n")
    assert "if (!workoutActive)" in templates
    assert "$('#template-strip').innerHTML = ''" in templates
    assert "workoutTemplates = []" not in templates
    assert "resetWorkoutTemplateLoadingGate()" in templates


def test_workout_state_ignores_trends_only_calendar_failure():
    history = _region("async function loadHistory() {", "\n    // <<< TRENDS_HISTORY")
    workout = _region("async function loadWorkoutTabData() {", "\n    }\n")
    assert "healthOsHistoryUnavailable" in history
    assert "healthOsCalendarUnavailable" in history
    assert "healthOsHistoryUnavailable" in workout
    assert "Couldn't load workout templates or history." not in workout


def test_trends_partial_failure_copy_names_the_failed_surface():
    fn = _region("async function loadHistory() {", "\n    // <<< TRENDS_HISTORY")
    assert "Recent logs are still available" in fn
    assert "Training calendar is still available" in fn


# --------------------------------------------------------------------------
# 3. Scanner camera permission-denied explicit state
# --------------------------------------------------------------------------

def test_scanner_permission_denied_markup_present_and_hidden_by_default():
    scan_mode = _region('id="finder-scan-mode"', 'id="finder-manual-mode"')
    assert 'id="scan-permission-denied"' in scan_mode
    match = re.search(r'<p id="scan-permission-denied" class="([^"]+)"', scan_mode)
    assert match, "scan-permission-denied must be a distinct element"
    classes = match.group(1).split()
    assert "hidden" in classes
    assert "tab-state" in classes
    # Manual entry remains the permanent fallback right alongside it.
    assert 'id="barcode-manual-form"' in scan_mode
    assert 'id="barcode-input"' in scan_mode
    assert "always works" not in scan_mode.lower()


def test_scanner_permission_denied_state_is_wired_distinctly_from_generic_errors():
    start_scanner = _region("function startScanner() {", "\n    function stopScanner")
    assert "reason === 'permission'" in start_scanner
    assert "'#scan-permission-denied'" in start_scanner


def test_scanner_permission_denied_state_resets_when_leaving_or_retrying_scan_mode():
    prepare = _region("function prepareScanMode() {", "\n    function startScanner")
    assert "'#scan-permission-denied'" in prepare


# --------------------------------------------------------------------------
# 4. Dynamic Type / larger-text resilience for the five named regions
# --------------------------------------------------------------------------

def test_connectivity_banner_resilient_to_larger_text():
    rule = _rule(".connectivity-banner")
    assert "overflow-wrap: anywhere" in rule


def test_primary_navigation_keeps_full_mobile_labels_and_reflows_when_needed():
    assert ".tab-label {" in STYLES
    rule = _rule(".tab-label")
    assert "white-space: nowrap" in rule
    assert "max-width: 100%" in rule
    assert ".tab-label-short" not in STYLES
    assert 'class="tab-label-short"' not in INDEX
    mobile = STYLES.split("@media (max-width: 680px) {", 1)[1].split("\n}", 1)[0]
    nav = mobile.split(".tab-nav {", 1)[1].split("}", 1)[0]
    # Ledger keeps the wrapping flex row: five equal cells while they fit,
    # and a second line when the owner's enlarged text makes them not fit,
    # which is what stops a label being truncated (v105).
    assert "display: flex" in nav and "flex-wrap: wrap" in nav
    assert "grid-template-columns: repeat(2" not in nav
    assert ".tab-button:last-child" not in mobile


def test_day_loop_rail_label_resilient_to_larger_text():
    rule = _rule(".day-loop-label")
    assert "overflow-wrap: anywhere" in rule


def test_trends_captions_resilient_to_larger_text():
    caption = _rule(".trend-caption")
    assert "overflow-wrap: anywhere" in caption
    legend_item = _rule(".calendar-legend-item")
    assert "overflow-wrap: anywhere" in legend_item


def test_sheet_action_rows_resilient_to_larger_text():
    rule = _rule(".sheet-close, .sheet-link")
    assert "overflow-wrap: anywhere" in rule


def test_food_mode_tabs_meet_the_44px_touch_floor():
    rule = _rule(".mode-tab")
    assert "min-height: var(--tap)" in rule


def test_mobile_nav_clearance_scales_with_larger_root_text():
    # S16 moved the repeated literal into --mobile-nav-height. The invariant is
    # unchanged and now has one definition: the clearance is a rem term (so it
    # grows with the root text size) plus the safe-area inset, never a fixed px.
    # Ledger retuned the numbers for the Ledger bar (a 24px icon over a
    # 1.3rem label line, three wrapped rows' worth of clearance plus 12px);
    # the rem term is what this test protects.
    nav_height = STYLES.split("--mobile-nav-height:", 1)[1].split(";", 1)[0]
    assert "1.3rem" in nav_height
    assert "env(safe-area-inset-bottom)" in nav_height
    mobile = STYLES.split("@media (max-width: 680px) {", 1)[1].split("\n}", 1)[0]
    shell = mobile.split(".shell {", 1)[1].split("}", 1)[0]
    assert "padding-bottom: calc(var(--mobile-nav-height) + 48px)" in shell
    assert "78px" not in shell
    tab_button = mobile.split(".tab-button {", 1)[1].split("}", 1)[0]
    assert "min-width: 0" in tab_button


def test_no_global_text_shrinking_or_overflow_hiding_introduced():
    # The resilience rules must wrap, not shrink font-size or hide overflow,
    # on any of the five newly touched selectors.
    for selector in (
        ".connectivity-banner",
        ".tab-label",
        ".day-loop-label",
        ".trend-caption",
        ".calendar-legend-item",
        ".sheet-close, .sheet-link",
    ):
        rule = _rule(selector)
        assert "overflow: hidden" not in rule


# --------------------------------------------------------------------------
# 5. Coherent PWA shell v55 -> v56
# --------------------------------------------------------------------------

def test_shell_advances_v55_to_v56_coherently():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "v=55" not in INDEX
    assert "v=55" not in SERVICE_WORKER
    assert "personal-health-os-v55" not in SERVICE_WORKER


def test_global_states_executable_harness_passes():
    node = shutil.which("node")
    assert node, "node runtime required for the S8 global-states harness"
    harness = Path(__file__).parent / "assets" / "global_states_s8_check.mjs"
    proc = subprocess.run(
        [node, str(harness)],
        cwd=STATIC.parent.parent,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # S21/B12 added the sixth: a tab state's copy is now formatted by the
    # shared friendly/offline formatter rather than printed raw.
    assert "6 checks passed" in proc.stdout


def test_state_wrapped_loader_race_harness_passes():
    node = shutil.which("node")
    assert node, "node runtime required for the S8 loader-race harness"
    harness = Path(__file__).parent / "assets" / "tab_loaders_s8_check.mjs"
    proc = subprocess.run(
        [node, str(harness)], cwd=STATIC.parent.parent,
        text=True, capture_output=True, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # S28/B14 added the eleventh and twelfth: a failed history read leaves no
    # "Loading this week…" placeholder, and a week already read survives it.
    assert "12 checks passed" in proc.stdout
