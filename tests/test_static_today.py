"""Static regression tests for the first Today command-center slice."""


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
INDEX_PRIMITIVES = (STATIC / "shared-primitives.js").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_PRIMITIVES + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")


def test_overview_is_presented_as_today_without_renaming_internal_panel():
    assert 'data-target="overview-panel" aria-label="Today" aria-current="page"' in INDEX
    assert '<span class="tab-label" aria-hidden="true">Today</span>' in INDEX
    assert 'id="overview-panel"' in INDEX
    assert INDEX.count('id="today-log-food"') == 1
    assert INDEX.count('id="today-start-workout"') == 1


def test_s3_today_command_center_regions_replace_shortcut_stack():
    overview = _region('id="overview-panel"', '<section id="workouts-panel"')
    assert 'data-s3-loaded="today-command-center"' in overview
    for marker in (
        'id="today-now"',
        'id="day-loop-rail"',
        'id="weekly-today-strip"',
        'class="all-stats-card"',
    ):
        assert marker in overview
    assert overview.index('id="today-now"') < overview.index('id="day-loop-rail"')
    assert overview.index('id="day-loop-rail"') < overview.index('id="weekly-today-strip"')
    assert overview.index('id="weekly-today-strip"') < overview.index('class="all-stats-card"')
    assert 'class="today-actions"' not in overview
    assert 'class="today-action"' not in overview
    assert 'class="readiness-card"' not in overview


def test_s3_day_loop_has_four_operational_rows_and_existing_entry_points():
    rail = _region('id="day-loop-rail"', '</div>\n\n        <section id="weekly-today-strip"')
    for label in ("Check-in", "Workout", "Weight"):
        assert label in rail
    for row_id in ('id="open-readiness"', 'id="today-start-workout"', 'id="today-log-weigh"'):
        assert rail.count(row_id) == 1
    assert 'aria-label="Today activities"' in rail
    assert 'data-loop-row="checkin"' in rail
    # S37 (spec §3.1): the Food row became the Nutrition group's "Log food"
    # button; it keeps its id, its row identity and its finder.
    nutrition = _region('class="today-nutrition-card', 'class="today-meals-card')
    assert nutrition.count('id="today-log-food"') == 1
    assert 'data-loop-row="food"' in nutrition and ">Food</span>" in nutrition
    assert 'data-loop-row="train"' in rail
    assert 'data-loop-row="weigh"' in rail


def test_s3_now_card_has_one_primary_cta_and_plan_list_is_demoted():
    assert 'id="today-now"' in INDEX
    assert 'id="today-now-cta"' in INDEX
    assert 'data-now-primary="true"' in INDEX
    assert "const nowAction = list[0]" in INDEX
    assert "const remaining = list.slice(1, 4)" in INDEX
    assert "todayPlanAdviceState = 'shown'" in INDEX
    assert 'aria-label="Next action"' in INDEX
    assert 'id="today-plan" class="today-plan today-plan-secondary hidden"' in INDEX


def test_s3_weekly_strip_is_today_get_only_and_read_only():
    overview = _region('id="overview-panel"', '<section id="workouts-panel"')
    assert 'id="weekly-today-strip"' in overview
    block = INDEX.split("// >>> TODAY_WEEKLY_STRIP", 1)[1].split("// <<< TODAY_WEEKLY_STRIP", 1)[0]
    assert "/api/coaching/weekly-recommendation?date=" in block
    assert "method: 'POST'" not in block
    assert "method: 'PUT'" not in block
    assert "loadTodayWeeklyStrip(contextDate, authViewGeneration);" in INDEX
    assert "clearTodayWeeklyStrip();" in INDEX
    assert "state === 'abstained'" in block
    assert "Weekly decision needed" in block
    assert "Weekly follow-up in progress" in block
    assert "Weekly coaching needs more context" in block
    assert "Settings shows what is missing" in block


def test_s3_now_empty_plan_fallback_is_one_safe_readiness_cta():
    block = INDEX.split("// >>> PLAN_ACTION_CTA_MARKUP", 1)[1].split("// <<< PLAN_ACTION_CTAS", 1)[0]
    assert "function renderNowCardFallback(context)" in block
    assert "Optional" in block
    assert "How are you feeling today?" in block
    assert "Check in" in block
    assert 'data-now-fallback="${task}"' in block
    assert "task === 'readiness' ? 'Check in'" in block
    assert "openReadinessSheet" in block
    assert "renderedNowFallbackGeneration" in INDEX
    fallback = block.split("function renderNowCardFallback(context)", 1)[1].split("\n    }", 1)[0]
    assert "Clear" not in fallback
    assert "Day clear" not in fallback
    assert "data-plan-action" not in fallback
    assert 'data-now-primary="true"' in fallback


def test_s3_command_center_mobile_density_styles_are_present():
    for selector in (
        ".today-command-center",
        ".today-now",
        ".day-loop-rail",
        ".day-loop-row",
        ".weekly-today-strip",
    ):
        assert selector in STYLES
    assert "min-height: var(--tap)" in STYLES.split(".day-loop-row", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: minmax(0, 1fr) auto" in STYLES.split(".day-loop-row", 1)[1].split("}", 1)[0]
    assert "padding-bottom: calc(var(--mobile-nav-height) + 48px)" in STYLES


def test_dated_food_action_gets_its_own_row_at_phone_width():
    """A long date must not squeeze food totals into one-character columns."""
    mobile = STYLES.split('@media (max-width: 430px) {\n  .day-loop-rail', 1)[1].split('  .strong-table-head', 1)[0]
    food = mobile.split('.day-loop-action-button[data-loop-row="food"] {', 1)[1].split("}", 1)[0]
    assert 'grid-template-areas: "step copy" "action action"' in food
    action = mobile.split('.day-loop-action-button[data-loop-row="food"] .day-loop-action {', 1)[1].split("}", 1)[0]
    assert "justify-self: stretch" in action


def test_today_actions_reuse_existing_food_and_workout_flows():
    assert "openFoodFinder('search', $('#today-log-food'), meal)" in INDEX
    assert "const ready = switchTab('workouts-panel')" in INDEX
    assert "await ready.catch(() => null)" in INDEX
    assert "focusWorkoutEntryPoint()" in INDEX
    # No duplicate Today food/workout form or direct mutation endpoint was introduced.
    today_markup = INDEX.split('data-s3-loaded="today-command-center"', 1)[1].split('<div id="readiness-sheet"', 1)[0]
    # The readiness form is the intentional issue-#26 check-in; no duplicate
    # food/workout mutation form was introduced.
    assert today_markup.count("<form") == 0
    assert "/api/" not in today_markup


def test_today_status_uses_existing_status_payload_only():
    assert "function renderTodayStatus(data)" in INDEX
    assert "renderTodayStatus(data);" in INDEX
    assert "`/api/status?date=${encodeURIComponent(contextDate)}`" in INDEX
    assert "data.nutrition" in INDEX
    assert "data.trends" in INDEX and "workouts_7d" in INDEX
    # Word-bounded so the coaching-profile "constraints" field (issue #74)
    # cannot mask a genuinely invented "strain" signal, or vice versa.
    for invented in ("hrv", "strain", "sleep_score", "readiness_score"):
        assert re.search(rf"\b{invented}\b", INDEX.lower()) is None, invented


def test_tab_semantics_and_focus_restoration_are_wired():
    assert "button.setAttribute('aria-current', 'page')" in INDEX
    assert "button.removeAttribute('aria-current')" in INDEX
    assert "class FoodCaptureFocusManager" in INDEX
    assert "foodCaptureFocus.openFinder(opener)" in INDEX
    assert "foodCaptureFocus.transitionToReview" in INDEX
    assert "focusFoodReviewDialog()" in INDEX
    assert "if (opener) opener.focus();" in INDEX
    assert 'class="day-loop-action list-row-value"' in INDEX


def test_today_date_and_focus_regression_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for Today date/focus harness")
    harness = Path(__file__).parent / "assets" / "today_focus_date_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Today date/focus harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_today_weekly_strip_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for Today weekly strip harness")
    harness = Path(__file__).parent / "assets" / "today_weekly_strip_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Today weekly strip harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_today_uses_local_calendar_date_helpers():
    assert "const today = localDateYmd();" in INDEX
    assert "toISOString().slice(0, 10)" not in INDEX
    assert "formatDateOnlyLocal(today, { weekday: 'long'" in INDEX
    assert "formatDateOnlyLocal($('#workout-date').value || today" in INDEX
    assert "new Date(today).toLocaleDateString" not in INDEX


def test_today_workout_focus_waits_for_initialization_without_timer():
    assert "let workoutTabReadyPromise = Promise.resolve();" in INDEX
    assert "workoutTabReadyPromise = loadWorkoutTabData();" in INDEX
    assert "return targetId === 'workouts-panel' ? workoutTabReadyPromise" in INDEX
    today_handler = INDEX.split("$('#today-start-workout').addEventListener('click', async () => {", 1)[1].split("\n    });", 1)[0]
    assert "const ready = switchTab('workouts-panel')" in today_handler
    assert "focusWorkoutEntryPoint();" in today_handler
    assert "await ready.catch(() => null)" in today_handler
    assert "focusWorkoutEntryPoint();" in today_handler
    assert "!$('#workouts-panel').classList.contains('hidden')" in today_handler
    assert "getAttribute('aria-current') === 'page'" in today_handler
    assert "setTimeout" not in today_handler
    assert "isFocusableVisible($('#start-workout'))" in INDEX


def test_today_actions_meet_mobile_touch_and_overflow_primitives():
    # The two-up `.today-actions` tile grid this test was written against was
    # replaced by the day-loop rail; S16 deleted the last of its orphaned CSS.
    # The primitives it guarded belong to the rows that actually ship now.
    assert ".today-actions" not in STYLES, "the retired two-up action grid must not come back"
    row = STYLES.split(".day-loop-row {", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in row
    assert "minmax(0, 1fr)" in row
    action = STYLES.split("#overview-panel .day-loop-action {", 1)[1].split("}", 1)[0]
    assert "overflow-wrap: anywhere" in action
    assert "env(safe-area-inset-bottom)" in STYLES


def test_v51_shell_cache_is_coherent():
    assert_content_digest_identity()
    assert f"personal-health-os-v{SHELL_VERSION}" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "personal-health-os-v27" not in SERVICE_WORKER
    # The service worker must never cache private /api/ responses.
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER


def _today_status_body():
    """The renderTodayStatus function body only (through the next declaration)."""
    body = INDEX.split("function renderTodayStatus(data) {", 1)[1]
    return body.split("\n    function ", 1)[0]


def _region(start_marker, end_marker):
    return INDEX.split(start_marker, 1)[1].split(end_marker, 1)[0]


def test_today_rail_is_goal_aware_and_accessible():
    # Goal-aware "remaining" values come from the shared pure helper.
    assert "function goalMetricState(loggedRaw, targetRaw, decimals = 0)" in INDEX
    assert "function renderRailGoalValue(label, state, unit, decimals)" in INDEX
    assert "function renderTrainingRailValue(count, target, workoutToday)" in INDEX
    body = _today_status_body()
    # Calories + protein must pass through the completeness-aware envelope
    # adapter before any target arithmetic is available.
    assert "nutrientGoalView(nutrition, 'calories', goals.calorie_target)" in body
    assert "nutrientGoalView(nutrition, 'protein_g', goals.protein_target_g)" in body
    assert "renderRailNutrient(nutrition, 'calories'" in body
    assert "renderRailNutrient(nutrition, 'protein_g'" in body
    assert "renderTrainingRailValue(workouts7d, goals.workouts_per_week, workoutToday)" in body
    assert "last 7 days" in INDEX
    # The three goal-aware headline states apply to nutrition and training.
    assert "'On target'" in INDEX
    assert "} left`" in INDEX and "} over`" in INDEX
    # Goal math is still clamped even though the S3 rail renders text values
    # instead of snapshot progress bars.
    assert "Math.min(100, Math.round(number))" in INDEX
    # Over target stays factual and neutral, never a danger/error row.
    rail_block = INDEX.split("function renderRailGoalValue", 1)[1].split("function renderTrainingRailValue", 1)[0]
    assert "} over`" in rail_block
    assert "danger" not in rail_block
    # The old undifferentiated "Not logged / —" snapshot wall is gone.
    assert "Not logged" not in body
    assert "snapshot-item" not in INDEX


def test_today_empty_day_is_one_next_action_state():
    body = _today_status_body()
    assert "No food logged today" in body
    # A fresh day has one prompt, not fabricated zero nutrient observations or
    # repeated per-metric "not logged" messages.
    assert "No food logged yet today." not in body
    assert "caloriesLogged = hasFood ? nutrition.calories : 0" not in body
    assert "proteinLogged = hasFood ? nutrition.protein_g : 0" not in body
    assert "const calories = hasFood ? renderRailNutrient" in body
    assert "const protein = hasFood ? renderRailNutrient" in body
    assert "workoutToday = Boolean(latestWorkout && latestWorkout.date === data.today)" in body
    assert "const setup = !(goalsDone && (!empty || workoutDone || weightDone))" in INDEX
    assert "isEmptyDay = !hasFood && workouts7d === 0" not in body
    assert 'data-loop-row="food"' in INDEX


def test_today_absent_goals_show_one_quiet_affordance():
    body = _today_status_body()
    # A single goals shortcut when a target is missing — never per-tile "Not set".
    assert "const goalsDone = Number(goals.calorie_target) > 0 && Number(goals.protein_target_g) > 0" in INDEX
    assert INDEX.count('id="today-set-goals"') == 1
    assert "Not set" not in body
    assert "switchTab('settings-panel')" in INDEX


def test_today_detailed_status_demoted_to_all_stats():
    # S24 / B17: Today carries exactly one disclosure ("Guidance & daily
    # stats"); the stats grid sits inside it under a plain heading rather than
    # behind a second nested summary.
    assert '<h3 id="all-stats-heading">All stats</h3>' in INDEX
    assert '<details class="all-stats-card">' not in INDEX
    details = _region('<section class="all-stats-card"', "</section>")
    assert 'id="status-summary"' in details
    # The detailed grid still renders into the preserved id.
    assert "statusSummary.innerHTML" in INDEX


def test_today_identity_and_logout_live_in_settings():
    header = _region('id="overview-panel"', '<div id="readiness-sheet"')
    assert 'id="logout"' not in header
    assert 'id="signed-in-as"' not in header
    settings = _region('id="settings-panel"', '<section id="exercise-picker-modal"')
    assert 'id="signed-in-as"' in settings
    assert 'id="logout"' in settings
    # Behavior preserved: same ids drive the same identity/logout wiring.
    assert "signedInAs.textContent = username" in INDEX
    assert "$('#logout').addEventListener('click'" in INDEX


def test_today_actions_are_context_aware_and_non_mutating():
    assert "function updateTodayActionLabels(" in INDEX
    assert "defaultMealForNow()" in INDEX
    assert "resumable ? 'Resume' : 'Start'" in INDEX
    assert "currentWorkoutDraftIsResumable()" in INDEX
    assert "hasResumableWorkoutDraft(storage, key)" in INDEX
    # Defensive: only a parseable, active object resumes; storage access guarded.
    assert "function readWorkoutDraft(storage, key)" in INDEX
    assert "draft.active === true" in INDEX
    assert "try { raw = storage.getItem(key); } catch (_) { return null; }" in INDEX
    assert "const draft = readWorkoutDraft(storage, workoutDraftKey);" in INDEX
    assert "localStorage.removeItem(workoutDraftKey);" in INDEX
    assert "return localStorage.getItem(workoutDraftKey) === null;" in INDEX
    # The label refresh only mutates DOM text — no api()/storage writes.
    labels = INDEX.split("function updateTodayActionLabels(", 1)[1].split("\n    }", 1)[0]
    assert "textContent" in labels
    assert "api(" not in labels and "setItem" not in labels
    # The food action still opens the existing finder; a pending meal list
    # retains its custom date/meal instead of resetting to the clock.
    assert "openFoodFinder('search', $('#today-log-food'), meal)" in INDEX


def test_dated_food_action_moves_to_a_full_row_at_extreme_zoom():
    narrow = STYLES.split("@media (max-width: 280px)", 1)[1]
    assert 'grid-template-areas: "step copy" "action action"' in narrow
    assert ".day-loop-action-button .day-loop-action" in narrow
    assert "justify-self: stretch" in narrow


def test_today_food_handoff_executes_across_midnight_without_writing():
    node = shutil.which("node")
    assert node, "node runtime required for Today food handoff"
    harness = Path(__file__).parent / "assets" / "today_food_handoff_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "rollover, meal, finder and no write passed" in proc.stdout


def test_today_snapshot_has_loading_and_error_states():
    assert "function renderTodayStatusLoading()" in INDEX
    assert "function renderTodayStatusError()" in INDEX
    assert "renderTodayStatusLoading();" in INDEX
    assert "renderTodayStatusError();" in INDEX
    assert "setAttribute('aria-busy', 'true')" in INDEX
    assert 'id="today-status-error" class="snapshot-error hidden" role="alert"' in INDEX
    assert 'id="today-status-error-message"' in INDEX
    assert 'id="today-status-retry"' in INDEX
    assert ('id="day-loop-rail" class="day-loop-rail list-group card ledger-flush" '
            'aria-label="Today activities" tabindex="-1"') in INDEX
    assert "rail?.focus();" in INDEX
    assert "loadStatus({ focusAfterRefresh: true });" in INDEX
    # The status fetch is never persisted (no offline caching of health data).
    load = INDEX.split("async function loadStatus({ focusAfterRefresh = false, skipNutrition = false } = {}) {", 1)[1].split("\n    function ", 1)[0]
    assert "setItem" not in load and "sessionStorage" not in load


def test_today_snapshot_helpers_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for Today snapshot harness")
    harness = Path(__file__).parent / "assets" / "today_snapshot_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Today snapshot harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


# --------------------------------------------------------------------------
# Grounded Coach's note card (issues #26/#28): a read-only, hide-when-unknown
# line on Today, fed by the coaching context read model.
# --------------------------------------------------------------------------

def test_today_coach_note_card_present_and_hidden_by_default():
    assert INDEX.count('id="today-coach"') == 1
    assert 'id="today-coach" class="today-coach hidden" role="note"' in INDEX
    marker = INDEX.split('id="today-coach"', 1)[1].split(">", 1)[0]
    # The boolean hidden attribute is present too, so nothing renders until a
    # grounded note arrives; the .today-coach card is styled in the stylesheet.
    assert marker.strip().endswith("hidden")
    assert ".today-coach {" in STYLES


def test_today_coach_note_consumes_read_only_coaching_endpoint():
    assert "async function loadCoachNote(contextDate, generation = authViewGeneration)" in INDEX
    assert "function localCoachingPhase" in INDEX
    assert "phase=${encodeURIComponent(phase)}" in INDEX
    # It is wired into the normal Today load, after the snapshot render.
    load = INDEX.split("async function loadStatus({ focusAfterRefresh = false, skipNutrition = false } = {}) {", 1)[1].split("\n    function ", 1)[0]
    assert "loadCoachNote(contextDate, authViewGeneration);" in load
    # A coaching failure hides the card; Today must never bounce to an error.
    assert "hideCoachNote();" in load


def test_today_coach_note_hides_when_no_grounded_note_and_escapes_output():
    body = INDEX.split("function renderCoachNote(context) {", 1)[1].split("\n    async function ", 1)[0]
    assert "if (!note) { hideCoachNote(); return; }" in body
    assert "escapeHtml(friendlyTodayText(note))" in body
    assert "escapeHtml(friendlyTodayText(provenance))" in body
    assert "escapeHtml(label)" in body


def test_today_coach_note_invents_no_device_signals():
    block = INDEX.split("function hideCoachNote() {", 1)[1].split("function currentWorkoutDraftIsResumable", 1)[0]
    for invented in ("hrv", "strain", "sleep_score", "steps"):
        assert invented not in block.lower()


def test_today_coach_note_race_privacy_and_live_region_guards():
    block = INDEX.split("function hideCoachNote() {", 1)[1].split("function currentWorkoutDraftIsResumable", 1)[0]
    assert "const requestId = ++coachingRequestId" in block
    assert "requestId !== coachingRequestId || generation !== authViewGeneration" in block
    assert "signature === renderedCoachSignature" in block
    assert "const contextDate = localDateYmd();" in INDEX
    show_login = INDEX.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    assert "hideCoachNote();" in show_login and "coachingRequestId += 1" in show_login
    logout = INDEX.split("$('#logout').addEventListener('click', async () => {", 1)[1].split("\n    });", 1)[0]
    assert logout.index("hideCoachNote();") < logout.index("await api('/api/auth/logout'")
    assert "refreshCoachNoteForVisibleToday();" in INDEX
    assert "document.addEventListener('visibilitychange'" in INDEX
    assert "document.visibilityState === 'visible'" in INDEX
    assert "if (logoutPending) return;" in INDEX
    assert INDEX.index("logoutPending = true;") < INDEX.index("await api('/api/auth/logout'")
    logout_start = INDEX.index("$('#logout').addEventListener('click'")
    logout_await = INDEX.index("await api('/api/auth/logout'", logout_start)
    logout_prefix = INDEX[logout_start:logout_await]
    assert "statusRequestId += 1;" in logout_prefix
    assert "appCard.classList.add('hidden');" in logout_prefix
    assert "document.body.classList.remove('signed-in');" in logout_prefix
    load_status = INDEX.split("async function loadStatus({ focusAfterRefresh = false, skipNutrition = false } = {}) {", 1)[1].split("\n    function ", 1)[0]
    assert "if (logoutPending) return;" in load_status
    assert "const generation = authViewGeneration;" in load_status
    assert load_status.count("ownsTodayStatusRequest(requestId, generation, contextDate)") >= 6


def test_today_coach_note_executable_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for Coach note DOM harness")
    harness = Path(__file__).parent / "assets" / "coach_note_dom_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Coach note DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
