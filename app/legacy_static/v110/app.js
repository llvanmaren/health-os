    let csrfToken = null;
    let latestHistory = { nutrition_days: [], body_metrics: [], workouts: [] };
    let latestStatus = null;
    let latestPostWorkoutReview = null;
    let editingBodyMetricId = null;
    let bodyMetricRevision = 0;
    let bodyMetricFeedbackGeneration = 0;
    let bodyMetricOperation = null;
    let bodyMetricOperationSequence = 0;
    let bodyCorrectionOperation = null;
    let bodyCorrectionOperationSequence = 0;
    let bodyDeleteReviewState = null;
    let bodyDeleteReviewSequence = 0;
    let bodyUndoState = null;
    let bodyUndoTimer = null;
    let workoutCorrectionOperation = null;
    let workoutCorrectionOperationSequence = 0;
    let workoutDeleteReviewState = null;
    let workoutDeleteReviewSequence = 0;
    let workoutUndoState = null;
    let workoutUndoTimer = null;
    let nutritionSummaryCorrectionOperation = null;
    let nutritionSummaryCorrectionOperationSequence = 0;
    let nutritionSummaryDeleteReview = null;
    let nutritionSummaryDeleteReviewSequence = 0;
    let nutritionSummaryUndoState = null;
    let nutritionSummaryUndoTimer = null;
    let editingWorkoutId = null;
    let historicalWorkoutEdit = false;
    let workoutSaveOperation = null;
    let workoutSaveSequence = 0;
    let workoutEditLoadOperation = null;
    let workoutEditLoadSequence = 0;
    const loginCard = document.querySelector('#login-card');
    const appCard = document.querySelector('#app-card');
    const loginForm = document.querySelector('#login-form');
    const loginError = document.querySelector('#login-error');
    const loginProgress = document.querySelector('#login-progress');
    const loginSubmit = document.querySelector('#login-submit');
    const usernameInput = document.querySelector('#username');
    const passwordInput = document.querySelector('#password');
    let loginAttemptSequence = 0;
    let loginAttempt = null;
    let loginReconciliationRequired = false;
    const signedInAs = document.querySelector('#signed-in-as');

    function loginOutcomeFor(error) {
      const outcome = error || {};
      if (outcome.status === 401) {
        return { message: 'Username or password wasn’t accepted.', focus: 'password', reconcile: false };
      }
      if (outcome.status === 429) {
        return { message: 'Too many sign-in attempts. Wait a few minutes, then try again.', focus: 'submit', reconcile: false };
      }
      if (outcome.code === 'OFFLINE_WRITE_BLOCKED') {
        return { message: 'You’re offline. Sign-in wasn’t sent. Reconnect, then try again.', focus: 'submit', reconcile: false };
      }
      if (Number(outcome.status) >= 500) {
        return { message: 'Health OS can’t complete sign-in right now. Try again.', focus: 'submit', reconcile: true };
      }
      if (Number(outcome.status) >= 400 && Number(outcome.status) < 500) {
        return { message: 'Check your username and password, then try again.', focus: 'username', reconcile: false };
      }
      return { message: 'Couldn’t confirm sign-in. Check your connection, then try again.', focus: 'submit', reconcile: true };
    }

    function ownsLoginAttempt(attemptId) {
      return Boolean(loginAttempt && loginAttempt.pending && loginAttempt.id === attemptId);
    }

    function syncLoginPending(pending, message = '') {
      usernameInput.disabled = pending;
      passwordInput.disabled = pending;
      loginSubmit.disabled = pending;
      loginForm.setAttribute('aria-busy', String(pending));
      loginProgress.textContent = message;
    }

    function invalidateLoginAttempt() {
      loginAttemptSequence += 1;
      loginAttempt = null;
      loginReconciliationRequired = false;
      syncLoginPending(false);
    }

    function finishLoginFailure(attemptId, error) {
      if (!ownsLoginAttempt(attemptId)) return;
      const outcome = loginOutcomeFor(error);
      loginReconciliationRequired = Boolean(error?.loginReconciliation || outcome.reconcile);
      loginAttempt = null;
      // A failed or unconfirmed login must never leave a candidate write
      // credential installed while the private application remains concealed.
      csrfToken = null;
      if (error?.status === 401) passwordInput.value = '';
      syncLoginPending(false);
      loginError.textContent = outcome.message;
      const focusTarget = outcome.focus === 'password'
        ? passwordInput
        : outcome.focus === 'username' ? usernameInput : loginSubmit;
      focusTarget.focus();
    }

    async function reconcileLoginSession(attemptId) {
      syncLoginPending(true, 'Checking sign-in status…');
      let response;
      try {
        response = await fetch('/api/auth/status', { credentials: 'same-origin' });
      } catch (_) {
        const error = new Error('login status uncertain');
        error.loginReconciliation = true;
        throw error;
      }
      if (!ownsLoginAttempt(attemptId)) return { stale: true };
      if (response.status === 401) return { authenticated: false };
      if (!response.ok) {
        const error = new Error('login status unavailable');
        error.status = response.status;
        error.loginReconciliation = true;
        throw error;
      }
      let auth;
      try { auth = await response.json(); } catch (_) {
        const error = new Error('login status uncertain');
        error.loginReconciliation = true;
        throw error;
      }
      if (auth?.authenticated !== true || !auth?.csrf_token || !auth?.user?.username) {
        const error = new Error('login status uncertain');
        error.loginReconciliation = true;
        throw error;
      }
      return { authenticated: true, auth };
    }
    const statusSummary = document.querySelector('#status-summary');
    const historyLists = document.querySelector('#history-lists');
    // >>> SHARED_PRIMITIVES
    // Production-readiness Task 8 seam. SessionExpiryPolicy, PwaUpdateState,
    // DirtyFormTracker, FoodCaptureFocusManager, and the API request
    // implementation live in the classic deferred /static/shared-primitives.js,
    // which the shell loads immediately before this script. Behavior is
    // unchanged from accepted PWA v81.
    //
    // app.js remains the owner of everything stateful and visible: the mutable
    // auth credential below, the login/logout teardown, the update UI and its
    // blocker survey, the modal DOM/inert behavior, and every domain renderer.
    const {
      SESSION_EXPIRED_MESSAGE,
      SessionExpiryPolicy,
      UPDATE_READY_MESSAGE,
      PwaUpdateState,
      DirtyFormTracker,
      FoodCaptureFocusManager,
      createApiClient,
    } = window.HealthOSSharedPrimitives;
    // <<< SHARED_PRIMITIVES
    const sessionExpiry = new SessionExpiryPolicy();
    const dirtyForms = new DirtyFormTracker();
    const pwaUpdate = new PwaUpdateState({
      hadControllerAtLoad: typeof navigator !== 'undefined'
        && 'serviceWorker' in navigator
        && !!navigator.serviceWorker.controller,
    });
    // >>> TODAY_DATE_HELPERS
    function localDateYmd(date = new Date()) {
      const year = date.getFullYear();
      const month = String(date.getMonth() + 1).padStart(2, '0');
      const day = String(date.getDate()).padStart(2, '0');
      return `${year}-${month}-${day}`;
    }
    function localNoonFromYmd(ymd) {
      const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(ymd || ''));
      if (!match) return new Date();
      return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]), 12);
    }
    function formatDateOnlyLocal(ymd, options) {
      return localNoonFromYmd(ymd).toLocaleDateString(undefined, options);
    }
    function validWorkoutDate(ymd) {
      if (typeof ymd !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(ymd)) return false;
      const date = document.createElement('input');
      date.type = 'date';
      date.value = ymd;
      return date.value === ymd;
    }
    // <<< TODAY_DATE_HELPERS
    // >>> TODAY_SNAPSHOT_HELPERS
    // Pure helpers for the Today snapshot: goal-aware "remaining" math and
    // defensive active-workout-draft detection. No DOM/network access so they
    // can be unit-tested from Node. Overshooting a target is never an error
    // state here — callers style "over" neutrally and clamp progress at 100%.
    function clampPercent(value) {
      const number = Number(value);
      if (!isFinite(number) || number <= 0) return 0;
      return Math.min(100, Math.round(number));
    }
    function fmtNum(value, decimals) {
      const number = Number(value);
      if (!isFinite(number)) return 0;
      return decimals ? Math.round(number * 10) / 10 : Math.round(number);
    }
    function goalMetricState(loggedRaw, targetRaw, decimals = 0) {
      const logged = Number(loggedRaw);
      const safeLogged = isFinite(logged) && logged > 0 ? logged : 0;
      const target = Number(targetRaw);
      const hasTarget = isFinite(target) && target > 0;
      if (!hasTarget) {
        return { hasTarget: false, logged: safeLogged, target: null, remaining: null, over: false, onTarget: false, percent: 0 };
      }
      const rawRemaining = target - safeLogged;
      // Match the precision shown to the user: a difference that rounds to zero
      // is "On target," never the contradictory "0 left" or "0 over."
      const precision = Math.max(0, Math.min(6, Number(decimals) || 0));
      const displayTolerance = 0.5 * (10 ** -precision);
      const onTarget = Math.abs(rawRemaining) < displayTolerance;
      const remaining = onTarget ? 0 : rawRemaining;
      return {
        hasTarget: true,
        logged: safeLogged,
        target,
        remaining,
        over: !onTarget && remaining < 0,
        onTarget,
        percent: clampPercent((safeLogged / target) * 100),
      };
    }
    function readWorkoutDraft(storage, key) {
      // localStorage may be missing/disabled (private mode) and can throw on
      // access; the stored value can also be absent or malformed.
      let raw = null;
      try { raw = storage.getItem(key); } catch (_) { return null; }
      if (!raw) return null;
      try {
        const draft = JSON.parse(raw);
        return draft && typeof draft === 'object' && !Array.isArray(draft) ? draft : null;
      } catch (_) { return null; }
    }
    function hasResumableWorkoutDraft(storage, key) {
      // Only a safely read object explicitly marked active resumes a workout.
      const draft = readWorkoutDraft(storage, key);
      return Boolean(draft && draft.active === true);
    }
    function describeWorkoutDraft(draft) {
      // Honest, deterministic one-line summary for the Resume/Discard prompt.
      // Pure (no DOM, no clock) so it is Node-testable and can never over-claim:
      // it counts only what the draft actually stores. A blank string means we
      // have nothing trustworthy to show and the caller should render no summary.
      if (!draft || typeof draft !== 'object' || Array.isArray(draft)) return '';
      const sets = Array.isArray(draft.sets) ? draft.sets : [];
      const exercises = new Set();
      let logged = 0;
      sets.forEach(item => {
        if (!item || typeof item !== 'object') return;
        if (typeof item.exercise === 'string' && item.exercise.trim()) exercises.add(item.exercise.trim().toLowerCase());
        if (item.done === true || Number(item.reps) > 0 || item.weight_kg != null) logged += 1;
      });
      const title = (typeof draft.title === 'string' && draft.title.trim()) ? draft.title.trim() : 'Workout';
      const exCount = exercises.size;
      const setCount = sets.length;
      const bits = [`${exCount} exercise${exCount === 1 ? '' : 's'}`, `${setCount} set${setCount === 1 ? '' : 's'}`];
      if (logged > 0) bits.push(`${logged} logged`);
      return `${title} · ${bits.join(', ')}`;
    }
    // <<< TODAY_SNAPSHOT_HELPERS
    const today = localDateYmd();
    let coachingRequestId = 0;
    let planRequestId = 0;
    let statusRequestId = 0;
    let authViewGeneration = 0;
    let logoutPending = false;
    let renderedCoachSignature = '';
    let renderedPlanSignature = '';
    let renderedPlanGeneration = null;
    let renderedNowFallbackGeneration = null;
    let pendingCoachContext = null;
    let todayPlanAdviceState = 'fallback';
    let coachingProfileRequestId = 0;          // latest-GET-wins guard
    let coachingProfileRequestKey = null;      // idempotency key for the next save
    let coachingProfileExpectedRevisionId = null;  // optimistic-concurrency anchor
    let coachingProfileDirty = false;          // there are unsaved visible edits
    let coachingProfileSubmitting = false;     // a save is in flight (controls locked)
    let weeklyEligibilityRequestId = 0;        // latest-GET-wins guard (read-only view)
    let weeklyRecommendationRequestId = 0;    // latest-GET-wins guard (read-only unless Save clicked)
    let weeklyReviewRequestId = 0;            // latest-GET-wins guard for the private read-only weekly review
    let weeklyRecommendationSignature = '';

    let currentSplitAuditRequestId = 0;       // latest-GET-wins guard for the private split audit
    let currentSplitAuditSignature = null;    // unchanged refreshes restore without re-announcing
    let fourWeekTrainingProposalRequestId = 0; // latest-GET-wins guard for the private proposal
    let fourWeekTrainingProposalSignature = null; // unchanged refreshes restore without re-announcing
    let followthroughRequestId = 0;           // latest-GET-wins guard for the follow-through card
    let todayWeeklyStripRequestId = 0;        // latest-GET-wins guard for Today's GET-only weekly strip
    let historyRequestId = 0;                 // latest-GET-wins guard for Trends history + charts
    let nutritionDiaryRequestId = 0;          // latest-GET-wins guard for the selected diary date
    let savedMealsRequestId = 0;              // latest-GET-wins guard for saved-meal renders
    let recipesRequestId = 0;                 // latest-GET-wins guard for recipe-list renders
    let nutritionInitialHydrationComplete = false; // conceal first-load geometry until Nutrition settles
    let nutritionInitialHydrationRequestId = 0; // latest first-hydration group alone may reveal Nutrition
    const HYDRATION_RECOVERY_DELAY_MS = 8000;
    let appHydrationRecoveryTimer = null;
    let nutritionHydrationRecoveryTimer = null;
    let appHydrationRetryFocusPending = false;
    let nutritionHydrationRetryFocusPending = false;
    let pantryRequestId = 0;                  // latest-GET-wins guard for private pantry and shopping data
    let shoppingItemAddPending = false;       // suppress duplicate manual-list submissions
    let goalsRequestId = 0;                   // auth-generation guard for private goal fields
    let workoutTemplatesRequestId = 0;        // auth-generation guard for private templates
    let workoutTabRequestId = 0;              // latest combined template/history tab load wins
    let workoutTemplateLoadStartWasDisabled = null;
    let readinessRequestId = 0;
    let readinessLifecycleEpoch = 0;
    let readinessRequestKey = null;
    let readinessExpectedRevisionId = null;
    let readinessSubmitting = false;
    let readinessCurrent = null;
    let readinessLoadedDate = null;
    let readinessDirty = false;
    let readinessFormRevisionId = null;
    let readinessFormRequestKey = null;
    // One private same-day draft, owned only by this JS realm. Never serialize it
    // to storage, URLs, caches, workers, telemetry, or logs.
    let readinessDraft = null;
    let readinessOpener = null;
    let restTimerId = null;
    let restSecondsRemaining = 0;
    let restEndTime = null;
    let workoutStartTime = null;
    let workoutActive = false;
    let editingWorkoutRevision = null;
    let historicalWorkoutSaveKey = null;
    let historicalWorkoutRetryBody = null;
    let workoutTemplates = [];
    let activeTemplateKey = null;
    let exerciseLibrary = [];
    let suggestedTargets = {};          // lowercased exercise name -> read-only target
    let suggestedTargetsRequestId = 0;  // guards against stale async target responses
    let templateBuilderExercises = [];
    let templateMutationPending = false;
    let exercisePickerMode = 'workout';
    let selectedExerciseName = '';
    let exercisePickerGeneration = 0;
    let exercisePickerInertedElements = [];
    const exercisePickerInvokers = { workout: null, template: null };
    const exercisePickerDrafts = {
      workout: { name: '', visible: false },
      template: { name: '', visible: false },
    };
    let todayRetryFocusOwner = null;
    let draggedTemplateIndex = null;
    let pointerDragIndex = null;
    let pickerBodyPart = 'Any Body Part';
    let pickerCategory = 'Any Category';
    let pickerSort = 'name';
    let activeWorkoutInput = null;
    const foodCaptureFocus = new FoodCaptureFocusManager();

    // >>> FOOD_CAPTURE_DIALOG_A11Y
    let foodCaptureInertedElements = [];
    function setFoodCaptureActiveModal(modal) {
      if (!modal) return;
      document.body.classList.add('food-capture-open');
      if (!foodCaptureInertedElements.length) {
        foodCaptureInertedElements = [...appCard.children].filter(element => !element.hasAttribute('inert'));
      }
      foodCaptureInertedElements.forEach(element => {
        if (element === modal) element.removeAttribute('inert');
        else element.setAttribute('inert', '');
      });
    }
    function clearFoodCaptureBackgroundInert() {
      foodCaptureInertedElements.forEach(element => element.removeAttribute('inert'));
      foodCaptureInertedElements = [];
      document.body.classList.remove('food-capture-open');
    }
    function foodCaptureFocusableElements(modal) {
      return [...modal.querySelectorAll('button:not([disabled]), select:not([disabled]), input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')]
        .filter(element => !element.closest('.hidden'));
    }
    function trapFoodCaptureFocus(event, modal) {
      if (event.key !== 'Tab' || !modal || modal.classList.contains('hidden')) return false;
      const focusable = foodCaptureFocusableElements(modal);
      if (!focusable.length) { event.preventDefault(); return true; }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      return true;
    }
    // <<< FOOD_CAPTURE_DIALOG_A11Y

    let workoutTabReadyPromise = Promise.resolve();
    const bodyPartOptions = ['Any Body Part', 'Chest', 'Back', 'Arms', 'Legs', 'Shoulders', 'Core'];
    const categoryOptions = ['Any Category', 'Barbell', 'Dumbbell', 'Cable', 'Machine', 'Bodyweight'];
    const workoutDraftKey = 'personal-health-os-active-workout-v2';
    const workoutWeightUnitKey = 'health-os-workout-weight-unit-v1';
    const workoutLbPerKg = 2.2046226218;
    let workoutWeightUnit = 'kg';
    try {
      const storedWorkoutWeightUnit = localStorage.getItem(workoutWeightUnitKey);
      if (storedWorkoutWeightUnit === 'kg' || storedWorkoutWeightUnit === 'lb') workoutWeightUnit = storedWorkoutWeightUnit;
    } catch (_) {}

    function $(selector) { return document.querySelector(selector); }
    function numberOrNull(value) { const normalized = String(value ?? '').trim(); return normalized === '' ? null : Number(normalized); }
    function textOrEmpty(value) { return value ? value.trim() : ''; }
    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
    }
    function setMessage(id, text, kind = 'ok') {
      const el = $(id);
      el.textContent = text;
      el.className = `message ${kind}`;
    }
    let selectedDiaryDateEpoch = 0;
    let selectedDiaryDateValue = $('#nutrition-date').value;
    function advanceSelectedDiaryDateEpoch(value) {
      const normalized = value == null ? '' : String(value);
      if (normalized === selectedDiaryDateValue) return selectedDiaryDateEpoch;
      selectedDiaryDateValue = normalized;
      selectedDiaryDateEpoch += 1;
      return selectedDiaryDateEpoch;
    }
    function setSelectedDiaryDate(value) {
      const input = $('#nutrition-date');
      const normalized = value == null ? '' : String(value);
      // Observe a direct DOM transition before applying the app-owned write so
      // even an eventless A→B→A sequence advances monotonically at each edge.
      advanceSelectedDiaryDateEpoch(input.value);
      if (input.value !== normalized) input.value = normalized;
      advanceSelectedDiaryDateEpoch(normalized);
    }
    function setValue(id, value) {
      if (id === '#nutrition-date') return setSelectedDiaryDate(value);
      $(id).value = value == null ? '' : value;
    }
    function setNumberValue(id, value) { $(id).value = value == null ? '' : Number(value); }

    // >>> TAB_STATE
    // Shared loading/empty/error/retry primitive (issue #41 S8) reused by
    // Nutrition, Workouts, Trends, and Settings top-level GET loads. Empty
    // by default (CSS `.tab-state:empty` collapses it) so a healthy tab
    // spends no layout space on it; every error retry is a real button
    // wired to re-invoke the same loader that failed.
    const offlineTabRetries = new Map();
    const OFFLINE_TAB_MESSAGES = {
      '#nutrition-tab-state': 'Nutrition is unavailable offline.',
      '#workout-tab-state': 'Workout templates are unavailable offline.',
      '#trends-history-state': 'Recent logs are unavailable offline.',
      '#settings-tab-state': 'Goals are unavailable offline.',
    };
    function renderTabState(containerId, kind, message, options = {}) {
      const el = $(containerId);
      if (!el) return;
      if (kind === 'error' && options.retryId && options.onRetry) {
        offlineTabRetries.set(containerId, options);
      }
      if (kind === 'error' && typeof navigator !== 'undefined' && navigator.onLine === false) {
        kind = 'offline';
        message = OFFLINE_TAB_MESSAGES[containerId] || 'This section is unavailable offline.';
      }
      const { retryId, retryLabel = 'Retry', onRetry } = options;
      el.className = `tab-state tab-state-${kind}`;
      el.setAttribute('role', kind === 'error' ? 'alert' : 'status');
      const retryHtml = kind === 'error' && retryId
        ? `<button type="button" id="${retryId}" class="tab-state-retry">${escapeHtml(retryLabel)}</button>`
        : '';
      el.innerHTML = `<p>${escapeHtml(message)}</p>${retryHtml}`;
      if (kind === 'error' && retryId && onRetry) {
        $(`#${retryId}`)?.addEventListener('click', () => {
          try { Promise.resolve(onRetry()).catch(() => null); } catch (_) {}
        });
      }
    }
    function clearTabState(containerId) {
      offlineTabRetries.delete(containerId);
      const el = $(containerId);
      if (!el) return;
      el.removeAttribute('role');
      el.className = 'tab-state';
      el.innerHTML = '';
    }
    // <<< TAB_STATE

    // >>> CONNECTIVITY_BANNER
    // Single global connectivity/recovery owner. Reacts only
    // to the browser's own online/offline signal — never polls or fetches —
    // so it can never claim private data is available offline, and it
    // never caches an API response. Hidden (zero layout height) whenever
    // the connection is healthy. It never initiates recovery work: reconnect
    // only makes explicit Retry controls available again.
    const offlineAriaState = new WeakMap();
    let connectivityActionObserver = null;
    let connectivityRestoreTimer = null;
    function setConnectivityBanner(text, tone = '') {
      const el = $('#connectivity-banner');
      if (!el) return;
      el.className = tone ? `connectivity-banner connectivity-banner-${tone}` : 'connectivity-banner';
      el.textContent = text;
    }
    function quietOfflineTopLevelStates() {
      Object.entries(OFFLINE_TAB_MESSAGES).forEach(([containerId, message]) => {
        const el = $(containerId);
        if (el && el.textContent.trim()) renderTabState(containerId, 'offline', message);
      });
    }
    function exposeOfflineTabRetries() {
      offlineTabRetries.forEach((options, containerId) => {
        renderTabState(containerId, 'error', 'Connection restored. Retry to refresh.', options);
      });
      offlineTabRetries.clear();
    }
    function syncOnlineRequiredActions() {
      if (typeof document === 'undefined') return;
      const offline = navigator.onLine === false;
      document.querySelectorAll('[data-online-required], [data-server-write]').forEach(control => {
        if (offline) {
          if (!offlineAriaState.has(control)) offlineAriaState.set(control, control.getAttribute('aria-disabled'));
          control.setAttribute('aria-disabled', 'true');
          control.classList.add('offline-action-blocked');
          return;
        }
        if (offlineAriaState.has(control)) {
          const prior = offlineAriaState.get(control);
          if (prior === null) control.removeAttribute('aria-disabled');
          else control.setAttribute('aria-disabled', prior);
          offlineAriaState.delete(control);
        }
        control.classList.remove('offline-action-blocked');
      });
    }
    function blockOfflineServerAction(event) {
      if (navigator.onLine !== false) return;
      const selector = '[data-online-required], [data-server-write]';
      const target = event.type === 'submit'
        ? (event.submitter?.closest?.(selector) || event.target.closest?.(selector) || event.target.querySelector?.(selector))
        : event.target.closest?.(selector);
      if (!target || !target.matches?.(selector)) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      setConnectivityBanner('Offline. Reconnect to load or save.', 'offline');
    }
    function handleConnectivityOffline() {
      if (connectivityRestoreTimer) clearTimeout(connectivityRestoreTimer);
      if (typeof document !== 'undefined') document.body?.classList.add('is-offline');
      setConnectivityBanner('Offline. Reconnect to load or save.', 'offline');
      quietOfflineTopLevelStates();
      if (typeof renderTodayStatusOffline === 'function') renderTodayStatusOffline();
      syncOnlineRequiredActions();
    }
    function handleConnectivityOnline() {
      if (typeof document !== 'undefined') document.body?.classList.remove('is-offline');
      setConnectivityBanner('Back online.', 'online');
      syncOnlineRequiredActions();
      exposeOfflineTabRetries();
      if (typeof exposeTodayStatusRetry === 'function') exposeTodayStatusRetry();
      connectivityRestoreTimer = setTimeout(() => setConnectivityBanner(''), 4000);
    }
    function initConnectivityBanner() {
      if (typeof document !== 'undefined') {
        document.addEventListener('click', blockOfflineServerAction, true);
        document.addEventListener('submit', blockOfflineServerAction, true);
        if (document.body && typeof MutationObserver !== 'undefined') {
          connectivityActionObserver = new MutationObserver(syncOnlineRequiredActions);
          connectivityActionObserver.observe(document.body, { childList: true, subtree: true });
        }
      }
      if (typeof navigator !== 'undefined' && navigator.onLine === false) handleConnectivityOffline();
      else syncOnlineRequiredActions();
      window.addEventListener('offline', handleConnectivityOffline);
      window.addEventListener('online', handleConnectivityOnline);
    }
    // <<< CONNECTIVITY_BANNER

    function setDefaultDates() {
      ['#body-date', '#workout-date'].forEach(selector => { $(selector).value = today; });
      setSelectedDiaryDate(today);
      $('#copy-target-date').value = today;
      $('#save-meal-date').value = today;
      $('#apply-meal-date').value = today;
    }

    // Central 401 reaction. Returns true when this call performed the teardown,
    // so parallel failures collapse into a single return-to-login.
    function expireSession(path) {
      if (logoutPending) return false;
      if (!sessionExpiry.shouldExpire(401, path)) return false;
      // A cold start with no cookie is not an "expired session" — only tell the
      // user their session ended when they were actually signed in.
      const wasSignedIn = document.body.classList.contains('signed-in');
      showLogin(wasSignedIn ? SESSION_EXPIRED_MESSAGE : '');
      return true;
    }

    function showLogin(message = '') {
      // Everything private goes first and synchronously: the credential that
      // authorises writes, the local media derivatives, then the rendered
      // content. No authenticated pixel may survive this call.
      invalidateLoginAttempt();
      passwordInput.value = '';
      sessionExpiry.invalidate();
      csrfToken = null;
      bodyMetricOperation = null;
      bodyMetricOperationSequence += 1;
      if (typeof syncBodyOperationUi === 'function') syncBodyOperationUi();
      if (typeof clearBodyCorrection === 'function') clearBodyCorrection({ authTeardown: true });
      if (typeof clearWorkoutCorrection === 'function') clearWorkoutCorrection({ authTeardown: true });
      if (typeof clearNutritionSummaryCorrection === 'function') clearNutritionSummaryCorrection({ authTeardown: true });
      if (typeof catalogAdd !== 'undefined') clearCatalogAdd(true);
      if (typeof mealDraft !== 'undefined') clearMealDraft();
      if (typeof clearEntryCorrection === 'function') clearEntryCorrection();
      if (typeof closeExercisePicker === 'function') closeExercisePicker({ restoreFocus: false, clearDraft: true, authTeardown: true });
      if (typeof invalidateWorkoutSaveOperation === 'function') invalidateWorkoutSaveOperation();
      if (typeof clearHistoricalWorkoutDraft === 'function') clearHistoricalWorkoutDraft();
      $('#nutrition-dashboard').innerHTML = '';
      $('#nutrition-selected-heading').textContent = 'Nutrition';
      $('#nutrition-diary-heading').textContent = 'Food diary';
      if (typeof clearVisionSession === 'function') clearVisionSession('SESSION_END');
      if (typeof closePurchaseReview === 'function') closePurchaseReview(true, false);
      // A new session must never inherit the previous one's private drafts or
      // edit targets. Reset the DOM and domain pointers before clearing their
      // bookkeeping so a later sign-in cannot reveal another session's input.
      if (typeof resetBodyMetricForm === 'function') resetBodyMetricForm({ open: false });
      document.querySelectorAll('#app-card form').forEach(form => form.reset());
      appCard.querySelectorAll('input, textarea, select').forEach(control => {
        if (control.type === 'checkbox' || control.type === 'radio') control.checked = false;
        else if (control.tagName === 'SELECT') control.selectedIndex = 0;
        else if (control.id === 'nutrition-date') setSelectedDiaryDate('');
        else control.value = '';
      });
      appCard.querySelectorAll('[role="dialog"]').forEach(dialog => dialog.classList.add('hidden'));
      appCard.querySelectorAll('[inert]').forEach(element => element.removeAttribute('inert'));
      editingBodyMetricId = null;
      editingWorkoutId = null;
      editingWorkoutRevision = null;
      historicalWorkoutSaveKey = null;
      historicalWorkoutRetryBody = null;
      historicalWorkoutEdit = false;
      latestStatus = null;
      latestPostWorkoutReview = null;
      templateBuilderExercises = [];
      templateMutationPending = false;
      exerciseLibrary = [];
      selectedExerciseName = '';
      todayRetryFocusOwner = null;
      $('#today-status-recovery').textContent = '';
      draggedTemplateIndex = null;
      pointerDragIndex = null;
      if (typeof resetCopyPreview === 'function') { copySubmitting = false; copySubmitted = false; resetCopyPreview(); }
      if (typeof clearEntryCorrection === 'function') clearEntryCorrection();
      if (typeof clearSavedMealOperation === 'function') clearSavedMealOperation();
      if (typeof resetRecipeBuilder === 'function') resetRecipeBuilder();
      if (typeof clearRecipeLogOperation === 'function') clearRecipeLogOperation();
      if (typeof closeRepeatReview === 'function') closeRepeatReview({ restoreFocus: false, force: true });
      if (typeof setWorkoutActive === 'function') setWorkoutActive(false);
      if (typeof reviewFood !== 'undefined') reviewFood = null;
      if (typeof activeLabelReview !== 'undefined') activeLabelReview = null;
      if (typeof reviewSubmitting !== 'undefined') reviewSubmitting = false;
      if (typeof legacyDiaryBusy !== 'undefined') legacyDiaryBusy = false;
      if (typeof labelOperationKey !== 'undefined') labelOperationKey = null;
      if (typeof finderSearchGuard !== 'undefined') finderSearchGuard.invalidate();
      if (typeof cnfAddSession !== 'undefined') cnfAddSession.discard();
      if (typeof reviewCnf !== 'undefined') reviewCnf = false;
      [
        '#status-summary', '#history-lists', '#saved-meals-list', '#recipes-list',
        '#food-search-results', '#cnf-search-results', '#exercise-picker-list', '#exercise-library-list',
        '#recipe-ingredient-results', '#recipe-ingredient-list', '#recipe-builder-totals',
        '#recipe-log-preview', '#copy-preview', '#apply-meal-preview', '#repeat-review-items',
        '#template-builder', '#workout-summary', '#post-workout-review', '#sets',
      ].forEach(selector => $(selector)?.replaceChildren());
      appCard.querySelectorAll('.message').forEach(element => { element.textContent = ''; });
      if (typeof copyLatestNutritionRequestId !== 'undefined') copyLatestNutritionRequestId += 1;
      dirtyForms.clearAll();
      barcodeLookupGuard.invalidate();
      labelPhotoSelectionGuard.invalidate();
      mealPhotoSelectionGuard.invalidate();
      authViewGeneration += 1;
      coachingRequestId += 1;
      planRequestId += 1;
      statusRequestId += 1;
      coachingProfileRequestId += 1;
      weeklyEligibilityRequestId += 1;
      todayWeeklyStripRequestId += 1;
      readinessRequestId += 1;
      nutritionDiaryRequestId += 1;
      savedMealsRequestId += 1;
      recipesRequestId += 1;
      nutritionInitialHydrationComplete = false;
      nutritionInitialHydrationRequestId += 1;
      appHydrationRetryFocusPending = false;
      nutritionHydrationRetryFocusPending = false;
      finishNutritionInitialHydration();
      pantryRequestId += 1;
      goalsRequestId += 1;
      workoutTemplatesRequestId += 1;
      workoutTabRequestId += 1;
      hideCoachNote();
      hideTodayPlan();
      clearNowCard();
      clearCoachingProfile();
      clearCurrentSplitAudit();
      clearFourWeekTrainingProposal();
      clearWeeklyReview();
      clearWeeklyEligibility();
      clearWeeklyRecommendation();
      clearRecommendationFollowthrough();
      clearTodayWeeklyStrip();
      clearReadiness();
      clearSuggestedTargets();
      clearHistory();
      clearTabState('#nutrition-diary-state');
      clearTabState('#workout-tab-state');
      clearTabState('#settings-tab-state');
      renderNutritionDiary({ meals: {}, totals: {} });
      renderGoals({});
      workoutTemplates = [];
      renderTemplateChips();
      resetWorkoutTemplateLoadingGate();
      stopScanner();
      clearLocalLabelMedia('LOGOUT');
      clearLocalMealPhoto('LOGOUT');
      // Media cleanup resets shared controls; clear the dismissed review again
      // afterward so no derived totals survive session teardown.
      if (typeof catalogAdd !== 'undefined') clearCatalogAdd(true);
      $('#food-finder-modal')?.classList.add('hidden');
      $('#food-review-modal')?.classList.add('hidden');
      clearFoodCaptureBackgroundInert();
      foodCaptureFocus.closeFinder();
      foodCaptureFocus.closeReview();
      finishAppInitialHydration();
      loginCard.classList.remove('hidden');
      appCard.classList.add('hidden');
      document.body.classList.remove('signed-in');
      loginError.textContent = message;
    }

    function showApp(username) {
      if (logoutPending) return;
      logoutPending = false;
      // A valid session again: the next genuine expiry must be able to fire.
      sessionExpiry.restore();
      if (!$('#nutrition-date').value) setSelectedDiaryDate(localDateYmd());
      loginCard.classList.add('hidden');
      appCard.classList.remove('hidden');
      document.body.classList.add('signed-in');
      signedInAs.textContent = username ? `Signed in as ${username}` : '';
    }

    function revealLoginAfterStatusFailure() {
      // On a cold start there is no authenticated state to tear down. Reveal a
      // usable login surface without touching local health drafts or claiming
      // that a sign-in request was sent. Mid-session refresh failures keep the
      // already authenticated app visible instead.
      if (document.body.classList.contains('signed-in')) return false;
      csrfToken = null;
      finishAppInitialHydration();
      loginCard.classList.remove('hidden');
      appCard.classList.add('hidden');
      document.body.classList.remove('signed-in');
      signedInAs.textContent = '';
      loginError.textContent = 'Couldn’t check sign-in. Check your connection, then try again.';
      return true;
    }

    function focusHydrationRetryStatus(kind) {
      const isApp = kind === 'app';
      if (!isApp && kind !== 'nutrition') return;
      if (isApp) appHydrationRetryFocusPending = true;
      else nutritionHydrationRetryFocusPending = true;
      $(`#${isApp ? 'app' : 'nutrition'}-hydration-message`)?.focus();
    }

    function restoreHydrationRetryFocus(kind) {
      const isApp = kind === 'app';
      if (!isApp && kind !== 'nutrition') return;
      const pending = isApp ? appHydrationRetryFocusPending : nutritionHydrationRetryFocusPending;
      const retry = $(`#${isApp ? 'app' : 'nutrition'}-hydration-retry`);
      if (!pending && (!retry || document.activeElement !== retry)) return;
      if (isApp) appHydrationRetryFocusPending = false;
      else nutritionHydrationRetryFocusPending = false;
      const selector = isApp
        ? '.tab-button.active'
        : '.tab-button[data-target="nutrition-panel"]';
      document.querySelector(selector)?.focus();
    }

    function retryAppInitialHydration() {
      const message = $('#app-hydration-message');
      const retry = $('#app-hydration-retry');
      message.textContent = 'Retrying…';
      retry.hidden = true;
      focusHydrationRetryStatus('app');
      const generation = authViewGeneration;
      const pending = loadStatus();
      const requestId = statusRequestId;
      return pending.then(() => {
        if (logoutPending || generation !== authViewGeneration || requestId !== statusRequestId) return;
        finishAppInitialHydration();
      }).catch(() => {
        if (logoutPending || generation !== authViewGeneration || requestId !== statusRequestId) return;
        message.textContent = 'Still unable to load. Check your connection, then retry.';
        retry.hidden = false;
        appHydrationRetryFocusPending = false;
        retry.focus();
      });
    }

    function beginAppInitialHydration(username, requestId = statusRequestId, generation = authViewGeneration) {
      const status = $('#app-hydration-status');
      const message = $('#app-hydration-message');
      const retry = $('#app-hydration-retry');
      if (appHydrationRecoveryTimer !== null) clearTimeout(appHydrationRecoveryTimer);
      appCard.classList.add('is-initial-hydrating');
      if (message) message.textContent = 'Loading your day…';
      if (retry) retry.hidden = true;
      if (status) status.hidden = false;
      const recoveryTimer = setTimeout(() => {
        if (appHydrationRecoveryTimer !== recoveryTimer) return;
        appHydrationRecoveryTimer = null;
        if (logoutPending || generation !== authViewGeneration || requestId !== statusRequestId
          || !appCard.classList.contains('is-initial-hydrating')) return;
        appCard.classList.remove('is-initial-hydrating');
        if (message) message.textContent = 'Some sections are still loading. Check your connection, then retry.';
        if (retry) {
          retry.hidden = false;
          if (appHydrationRetryFocusPending) {
            appHydrationRetryFocusPending = false;
            retry.focus();
          }
        }
      }, HYDRATION_RECOVERY_DELAY_MS);
      appHydrationRecoveryTimer = recoveryTimer;
      showApp(username);
    }

    function finishAppInitialHydration() {
      const status = $('#app-hydration-status');
      const retry = $('#app-hydration-retry');
      if (appHydrationRecoveryTimer !== null) clearTimeout(appHydrationRecoveryTimer);
      appHydrationRecoveryTimer = null;
      appCard.classList.remove('is-initial-hydrating');
      if (retry) retry.hidden = true;
      if (status) status.hidden = true;
      restoreHydrationRetryFocus('app');
    }

    function beginNutritionInitialHydration(requestId = nutritionInitialHydrationRequestId, generation = authViewGeneration) {
      const panel = $('#nutrition-panel');
      const status = $('#nutrition-hydration-status');
      const message = $('#nutrition-hydration-message');
      const retry = $('#nutrition-hydration-retry');
      if (!panel || !status) return;
      if (nutritionHydrationRecoveryTimer !== null) clearTimeout(nutritionHydrationRecoveryTimer);
      panel.classList.add('is-initial-hydrating');
      if (message) message.textContent = 'Loading Nutrition…';
      if (retry) retry.hidden = true;
      status.hidden = false;
      const recoveryTimer = setTimeout(() => {
        if (nutritionHydrationRecoveryTimer !== recoveryTimer) return;
        nutritionHydrationRecoveryTimer = null;
        if (logoutPending || generation !== authViewGeneration
          || requestId !== nutritionInitialHydrationRequestId
          || !panel.classList.contains('is-initial-hydrating')) return;
        nutritionInitialHydrationComplete = true;
        panel.classList.remove('is-initial-hydrating');
        if (message) message.textContent = 'Some sections are still loading. Check your connection, then retry.';
        if (retry) {
          retry.hidden = false;
          if (nutritionHydrationRetryFocusPending) {
            nutritionHydrationRetryFocusPending = false;
            retry.focus();
          }
        }
      }, HYDRATION_RECOVERY_DELAY_MS);
      nutritionHydrationRecoveryTimer = recoveryTimer;
    }

    function finishNutritionInitialHydration() {
      const panel = $('#nutrition-panel');
      const status = $('#nutrition-hydration-status');
      const retry = $('#nutrition-hydration-retry');
      if (!panel || !status) return;
      if (nutritionHydrationRecoveryTimer !== null) clearTimeout(nutritionHydrationRecoveryTimer);
      nutritionHydrationRecoveryTimer = null;
      panel.classList.remove('is-initial-hydrating');
      restoreHydrationRetryFocus('nutrition');
      if (retry) retry.hidden = true;
      status.hidden = true;
    }

    function switchTab(targetId) {
      document.querySelectorAll('.tab-panel').forEach(panel => panel.classList.toggle('hidden', panel.id !== targetId));
      document.querySelectorAll('.tab-button').forEach(button => {
        const isActive = button.dataset.target === targetId;
        button.classList.toggle('active', isActive);
        if (isActive) button.setAttribute('aria-current', 'page');
        else button.removeAttribute('aria-current');
      });
      if (targetId === 'trends-panel') {
        loadHistory().catch(() => {});
        loadCurrentSplitAudit(authViewGeneration);
        loadFourWeekTrainingProposal(authViewGeneration);
        loadWeeklyReview(authViewGeneration);
        loadWeeklyEligibility(authViewGeneration);
        loadWeeklyRecommendation(authViewGeneration);
      }
      if (targetId === 'workouts-panel') {
        // Establish the local draft decision synchronously, before any network
        // request can leave Start exposed long enough to overwrite that draft.
        maybePromptWorkoutResume();
        workoutTabReadyPromise = loadWorkoutTabData();
      }
      if (targetId === 'nutrition-panel') {
        const firstHydration = !nutritionInitialHydrationComplete;
        const generation = authViewGeneration;
        const hydrationRequestId = firstHydration ? ++nutritionInitialHydrationRequestId : nutritionInitialHydrationRequestId;
        if (firstHydration) beginNutritionInitialHydration(hydrationRequestId, generation);
        const nutritionLoads = [
          loadStatus().catch(err => setMessage('#nutrition-message', err.message, 'error')),
          loadNutritionDiary().catch(err => setMessage('#nutrition-message', err.message, 'error')),
          loadSavedMeals().catch(err => setSavedMealMessage(err.message, 'error')),
          loadRecipes().catch(err => setRecipeMessage(err.message, 'error')),
          loadPantry().catch(err => renderTabState('#pantry-shopping-state', 'error', err.message, { retryId: 'pantry-retry', onRetry: loadPantry })),
        ];
        if (firstHydration) {
          Promise.allSettled(nutritionLoads).then(() => {
            if (logoutPending || generation !== authViewGeneration
              || hydrationRequestId !== nutritionInitialHydrationRequestId) return;
            nutritionInitialHydrationComplete = true;
            finishNutritionInitialHydration();
          });
        }
      }
      if (targetId === 'settings-panel') {
        loadGoals().catch(err => setMessage('#goals-message', err.message, 'error'));
        loadCoachingProfile(authViewGeneration);
      }
      // Returning to Today re-derives the meal-aware food label and Resume/Start
      // workout label from the current time and on-device draft.
      if (targetId === 'overview-panel') {
        updateTodayActionLabels();
        refreshCoachNoteForVisibleToday();
        refreshTodayPlanForVisibleToday();
      }
      if (typeof syncSoftwareKeyboardNavigationState === 'function') syncSoftwareKeyboardNavigationState();
      return targetId === 'workouts-panel' ? workoutTabReadyPromise : Promise.resolve();
    }

    // >>> SOFTWARE_KEYBOARD_NAV
    const SOFTWARE_KEYBOARD_MIN_OCCLUSION_PX = 140;
    let softwareKeyboardViewportHeight = window.visualViewport?.height || window.innerHeight || 0;
    let softwareKeyboardViewportWidth = window.visualViewport?.width || window.innerWidth || 0;

    function isSoftwareKeyboardField(element) {
      if (!element || element.disabled || element.readOnly || element.closest?.('.tab-panel.hidden')) return false;
      if (element.isContentEditable) return true;
      const tagName = String(element.tagName || '').toUpperCase();
      if (tagName === 'TEXTAREA') return true;
      if (tagName !== 'INPUT') return false;
      const inputType = String(element.type || 'text').toLowerCase();
      return ['text', 'search', 'email', 'url', 'tel', 'password', 'number'].includes(inputType);
    }

    function clearSoftwareKeyboardNavigationState() {
      document.body.classList.remove('software-keyboard-open');
    }

    function syncSoftwareKeyboardNavigationState() {
      const viewport = window.visualViewport;
      if (!viewport) {
        clearSoftwareKeyboardNavigationState();
        return;
      }
      if (Math.abs(viewport.width - softwareKeyboardViewportWidth) > 1) {
        softwareKeyboardViewportWidth = viewport.width;
        softwareKeyboardViewportHeight = viewport.height;
        clearSoftwareKeyboardNavigationState();
        return;
      }
      softwareKeyboardViewportHeight = Math.max(softwareKeyboardViewportHeight, viewport.height);
      const keyboardFieldFocused = isSoftwareKeyboardField(document.activeElement);
      const viewportOcclusion = softwareKeyboardViewportHeight - viewport.height;
      document.body.classList.toggle(
        'software-keyboard-open',
        keyboardFieldFocused && viewportOcclusion >= SOFTWARE_KEYBOARD_MIN_OCCLUSION_PX,
      );
    }

    function initSoftwareKeyboardNavigation() {
      if (!window.visualViewport) return;
      window.visualViewport.addEventListener('resize', syncSoftwareKeyboardNavigationState);
      window.visualViewport.addEventListener('scroll', syncSoftwareKeyboardNavigationState);
      document.addEventListener('focusin', syncSoftwareKeyboardNavigationState);
      document.addEventListener('focusout', clearSoftwareKeyboardNavigationState);
      window.addEventListener('pagehide', clearSoftwareKeyboardNavigationState);
      window.addEventListener('pageshow', syncSoftwareKeyboardNavigationState);
    }

    initSoftwareKeyboardNavigation();
    // <<< SOFTWARE_KEYBOARD_NAV

    // >>> BODY_ENTRY_NAV
    function openBodyMetricEntry({ updateHash = true } = {}) {
      const entry = $('#body-metric-entry');
      if (!entry) return false;
      switchTab('trends-panel');
      entry.open = true;
      if (updateHash && window.history?.replaceState) {
        history.replaceState(null, '', '#body-metric-entry');
      }
      entry.scrollIntoView({ block: 'start' });
      $('#weight-kg')?.focus({ preventScroll: true });
      return true;
    }

    function openBodyMetricEntryFromHash() {
      const app = $('#app-card');
      if (location.hash !== '#body-metric-entry' || logoutPending || app?.classList.contains('hidden')
          || app?.classList.contains('is-initial-hydrating')) return false;
      return openBodyMetricEntry({ updateHash: false });
    }

    window.addEventListener('hashchange', openBodyMetricEntryFromHash);
    // <<< BODY_ENTRY_NAV

    // >>> TRENDS_HISTORY
    // Recent-logs history plus the S6 (issue #41) truthful Trends chart
    // overview: a body-weight sparkline and a training-activity bar view,
    // built only from finite/valid facts already returned by GET
    // /api/history. buildWeightTrend/buildWorkoutActivity are pure (no DOM,
    // no network) so they are Node-testable in isolation; render* functions
    // turn that data into markup, escaping any interpolated date text.
    function renderList(title, items, formatter) {
      const rows = items.length ? items.map(formatter).join('') : '<li class="muted">Nothing logged yet.</li>';
      return `<article><h3>${title}</h3><ul class="history-list">${rows}</ul></article>`;
    }

    function ymdUtcMs(value) {
      if (typeof value !== 'string') return null;
      const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
      if (!match) return null;
      const year = Number(match[1]);
      const month = Number(match[2]);
      const day = Number(match[3]);
      if (year < 1) return null;
      const parsed = new Date(`${value}T00:00:00Z`);
      const time = parsed.getTime();
      if (!Number.isFinite(time)) return null;
      return parsed.getUTCFullYear() === year
        && parsed.getUTCMonth() + 1 === month
        && parsed.getUTCDate() === day
        ? time
        : null;
    }

    function isValidYmd(value) {
      return ymdUtcMs(value) !== null;
    }

    function finiteWeightOrNull(value) {
      const n = Number(value);
      return Number.isFinite(n) && n > 0 ? n : null;
    }

    function compareByDateThenId(a, b) {
      if (a.date !== b.date) return a.date < b.date ? -1 : 1;
      return (Number(a.id) || 0) - (Number(b.id) || 0);
    }

    function buildWeightTrend(bodyMetrics) {
      const valid = (Array.isArray(bodyMetrics) ? bodyMetrics : [])
        .filter(item => item && isValidYmd(item.date))
        .map(item => ({ date: item.date, id: item.id, weight_kg: finiteWeightOrNull(item.weight_kg) }))
        .filter(item => item.weight_kg !== null)
        .sort(compareByDateThenId);
      if (valid.length < 2) {
        const message = 'This view checks valid weights from up to the latest 8 body records. Not enough weight history yet — log at least two measurements with a weight to see a trend.';
        return { insufficient: true, points: [], caption: message, summary: message };
      }
      const weights = valid.map(p => p.weight_kg);
      const min = Math.min(...weights);
      const max = Math.max(...weights);
      const first = valid[0];
      const last = valid[valid.length - 1];
      const delta = Math.round((last.weight_kg - first.weight_kg) * 10) / 10;
      const direction = delta > 0 ? 'up' : delta < 0 ? 'down' : 'flat';
      const magnitude = Math.abs(delta);
      const daySpan = Math.round((ymdUtcMs(last.date) - ymdUtcMs(first.date)) / 86400000);
      const spanWord = `${daySpan} day${daySpan === 1 ? '' : 's'}`;
      // Concise, visible trend summary: direction + exact delta + date span.
      // Every individual value moves to `caption` (the sr-only exhaustive
      // accessible equivalent) so the visible text stops crowding the
      // screen, per Luka's v51 real-iPhone feedback.
      const summary = direction === 'flat'
        ? `Weight flat over ${spanWord}: ${first.weight_kg} kg on ${first.date} → ${last.weight_kg} kg on ${last.date} (${valid.length} points plotted).`
        : `Weight ${direction} ${magnitude} kg over ${spanWord}: ${first.weight_kg} kg on ${first.date} → ${last.weight_kg} kg on ${last.date} (${valid.length} points plotted).`;
      const legacySummary = direction === 'flat'
        ? `Weight flat: ${first.weight_kg} kg on ${first.date} → ${last.weight_kg} kg on ${last.date} (${valid.length} points).`
        : `Weight ${direction} ${magnitude} kg: ${first.weight_kg} kg on ${first.date} → ${last.weight_kg} kg on ${last.date} (${valid.length} points).`;
      const pointSummary = valid.map(point => `${point.date}: ${point.weight_kg} kg`).join('; ');
      const caption = `${legacySummary} This chart uses valid weights from up to the latest 8 body records: ${pointSummary}.`;
      return { insufficient: false, points: valid, min, max, first, last, delta, direction, caption, summary };
    }

    // Minimum horizontal gap (SVG user units) between two adjacent text
    // labels before the later one is skipped. Deterministic and density
    // aware: dense data still plots every dot/value, it just stops showing
    // every label once labels would overlap. The first and last labels
    // (the anchors used in the trend summary) always render.
    const TREND_LABEL_MIN_GAP = 34;

    function renderWeightTrendChart(trend) {
      if (!trend || trend.insufficient) return '<p class="trend-empty" aria-hidden="true">–</p>';
      const w = 320, h = 150, padL = 34, padR = 10, padT = 14, padB = 26;
      const plotW = w - padL - padR;
      const plotH = h - padT - padB;
      const span = trend.max - trend.min;
      const times = trend.points.map(p => ymdUtcMs(p.date));
      const firstTime = times[0];
      const timeSpan = times[times.length - 1] - firstTime;
      const coords = trend.points.map((p, i) => ({
        x: padL + (timeSpan > 0 ? ((times[i] - firstTime) / timeSpan) * plotW : plotW / 2),
        y: padT + (span > 0 ? (1 - (p.weight_kg - trend.min) / span) * plotH : plotH / 2),
        point: p,
      }));

      // Y axis: min/max kg gridlines + labels (a single mid tick when the
      // trend is perfectly flat, since there is no span to divide).
      const yTicks = span > 0
        ? [{ value: trend.max, y: padT }, { value: trend.min, y: padT + plotH }]
        : [{ value: trend.points[0].weight_kg, y: padT + plotH / 2 }];
      const yAxis = yTicks.map(t => `<line x1="${padL}" y1="${t.y.toFixed(1)}" x2="${(w - padR).toFixed(1)}" y2="${t.y.toFixed(1)}" class="trend-gridline"></line><text x="${(padL - 4).toFixed(1)}" y="${t.y.toFixed(1)}" class="trend-axis-label trend-axis-y">${t.value}</text>`).join('');

      // Reserve room for both endpoint labels before rendering any interior
      // labels. A one-pass "always show the last label" rule can otherwise
      // crowd the final interior label against the endpoint (the v52 phone QA
      // caught 08-20 and 08-26 only 21.5 SVG units apart).
      function collisionSafeLabelIndices() {
        if (!coords.length) return new Set();
        const lastIndex = coords.length - 1;
        const selected = [0];
        for (let i = 1; i < lastIndex; i += 1) {
          const enoughFromPrevious = coords[i].x - coords[selected[selected.length - 1]].x >= TREND_LABEL_MIN_GAP;
          const reservesFinalEndpoint = coords[lastIndex].x - coords[i].x >= TREND_LABEL_MIN_GAP;
          if (enoughFromPrevious && reservesFinalEndpoint) selected.push(i);
        }
        if (lastIndex > 0) selected.push(lastIndex);
        return new Set(selected);
      }
      const visibleLabelIndices = collisionSafeLabelIndices();

      // X axis: a tick per point; labels use the collision-safe index set.
      const xAxis = coords.map((c, i) => {
        const label = visibleLabelIndices.has(i) ? `<text x="${c.x.toFixed(1)}" y="${(h - 6).toFixed(1)}" class="trend-axis-label trend-axis-x">${escapeHtml(String(c.point.date).slice(5))}</text>` : '';
        return `<line x1="${c.x.toFixed(1)}" y1="${(padT + plotH).toFixed(1)}" x2="${c.x.toFixed(1)}" y2="${(padT + plotH + 4).toFixed(1)}" class="trend-tick"></line>${label}`;
      }).join('');

      // Per-point values use the same collision-safe set. Every dot remains
      // plotted, and every omitted visible value remains present in the
      // authoritative screen-reader detail immediately below the chart.
      const pointLabels = coords.map((c, i) => visibleLabelIndices.has(i)
        ? `<text x="${c.x.toFixed(1)}" y="${(c.y - 6).toFixed(1)}" class="trend-point-label">${c.point.weight_kg}</text>`
        : '').join('');

      const polyPoints = coords.map(c => `${c.x.toFixed(2)},${c.y.toFixed(2)}`).join(' ');
      const dots = coords.map((c, i) => {
        const isEdge = i === 0 || i === coords.length - 1;
        return `<circle cx="${c.x.toFixed(2)}" cy="${c.y.toFixed(2)}" r="${isEdge ? 3.4 : 2.6}" class="trend-dot${isEdge ? ' trend-dot-endpoint' : ''}"></circle>`;
      }).join('');

      return `<svg viewBox="0 0 ${w} ${h}" class="trend-svg" aria-hidden="true" focusable="false">${yAxis}${xAxis}<polyline points="${polyPoints}" class="trend-line" fill="none"></polyline>${dots}${pointLabels}</svg>`;
    }

    // --- 12-week training-activity calendar --------------------------------
    // Consumes GET /api/activity-calendar (see app/activity_calendar.py),
    // not the bounded Recent-logs history fetch, so a sparse training
    // history reads as a truthful calendar with visible gaps instead of
    // implying the user trains every day (Luka's v51 real-iPhone feedback).

    const CALENDAR_WEEKDAY_LABELS = ['M', 'T', 'W', 'T', 'F', 'S', 'S'];
    const CALENDAR_MONTH_LABELS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

    function calendarSessionLevel(sessions) {
      if (!Number.isFinite(sessions) || sessions <= 0) return 0;
      if (sessions === 1) return 1;
      if (sessions === 2) return 2;
      return 3;
    }

    function buildActivityCalendarView(calendar) {
      const rawDays = Array.isArray(calendar && calendar.days) ? calendar.days : [];
      const days = rawDays
        .filter(d => d && isValidYmd(d.date))
        .map(d => {
          const future = !!d.future;
          const sessionsNum = Number(d.sessions);
          const sessions = !future && Number.isFinite(sessionsNum) && sessionsNum > 0 ? Math.trunc(sessionsNum) : 0;
          return { date: d.date, sessions, future };
        });
      if (days.length === 0) {
        const message = 'No training-calendar data available.';
        return { empty: true, weeks: [], monthLabels: [], summary: message, detail: message };
      }
      const weeks = [];
      for (let i = 0; i < days.length; i += 7) weeks.push(days.slice(i, i + 7));

      const monthLabels = weeks.map((week, i) => {
        const monthNum = Number(week[0].date.slice(5, 7));
        if (i === 0) return CALENDAR_MONTH_LABELS[monthNum - 1] || '';
        const prevMonthNum = Number(weeks[i - 1][0].date.slice(5, 7));
        return monthNum !== prevMonthNum ? (CALENDAR_MONTH_LABELS[monthNum - 1] || '') : '';
      });

      const loggedDays = days.filter(d => d.sessions > 0);
      const totalSessions = Number.isFinite(Number(calendar.total_sessions)) ? Number(calendar.total_sessions) : loggedDays.reduce((sum, d) => sum + d.sessions, 0);
      const loggedDayCount = Number.isFinite(Number(calendar.logged_day_count)) ? Number(calendar.logged_day_count) : loggedDays.length;
      const startDate = typeof calendar.start_date === 'string' ? calendar.start_date : days[0].date;
      const endDate = typeof calendar.end_date === 'string' ? calendar.end_date : days[days.length - 1].date;
      const weekCount = weeks.length;

      const summary = `Training calendar, last ${weekCount} weeks (${startDate} to ${endDate}): ${totalSessions} session${totalSessions === 1 ? '' : 's'} across ${loggedDayCount} logged day${loggedDayCount === 1 ? '' : 's'}.`;
      const detail = loggedDays.length
        ? `Logged days: ${loggedDays.map(d => `${d.date}: ${d.sessions} session${d.sessions === 1 ? '' : 's'}`).join('; ')}. Days without a color are not logged; future days are excluded from coloring.`
        : 'No sessions logged in this period. Days without a color are not logged; future days are excluded from coloring.';

      return { empty: false, weeks, monthLabels, totalSessions, loggedDayCount, startDate, endDate, weekCount, summary, detail };
    }

    function renderActivityCalendarChart(view) {
      if (!view || view.empty) return '<p class="trend-empty" aria-hidden="true">–</p>';
      const monthsRow = `<div class="calendar-months">${view.monthLabels.map(label => `<span class="calendar-month-label">${label}</span>`).join('')}</div>`;
      const weekdayCol = `<div class="calendar-weekdays">${CALENDAR_WEEKDAY_LABELS.map(l => `<span class="calendar-weekday-label">${l}</span>`).join('')}</div>`;
      const grid = `<div class="calendar-grid">${view.weeks.map(week => `<span class="calendar-week-col">${week.map(day => {
        const level = calendarSessionLevel(day.sessions);
        const cls = day.future ? 'calendar-cell calendar-future' : `calendar-cell calendar-level-${level}`;
        const text = !day.future && day.sessions > 0 ? day.sessions : '';
        return `<span class="${cls}">${text}</span>`;
      }).join('')}</span>`).join('')}</div>`;
      const legend = `<div class="calendar-legend">${[0, 1, 2, 3].map(level => `<span class="calendar-legend-item"><span class="calendar-cell calendar-level-${level}"></span>${level === 3 ? '3+' : level}</span>`).join('')}</div>`;
      return `<div class="calendar-wrap">${monthsRow}<div class="calendar-body">${weekdayCol}${grid}</div>${legend}</div>`;
    }

    function renderTrendsCharts(data, calendar) {
      renderWeightTrend(data);
      renderActivityCalendar(calendar);
    }

    function renderWeightTrend(data) {
      const weightTrend = buildWeightTrend((data && data.body_metrics) || []);
      $('#weight-trend-chart').innerHTML = renderWeightTrendChart(weightTrend);
      $('#weight-trend-caption').textContent = weightTrend.summary;
      $('#weight-trend-detail').textContent = weightTrend.caption;
    }

    function renderActivityCalendar(calendar) {
      const activityView = buildActivityCalendarView(calendar);
      $('#workout-activity-chart').innerHTML = renderActivityCalendarChart(activityView);
      $('#workout-activity-caption').textContent = activityView.summary;
      $('#workout-activity-detail').textContent = activityView.detail;
    }

    function clearHistoryData() {
      latestHistory = { nutrition_days: [], body_metrics: [], workouts: [] };
      historyLists.innerHTML = '';
      renderBodyMetricHistory([]);
      $('#weight-trend-chart').innerHTML = '';
      $('#weight-trend-caption').textContent = '';
      $('#weight-trend-detail').textContent = '';
      clearTabState('#trends-history-state');
    }

    function clearActivityCalendar() {
      $('#workout-activity-chart').innerHTML = '';
      $('#workout-activity-caption').textContent = '';
      $('#workout-activity-detail').textContent = '';
    }

    function clearHistory() {
      // Logout/auth change: every surface is derived from private logging
      // data, so wipe it immediately and invalidate both reads in flight.
      historyRequestId += 1;
      clearHistoryData();
      clearActivityCalendar();
    }

    function renderBodyMetricHistory(items) {
      const bodyHistory = $('#body-history');
      if (!bodyHistory) return;
      bodyHistory.innerHTML = items.length ? items.map(item => `
        <article class="timeline-item">
          <div><strong>${escapeHtml(String(item.date || 'Undated'))}</strong><span>${item.weight_kg != null ? `${escapeHtml(String(item.weight_kg))} kg` : 'No weight'}${item.body_fat_pct != null ? ` · ${escapeHtml(String(item.body_fat_pct))}% body fat` : ''}${item.waist_cm != null ? ` · ${escapeHtml(String(item.waist_cm))} cm waist` : ''}</span></div>
          <div class="mini-actions"><button type="button" class="secondary compact" data-action="edit-body" data-id="${escapeHtml(String(item.id))}" aria-label="Edit body metric from ${escapeHtml(String(item.date || 'unknown date'))}">Edit</button><button type="button" class="danger compact" data-action="delete-body" data-server-write data-online-required data-id="${escapeHtml(String(item.id))}" aria-label="Delete body metric from ${escapeHtml(String(item.date || 'unknown date'))}">Delete</button></div>
        </article>`).join('') : '<p class="muted">No recent body metrics yet. Save your first entry above.</p>';
    }

    function renderHistory(data) {
      latestHistory = data;
      renderBodyMetricHistory(data.body_metrics || []);
      historyLists.innerHTML = `
        ${renderList('Nutrition', data.nutrition_days || [], item => `<li><strong>${item.date}</strong><span>${escapeHtml(nutrientSummaryText(item, ['calories', 'protein_g']))}</span><div class="mini-actions">${item.source === 'entries' ? `<button type="button" class="secondary" data-action="open-nutrition-diary" data-online-required data-date="${item.date}">Open diary</button>` : item.source === 'summary' ? `<button type="button" class="secondary" data-action="edit-nutrition" data-date="${item.date}">Edit</button><button type="button" class="danger" data-action="delete-nutrition" data-server-write data-online-required data-date="${item.date}">Delete summary</button>` : ''}</div></li>`)}
        ${renderList('Body', data.body_metrics || [], item => `<li><strong>${item.date}</strong><span>${item.weight_kg != null ? `${item.weight_kg} kg` : 'No weight'}${item.body_fat_pct != null ? ` / ${item.body_fat_pct}%` : ''}</span><div class="mini-actions"><button type="button" class="secondary" data-action="edit-body" data-id="${item.id}">Edit</button><button type="button" class="danger" data-action="delete-body" data-server-write data-online-required data-id="${item.id}">Delete</button></div></li>`)}
        ${renderList('Workouts', data.workouts || [], item => `<li><strong>${item.date}</strong><span>${escapeHtml(item.title)} · ${item.set_count} set${item.set_count === 1 ? '' : 's'}</span><div class="mini-actions"><button type="button" class="secondary" data-action="edit-workout" data-online-required data-id="${item.id}">Edit</button><button type="button" class="danger" data-action="delete-workout" data-server-write data-online-required data-id="${item.id}" aria-label="Delete workout ${escapeHtml(String(item.title))} from ${escapeHtml(String(item.date))}">Delete</button></div></li>`)}
      `;
    }

    async function loadHistory() {
      if (logoutPending) return;
      const requestId = ++historyRequestId;
      const generation = authViewGeneration;
      renderTabState('#trends-history-state', 'loading', 'Loading recent logs…');
      const [historyResult, calendarResult] = await Promise.allSettled([
        api('/api/history?limit=8'),
        api('/api/activity-calendar'),
      ]);
      if (logoutPending || requestId !== historyRequestId || generation !== authViewGeneration) return;
      let error = null;
      if (historyResult.status === 'fulfilled') {
        const data = historyResult.value;
        renderHistory(data);
        renderWeightTrend(data);
        renderWorkoutHistory(data.workouts || []);
      } else {
        clearHistoryData();
        error = historyResult.reason;
      }
      if (calendarResult.status === 'fulfilled') {
        renderActivityCalendar(calendarResult.value);
      } else {
        clearActivityCalendar();
        error ||= calendarResult.reason;
      }
      if (error) {
        const message = historyResult.status === 'rejected' && calendarResult.status === 'rejected'
          ? "Couldn't load recent logs or the training calendar."
          : historyResult.status === 'rejected'
            ? "Couldn't load recent logs. Training calendar is still available."
            : "Couldn't load the training calendar. Recent logs are still available.";
        renderTabState('#trends-history-state', 'error', message, { retryId: 'trends-history-retry', onRetry: () => loadHistory() });
        const failure = new Error(error?.message || 'History unavailable.');
        failure.healthOsHistoryUnavailable = historyResult.status === 'rejected';
        failure.healthOsCalendarUnavailable = calendarResult.status === 'rejected';
        throw failure;
      }
      clearTabState('#trends-history-state');
    }
    // <<< TRENDS_HISTORY

    // >>> NUTRIENT_KNOWLEDGE_UI
    const NUTRIENT_UI = Object.freeze({
      calories: Object.freeze({ label: 'Calories', noun: 'calories', unit: 'kcal' }),
      protein_g: Object.freeze({ label: 'Protein', noun: 'protein', unit: 'g' }),
      carbs_g: Object.freeze({ label: 'Carbs', noun: 'carbs', unit: 'g' }),
      fat_g: Object.freeze({ label: 'Fat', noun: 'fat', unit: 'g' }),
      fiber_g: Object.freeze({ label: 'Fiber', noun: 'fiber', unit: 'g' }),
      sugar_g: Object.freeze({ label: 'Sugar', noun: 'sugar', unit: 'g' }),
      saturated_fat_g: Object.freeze({ label: 'Saturated fat', noun: 'saturated fat', unit: 'g' }),
      sodium_mg: Object.freeze({ label: 'Sodium', noun: 'sodium', unit: 'mg' }),
    });
    function nutrientNumber(value) {
      if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return null;
      return value;
    }
    function validNutrientFact(fact) {
      if (!fact || typeof fact !== 'object') return null;
      const names = ['known_count', 'unknown_count', 'unverified_count'];
      if (!names.every(name => Number.isInteger(fact[name]) && fact[name] >= 0)) return null;
      const knownTotal = fact.known_total == null ? null : nutrientNumber(fact.known_total);
      if (fact.known_total != null && knownTotal == null) return null;
      if ((fact.known_count === 0) !== (knownTotal == null)) return null;
      const expected = fact.known_count > 0 && fact.unknown_count === 0 && fact.unverified_count === 0 ? knownTotal : null;
      if (fact.value !== expected) return null;
      return { ...fact, known_total: knownTotal, value: expected };
    }
    function nutrientRecordedValue(record, key) {
      const values = record && record.totals && typeof record.totals === 'object' ? record.totals : record;
      return nutrientNumber(values && values[key]);
    }
    function nutrientView(record, key) {
      const spec = NUTRIENT_UI[key];
      if (!spec) return { state: 'unknown', value: null, text: 'Unknown', explanation: 'Nutrient is not supported.' };
      const fact = validNutrientFact(record && record.nutrient_knowledge && record.nutrient_knowledge[key]);
      const recorded = nutrientRecordedValue(record, key);
      const amount = value => `${fmtNutrient(value)} ${spec.unit}`;
      if (!fact) {
        return recorded == null
          ? { state: 'unverified', value: null, text: `Unknown ${spec.noun}`, explanation: `${spec.label} completeness is unverified.`, disclosureStatus: 'Completeness unverified' }
          : { state: 'unverified', value: null, text: `Recorded ${amount(recorded)} · completeness unverified`, explanation: `${spec.label} was recorded before nutrient completeness was verified.`, disclosureStatus: 'Completeness unverified' };
      }
      const observations = fact.known_count + fact.unknown_count + fact.unverified_count;
      if (observations === 0) return { state: 'empty', value: null, text: `Unknown ${spec.noun}`, explanation: `No ${spec.noun} observation was logged.`, disclosureStatus: 'No observations logged' };
      if (fact.value != null) return { state: 'known', value: fact.value, text: `${amount(fact.value)}${key === 'sugar_g' ? ' sugar' : ''}`, explanation: `${spec.label} is known for all ${fact.known_count} recorded observation${fact.known_count === 1 ? '' : 's'}.`, disclosureStatus: null };
      const coverage = `${fact.known_count} known, ${fact.unknown_count} unknown, ${fact.unverified_count} unverified`;
      if (fact.known_total != null) return { state: 'mixed', value: null, text: `${amount(fact.known_total)} known · incomplete`, explanation: `${spec.label} coverage is incomplete: ${coverage}.`, disclosureStatus: `Incomplete · ${fact.known_count} of ${observations} observations known` };
      if (fact.unverified_count > 0) return { state: 'unverified', value: null, text: recorded == null ? `Unknown ${spec.noun} · completeness unverified` : `Recorded ${amount(recorded)} · completeness unverified`, explanation: `${spec.label} coverage is unverified: ${coverage}.`, disclosureStatus: 'Completeness unverified' };
      return { state: 'unknown', value: null, text: `Unknown ${spec.noun}`, explanation: `${spec.label} was not provided: ${coverage}.`, disclosureStatus: null };
    }
    function nutrientPresentation(record, keys = ['calories', 'protein_g', 'carbs_g', 'fat_g']) {
      const items = keys.map(key => ({ key, label: NUTRIENT_UI[key].label, ...nutrientView(record, key) }));
      const knownCount = items.filter(item => item.state === 'known').length;
      const totalCount = items.length;
      return {
        items, knownCount, totalCount,
        status: knownCount === totalCount
          ? 'Complete'
          : `${knownCount} of ${totalCount} nutrients complete`,
      };
    }
    function nutrientEscapeHtml(value) {
      return String(value).replace(/[&<>"']/g, character => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;',
      })[character]);
    }
    function compactNutrientMarkup(record, keys = ['calories', 'protein_g'], { status = true, statusKeys = keys } = {}) {
      const presentation = nutrientPresentation(record, keys);
      const statusPresentation = statusKeys === keys ? presentation : nutrientPresentation(record, statusKeys);
      const items = presentation.items.map(item => `<span class="nutrient-compact-item"><span class="nutrient-label">${nutrientEscapeHtml(item.label)}</span><span class="nutrient-value">${nutrientEscapeHtml(item.text)}</span></span>`).join('');
      return `<span class="nutrient-compact">${items}${status ? `<small class="nutrient-status">${nutrientEscapeHtml(statusPresentation.status)}</small>` : ''}</span>`;
    }
    function nutrientDisclosureMarkup(record, keys = Object.keys(NUTRIENT_UI), label = 'Nutrient details') {
      const presentation = nutrientPresentation(record, keys);
      const hasCoverageExceptions = presentation.items.some(item => item.state !== 'known');
      const rows = presentation.items.map(item => `<li><span class="nutrient-label">${nutrientEscapeHtml(item.label)}</span><span class="nutrient-value">${nutrientEscapeHtml(item.text)}</span>${item.disclosureStatus ? `<small>${nutrientEscapeHtml(item.disclosureStatus)}</small>` : ''}</li>`).join('');
      const note = hasCoverageExceptions ? '<p class="nutrient-coverage-note" role="note">Coverage counts refer to recorded observations. Missing values are unknown, not zero.</p>' : '';
      return `<details class="nutrient-details"><summary>${nutrientEscapeHtml(label)}</summary><ul>${rows}</ul>${note}</details>`;
    }
    function nutrientSummaryText(record, keys = ['calories', 'protein_g', 'carbs_g', 'fat_g']) {
      const presentation = nutrientPresentation(record, keys);
      return `${presentation.items.map(item => `${item.label}: ${item.text}`).join(' · ')} · ${presentation.status}`;
    }
    function nutrientGoalView(record, key, target) {
      const view = nutrientView(record, key);
      const targetValue = nutrientNumber(Number(target));
      if (view.state !== 'known' || targetValue == null || targetValue <= 0) {
        return { available: false, value: null, target: targetValue, remaining: null, percent: null, complete: false };
      }
      const remaining = targetValue - view.value;
      return { available: true, value: view.value, target: targetValue, remaining,
        percent: Math.min(100, Math.round((view.value / targetValue) * 100)), complete: view.value >= targetValue };
    }
    function catalogKnowledge(food) {
      return Object.fromEntries(Object.keys(NUTRIENT_UI).map(key => {
        const sourceKey = key === 'calories' ? 'calories_kcal' : key;
        const value = nutrientNumber(food && food[sourceKey]);
        return [key, value == null
          ? { known_total: null, known_count: 0, unknown_count: 1, unverified_count: 0, value: null }
          : { known_total: value, known_count: 1, unknown_count: 0, unverified_count: 0, value }];
      }));
    }
    function nutrientRecordFromValues(values = {}) {
      const record = { ...values };
      record.nutrient_knowledge = Object.fromEntries(Object.keys(NUTRIENT_UI).map(key => {
        const value = nutrientNumber(values[key]);
        return [key, value == null
          ? { known_total: null, known_count: 0, unknown_count: 1, unverified_count: 0, value: null }
          : { known_total: value, known_count: 1, unknown_count: 0, unverified_count: 0, value }];
      }));
      return record;
    }
    function catalogNutrientRecord(item) {
      return { ...item, calories: item?.calories_kcal, nutrient_knowledge: catalogKnowledge(item) };
    }
    function catalogCalorieText(item) {
      const view = nutrientView(catalogNutrientRecord(item), 'calories');
      return `${view.text}${view.state === 'known' ? ' / 100 g' : ` (${view.explanation})`}`;
    }
    function correctionPreviewRecord(review) {
      return { ...review.after, nutrient_knowledge: review.after_nutrient_knowledge };
    }
    function recipeReceiptAction(result) {
      const record = {
        totals: result.reviewed_totals ?? result.plan?.totals,
        nutrient_knowledge: result.reviewed_nutrient_knowledge ?? result.plan?.nutrient_knowledge,
      };
      const calories = nutrientView(record, 'calories').text;
      return result.duplicate
        ? `Already logged · reviewed when logged: ${calories}`
        : `Logged ${calories}`;
    }
    // <<< NUTRIENT_KNOWLEDGE_UI

    function progressBar(label, record, key, target, unit = '') {
      const view = nutrientView(record, key);
      const goal = nutrientGoalView(record, key, target);
      const presentation = nutrientPresentation(record, [key]);
      const detail = view.state === 'known' ? '' : nutrientDisclosureMarkup(record, [key], `${label} details`);
      if (!goal.available) {
        return `<article class="macro-card no-target"><div class="macro-row"><strong class="nutrient-label">${label}</strong></div><span class="macro-amount nutrient-value">${escapeHtml(view.text)}</span><small class="nutrient-status">${escapeHtml(presentation.status)}</small>${detail}</article>`;
      }
      return `<article class="macro-card"><div class="macro-row"><strong class="nutrient-label">${label}</strong><span class="nutrient-value">${goal.value} / ${goal.target}${unit} · ${goal.percent}%</span></div><small class="nutrient-status">${escapeHtml(presentation.status)}</small><div class="progress-track" role="progressbar" aria-label="${label}" aria-valuemin="0" aria-valuemax="${goal.target}" aria-valuenow="${goal.value}"><div class="progress-fill" style="width:${goal.percent}%"></div></div></article>`;
    }

    function renderNutritionDashboard(data) {
      const el = $('#nutrition-dashboard');
      if (!el) return;
      const nutrition = data.nutrition || {};
      const goals = data.goals || {};
      el.innerHTML = `
        ${progressBar('Calories', nutrition, 'calories', goals.calorie_target, ' kcal')}
        ${progressBar('Protein', nutrition, 'protein_g', goals.protein_target_g, 'g')}
        ${progressBar('Carbs', nutrition, 'carbs_g', null, 'g')}
        ${progressBar('Fat', nutrition, 'fat_g', null, 'g')}
        ${progressBar('Fiber', nutrition, 'fiber_g', null, 'g')}
      `;
    }

    function macroLine(record = {}) {
      return nutrientSummaryText(record);
    }

    function renderNutritionDiary(diary) {
      const el = $('#nutrition-diary');
      if (!el) return;
      const meals = diary.meals || {};
      const hasEntries = Object.values(meals).some(group => group?.entries?.length);
      const allKeys = Object.keys(NUTRIENT_UI);
      const dailyMarkup = hasEntries
        ? `${compactNutrientMarkup(diary, ['calories', 'protein_g'], { statusKeys: allKeys })}${nutrientDisclosureMarkup(diary, allKeys, 'Daily nutrient details')}`
        : '<strong>No food logged</strong>';
      el.innerHTML = `<div class="diary-total"><span>Daily total</span><div>${dailyMarkup}</div></div>` +
        ['Breakfast', 'Lunch', 'Dinner', 'Snacks'].map(meal => {
          const group = meals[meal] || { entries: [], totals: {} };
          const rows = group.entries.length ? group.entries.map(entry => `
            <article class="food-entry">
              <div class="food-entry-content"><strong>${escapeHtml(entry.food_name)}</strong><span>${escapeHtml(entry.serving || 'No serving')}</span>${entry.notes ? `<small>${escapeHtml(entry.notes)}</small>` : ''}${entry.user_corrected ? '<small>User corrected · original source retained</small>' : ''}${compactNutrientMarkup(entry, ['calories', 'protein_g'], { statusKeys: allKeys })}${nutrientDisclosureMarkup(entry, allKeys, `${entry.food_name} nutrient details`)}</div>
              <div class="mini-actions">
                <button type="button" class="secondary compact" data-action="edit-nutrition-entry" data-online-required data-id="${entry.id}" aria-label="Edit logged entry ${escapeHtml(entry.food_name)}">Edit</button>
                <button type="button" class="secondary compact" data-action="repeat-nutrition-entry" data-online-required data-id="${entry.id}" aria-label="Duplicate ${escapeHtml(entry.food_name)}">Duplicate</button>
                <button type="button" class="danger compact" data-action="delete-nutrition-entry" data-server-write data-id="${entry.id}" aria-label="Delete ${escapeHtml(entry.food_name)}">Delete</button>
              </div>
            </article>
          `).join('') : '<p class="muted">No foods yet.</p>';
          const groupMarkup = group.entries.length
            ? `${compactNutrientMarkup(group, ['calories', 'protein_g'], { statusKeys: allKeys })}${nutrientDisclosureMarkup(group, allKeys, `${meal} nutrient details`)}`
            : '<span>No food logged</span>';
          return `<section class="meal-group"><header><h3>${meal}</h3><div>${groupMarkup}</div></header>${rows}</section>`;
        }).join('');
      if (diary.deleted_entries?.length) el.innerHTML += `<section aria-label="Recently deleted entries"><p>Recently deleted · Undo available for 10 minutes.</p>${diary.deleted_entries.map(entry => `<button type="button" class="secondary" data-action="undo-nutrition-entry" data-server-write data-id="${entry.id}" aria-label="Undo deletion of ${escapeHtml(entry.food_name)}">Undo ${escapeHtml(entry.food_name)}</button>`).join('')}</section>`;
    }

    async function loadNutritionDiary() {
      if (logoutPending) return;
      if ($('#nutrition-panel').classList.contains('hidden')) return;
      const requestId = ++nutritionDiaryRequestId;
      const generation = authViewGeneration;
      const date = $('#nutrition-date').value;
      $('#nutrition-selected-heading').textContent = `Nutrition · ${date}`;
      $('#nutrition-diary-heading').textContent = `Food diary · ${date}`;
      $('#nutrition-dashboard').innerHTML = '';
      $('#nutrition-diary').innerHTML = '';
      if (!date) {
        $('#nutrition-selected-heading').textContent = 'Nutrition';
        $('#nutrition-diary-heading').textContent = 'Food diary';
        renderTabState('#nutrition-diary-state', 'error', 'Choose a diary date to load Nutrition.');
        return;
      }
      const owns = () => !logoutPending && requestId === nutritionDiaryRequestId
        && generation === authViewGeneration && $('#nutrition-date').value === date;
      renderTabState('#nutrition-diary-state', 'loading', `Loading Nutrition for ${date}…`);
      try {
        const [diary, summary] = await Promise.all([
          api(`/api/nutrition/${date}/entries`),
          api(`/api/status?date=${date}`),
        ]);
        if (!owns()) return;
        if (diary.date !== date || summary.today !== date) throw new Error('Nutrition date did not match. Please retry.');
        clearTabState('#nutrition-diary-state');
        renderNutritionDashboard(summary);
        renderNutritionDiary(diary);
        return diary;
      } catch (err) {
        if (!owns()) return;
        renderTabState('#nutrition-diary-state', 'error', `Could not load Nutrition for ${date}.`, { retryId: 'nutrition-diary-retry', onRetry: () => loadNutritionDiary() });
        throw err;
      }
    }

    function renderWorkoutHistory(workouts) {
      const el = $('#workout-history');
      if (!el) return;
      el.innerHTML = workouts.length ? workouts.map(item => `
        <article class="timeline-item">
          <div><strong>${escapeHtml(item.title)}</strong><span>${item.date} · ${item.set_count} set${item.set_count === 1 ? '' : 's'}</span></div>
          <div class="mini-actions"><button type="button" class="secondary" data-action="edit-workout" data-online-required data-id="${item.id}">Edit</button><button type="button" class="danger" data-action="delete-workout" data-server-write data-online-required data-id="${item.id}" aria-label="Delete workout ${escapeHtml(String(item.title))} from ${escapeHtml(String(item.date))}">Delete</button></div>
        </article>`).join('') : '<p class="muted">No workouts logged yet.</p>';
    }

    function renderGoals(goals) {
      setNumberValue('#goal-calories', goals.calorie_target);
      setNumberValue('#goal-protein', goals.protein_target_g);
      setNumberValue('#goal-weight', goals.body_weight_target_kg);
      setNumberValue('#goal-workouts', goals.workouts_per_week);
      setValue('#goal-notes', goals.notes || '');
    }

    async function loadGoals() {
      if (logoutPending) return;
      const requestId = ++goalsRequestId;
      const generation = authViewGeneration;
      renderGoals({});
      renderTabState('#settings-tab-state', 'loading', 'Loading goals…');
      let data;
      try {
        data = await api('/api/goals');
      } catch (err) {
        if (logoutPending || requestId !== goalsRequestId || generation !== authViewGeneration) return;
        renderTabState('#settings-tab-state', 'error', "Couldn't load goals.", { retryId: 'settings-tab-retry', onRetry: () => loadGoals() });
        throw err;
      }
      if (logoutPending || requestId !== goalsRequestId || generation !== authViewGeneration) return;
      clearTabState('#settings-tab-state');
      renderGoals(data.goals || {});
    }

    // >>> COACHING_PROFILE
    // Versioned coaching profile (issue #74). Every save appends one complete
    // revision; nothing here writes goals, templates, workouts, or diary data.
    // A list field distinguishes "not answered" (null) from "reviewed, none"
    // ([]) via its own Answered checkbox, so the two never collapse together.
    const COACHING_PROFILE_LIST_FIELDS = Object.freeze([
      Object.freeze({ key: 'equipment', text: '#profile-equipment', answered: '#profile-equipment-answered' }),
      Object.freeze({ key: 'exercise_preferences', text: '#profile-exercise-preferences', answered: '#profile-exercise-preferences-answered' }),
      Object.freeze({ key: 'constraints', text: '#profile-constraints', answered: '#profile-constraints-answered' }),
    ]);
    const COACHING_PROFILE_CONTROLS = Object.freeze([
      '#profile-effective-date', '#profile-primary-goal', '#profile-timeline-kind', '#profile-target-date',
      '#profile-training-age', '#profile-available-days', '#profile-session-minutes',
      '#profile-equipment', '#profile-equipment-answered',
      '#profile-exercise-preferences', '#profile-exercise-preferences-answered',
      '#profile-constraints', '#profile-constraints-answered',
      '#profile-weight-direction', '#profile-pain-status', '#profile-pain-note',
      '#profile-nutrition-status', '#profile-nutrition-note', '#save-coaching-profile',
    ]);
    const COACHING_PROFILE_FIELD_COUNT = 11;

    function newCoachingProfileRequestKey() {
      const cryptoApi = typeof crypto !== 'undefined' ? crypto : null;
      const unique = (cryptoApi && cryptoApi.randomUUID)
        ? cryptoApi.randomUUID()
        : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
      // The server contract is [A-Za-z0-9._-]{8,200}; sanitize rather than trust.
      return `profile-${unique}`.replace(/[^A-Za-z0-9._-]/g, '-').slice(0, 200);
    }
    function parseProfileListText(value) {
      return String(value == null ? '' : value)
        .split('\n')
        .map(line => line.trim())
        .filter(line => line.length > 0);
    }
    function formatProfileListText(items) {
      return Array.isArray(items) ? items.join('\n') : '';
    }
    function toggleProfileField(selector, visible) {
      const el = $(selector);
      if (el) el.classList.toggle('hidden', !visible);
    }
    function syncCoachingProfileConditionalFields() {
      // Notes and the target date only exist for the answer that justifies
      // them, so a superseded note can never sit hidden in the form.
      const timeline = $('#profile-timeline-kind');
      const pain = $('#profile-pain-status');
      const nutrition = $('#profile-nutrition-status');
      const painPresent = !!pain && pain.value === 'present';
      const nutritionConcern = !!nutrition && nutrition.value === 'concern';
      toggleProfileField('#profile-target-date-field', !!timeline && timeline.value === 'target_date');
      toggleProfileField('#profile-pain-note-field', painPresent);
      toggleProfileField('#profile-pain-abstain', painPresent);
      toggleProfileField('#profile-nutrition-note-field', nutritionConcern);
      toggleProfileField('#profile-nutrition-abstain', nutritionConcern);
    }
    function renderCoachingProfileStatus(payload) {
      const el = $('#coaching-profile-status');
      if (!el) return;
      const provenance = (payload && payload.provenance) || {};
      const known = (payload && Array.isArray(payload.known)) ? payload.known.length : 0;
      if (!payload || !payload.profile || provenance.revision_id == null) {
        el.textContent = 'No coaching profile saved yet. Coaching treats every field below as unknown.';
        return;
      }
      // Server-provided text is escaped even though this is a text node
      // assignment, so a future markup change cannot turn it into HTML.
      el.textContent = `Revision ${escapeHtml(String(provenance.revision_id))}`
        + `, in effect from ${escapeHtml(String(provenance.effective_date || 'an unknown date'))}`
        + `. ${known} of ${COACHING_PROFILE_FIELD_COUNT} fields answered.`;
    }
    function renderCoachingProfile(payload) {
      const profile = (payload && payload.profile) || null;
      setValue('#profile-effective-date', (profile && profile.effective_date) || localDateYmd());
      setValue('#profile-primary-goal', (profile && profile.primary_goal) || '');
      setValue('#profile-timeline-kind', (profile && profile.timeline_kind) || 'unknown');
      setValue('#profile-target-date', (profile && profile.target_date) || '');
      setNumberValue('#profile-training-age', profile ? profile.training_age_months : null);
      setNumberValue('#profile-available-days', profile ? profile.available_days_per_week : null);
      setNumberValue('#profile-session-minutes', profile ? profile.session_duration_minutes : null);
      COACHING_PROFILE_LIST_FIELDS.forEach(field => {
        const stored = profile ? profile[field.key] : null;
        setValue(field.text, formatProfileListText(stored));
        const answered = $(field.answered);
        if (answered) answered.checked = Array.isArray(stored);
      });
      setValue('#profile-weight-direction', (profile && profile.weight_direction) || 'unknown');
      setValue('#profile-pain-status', (profile && profile.pain_injury_status) || 'unknown');
      setValue('#profile-pain-note', (profile && profile.pain_injury_note) || '');
      setValue('#profile-nutrition-status', (profile && profile.nutrition_safety_status) || 'unknown');
      setValue('#profile-nutrition-note', (profile && profile.nutrition_safety_note) || '');
      // The as-of profile may intentionally exclude a future-effective
      // revision. Use the separate global append head for optimistic
      // concurrency so reloading after a 409 can always recover.
      coachingProfileExpectedRevisionId = payload
        && Object.prototype.hasOwnProperty.call(payload, 'concurrency_head_revision_id')
        ? payload.concurrency_head_revision_id
        : (profile ? profile.revision_id : null);
      coachingProfileDirty = false;
      coachingProfileRequestKey = newCoachingProfileRequestKey();
      syncCoachingProfileConditionalFields();
      renderCoachingProfileStatus(payload);
    }
    function clearCoachingProfile() {
      // Logout/auth change: conceal private profile answers immediately rather
      // than leaving them sitting in form controls behind a hidden panel.
      COACHING_PROFILE_LIST_FIELDS.forEach(field => {
        const answered = $(field.answered);
        if (answered) answered.checked = false;
      });
      [
        '#profile-effective-date', '#profile-target-date', '#profile-training-age',
        '#profile-available-days', '#profile-session-minutes', '#profile-equipment',
        '#profile-exercise-preferences', '#profile-constraints', '#profile-pain-note',
        '#profile-nutrition-note',
      ].forEach(selector => { if ($(selector)) setValue(selector, ''); });
      if ($('#profile-primary-goal')) setValue('#profile-primary-goal', '');
      ['#profile-timeline-kind', '#profile-weight-direction', '#profile-pain-status', '#profile-nutrition-status']
        .forEach(selector => { if ($(selector)) setValue(selector, 'unknown'); });
      const card = $('#coaching-profile-card');
      if (card) card.open = false;
      const status = $('#coaching-profile-status');
      if (status) status.textContent = '';
      const message = $('#coaching-profile-message');
      if (message) message.textContent = '';
      coachingProfileExpectedRevisionId = null;
      coachingProfileRequestKey = null;
      coachingProfileDirty = false;
      coachingProfileSubmitting = false;
      syncCoachingProfileConditionalFields();
    }
    function setCoachingProfileBusy(busy) {
      coachingProfileSubmitting = busy;
      COACHING_PROFILE_CONTROLS.forEach(selector => {
        const el = $(selector);
        if (el) el.disabled = busy;
      });
    }
    async function loadCoachingProfile(generation = authViewGeneration) {
      if (logoutPending) return;
      const requestId = ++coachingProfileRequestId;
      let payload;
      try {
        payload = await api(`/api/coaching/profile?date=${encodeURIComponent(localDateYmd())}`);
      } catch (err) {
        if (logoutPending || requestId !== coachingProfileRequestId || generation !== authViewGeneration) return;
        // A failed load must never wipe what is on screen.
        setMessage('#coaching-profile-message', err.message, 'error');
        return;
      }
      if (logoutPending || requestId !== coachingProfileRequestId || generation !== authViewGeneration) return;
      // Unsaved edits and an in-flight save both outrank a background refresh.
      if (coachingProfileDirty || coachingProfileSubmitting) {
        renderCoachingProfileStatus(payload);
        return;
      }
      renderCoachingProfile(payload);
    }
    function coachingProfileFormPayload() {
      const timelineKind = $('#profile-timeline-kind').value || 'unknown';
      const painStatus = $('#profile-pain-status').value || 'unknown';
      const nutritionStatus = $('#profile-nutrition-status').value || 'unknown';
      const body = {
        request_id: coachingProfileRequestKey || newCoachingProfileRequestKey(),
        effective_date: $('#profile-effective-date').value || localDateYmd(),
        expected_revision_id: coachingProfileExpectedRevisionId,
        primary_goal: $('#profile-primary-goal').value || null,
        timeline_kind: timelineKind,
        target_date: timelineKind === 'target_date' ? ($('#profile-target-date').value || null) : null,
        training_age_months: numberOrNull($('#profile-training-age').value),
        available_days_per_week: numberOrNull($('#profile-available-days').value),
        session_duration_minutes: numberOrNull($('#profile-session-minutes').value),
        weight_direction: $('#profile-weight-direction').value || 'unknown',
        pain_injury_status: painStatus,
        pain_injury_note: painStatus === 'present' ? textOrEmpty($('#profile-pain-note').value) : '',
        nutrition_safety_status: nutritionStatus,
        nutrition_safety_note: nutritionStatus === 'concern' ? textOrEmpty($('#profile-nutrition-note').value) : '',
      };
      COACHING_PROFILE_LIST_FIELDS.forEach(field => {
        const answered = $(field.answered);
        // Unticked = not answered (null). Ticked = an answer, even when empty.
        body[field.key] = (answered && answered.checked) ? parseProfileListText($(field.text).value) : null;
      });
      return body;
    }
    async function submitCoachingProfile() {
      if (coachingProfileSubmitting) return;
      const generation = authViewGeneration;
      const body = coachingProfileFormPayload();
      setCoachingProfileBusy(true);
      setMessage('#coaching-profile-message', 'Saving coaching profile…');
      let data;
      try {
        data = await api('/api/coaching/profile', { method: 'PUT', body: JSON.stringify(body) });
      } catch (err) {
        if (logoutPending || generation !== authViewGeneration) { setCoachingProfileBusy(false); return; }
        setCoachingProfileBusy(false);
        // Every failure keeps the visible edits exactly as typed. A stale 409
        // additionally refuses to retry, so nothing can be overwritten.
        if (err.status === 409) {
          coachingProfileRequestKey = newCoachingProfileRequestKey();
          setMessage('#coaching-profile-message',
            'Not saved: the coaching profile changed somewhere else. Your edits are kept — reload Health OS to see the newer profile before saving again.',
            'error');
          return;
        }
        setMessage('#coaching-profile-message', err.message, 'error');
        return;
      }
      if (logoutPending || generation !== authViewGeneration) { setCoachingProfileBusy(false); return; }
      setCoachingProfileBusy(false);
      coachingProfileExpectedRevisionId = data
        && Object.prototype.hasOwnProperty.call(data, 'concurrency_head_revision_id')
        ? data.concurrency_head_revision_id
        : data.revision_id;
      coachingProfileDirty = false;
      coachingProfileRequestKey = newCoachingProfileRequestKey();
      renderCoachingProfileStatus(data);
      setMessage('#coaching-profile-message',
        `Saved coaching profile revision ${escapeHtml(String(data.revision_id))}. Goals and templates were not changed.`);
      // Answering a profile field can close a gate, so re-read the read-only
      // weekly verdict rather than leaving the pre-save gates on screen.
      loadWeeklyEligibility(generation);
    }
    // <<< COACHING_PROFILE

    // >>> CURRENT_SPLIT_AUDIT
    function setCurrentSplitAuditStatus(text) {
      const status = $('#current-split-audit-status');
      if (status) status.textContent = text;
    }

    function clearCurrentSplitAudit() {
      currentSplitAuditRequestId += 1;
      const root = $('#current-split-audit');
      if (root) { root.innerHTML = ''; root.hidden = false; }
      currentSplitAuditSignature = null;
      setCurrentSplitAuditStatus('');
    }

    function currentSplitLaneMarkup(label, lane) {
      const view = lane && typeof lane === 'object' ? lane : {};
      const relation = ['up', 'same', 'down', 'insufficient'].includes(view.relation)
        ? view.relation : 'insufficient';
      const count = Number.isInteger(view.compatible_exposures) ? view.compatible_exposures : 0;
      return `<span class="split-progression"><strong>${escapeHtml(label)}:</strong> ${escapeHtml(relation)} · ${escapeHtml(String(count))} compatible exposure${count === 1 ? '' : 's'}</span>`;
    }

    function currentSplitAuditMarkup(payload) {
      if (!payload || !payload.evidence_window || !payload.template_snapshot || !payload.observed || !payload.coverage) return '';
      const snapshot = payload.template_snapshot;
      const statusText = {
        known: `${Number.isInteger(snapshot.template_count) ? snapshot.template_count : 0} saved template${snapshot.template_count === 1 ? '' : 's'}`,
        not_saved: 'Templates are not saved',
        invalid: 'Saved templates are malformed',
        storage_unavailable: 'Template storage is unavailable',
      };
      const templates = Array.isArray(snapshot.templates) ? snapshot.templates : [];
      const templateNames = templates.map(item => escapeHtml(String(item && item.title || ''))).filter(Boolean);
      const rows = Array.isArray(payload.coverage.exercises) ? payload.coverage.exercises : [];
      const rowMarkup = rows.length ? rows.map(row => {
        const weekly = Array.isArray(row.observed_by_week) ? row.observed_by_week : [];
        const weekCopy = weekly.map(item => {
          const sessions = Number.isInteger(item.sessions) ? item.sessions : 0;
          const sets = Number.isInteger(item.performed_sets) ? item.performed_sets : 0;
          return `${sessions} session${sessions === 1 ? '' : 's'} / ${sets} set${sets === 1 ? '' : 's'}`;
        }).join(' · ');
        const chip = row.coverage_state === 'template_only' ? 'Template only'
          : row.coverage_state === 'observed_only' ? 'Observed only' : 'Template + observed';
        const progression = row.progression || {};
        const templateCopy = row.coverage_state === 'observed_only'
          ? 'Not in current saved templates.'
          : `One template rotation: ${escapeHtml(String(Number.isInteger(row.template_sets_per_rotation) ? row.template_sets_per_rotation : 0))} sets. Planned weekly frequency and sets: unknown.`;
        return '<details class="current-split-exercise">'
          + `<summary class="current-split-exercise-head"><h3>${escapeHtml(String(row.display_name || 'Unknown exercise'))}</h3><span class="split-chip split-chip-${escapeHtml(String(row.coverage_state || 'unknown'))}">${escapeHtml(chip)}</span></summary>`
          + `<div class="current-split-exercise-body"><p>${templateCopy}</p>`
          + `<p>Observed by complete week: ${escapeHtml(weekCopy || 'No performed sets')}</p>`
          + '<div class="current-split-progression">'
          + currentSplitLaneMarkup('External-load e1RM', progression.external_load_e1rm)
          + currentSplitLaneMarkup('Bodyweight reps', progression.bodyweight_reps)
          + '</div><p class="muted">Declared progression method: unknown.</p></div></details>';
      }).join('') : '<p>No template or performed exercise rows are available in this evidence window.</p>';
      const unknowns = Array.isArray(payload.unknowns) ? payload.unknowns : [];
      const unknownMarkup = unknowns.map(item => `<li>${escapeHtml(String(item).replaceAll('_', ' '))}</li>`).join('');
      const safetyPaused = payload.safety && payload.safety.state === 'paused';
      const safetyUnknown = !payload.safety || payload.safety.state === 'unknown';
      const safetyMarkup = safetyPaused
        ? '<div class="current-split-safety" role="status"><strong>Interpretation paused.</strong> Current pain information means this audit should not be used to judge plan readiness. Historical facts remain visible; Health OS cannot assess or clear an injury.</div>'
        : safetyUnknown
          ? '<div class="current-split-safety-unknown" role="status"><strong>Safety status is unknown.</strong> Historical training facts remain visible, but this audit does not establish plan readiness.</div>'
          : '';
      return '<div class="current-split-card">'
        + safetyMarkup
        + `<p><strong>Evidence window:</strong> ${escapeHtml(String(payload.evidence_window.start || ''))}–${escapeHtml(String(payload.evidence_window.end || ''))} · three complete Monday–Sunday weeks.</p>`
        + `<p><strong>Current templates:</strong> ${escapeHtml(statusText[snapshot.status] || 'Unknown')} ${templateNames.length ? '· ' + templateNames.join(', ') : ''}</p>`
        + `<p><strong>Observed:</strong> ${escapeHtml(String(Number.isInteger(payload.observed.completed_sessions) ? payload.observed.completed_sessions : 0))} sessions · ${escapeHtml(String(Number.isInteger(payload.observed.performed_sets) ? payload.observed.performed_sets : 0))} performed sets.</p>`
        + `<div class="current-split-exercises">${rowMarkup}</div>`
        + '<details class="current-split-limits"><summary>Unknowns and limits</summary>'
        + '<p>Coverage means exact trimmed, case-folded exercise-name overlap only. It does not establish muscle or movement coverage, direct/indirect stimulus, RIR, tempo, range of motion, technique, efficacy, or a recommended adjustment.</p>'
        + `<ul>${unknownMarkup}</ul></details></div>`;
    }

    async function loadCurrentSplitAudit(generation = authViewGeneration) {
      if (logoutPending) return;
      const requestId = ++currentSplitAuditRequestId;
      const requestDate = localDateYmd();
      const root = $('#current-split-audit');
      if (!root) return;
      // Conceal stale private evidence while pending, but preserve its markup so
      // an unchanged response can be revealed without re-announcing aria-live.
      root.hidden = true;
      setCurrentSplitAuditStatus('Loading current split audit…');
      let payload;
      try {
        payload = await api(`/api/coaching/current-split-audit?date=${requestDate}`);
      } catch (_) {
        if (requestId === currentSplitAuditRequestId && generation === authViewGeneration) {
          root.innerHTML = '';
          currentSplitAuditSignature = null;
          root.hidden = false;
          setCurrentSplitAuditStatus("Couldn't load the current split audit.");
        }
        return;
      }
      if (logoutPending || requestId !== currentSplitAuditRequestId || generation !== authViewGeneration || localDateYmd() !== requestDate) {
        if (requestId === currentSplitAuditRequestId) clearCurrentSplitAudit();
        return;
      }
      const markup = currentSplitAuditMarkup(payload);
      if (!markup) { clearCurrentSplitAudit(); return; }
      if (markup !== currentSplitAuditSignature) {
        root.innerHTML = markup;
        currentSplitAuditSignature = markup;
      }
      root.hidden = false;
      setCurrentSplitAuditStatus(payload.state === 'ready' ? 'Current split evidence loaded.' : 'Current split evidence is incomplete; unknowns remain explicit.');
    }
    // <<< CURRENT_SPLIT_AUDIT

    // >>> WEEKLY_REVIEW
    // Private, read-only weekly observation. It summarizes completed calendar
    // weeks and points to the existing recommendation workflow; it never writes.
    let weeklyReviewSignature = '';
    function setWeeklyReviewStatus(text) {
      const status = $('#weekly-review-status');
      if (status) status.textContent = text;
    }

    function clearWeeklyReview() {
      weeklyReviewRequestId += 1;
      const el = $('#weekly-review');
      if (el) {
        el.innerHTML = '';
        el.hidden = false;
      }
      weeklyReviewSignature = '';
      setWeeklyReviewStatus('');
    }

    function weeklyReviewIsoDate(value) {
      if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
      const parsed = new Date(value + 'T00:00:00Z');
      return !Number.isNaN(parsed.getTime()) && parsed.getUTCFullYear() === Number(value.slice(0, 4))
        && parsed.getUTCMonth() + 1 === Number(value.slice(5, 7))
        && parsed.getUTCDate() === Number(value.slice(8, 10));
    }

    function weeklyReviewSourcesMarkup(week) {
      const workouts = week.workouts || {};
      const ids = workouts.session_ids;
      const dates = workouts.session_dates;
      const validWindow = weeklyReviewIsoDate(week.start) && weeklyReviewIsoDate(week.end)
        && week.start <= week.end;
      const valid = workouts.status === 'known' && validWindow && Number.isSafeInteger(workouts.completed_sessions)
        && workouts.completed_sessions >= 0 && Array.isArray(ids) && Array.isArray(dates)
        && ids.length === dates.length && ids.length === workouts.completed_sessions
        && ids.every(id => Number.isSafeInteger(id) && id > 0)
        && new Set(ids).size === ids.length
        && dates.every(date => weeklyReviewIsoDate(date) && date >= week.start && date <= week.end);
      const body = !valid ? '<p>Sources unavailable for this week.</p>'
        : ids.length === 0 ? '<p>No completed sessions recorded for this week.</p>'
          : '<ul>' + ids.map((id, index) => `<li>${escapeHtml(dates[index])} · Session ID ${escapeHtml(id)}</li>`).join('') + '</ul>';
      return '<details class="weekly-review-sources"><summary>Training sources, '
        + escapeHtml(validWindow ? week.start : 'unknown week') + ' to '
        + escapeHtml(validWindow ? week.end : 'unknown week') + '</summary>' + body + '</details>';
    }

    function weeklyReviewContextSourcesMarkup(week, kind) {
      const windowValid = weeklyReviewIsoDate(week.start) && weeklyReviewIsoDate(week.end)
        && (Date.parse(week.end + 'T00:00:00Z') - Date.parse(week.start + 'T00:00:00Z')) === 6 * 86400000;
      const rows = (week[kind] || {}).sources;
      const expected = windowValid ? Array.from({length: 7}, (_, index) => {
        const day = new Date(Date.parse(week.start + 'T00:00:00Z') + index * 86400000);
        return String(day.getUTCFullYear()).padStart(4, '0') + '-'
          + String(day.getUTCMonth() + 1).padStart(2, '0') + '-'
          + String(day.getUTCDate()).padStart(2, '0');
      }) : [];
      const nutrientStates = ['unknown', 'complete', 'incomplete', 'conflict'];
      const provenance = {none: 'No record', diary_entries: 'Diary entries', daily_summary: 'Daily summary', conflict: 'Conflicting source'};
      const fields = ['sleep_quality', 'energy', 'soreness', 'hunger', 'stress', 'pain_status', 'available_time_minutes', 'intent'];
      const valid = windowValid && Array.isArray(rows) && rows.length === 7 && rows.every((row, index) => {
        if (!row || row.date !== expected[index]) return false;
        if (kind === 'nutrition') {
          return Object.hasOwn(provenance, row.provenance) && nutrientStates.includes(row.calories)
            && nutrientStates.includes(row.protein)
            && (row.provenance !== 'none' || (row.calories === 'unknown' && row.protein === 'unknown'))
            && (row.provenance !== 'conflict' || (row.calories === 'conflict' && row.protein === 'conflict'));
        }
        return Array.isArray(row.answered_fields) && row.answered_fields.length <= fields.length
          && row.answered_fields.every(field => fields.includes(field))
          && new Set(row.answered_fields).size === row.answered_fields.length
          && (row.state === 'conflict'
            ? row.revision_id === null && row.answered_fields.length === 0
            : row.state === undefined && (row.revision_id === null
              ? row.answered_fields.length === 0
              : Number.isSafeInteger(row.revision_id) && row.revision_id > 0));
      });
      const title = kind === 'nutrition' ? 'Nutrition' : 'Readiness';
      const body = !valid ? '<p>Sources unavailable for this week.</p>'
        : '<ul>' + rows.map(row => {
          if (kind === 'nutrition') {
            return `<li>${escapeHtml(row.date)} · ${escapeHtml(provenance[row.provenance])} · Calories ${escapeHtml(row.calories)} · Protein ${escapeHtml(row.protein)}</li>`;
          }
          const revision = row.state === 'conflict' ? 'Conflicting source'
            : row.revision_id === null ? 'No check-in recorded' : `Revision ${row.revision_id}`;
          const answered = row.answered_fields.length ? row.answered_fields.join(', ') : 'none';
          return `<li>${escapeHtml(row.date)} · ${escapeHtml(revision)} · Answered: ${escapeHtml(answered)}</li>`;
        }).join('') + '</ul>';
      return '<details class="weekly-review-context-sources"><summary>' + title + ' sources, '
        + escapeHtml(windowValid ? week.start : 'unknown week') + ' to '
        + escapeHtml(windowValid ? week.end : 'unknown week') + '</summary>' + body + '</details>';
    }

    function weeklyReviewMetricMarkup(label, value, detail, extra = '') {
      return '<div class="weekly-review-metric">'
        + `<span class="weekly-review-metric-label">${escapeHtml(label)}</span>`
        + `<strong>${escapeHtml(value)}</strong>`
        + `<span class="weekly-review-metric-detail">${escapeHtml(detail)}</span>`
        + extra
        + '</div>';
    }

    function weeklyReviewMarkup(payload) {
      if (!payload || payload.state !== 'ready' || !payload.weeks) {
        return '<div class="weekly-review-card">'
          + '<h3>Last complete week</h3>'
          + '<p>This review is not available for that date. Missing information stays unknown.</p>'
          + '</div>';
      }
      const week = payload.weeks.current_week || {};
      const workouts = week.workouts || {};
      const nutrition = week.nutrition || {};
      const weight = week.body_weight || {};
      const readinessView = week.readiness || {};
      const energy = readinessView.energy || {};
      const soreness = readinessView.soreness || {};
      const hunger = readinessView.hunger || {};
      const sessions = workouts.status === 'known' && Number.isSafeInteger(workouts.completed_sessions)
        && workouts.completed_sessions >= 0
        ? String(workouts.completed_sessions) : 'Unknown';
      const nutritionCoverage = Number.isInteger(nutrition.calendar_days)
        ? String(nutrition.verified_calorie_days || 0) + ' calorie-complete and '
          + String(nutrition.verified_protein_days || 0) + ' protein-complete of '
          + String(nutrition.calendar_days) + ' days' : 'Unknown';
      const nutritionAverages = [];
      if (Number.isFinite(nutrition.verified_average_calories)) {
        nutritionAverages.push(String(nutrition.verified_average_calories) + ' kcal · '
          + String(nutrition.verified_calorie_days || 0) + '-day verified denominator');
      }
      if (Number.isFinite(nutrition.verified_average_protein_g)) {
        nutritionAverages.push(String(nutrition.verified_average_protein_g) + ' g protein · '
          + String(nutrition.verified_protein_days || 0) + '-day verified denominator');
      }
      const incompleteNutrition = Number(nutrition.incomplete_calorie_days || 0)
        + Number(nutrition.incomplete_protein_days || 0);
      const nutritionAverage = nutritionAverages.length
        ? nutritionAverages.join(' · ') + (incompleteNutrition ? ' · ' + String(incompleteNutrition) + ' incomplete nutrient-day values excluded' : '')
        : 'Verified average unavailable' + (incompleteNutrition ? ' · ' + String(incompleteNutrition) + ' incomplete nutrient-day values excluded' : '');
      const energyCopy = Number.isFinite(energy.average)
        ? String(energy.average) + ' average · ' + String(energy.days || 0) + ' check-ins' : 'Unknown';
      const sorenessCopy = Number.isFinite(soreness.average)
        ? String(soreness.average) + ' average · ' + String(soreness.days || 0) + ' check-ins' : 'Unknown';
      const hungerCopy = Number.isFinite(hunger.average)
        ? String(hunger.average) + ' average · ' + String(hunger.days || 0) + ' check-ins' : 'Unknown';
      const earliestWeight = weight.earliest && Number.isFinite(weight.earliest.weight_kg)
        ? String(weight.earliest.weight_kg) + ' kg' : 'Unknown';
      const latestWeight = weight.latest && Number.isFinite(weight.latest.weight_kg)
        ? String(weight.latest.weight_kg) + ' kg' : 'Unknown';
      const previous = payload.weeks.comparison_week || {};
      const previousWorkouts = previous.workouts || {};
      const previousNutrition = previous.nutrition || {};
      const previousWeight = previous.body_weight || {};
      const previousReadiness = previous.readiness || {};
      const previousEnergy = previousReadiness.energy || {};
      const previousSoreness = previousReadiness.soreness || {};
      const previousHunger = previousReadiness.hunger || {};
      const previousSessions = previousWorkouts.status === 'known' && Number.isSafeInteger(previousWorkouts.completed_sessions)
        && previousWorkouts.completed_sessions >= 0
        ? String(previousWorkouts.completed_sessions) : 'Unknown';
      const previousNutritionCoverage = Number.isInteger(previousNutrition.calendar_days)
        ? String(previousNutrition.verified_calorie_days || 0) + ' calorie-complete and '
          + String(previousNutrition.verified_protein_days || 0) + ' protein-complete of '
          + String(previousNutrition.calendar_days) + ' days' : 'Unknown';
      const previousNutritionAverages = [];
      if (Number.isFinite(previousNutrition.verified_average_calories)) {
        previousNutritionAverages.push(String(previousNutrition.verified_average_calories) + ' kcal · '
          + String(previousNutrition.verified_calorie_days || 0) + '-day verified denominator');
      }
      if (Number.isFinite(previousNutrition.verified_average_protein_g)) {
        previousNutritionAverages.push(String(previousNutrition.verified_average_protein_g) + ' g protein · '
          + String(previousNutrition.verified_protein_days || 0) + '-day verified denominator');
      }
      const previousIncompleteNutrition = Number(previousNutrition.incomplete_calorie_days || 0)
        + Number(previousNutrition.incomplete_protein_days || 0);
      const previousNutritionAverage = previousNutritionAverages.length
        ? previousNutritionAverages.join(' · ') + (previousIncompleteNutrition ? ' · ' + String(previousIncompleteNutrition) + ' incomplete nutrient-day values excluded' : '')
        : 'Verified average unavailable' + (previousIncompleteNutrition ? ' · ' + String(previousIncompleteNutrition) + ' incomplete nutrient-day values excluded' : '');
      const previousEnergyCopy = Number.isFinite(previousEnergy.average)
        ? String(previousEnergy.average) + ' average · '
          + String(previousEnergy.days || 0) + ' check-ins' : 'Unknown';
      const previousSorenessCopy = Number.isFinite(previousSoreness.average)
        ? String(previousSoreness.average) + ' average · '
          + String(previousSoreness.days || 0) + ' check-ins' : 'Unknown';
      const previousHungerCopy = Number.isFinite(previousHunger.average)
        ? String(previousHunger.average) + ' average · '
          + String(previousHunger.days || 0) + ' check-ins' : 'Unknown';
      const previousEarliestWeight = previousWeight.earliest
        && Number.isFinite(previousWeight.earliest.weight_kg)
        ? String(previousWeight.earliest.weight_kg) + ' kg' : 'Unknown';
      const previousLatestWeight = previousWeight.latest
        && Number.isFinite(previousWeight.latest.weight_kg)
        ? String(previousWeight.latest.weight_kg) + ' kg' : 'Unknown';
      const cycle = payload.prior_cycle || {};
      const decision = cycle.decision || {};
      const confirmation = cycle.confirmation || {};
      const observed = cycle.current_evidence || {};
      const evaluation = cycle.outcome_evaluation || null;
      const refinementLabels = {
        hold: 'Hold the evaluated threshold for another week.',
        review_feasibility: 'Review feasibility and constraints; do not increase frequency.',
        none: 'Abstain from refinement.',
      };
      const safeNextStep = evaluation && Object.hasOwn(refinementLabels, evaluation.refinement_permission)
        ? refinementLabels[evaluation.refinement_permission] : 'Abstain from refinement.';
      const outcomeMarkup = evaluation
        ? '<div class="weekly-review-section weekly-review-outcome">'
          + '<h3>Outcome review</h3>'
          + `<p><strong>What was proposed:</strong> ${escapeHtml(String(cycle.recommendation_code || 'unknown'))}</p>`
          + `<p><strong>Decision recorded:</strong> ${escapeHtml(String(decision.decision || 'unknown'))}</p>`
          + `<p><strong>Expected sessions:</strong> ${escapeHtml(Number.isInteger(evaluation.expected_sessions) ? String(evaluation.expected_sessions) : 'unknown')}</p>`
          + `<p><strong>Canonical sessions logged:</strong> ${escapeHtml(Number.isInteger(evaluation.observed_sessions) ? String(evaluation.observed_sessions) : 'unknown')}</p>`
          + `<p><strong>User-confirmed follow-through:</strong> ${escapeHtml(String(evaluation.user_reported_status || 'unknown'))}</p>`
          + `<p><strong>Evaluation classification:</strong> ${escapeHtml(String(evaluation.classification || evaluation.state || 'unknown'))}</p>`
          + `<p><strong>Safe next step:</strong> ${escapeHtml(safeNextStep)}</p>`
          + '<p class="weekly-review-disclaimer">This evaluates execution only. It does not establish strength, hypertrophy, or recovery changes.</p>'
          + '<details><summary>Evaluation provenance and limits</summary>'
          + `<p>${escapeHtml(String(evaluation.summary || ''))}</p>`
          + `<p>${escapeHtml(Array.isArray(evaluation.limitations) ? evaluation.limitations.join(' · ') : 'Causality is not established.')}</p>`
          + '</details></div>'
        : '';
      const priorMarkup = outcomeMarkup || (cycle.evaluation === 'observation_only'
        ? '<div class="weekly-review-section">'
          + '<h3>Previous recommendation</h3>'
          + `<p>Logs show ${escapeHtml(Number.isInteger(observed.observed_sessions) ? String(observed.observed_sessions) : 'unknown')} completed sessions.</p>`
          + `<p>You recorded: ${escapeHtml(String(confirmation.reported_status || 'unknown'))}. Decision: ${escapeHtml(String(decision.decision || 'unknown'))}.</p>`
          + (confirmation.note ? `<p>${escapeHtml(String(confirmation.note))}</p>` : '')
          + (cycle.evidence_changed_since_confirmation
            ? '<p>Recorded workout evidence changed since confirmation. The frozen answer remains unchanged.</p>' : '')
          + '<p class="weekly-review-disclaimer">Observation only: the recommendation and recorded result are shown separately.</p>'
          + '</div>'
        : '<div class="weekly-review-section"><h3>Previous recommendation</h3>'
          + `<p>${escapeHtml(String(cycle.summary || 'No complete prior recommendation and answer are available for this week.'))}</p></div>`);
      const proposal = payload.current_proposal || {};
      const comparison = proposal.comparison || {};
      const comparisonLabels = {
        keep: 'Current target is unchanged',
        increase_one: 'Current target is one session higher',
        decrease_one: 'Current target is one session lower',
        other_change: 'Current target is different',
      };
      const comparisonCopy = Object.hasOwn(comparisonLabels, comparison.category)
        ? comparisonLabels[comparison.category] : 'No target comparison is available';
      const safetyPaused = payload.safety && payload.safety.state === 'abstained';
      const safetySummary = safetyPaused && payload.safety.summary
        ? String(payload.safety.summary) : 'Safety information pauses adjustment review.';
      const historicalSafetyMarkup = safetyPaused
        ? '<div class="weekly-review-section"><h3>Safety context for reviewed weeks</h3>'
          + `<p>${escapeHtml(safetySummary)}</p></div>` : '';
      const currentSafetyPaused = proposal.current_safety
        && proposal.current_safety.state === 'abstained';
      const proposalStatusCopy = currentSafetyPaused
        ? 'Current safety information pauses proposal actions.' : comparisonCopy;
      const ctaSupported = proposal.cta && proposal.cta.supported === true;
      const proposalMarkup = '<div class="weekly-review-section">'
        + '<h3>Current proposal</h3>'
        + `<p>${escapeHtml(proposalStatusCopy)}</p>`
        + '<p>Nutrition, weight, and readiness are context only in this version.</p>'
        + (ctaSupported
          ? '<button class="weekly-review-proposal-cta" type="button">Review current proposal</button>' : '')
        + '</div>';
      return '<div class="weekly-review-card">'
        + `<h3>Last complete week · ${escapeHtml(String(week.start || ''))}–${escapeHtml(String(week.end || ''))}</h3>`
        + '<p>Current view of your recorded week. Missing days stay unknown. Averages use logged days only.</p>'
        + '<div class="weekly-review-metrics">'
        + weeklyReviewMetricMarkup('Training', sessions, 'completed sessions', weeklyReviewSourcesMarkup(week))
        + weeklyReviewMetricMarkup('Nutrition', nutritionCoverage, nutritionAverage, weeklyReviewContextSourcesMarkup(week, 'nutrition'))
        + weeklyReviewMetricMarkup('Readiness', energyCopy, 'Soreness: ' + sorenessCopy, weeklyReviewContextSourcesMarkup(week, 'readiness'))
        + weeklyReviewMetricMarkup('Hunger', hungerCopy, 'observed check-ins only')
        + weeklyReviewMetricMarkup('Weight', earliestWeight + ' → ' + latestWeight, 'earliest to latest recorded value')
        + '</div>'
        + '<div class="weekly-review-section">'
        + `<h3>Previous complete week · ${escapeHtml(String(previous.start || ''))}–${escapeHtml(String(previous.end || ''))}</h3>`
        + '<div class="weekly-review-metrics">'
        + weeklyReviewMetricMarkup('Training', previousSessions, 'completed sessions', weeklyReviewSourcesMarkup(previous))
        + weeklyReviewMetricMarkup('Nutrition', previousNutritionCoverage, previousNutritionAverage, weeklyReviewContextSourcesMarkup(previous, 'nutrition'))
        + weeklyReviewMetricMarkup('Readiness', previousEnergyCopy, 'Soreness: ' + previousSorenessCopy, weeklyReviewContextSourcesMarkup(previous, 'readiness'))
        + weeklyReviewMetricMarkup('Hunger', previousHungerCopy, 'observed check-ins only')
        + weeklyReviewMetricMarkup('Weight', previousEarliestWeight + ' → ' + previousLatestWeight, 'earliest to latest recorded value')
        + '</div>'
        + '</div>'
        + historicalSafetyMarkup
        + priorMarkup
        + proposalMarkup
        + '</div>';
    }

    function wireWeeklyReview(container) {
      const cta = container.querySelector('.weekly-review-proposal-cta');
      if (!cta) return;
      cta.addEventListener('click', () => {
        if (logoutPending) return;
        const target = $('#weekly-recommendation');
        if (!target) return;
        target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        target.tabIndex = -1;
        target.focus({ preventScroll: true });
      });
    }

    async function loadWeeklyReview(generation = authViewGeneration) {
      if (logoutPending) return;
      const requestId = ++weeklyReviewRequestId;
      const el = $('#weekly-review');
      if (!el) return;
      el.hidden = true;
      setWeeklyReviewStatus('Loading weekly review…');
      let payload;
      try {
        payload = await api(`/api/coaching/weekly-review?date=${encodeURIComponent(localDateYmd())}`);
      } catch (err) {
        if (logoutPending || requestId !== weeklyReviewRequestId || generation !== authViewGeneration) return;
        el.innerHTML = '';
        weeklyReviewSignature = '';
        el.hidden = false;
        setWeeklyReviewStatus('Could not load weekly review. Try again.');
        return;
      }
      if (logoutPending || requestId !== weeklyReviewRequestId || generation !== authViewGeneration) return;
      const markup = weeklyReviewMarkup(payload);
      if (markup !== weeklyReviewSignature) {
        el.innerHTML = markup;
        weeklyReviewSignature = markup;
        wireWeeklyReview(el);
      }
      el.hidden = false;
      setWeeklyReviewStatus(payload.date ? `Reviewed for ${payload.date}.` : 'Weekly review loaded.');
    }
    // <<< WEEKLY_REVIEW

    // >>> WEEKLY_ELIGIBILITY
    // A read-only mirror of GET /api/coaching/weekly-eligibility (issue #29,
    // issue #50 Release 1). It reports whether already-recorded data would
    // permit a weekly recommendation and names every open gate. It generates
    // no advice, writes nothing, and never substitutes a number, date, or
    // verdict the server did not send.
    const WEEKLY_ELIGIBILITY_LANES = Object.freeze([
      { key: 'training', label: 'Training' },
      { key: 'nutrition', label: 'Nutrition' },
    ]);
    // Reason codes that carry no server-side measurement of their own.
    const WEEKLY_ELIGIBILITY_REASON_TEXT = Object.freeze({
      profile_missing: 'No coaching profile is saved yet, so every profile answer counts as unknown.',
      primary_goal_unknown: 'Coaching profile: primary goal is not answered.',
      timeline_unknown: 'Coaching profile: timeline is not answered.',
      training_age_unknown: 'Coaching profile: training age is not answered.',
      available_days_unknown: 'Coaching profile: days available per week is not answered.',
      session_duration_unknown: 'Coaching profile: usual session length is not answered.',
      equipment_unknown: 'Coaching profile: equipment is not answered.',
      exercise_preferences_unknown: 'Coaching profile: exercise preferences are not answered.',
      constraints_unknown: 'Coaching profile: constraints to work around are not answered.',
      weight_direction_unknown: 'Coaching profile: body weight direction is not answered.',
      pain_injury_unknown: 'Coaching profile: pain or injury right now is not answered.',
      nutrition_safety_unknown: 'Coaching profile: nutrition or eating concern is not answered.',
      pain_injury_present: 'Your coaching profile records pain or injury. Health OS cannot assess or clear an injury, so it holds back training proposals while that answer stands.',
      readiness_pain_present: 'Your check-in for this date reports pain, so Health OS holds back training proposals for this date.',
      nutrition_safety_concern: 'Your coaching profile records a nutrition or eating concern, so Health OS holds back calorie and protein proposals while that answer stands.',
    });
    // Reason codes whose sentence quotes a measured count against its threshold.
    const WEEKLY_ELIGIBILITY_COUNT_REASONS = Object.freeze({
      training_history_insufficient_workouts: { lane: 'training', field: 'workout_count', threshold: 'training_workouts', noun: 'workouts recorded' },
      readiness_history_insufficient_days: { lane: 'readiness', field: 'checkin_day_count', threshold: 'readiness_days', noun: 'days with a check-in' },
      nutrition_history_insufficient_days: { lane: 'nutrition', field: 'logged_day_count', threshold: 'nutrition_logged_days', noun: 'days with food logged' },
      weight_history_insufficient_measurements: { lane: 'weight', field: 'measurement_day_count', threshold: 'weight_measurement_days', noun: 'days with a body weight' },
    });
    // Reason codes whose sentence quotes a measured span against its threshold.
    const WEEKLY_ELIGIBILITY_SPAN_REASONS = Object.freeze({
      training_history_insufficient_span: { lane: 'training', threshold: 'training_span_days', noun: 'Workouts' },
      weight_history_insufficient_span: { lane: 'weight', threshold: 'weight_span_days', noun: 'Body weights' },
    });

    function weeklyEligibilityDays(value) {
      return `${value} day${value === 1 ? '' : 's'}`;
    }
    function weeklyEligibilityCount(have, need) {
      // A zero count is a known measurement and must still render: compare
      // against null, never truthiness.
      return (have == null || need == null) ? null : `${have} of ${need}`;
    }
    function weeklyEligibilityReasonText(code, payload) {
      const history = (payload && payload.history) || {};
      const thresholds = (payload && payload.thresholds) || {};
      const baseline = (payload && payload.windows && payload.windows.baseline) || {};
      const scope = baseline.calendar_days == null ? '' : ` in the ${baseline.calendar_days}-day baseline`;
      // Object.hasOwn keeps a reason code that collides with an inherited
      // Object.prototype member (constructor, toString, …) from picking up an
      // inherited value instead of falling through to the verbatim fallback.
      if (Object.hasOwn(WEEKLY_ELIGIBILITY_COUNT_REASONS, code)) {
        const spec = WEEKLY_ELIGIBILITY_COUNT_REASONS[code];
        const counted = weeklyEligibilityCount((history[spec.lane] || {})[spec.field], thresholds[spec.threshold]);
        return counted === null
          ? `Not enough ${spec.noun}${scope}.`
          : `${counted} ${spec.noun}${scope}.`;
      }
      if (Object.hasOwn(WEEKLY_ELIGIBILITY_SPAN_REASONS, code)) {
        const spec = WEEKLY_ELIGIBILITY_SPAN_REASONS[code];
        const need = thresholds[spec.threshold];
        const needText = need == null ? 'a longer stretch' : weeklyEligibilityDays(need);
        const span = (history[spec.lane] || {}).span_days;
        return span == null
          ? `${spec.noun} need to span ${needText}; none are recorded${scope}.`
          : `${spec.noun} span ${weeklyEligibilityDays(span)}; ${needText} needed.`;
      }
      if (Object.hasOwn(WEEKLY_ELIGIBILITY_REASON_TEXT, code)) return WEEKLY_ELIGIBILITY_REASON_TEXT[code];
      // An unrecognized server code is shown verbatim rather than dropped, so
      // a newly added gate can never silently disappear from this list.
      return `Not met: ${String(code)}`;
    }
    function weeklyEligibilityLaneMarkup(lane, payload) {
      const laneResult = ((payload && payload.eligibility) || {})[lane.key] || {};
      const reasons = Array.isArray(laneResult.reasons) ? laneResult.reasons : [];
      // A payload that claims eligibility while still listing reasons is shown
      // as blocked: the named gates are the honest answer, not the flag.
      const possible = laneResult.eligible === true && reasons.length === 0;
      let body;
      if (possible) {
        body = '<p class="weekly-eligibility-clear">Everything this lane needs is recorded.</p>';
      } else if (reasons.length === 0) {
        // Blocked with no named gate: say that plainly rather than showing an
        // empty list, and never guess which gate the server meant.
        body = '<p class="weekly-eligibility-clear">Health OS did not name a gate for this lane.</p>';
      } else {
        body = `<ul class="weekly-eligibility-reasons">${reasons.map(code =>
          `<li>${escapeHtml(weeklyEligibilityReasonText(code, payload))}</li>`).join('')}</ul>`;
      }
      return '<article class="weekly-eligibility-lane">'
        + '<p class="weekly-eligibility-lane-head">'
        + `<span class="weekly-eligibility-lane-name">${escapeHtml(lane.label)}</span>`
        + `<span class="weekly-eligibility-verdict ${possible ? 'is-possible' : 'is-blocked'}">`
        + `${escapeHtml(possible ? 'Possible' : 'Not yet')}</span>`
        + `</p>${body}</article>`;
    }
    function weeklyEligibilityMetaMarkup(payload) {
      const windows = (payload && payload.windows) || {};
      const baseline = windows.baseline || {};
      const outcome = windows.outcome || {};
      const profile = (payload && payload.profile) || {};
      const rows = [];
      if (baseline.start && baseline.end) {
        const days = baseline.calendar_days == null ? '' : ` (${weeklyEligibilityDays(baseline.calendar_days)})`;
        rows.push(['Baseline measured', `${baseline.start} to ${baseline.end}${days}`]);
      }
      if (outcome.evaluable_on) rows.push(['Could be judged on', outcome.evaluable_on]);
      rows.push(['Coaching profile', profile.revision_id == null
        ? 'None saved yet'
        : `Revision ${profile.revision_id}, in effect from ${profile.effective_date || 'an unknown date'}`]);
      return `<dl class="weekly-eligibility-meta">${rows.map(([term, value]) =>
        `<dt>${escapeHtml(term)}</dt><dd>${escapeHtml(value)}</dd>`).join('')}</dl>`;
    }
    function resetWeeklyEligibilityContent() {
      const el = $('#weekly-eligibility');
      if (el) el.innerHTML = '';
    }
    function setWeeklyEligibilityStatus(text) {
      const status = $('#weekly-eligibility-status');
      if (status) status.textContent = text;
    }
    function renderWeeklyEligibility(payload) {
      const el = $('#weekly-eligibility');
      if (!el) return;
      if (!payload || !payload.eligibility) {
        // Never invent a verdict for a response that did not carry one.
        resetWeeklyEligibilityContent();
        setWeeklyEligibilityStatus('Weekly recommendation status is unavailable for this date.');
        return;
      }
      el.innerHTML = WEEKLY_ELIGIBILITY_LANES.map(lane => weeklyEligibilityLaneMarkup(lane, payload)).join('')
        + weeklyEligibilityMetaMarkup(payload)
        + '<p class="weekly-eligibility-note">Health OS does not generate weekly recommendations yet.'
        + ' This only reports whether the recorded data would allow one.</p>';
      setWeeklyEligibilityStatus(payload.date ? `Checked for ${payload.date}.` : 'Checked.');
    }
    function clearWeeklyEligibility() {
      // Logout/auth change: this verdict is derived from private profile and
      // logging data, so remove it immediately and discard anything in flight.
      weeklyEligibilityRequestId += 1;
      resetWeeklyEligibilityContent();
      setWeeklyEligibilityStatus('');
    }
    async function loadWeeklyEligibility(generation = authViewGeneration) {
      if (logoutPending) return;
      // Latest request wins; auth changes invalidate in-flight private content.
      const requestId = ++weeklyEligibilityRequestId;
      setWeeklyEligibilityStatus('Checking recorded data…');
      let payload;
      try {
        payload = await api(`/api/coaching/weekly-eligibility?date=${encodeURIComponent(localDateYmd())}`);
      } catch (err) {
        if (logoutPending || requestId !== weeklyEligibilityRequestId || generation !== authViewGeneration) return;
        // A failed read must never leave an out-of-date verdict on screen.
        resetWeeklyEligibilityContent();
        setWeeklyEligibilityStatus(`Could not check weekly recommendations: ${err.message}`);
        return;
      }
      if (logoutPending || requestId !== weeklyEligibilityRequestId || generation !== authViewGeneration) return;
      renderWeeklyEligibility(payload);
    }
    // <<< WEEKLY_ELIGIBILITY

    // >>> WEEKLY_RECOMMENDATION
    // Loads, renders, saves, and records decisions for the weekly training
    // recommendation (issue #29, #50 Release 1). GET is read-only (no rows
    // created). POST freezes one row per ISO week (idempotent). Decision
    // buttons use PUT /api/coaching/recommendations/{id}/decision.
    // All seven codes are handled:
    //   training_hold_conflicting_signals
    //   training_frequency_add_one_session
    //   training_hold_on_track
    //   training_hold_on_track_target_zero
    //   training_hold_single_down_week
    //   training_hold_evaluated_threshold
    //   training_hold_review_feasibility
    // All server content is passed through escapeHtml. Nothing here alters
    // goals, templates, workouts, readiness, nutrition, or profile data.
    const WTR_POLICY_VERSION = '1.1.0';

    function setWeeklyRecommendationStatus(text) {
      const el = $('#weekly-recommendation-status');
      if (el) el.textContent = text;
    }

    function clearWeeklyRecommendation() {
      weeklyRecommendationRequestId += 1;
      const el = $('#weekly-recommendation');
      if (el) { el.innerHTML = ''; el.hidden = false; }
      weeklyRecommendationSignature = '';
      setWeeklyRecommendationStatus('');
    }

    function weeklyRecRefinementMarkup(rec) {
      const evaluation = rec.prior_evaluation || null;
      const refinement = rec.refinement_policy || {};
      if (!evaluation && !refinement.action) return '';
      const actionLabels = {
        hold: 'Hold the evaluated threshold',
        review_feasibility: 'Review feasibility',
        abstain: 'Abstain from refinement',
        none: 'No prior execution evaluation governs this proposal',
      };
      const action = Object.hasOwn(actionLabels, refinement.action)
        ? actionLabels[refinement.action] : 'Abstain from refinement';
      const classification = evaluation
        ? String(evaluation.classification || evaluation.state || 'unknown') : 'not available';
      return '<div class="weekly-rec-refinement">'
        + '<h3>Prior outcome and safe refinement</h3>'
        + `<p>Prior evaluation: ${escapeHtml(classification)}.</p>`
        + `<p>Safe next step: ${escapeHtml(action)}.</p>`
        + '<p>This evaluates execution only and never applies or escalates training frequency.</p>'
        + '</div>';
    }

    function commitWeeklyRecommendationMarkup(el, markup) {
      const changed = markup !== weeklyRecommendationSignature || el.innerHTML !== markup;
      if (changed) {
        el.innerHTML = markup;
        weeklyRecommendationSignature = markup;
      }
      el.hidden = false;
      return changed;
    }

    function weeklyRecAbstainedMarkup(reasons) {
      const items = Array.isArray(reasons) && reasons.length
        ? reasons.map(r => `<li>${escapeHtml(String(r))}</li>`).join('')
        : '';
      return '<div class="weekly-rec-card">'
        + '<p class="weekly-rec-summary">Health OS cannot generate a weekly training recommendation yet.</p>'
        + (items ? `<ul>${items}</ul>` : '')
        + '<p class="weekly-rec-rationale">Record enough training history, readiness check-ins, and profile data for a proposal to become available. Nothing here changes your goals, templates, or logs.</p>'
        + '</div>';
    }

    function weeklyRecAvailableMarkup(rec) {
      // Available state: rec.recommendation is the flat policy dict
      // {code, summary, rationale, tradeoffs, confidence, ...}.
      // Stored state uses a nested view; this function handles only available.
      const r = rec.recommendation || {};
      const code = String(rec.code || r.code || '');
      const summary = String(r.summary || '');
      const rationale = String(r.rationale || '');
      const tradeoffs = Array.isArray(r.tradeoffs) ? r.tradeoffs : [];
      const confidence = String((r.confidence && r.confidence.reason) || '');
      const tradeoffItems = tradeoffs.map(t => `<li>${escapeHtml(String(t))}</li>`).join('');
      return '<div class="weekly-rec-card">'
        + `<p class="weekly-rec-code">${escapeHtml(code)}</p>`
        + `<p class="weekly-rec-summary">${escapeHtml(summary)}</p>`
        + `<p class="weekly-rec-rationale">${escapeHtml(rationale)}</p>`
        + (tradeoffItems ? `<ul class="weekly-rec-tradeoffs">${tradeoffItems}</ul>` : '')
        + `<p class="weekly-rec-confidence">Confidence: ${escapeHtml(confidence)}</p>`
        + '<p class="weekly-rec-disclaimer">Saving records the proposal. Nothing here changes your goals, templates, or logs.</p>'
        + '<button id="save-weekly-recommendation" type="button" data-server-write>Save recommendation</button>'
        + '</div>';
    }

    function weeklyRecStoredMarkup(rec) {
      const r = (rec.recommendation && rec.recommendation.recommendation) || {};
      const code = String(r.code || '');
      const summary = String(r.summary || '');
      const rationale = String(r.rationale || '');
      const tradeoffs = Array.isArray(r.tradeoffs) ? r.tradeoffs : [];
      const confidence = String((r.confidence && r.confidence.reason) || '');
      const tradeoffItems = tradeoffs.map(t => `<li>${escapeHtml(String(t))}</li>`).join('');
      const revId = String(rec.recommendation_revision_id || '');
      const concurrencyHead = rec.concurrency_head_decision_revision_id == null
        ? '' : String(rec.concurrency_head_decision_revision_id);
      const dec = rec.decision && Object.hasOwn(rec.decision, 'decision') ? rec.decision.decision : null;
      const decisionBadge = dec
        ? `<p>Recorded decision: <strong>${escapeHtml(String(dec))}</strong></p>`
        : '';
      return `<div class="weekly-rec-card" data-concurrency-head="${escapeHtml(concurrencyHead)}">`
        + `<p class="weekly-rec-code">${escapeHtml(code)}</p>`
        + `<p class="weekly-rec-summary">${escapeHtml(summary)}</p>`
        + `<p class="weekly-rec-rationale">${escapeHtml(rationale)}</p>`
        + (tradeoffItems ? `<ul class="weekly-rec-tradeoffs">${tradeoffItems}</ul>` : '')
        + `<p class="weekly-rec-confidence">Confidence: ${escapeHtml(confidence)}</p>`
        + decisionBadge
        + '<p class="weekly-rec-disclaimer">Decisions record feedback only. Nothing here changes your goals, templates, workouts, or logs. Approve maps to accept but applies nothing.</p>'
        + '<div class="weekly-rec-decision-row">'
        + `<button data-decision="keep" data-server-write data-rev="${escapeHtml(revId)}" type="button">Keep</button>`
        + `<button data-decision="accept" data-server-write data-rev="${escapeHtml(revId)}" type="button">Approve</button>`
        + `<button data-decision="modify" data-rev="${escapeHtml(revId)}" type="button">Modify</button>`
        + `<button data-decision="discuss" data-server-write data-rev="${escapeHtml(revId)}" type="button">Discuss</button>`
        + '</div>'
        + '<textarea class="weekly-rec-modification" maxlength="500" placeholder="Modification note (max 500 chars)" style="display:none" aria-label="Modification note (max 500 characters)"></textarea>'
        + '<button class="weekly-rec-modify-submit" type="button" data-server-write style="display:none" aria-label="Submit modification">Submit modification</button>'
        + '</div>';
    }

    function wireWeeklyRecDecisionButtons(container, requestId, concurrencyHead, generation) {
      const textarea = container.querySelector('.weekly-rec-modification');
      const submitBtn = container.querySelector('.weekly-rec-modify-submit');
      const existing = container._weeklyRecDecisionBinding;
      if (
        existing
        && existing.textarea === textarea
        && existing.submitBtn === submitBtn
      ) {
        existing.requestId = requestId;
        existing.generation = generation;
        existing.headRef.value = concurrencyHead;
        return;
      }
      // Mutable reference so a silent refresh can update the head without
      // re-rendering the card or clobbering the conflict status/typed note.
      const headRef = { value: concurrencyHead };
      const binding = { requestId, generation, textarea, submitBtn, headRef };
      container._weeklyRecDecisionBinding = binding;

      async function _silentRefreshHead(capturedRequestId) {
        let fresh;
        try {
          fresh = await api(`/api/coaching/weekly-recommendation?date=${encodeURIComponent(localDateYmd())}`);
        } catch (e) {
          return; // network/auth error — conflict message remains; user retries manually
        }
        if (logoutPending || capturedRequestId !== weeklyRecommendationRequestId) return;
        if (fresh && Object.prototype.hasOwnProperty.call(fresh, 'concurrency_head_decision_revision_id')) {
          headRef.value = fresh.concurrency_head_decision_revision_id;
        }
      }

      async function _sendDecision(revId, decision, modification, capturedRequestId) {
        const allBtns = container.querySelectorAll('[data-decision]');
        allBtns.forEach(b => { b.disabled = true; });
        if (textarea) textarea.disabled = true;
        if (submitBtn) submitBtn.disabled = true;
        const reqId = `wtr-dec-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 9)}`;
        try {
          await api(`/api/coaching/recommendations/${revId}/decision`, {
            method: 'PUT',
            body: JSON.stringify({
              request_id: reqId,
              decision,
              reason: '',
              modification,
              expected_decision_revision_id: headRef.value,
            }),
          });
        } catch (err) {
          if (textarea) textarea.disabled = false;
          allBtns.forEach(b => { b.disabled = false; });
          if (submitBtn) submitBtn.disabled = false;
          if (!logoutPending && capturedRequestId === weeklyRecommendationRequestId) {
            if (err.status === 409) {
              setWeeklyRecommendationStatus('Conflict detected — please try again.');
              _silentRefreshHead(capturedRequestId);
            } else {
              setWeeklyRecommendationStatus(`Could not record decision: ${err.message}`);
            }
          }
          return false;
        }
        return true;
      }

      container.querySelectorAll('[data-decision]').forEach(btn => {
        btn.addEventListener('click', async () => {
          const capturedRequestId = binding.requestId;
          const capturedGeneration = binding.generation;
          if (logoutPending || capturedRequestId !== weeklyRecommendationRequestId) return;
          const decision = btn.dataset.decision;
          const revId = btn.dataset.rev;
          if (decision === 'modify') {
            if (textarea) { textarea.style.display = ''; textarea.focus(); }
            if (submitBtn) submitBtn.style.display = '';
            return;
          }
          const ok = await _sendDecision(revId, decision, null, capturedRequestId);
          if (!ok) return;
          if (
            logoutPending
            || capturedGeneration !== authViewGeneration
            || container._weeklyRecDecisionBinding !== binding
            || container.querySelector('.weekly-rec-modification') !== textarea
          ) return;
          loadWeeklyRecommendation(capturedGeneration);
        });
      });

      if (submitBtn && textarea) {
        submitBtn.addEventListener('click', async () => {
          const capturedRequestId = binding.requestId;
          const capturedGeneration = binding.generation;
          if (logoutPending || capturedRequestId !== weeklyRecommendationRequestId) return;
          const note = textarea.value.trim().slice(0, 500);
          if (!note) {
            setWeeklyRecommendationStatus('Enter a modification note before submitting.');
            return;
          }
          const modBtn = container.querySelector('[data-decision="modify"]');
          const revId = modBtn && modBtn.dataset.rev;
          if (!revId) return;
          const ok = await _sendDecision(
            revId, 'modify', { schema_version: 1, summary: note }, capturedRequestId
          );
          if (!ok) return;
          if (
            logoutPending
            || capturedGeneration !== authViewGeneration
            || container._weeklyRecDecisionBinding !== binding
            || container.querySelector('.weekly-rec-modification') !== textarea
          ) return;
          loadWeeklyRecommendation(capturedGeneration);
        });
        submitBtn.addEventListener('keydown', e => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            submitBtn.click();
          }
        });
      }
    }

    function wireWeeklyRecSaveButton(container, requestId, generation) {
      const saveBtn = container.querySelector('#save-weekly-recommendation');
      if (!saveBtn) return;
      const existing = container._weeklyRecSaveBinding;
      if (existing && existing.saveBtn === saveBtn) {
        existing.requestId = requestId;
        existing.generation = generation;
        return;
      }
      const binding = { saveBtn, requestId, generation };
      container._weeklyRecSaveBinding = binding;
      saveBtn.addEventListener('click', async () => {
        const capturedRequestId = binding.requestId;
        const capturedGeneration = binding.generation;
        if (logoutPending || capturedRequestId !== weeklyRecommendationRequestId) return;
        saveBtn.disabled = true;
        try {
          await api('/api/coaching/weekly-recommendation', {
            method: 'POST',
            body: JSON.stringify({
              date: localDateYmd(), expected_policy_version: WTR_POLICY_VERSION,
            }),
          });
        } catch (err) {
          if (!logoutPending && capturedRequestId === weeklyRecommendationRequestId) {
            setWeeklyRecommendationStatus(`Could not save: ${err.message}`);
          }
          saveBtn.disabled = false;
          return;
        }
        if (
          logoutPending
          || capturedGeneration !== authViewGeneration
          || container._weeklyRecSaveBinding !== binding
          || container.querySelector('#save-weekly-recommendation') !== saveBtn
        ) return;
        loadWeeklyRecommendation(capturedGeneration);
      });
    }

    async function loadWeeklyRecommendation(generation = authViewGeneration) {
      if (logoutPending) return;
      const requestId = ++weeklyRecommendationRequestId;
      const el = $('#weekly-recommendation');
      if (!el) return;
      // Conceal stale actionable/private advice synchronously while preserving
      // its escaped markup for an unchanged, non-announcing restoration.
      el.hidden = true;
      concealRecommendationFollowthrough();
      setWeeklyRecommendationStatus('Loading recommendation…');
      let rec;
      try {
        rec = await api(`/api/coaching/weekly-recommendation?date=${encodeURIComponent(localDateYmd())}`);
      } catch (err) {
        if (logoutPending || requestId !== weeklyRecommendationRequestId || generation !== authViewGeneration) return;
        el.innerHTML = '';
        weeklyRecommendationSignature = '';
        el.hidden = false;
        clearRecommendationFollowthrough();
        setWeeklyRecommendationStatus(`Could not load: ${err.message}`);
        return;
      }
      if (logoutPending || requestId !== weeklyRecommendationRequestId || generation !== authViewGeneration) return;
      const state = rec && rec.state;
      if (state === 'abstained') {
        const html = weeklyRecAbstainedMarkup(rec.abstention_reasons)
          + weeklyRecRefinementMarkup(rec);
        commitWeeklyRecommendationMarkup(el, html);
        setWeeklyRecommendationStatus('Not yet available for this date.');
        clearRecommendationFollowthrough();
      } else if (state === 'available') {
        const html = weeklyRecAvailableMarkup(rec) + weeklyRecRefinementMarkup(rec);
        commitWeeklyRecommendationMarkup(el, html);
        setWeeklyRecommendationStatus('Proposal ready — review and save.');
        clearRecommendationFollowthrough();
        wireWeeklyRecSaveButton(el, requestId, generation);
      } else if (state === 'stored') {
        const html = weeklyRecStoredMarkup(rec) + weeklyRecRefinementMarkup(rec);
        commitWeeklyRecommendationMarkup(el, html);
        setWeeklyRecommendationStatus('Saved for this week.');
        wireWeeklyRecDecisionButtons(
          el, requestId, rec.concurrency_head_decision_revision_id, generation
        );
        loadRecommendationFollowthrough(rec.recommendation_revision_id, generation);
      } else {
        el.innerHTML = '';
        weeklyRecommendationSignature = '';
        el.hidden = false;
        clearRecommendationFollowthrough();
        setWeeklyRecommendationStatus('');
      }
    }
    // <<< WEEKLY_RECOMMENDATION

    // >>> RECOMMENDATION_FOLLOWTHROUGH
    // Observed follow-through on a stored weekly recommendation (issue #29).
    // GET is read-only. The only POST is behind an explicit two-step confirm.
    //
    // The card is deliberately quiet until it can be truthful:
    //   * window still open      -> state the exact dates, offer nothing
    //   * decision not actionable-> explain why, offer nothing
    //   * window closed + decided-> offer the four controlled answers
    // It reports what the logs show and what the user says. It never claims the
    // recommendation produced a result, and it applies nothing.
    const FOLLOWTHROUGH_LABELS = {
      followed: 'Followed it',
      partially_followed: 'Partly followed it',
      not_followed: 'Did not follow it',
      unknown: 'Not sure',
    };

    const FOLLOWTHROUGH_INAPPLICABLE_COPY = {
      no_decision_recorded: 'Record a decision on this recommendation first. Follow-through applies once you have approved, modified, or kept it.',
      decision_under_discussion: 'This proposal is still marked for discussion, so there is nothing to follow through on yet.',
      decision_rejected: 'You rejected this proposal, so follow-through does not apply. A rejected proposal is not recorded as unfollowed.',
      decision_unreadable: 'This recommendation’s decision could not be read, so follow-through is unavailable.',
    };

    function setFollowthroughStatus(text) {
      const el = $('#recommendation-followthrough-status');
      if (el) el.textContent = text;
    }

    function concealRecommendationFollowthrough() {
      followthroughRequestId += 1;
      const el = $('#recommendation-followthrough');
      if (el) el.hidden = true;
    }

    function clearRecommendationFollowthrough() {
      followthroughRequestId += 1;
      const el = $('#recommendation-followthrough');
      if (el) {
        el.innerHTML = '';
        el.hidden = false;
      }
      setFollowthroughStatus('');
    }

    function followthroughPendingMarkup(payload) {
      // Only the server's own window dates are quoted; nothing is counted up.
      const window = payload.outcome_window || {};
      const observed = payload.observed || {};
      return '<div class="followthrough-card">'
        + '<h3 class="followthrough-heading">Follow-through</h3>'
        + `<p class="followthrough-window">Observation window ${escapeHtml(String(window.start || ''))} to ${escapeHtml(String(window.end || ''))}.</p>`
        + `<p class="followthrough-pending">You can record follow-through on ${escapeHtml(String(window.evaluable_on || ''))}.</p>`
        + `<p class="muted followthrough-observed">${escapeHtml(String(observed.summary || ''))}</p>`
        + '</div>';
    }

    function followthroughInapplicableMarkup(payload) {
      const verdict = payload.decision_applicability || {};
      const code = String(verdict.reason_code || '');
      const copy = Object.hasOwn(FOLLOWTHROUGH_INAPPLICABLE_COPY, code)
        ? FOLLOWTHROUGH_INAPPLICABLE_COPY[code]
        : 'Follow-through is not available for this recommendation yet.';
      return '<div class="followthrough-card">'
        + '<h3 class="followthrough-heading">Follow-through</h3>'
        + `<p class="followthrough-inapplicable">${escapeHtml(copy)}</p>`
        + '</div>';
    }

    function followthroughChoicesMarkup() {
      // Never preselected. What the logs show must not answer for the user, so
      // no choice is derived from the observed comparison.
      return '<div class="followthrough-choices" role="group" aria-label="What did you do?">'
        + Object.keys(FOLLOWTHROUGH_LABELS).map(status =>
            `<button class="followthrough-choice" type="button" data-followthrough-choice="${escapeHtml(status)}" aria-pressed="false">${escapeHtml(FOLLOWTHROUGH_LABELS[status])}</button>`
          ).join('')
        + '</div>';
    }

    function followthroughConfirmMarkup(payload) {
      const window = payload.outcome_window || {};
      const observed = payload.observed || {};
      return '<div class="followthrough-card">'
        + '<h3 class="followthrough-heading">Follow-through</h3>'
        + `<p class="followthrough-window">Observation window ${escapeHtml(String(window.start || ''))} to ${escapeHtml(String(window.end || ''))}.</p>`
        + `<p class="followthrough-observed">${escapeHtml(String(observed.summary || ''))}</p>`
        + '<p class="followthrough-question">What did you actually do in that week?</p>'
        + followthroughChoicesMarkup()
        + '<textarea class="followthrough-note" maxlength="500" placeholder="Optional note (max 500 chars)" aria-label="Optional follow-through note (max 500 characters)"></textarea>'
        + '<button class="followthrough-submit" type="button">Record follow-through</button>'
        + '<div class="followthrough-confirm" hidden>'
        + '<p class="followthrough-confirm-text"></p>'
        + '<button class="followthrough-confirm-yes followthrough-confirm-action" type="button" data-server-write>Confirm</button>'
        + '<button class="followthrough-confirm-cancel followthrough-confirm-action" type="button">Cancel</button>'
        + '</div>'
        + '<p class="muted followthrough-disclaimer">This records what you did. It does not change your goals, templates, workouts, or logs, and it is not a judgement of the recommendation.</p>'
        + '</div>';
    }

    function followthroughRecordedMarkup(payload) {
      const recorded = payload.followthrough || {};
      const window = payload.outcome_window || {};
      const observed = payload.observed || {};
      const status = String(recorded.reported_status || '');
      const label = Object.hasOwn(FOLLOWTHROUGH_LABELS, status)
        ? FOLLOWTHROUGH_LABELS[status] : status;
      const note = String(recorded.note || '');
      const currentDecisionId = (payload.decision_applicability || {}).decision_revision_id;
      const belongsToCurrentDecision = recorded.decision_revision_id === currentDecisionId;
      const recordedPrefix = belongsToCurrentDecision
        ? 'You recorded:'
        : 'Earlier decision answer:';
      const decisionContext = belongsToCurrentDecision
        ? ''
        : '<p class="followthrough-decision-context">The recommendation decision changed after this answer. Record a new answer below only after reviewing the current proposal.</p>';
      const question = belongsToCurrentDecision
        ? 'Change your answer?'
        : 'What did you do after the current decision?';
      const submitLabel = belongsToCurrentDecision
        ? 'Record correction'
        : 'Record follow-through';
      return '<div class="followthrough-card">'
        + '<h3 class="followthrough-heading">Follow-through</h3>'
        + `<p class="followthrough-window">Observation window ${escapeHtml(String(window.start || ''))} to ${escapeHtml(String(window.end || ''))}.</p>`
        + `<p class="followthrough-observed">${escapeHtml(String(observed.summary || ''))}</p>`
        + `<p class="followthrough-recorded">${escapeHtml(recordedPrefix)} <strong>${escapeHtml(label)}</strong></p>`
        + (note ? `<p class="followthrough-recorded-note">${escapeHtml(note)}</p>` : '')
        + decisionContext
        + `<p class="followthrough-question">${escapeHtml(question)}</p>`
        + followthroughChoicesMarkup()
        + '<textarea class="followthrough-note" maxlength="500" placeholder="Optional note (max 500 chars)" aria-label="Optional follow-through note (max 500 characters)"></textarea>'
        + `<button class="followthrough-submit" type="button">${escapeHtml(submitLabel)}</button>`
        + '<div class="followthrough-confirm" hidden>'
        + '<p class="followthrough-confirm-text"></p>'
        + '<button class="followthrough-confirm-yes followthrough-confirm-action" type="button" data-server-write>Confirm</button>'
        + '<button class="followthrough-confirm-cancel followthrough-confirm-action" type="button">Cancel</button>'
        + '</div>'
        + '<p class="muted followthrough-disclaimer">Corrections are appended. Your earlier answer stays in the record and nothing else changes.</p>'
        + '</div>';
    }

    function wireFollowthroughControls(container, revisionId, requestId, payload) {
      const choices = container.querySelectorAll('[data-followthrough-choice]');
      const note = container.querySelector('.followthrough-note');
      const submit = container.querySelector('.followthrough-submit');
      const confirmBox = container.querySelector('.followthrough-confirm');
      const confirmText = container.querySelector('.followthrough-confirm-text');
      const confirmYes = container.querySelector('.followthrough-confirm-yes');
      const confirmCancel = container.querySelector('.followthrough-confirm-cancel');
      // Mutable heads so a conflict refresh can re-anchor without re-rendering
      // the card, which would silently discard the chosen answer and the note.
      const heads = {
        followthrough: payload.concurrency_head_followthrough_revision_id,
        decision: (payload.decision_applicability || {}).decision_revision_id,
      };
      let chosen = null;
      let attemptFingerprint = null;
      let attemptRequestId = null;

      function lock(disabled) {
        choices.forEach(button => { button.disabled = disabled; });
        if (note) note.disabled = disabled;
        if (submit) submit.disabled = disabled;
        if (confirmYes) confirmYes.disabled = disabled;
        if (confirmCancel) confirmCancel.disabled = disabled;
      }

      function hideConfirm() {
        if (confirmBox) confirmBox.hidden = true;
      }

      choices.forEach(button => {
        button.addEventListener('click', () => {
          if (logoutPending || requestId !== followthroughRequestId) return;
          chosen = button.dataset.followthroughChoice;
          choices.forEach(other => {
            other.setAttribute('aria-pressed', other === button ? 'true' : 'false');
          });
          hideConfirm();
          setFollowthroughStatus('');
        });
      });

      if (submit) {
        submit.addEventListener('click', () => {
          if (logoutPending || requestId !== followthroughRequestId) return;
          if (!chosen) {
            setFollowthroughStatus('Choose what you did before recording.');
            return;
          }
          const window = payload.outcome_window || {};
          if (confirmText) {
            confirmText.textContent = `Record "${FOLLOWTHROUGH_LABELS[chosen]}" for ${window.start} to ${window.end}?`;
          }
          if (confirmBox) confirmBox.hidden = false;
        });
      }

      if (confirmCancel) {
        confirmCancel.addEventListener('click', () => {
          hideConfirm();
          setFollowthroughStatus('');
        });
      }

      function requestIdForIntent(normalizedNote) {
        const fingerprint = JSON.stringify({
          recommendation_revision_id: revisionId,
          decision_revision_id: heads.decision,
          reported_status: chosen,
          note: normalizedNote,
        });
        if (fingerprint !== attemptFingerprint || !attemptRequestId) {
          attemptFingerprint = fingerprint;
          attemptRequestId = `ft-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 9)}`;
        }
        return attemptRequestId;
      }

      async function _silentRefreshFollowthroughHeads() {
        // A 409 may re-anchor only the append-only follow-through head. A moved
        // decision changes what the answer is about and requires visible review.
        let fresh;
        try {
          fresh = await api(`/api/coaching/recommendations/${revisionId}/followthrough?date=${encodeURIComponent(localDateYmd())}`);
        } catch (e) {
          return 'refresh_error';
        }
        if (logoutPending || requestId !== followthroughRequestId) return 'stale';
        const freshDecision = fresh && fresh.decision_applicability;
        if (
          !freshDecision
          || freshDecision.state !== 'actionable'
          || freshDecision.decision_revision_id !== heads.decision
        ) {
          setFollowthroughStatus(
            'The recommendation decision changed. Review the refreshed recommendation before recording this draft.'
          );
          loadWeeklyRecommendation(authViewGeneration);
          return 'decision_changed';
        }
        if (fresh && Object.hasOwn(fresh, 'concurrency_head_followthrough_revision_id')) {
          heads.followthrough = fresh.concurrency_head_followthrough_revision_id;
        }
        return 'reanchored';
      }

      if (confirmYes) {
        confirmYes.addEventListener('click', async () => {
          if (logoutPending || requestId !== followthroughRequestId) return;
          if (!chosen) return;
          lock(true);
          const normalizedNote = note ? note.value.trim().slice(0, 500) : '';
          const reqId = requestIdForIntent(normalizedNote);
          try {
            await api(`/api/coaching/recommendations/${revisionId}/followthrough`, {
              method: 'POST',
              body: JSON.stringify({
                request_id: reqId,
                reported_status: chosen,
                note: normalizedNote,
                expected_followthrough_revision_id: heads.followthrough,
                expected_decision_revision_id: heads.decision,
                date: localDateYmd(),
              }),
            });
          } catch (err) {
            if (!logoutPending && requestId === followthroughRequestId) {
              hideConfirm();
              if (err.status === 409) {
                const refreshState = await _silentRefreshFollowthroughHeads();
                if (refreshState === 'reanchored') {
                  lock(false);
                  setFollowthroughStatus(
                    'This follow-through changed since you loaded it. Your answer is still here — confirm again.'
                  );
                } else if (refreshState === 'refresh_error') {
                  lock(false);
                  setFollowthroughStatus(
                    'Could not refresh the changed record. Your answer is still here; try again after reconnecting.'
                  );
                }
              } else {
                lock(false);
                setFollowthroughStatus(`Could not record follow-through: ${err.message}`);
              }
            }
            return;
          }
          if (logoutPending || requestId !== followthroughRequestId) return;
          loadRecommendationFollowthrough(revisionId, authViewGeneration);
        });
      }
    }

    async function loadRecommendationFollowthrough(revisionId, generation = authViewGeneration) {
      if (logoutPending) return;
      const requestId = ++followthroughRequestId;
      const el = $('#recommendation-followthrough');
      if (!el || !revisionId) return;
      el.hidden = true;
      setFollowthroughStatus('Loading follow-through…');
      let payload;
      try {
        payload = await api(`/api/coaching/recommendations/${revisionId}/followthrough?date=${encodeURIComponent(localDateYmd())}`);
      } catch (err) {
        if (logoutPending || requestId !== followthroughRequestId || generation !== authViewGeneration) return;
        el.innerHTML = '';
        el.hidden = false;
        setFollowthroughStatus(`Could not load follow-through: ${err.message}`);
        return;
      }
      if (logoutPending || requestId !== followthroughRequestId || generation !== authViewGeneration) return;

      const observed = payload.observed || {};
      const verdict = payload.decision_applicability || {};
      if (observed.window_state !== 'evaluable') {
        el.innerHTML = followthroughPendingMarkup(payload);
        el.hidden = false;
        setFollowthroughStatus('');
        return;
      }
      if (verdict.state !== 'actionable') {
        el.innerHTML = followthroughInapplicableMarkup(payload);
        el.hidden = false;
        setFollowthroughStatus('');
        return;
      }
      el.innerHTML = payload.followthrough
        ? followthroughRecordedMarkup(payload)
        : followthroughConfirmMarkup(payload);
      el.hidden = false;
      setFollowthroughStatus('');
      wireFollowthroughControls(el, revisionId, requestId, payload);
    }
    // <<< RECOMMENDATION_FOLLOWTHROUGH

    // >>> TODAY_WEEKLY_STRIP
    function clearTodayWeeklyStrip() {
      todayWeeklyStripRequestId += 1;
      const el = $('#weekly-today-strip');
      if (!el) return;
      el.innerHTML = '';
      el.classList.add('hidden');
      el.setAttribute('hidden', '');
    }
    function weeklyTodayStripMarkup(rec) {
      const state = rec && rec.state;
      if (state === 'stored') {
        const r = (rec.recommendation && rec.recommendation.recommendation) || {};
        const summary = String(r.summary || 'This week has a saved training proposal.');
        const decided = rec.decision && Object.hasOwn(rec.decision, 'decision') && rec.decision.decision;
        const headline = decided ? 'Week set' : "This week's proposal is ready";
        const decisionLabels = Object.freeze({
          accept: 'Decision recorded.',
          modify: 'Modification recorded.',
          reject: 'Decision recorded.',
          keep: 'Keep decision recorded.',
          discuss: 'Discussion requested.',
        });
        const status = decided && Object.hasOwn(decisionLabels, decided) ? decisionLabels[decided] : 'Review in Settings';
        return `<details><summary>${escapeHtml(headline)}</summary><p>${escapeHtml(summary)}</p><p class="weekly-rec-rationale">${escapeHtml(status)}</p></details>`;
      }
      if (state === 'available') {
        const r = rec.recommendation || {};
        const summary = String(r.summary || "Health OS can propose this week's training.");
        return `<details><summary>Weekly proposal available</summary><p>${escapeHtml(summary)}</p><p class="weekly-rec-rationale">Open Settings to review and save. Today is read-only.</p></details>`;
      }
      if (state === 'abstained') {
        const reasons = Array.isArray(rec.abstention_reasons) ? rec.abstention_reasons.map(reason => String(reason)) : [];
        if (reasons.includes('prior_decision_pending')) {
          return '<details><summary>Weekly decision needed</summary><p>Review or resolve the current proposal in Settings.</p><p class="weekly-rec-rationale">A current proposal still needs a resolving decision.</p></details>';
        }
        if (reasons.includes('evaluation_window_open')) {
          return '<details><summary>Weekly follow-up in progress</summary><p>Monitor the evaluation window before another weekly decision.</p><p class="weekly-rec-rationale">The current recommendation is still inside its evaluation window.</p></details>';
        }
        return '<details><summary>Weekly coaching needs more context</summary><p>Settings shows what is missing before weekly coaching can propose a change.</p><p class="weekly-rec-rationale">Use Settings to review the missing profile, training, nutrition, and readiness context.</p></details>';
      }
      return '';
    }
    function renderTodayWeeklyStrip(rec) {
      const el = $('#weekly-today-strip');
      if (!el) return;
      const markup = weeklyTodayStripMarkup(rec);
      if (!markup) {
        clearTodayWeeklyStrip();
        return;
      }
      el.innerHTML = markup;
      el.removeAttribute('hidden');
      el.classList.remove('hidden');
    }
    async function loadTodayWeeklyStrip(contextDate, generation = authViewGeneration) {
      if (logoutPending) return;
      const requestId = ++todayWeeklyStripRequestId;
      let rec;
      try {
        rec = await api(`/api/coaching/weekly-recommendation?date=${encodeURIComponent(contextDate)}`);
      } catch (_) {
        if (logoutPending || requestId !== todayWeeklyStripRequestId || generation !== authViewGeneration) return;
        clearTodayWeeklyStrip();
        return;
      }
      if (logoutPending || requestId !== todayWeeklyStripRequestId || generation !== authViewGeneration) return;
      renderTodayWeeklyStrip(rec);
    }
    // <<< TODAY_WEEKLY_STRIP

    // >>> READINESS
    function readinessKey() {
      const raw = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
      return `readiness-${raw}`.replace(/[^A-Za-z0-9._-]/g, '-').slice(0, 200);
    }
    function readinessDraftMatches(day = localDateYmd(), generation = authViewGeneration) {
      return Boolean(readinessDraft && readinessDraft.date === day && readinessDraft.authGeneration === generation);
    }
    function readinessOperationOwned(generation, day, epoch) {
      return !logoutPending
        && generation === authViewGeneration
        && day === localDateYmd()
        && epoch === readinessLifecycleEpoch;
    }
    function discardReadinessDraft() {
      readinessDraft = null;
    }
    function eraseReadinessDraftState() {
      // Invalidate every async submit continuation before clearing private state.
      readinessLifecycleEpoch += 1;
      // A stale operation no longer owns this surface. Release its UI lock now;
      // its guarded continuation cannot clear or overwrite a newer operation.
      setReadinessBusy(false);
      // Ownership boundaries erase both the memory snapshot and the rendered
      // private values. A failed refresh must not leave yesterday's answers or
      // operation identity in the DOM where a later open could retarget them.
      discardReadinessDraft();
      readinessDirty = false;
      readinessFormRevisionId = null;
      readinessFormRequestKey = null;
      ['sleep-quality','energy','soreness','hunger','stress'].forEach(field => setReadinessScale(field, null, false));
      ['#readiness-date','#readiness-pain-status','#readiness-pain-note','#readiness-available-time','#readiness-intent'].forEach(id => { const field=$(id); if(field) field.value=''; });
      $('#readiness-pain-note-field')?.classList.add('hidden');
      $('#reload-readiness')?.classList.add('hidden');
      setMessage('#readiness-message', '');
      syncReadinessDraftAffordance();
    }
    function syncReadinessDraftAffordance() {
      const close = $('#close-readiness');
      if (close) {
        const label = readinessDirty ? 'Close and keep unsaved check-in' : 'Close';
        if (typeof close.setAttribute === 'function') close.setAttribute('aria-label', label);
        else close.ariaLabel = label;
      }
      $('#discard-readiness-draft')?.classList.toggle('hidden', !readinessDirty);
    }
    function noteReadinessDraftInput() {
      readinessDirty = true;
      const previous = readinessDraftMatches() ? readinessDraft : null;
      const snapshot = captureReadinessForm();
      const unchanged = Boolean(previous)
        && previous.requestKey === snapshot.requestKey
        && previous.revisionId === snapshot.revisionId
        && JSON.stringify(previous.values) === JSON.stringify(snapshot.values);
      if (previous?.body && !unchanged) {
        // The prior key may already identify committed bytes after an uncertain
        // outcome. Changed bytes are a new operation and require a fresh key.
        readinessFormRequestKey = readinessKey();
        snapshot.requestKey = readinessFormRequestKey;
      }
      readinessDraft = {
        ...snapshot,
        date: $('#readiness-date').value || localDateYmd(),
        authGeneration: authViewGeneration,
        // Populated before a PUT. Keeping this object in page memory makes an
        // explicit retry after an unknown outcome byte-for-byte stable.
        body: unchanged ? previous.body : null,
      };
      syncReadinessDraftAffordance();
    }
    function setReadinessScale(field, value, markDirty = true) {
      const id = `#readiness-${field}`;
      $(id).value = value == null ? '' : String(value);
      document.querySelectorAll(`[data-readiness-scale="${field}"]`).forEach(button => {
        button.setAttribute('aria-pressed', button.dataset.value === $(id).value ? 'true' : 'false');
      });
      if (markDirty) noteReadinessDraftInput();
    }
    function closeReadinessSheet() {
      if (readinessDirty) noteReadinessDraftInput();
      $('#readiness-sheet').classList.add('hidden');
      const opener = readinessOpener;
      readinessOpener = null;
      const openerIsHidden = opener && typeof opener.closest === 'function' && opener.closest('.hidden');
      const focusTarget = opener && opener.isConnected !== false && !openerIsHidden ? opener : $('#open-readiness');
      if (focusTarget && typeof focusTarget.focus === 'function') requestAnimationFrame(() => focusTarget.focus());
    }
    function hideReadinessCompletion(restoreFocus = false) {
      const confirmation = $('#readiness-completion');
      if (!confirmation) return;
      if (restoreFocus && confirmation.contains(document.activeElement)) $('#day-loop-rail')?.focus();
      confirmation.classList.add('hidden');
      confirmation.hidden = true;
    }
    function showReadinessCompletion() {
      const confirmation = $('#readiness-completion');
      if (!confirmation) return;
      confirmation.hidden = false;
      confirmation.classList.remove('hidden');
    }
    function clearReadiness() {
      // Teardown is synchronous and precedes every rendered/login transition.
      // This drops pain notes, exact values, request identity, and any retry body.
      discardReadinessDraft();
      readinessLifecycleEpoch += 1;
      readinessRequestId += 1; readinessCurrent = null; readinessRequestKey = null;
      readinessLoadedDate = null;
      readinessExpectedRevisionId = null; readinessDirty = false;
      readinessFormRevisionId = null; readinessFormRequestKey = null; readinessOpener = null;
      setReadinessBusy(false);
      syncReadinessDraftAffordance();
      $('#readiness-summary').textContent = '';
      setReadinessPainLine(null, false);
      ['#readiness-date','#readiness-sleep-quality','#readiness-energy','#readiness-soreness','#readiness-hunger','#readiness-stress','#readiness-pain-status','#readiness-pain-note','#readiness-available-time','#readiness-intent'].forEach(id => { const el=$(id); if(el) el.value=''; });
      document.querySelectorAll('[data-readiness-scale]').forEach(button => button.setAttribute('aria-pressed', 'false'));
      $('#reload-readiness').classList.add('hidden'); $('#retry-readiness').classList.add('hidden');
      $('#readiness-pain-note-field').classList.add('hidden');
      setMessage('#readiness-message', '');
      $('#readiness-sheet').classList.add('hidden');
      hideReadinessCompletion();
    }
    // The Today Plan can pause training guidance because of this exact-date
    // answer, so the card states the answer itself. Only an explicit 'none'
    // reads as no pain and only an explicit 'present' as reported; a check-in
    // that left the question blank stays unanswered. Without a check-in for the
    // visible date there is no answer to state, and the summary already says so.
    function setReadinessPainLine(painStatus, hasCheckin) {
      const line = $('#readiness-pain');
      if (!line) return;
      const state = !hasCheckin ? '' : painStatus === 'present' ? 'present' : painStatus === 'none' ? 'none' : 'unanswered';
      line.dataset.pain = state;
      line.textContent = state === 'present' ? 'Pain reported'
        : state === 'none' ? 'No pain reported'
        : state === 'unanswered' ? 'Pain not answered' : '';
      line.classList.toggle('hidden', state === '');
    }
    function renderReadiness(data, day = localDateYmd()) {
      readinessLoadedDate = day;
      readinessCurrent = data.readiness || null;
      readinessExpectedRevisionId = readinessCurrent ? readinessCurrent.revision_id : null;
      // This key belongs to the newly rendered server head. A retained draft
      // owns its key separately, so a background refresh cannot alter it; if the
      // user explicitly reloads this head, however, that is a new operation and
      // must not reuse the retained draft's request key with different content.
      readinessRequestKey = readinessKey();
      $('#retry-readiness').classList.add('hidden');
      if (!$('#readiness-sheet').classList.contains('hidden') && readinessDirty && readinessFormRevisionId !== readinessExpectedRevisionId) {
        $('#reload-readiness').classList.remove('hidden');
      }
      const r = readinessCurrent;
      const row = $('[data-loop-row="checkin"]');
      if (!r) {
        $('#readiness-summary').textContent = 'Not checked in today.';
        if (row) row.classList.remove('is-complete');
        setReadinessPainLine(null, false);
        return;
      }
      if (row) row.classList.add('is-complete');
      setReadinessPainLine(r.pain_status, true);
      const bits=[];
      if(r.sleep_quality != null) bits.push(`Sleep ${r.sleep_quality}/5`);
      if(r.energy != null) bits.push(`Energy ${r.energy}/5`);
      if(r.soreness != null) bits.push(`Soreness ${r.soreness}/5`);
      if(r.intent) bits.push(r.intent === 'train' ? 'Train' : r.intent === 'rest' ? 'Rest' : 'Unsure');
      // The plan quotes this answer back — "fits your recorded N-minute window",
      // or the zero-minute training conflict — so the card has to state it too.
      // Compare against null, never truthiness: 0 is the value that changes the
      // plan most, and it is exactly the one a falsy check would hide.
      if(r.available_time_minutes != null) bits.push(`${r.available_time_minutes} min available`);
      $('#readiness-summary').textContent = bits.length ? bits.join(' · ') : 'Checked in.';
    }
    async function loadReadiness(generation = authViewGeneration, day = localDateYmd()) {
      if (logoutPending) return false;
      if (readinessDraft && !readinessDraftMatches(day, generation)) {
        eraseReadinessDraftState();
      }
      const requestId = ++readinessRequestId;
      setReadinessPainLine(null, false);
      if (readinessLoadedDate !== day) {
        hideReadinessCompletion();
        readinessLoadedDate = null; readinessCurrent = null; readinessExpectedRevisionId = null;
        readinessRequestKey = null; readinessFormRevisionId = null; readinessFormRequestKey = null;
        $('#readiness-summary').textContent = 'Loading readiness…';
        $('[data-loop-row="checkin"]')?.classList.remove('is-complete');
        $('#readiness-sheet').classList.add('hidden');
        ['sleep-quality','energy','soreness','hunger','stress'].forEach(field => setReadinessScale(field, null, false));
        ['#readiness-date','#readiness-pain-status','#readiness-pain-note','#readiness-available-time','#readiness-intent'].forEach(id => { $(id).value=''; });
        $('#readiness-pain-note-field').classList.add('hidden');
        setMessage('#readiness-message', '');
      }
      try {
        const data = await api(`/api/readiness?date=${encodeURIComponent(day)}`);
        if (logoutPending || requestId !== readinessRequestId || generation !== authViewGeneration || day !== localDateYmd()) return false;
        renderReadiness(data, day);
        return true;
      } catch (_) {
        if (logoutPending || requestId !== readinessRequestId || generation !== authViewGeneration) return false;
        readinessLoadedDate = null; readinessCurrent = null; readinessExpectedRevisionId = null; readinessRequestKey = null;
        $('#readiness-summary').textContent = 'Readiness unavailable.';
        $('[data-loop-row="checkin"]')?.classList.remove('is-complete');
        setReadinessPainLine(null, false);
        $('#retry-readiness').classList.remove('hidden');
        return false;
      }
    }
    function reloadReadinessForm() {
      // Reload is the one explicit discard path: the user chose the latest
      // server version, so retained local answers and retry state are erased.
      discardReadinessDraft();
      const r=readinessCurrent || {}; $('#readiness-date').value=localDateYmd();
      ['sleep_quality','energy','soreness','hunger','stress'].forEach(field => setReadinessScale(field.replace('_','-'), r[field], false));
      $('#readiness-pain-status').value=r.pain_status || ''; $('#readiness-pain-note').value=r.pain_note || '';
      $('#readiness-available-time').value=r.available_time_minutes == null ? '' : r.available_time_minutes;
      $('#readiness-intent').value=r.intent || ''; $('#readiness-pain-note-field').classList.toggle('hidden', r.pain_status !== 'present');
      readinessFormRevisionId = readinessExpectedRevisionId;
      readinessFormRequestKey = readinessRequestKey || readinessKey();
      readinessDirty = false; $('#reload-readiness').classList.add('hidden'); setMessage('#readiness-message', 'Review this check-in before saving.');
      syncReadinessDraftAffordance();
    }
    function discardReadinessDraftAndRestore() {
      // Explicit no-write escape hatch for a retained draft and a pending PWA
      // update. Restore only the last successfully loaded same-day server view.
      if (readinessLoadedDate !== localDateYmd()) {
        eraseReadinessDraftState();
        closeReadinessSheet();
        return;
      }
      reloadReadinessForm();
      setMessage('#readiness-message', 'Unsaved changes discarded. The last loaded check-in is restored.');
    }
    async function openReadinessSheet(opener = null) {
      readinessOpener = opener?.currentTarget || opener || document.activeElement;
      const generation = authViewGeneration;
      const day = localDateYmd();
      if (readinessDraft && !readinessDraftMatches(day, generation)) eraseReadinessDraftState();
      const retained = readinessDraftMatches(day, generation);
      if (!retained && readinessLoadedDate !== day && !await loadReadiness(generation, day)) return;
      if (logoutPending || generation !== authViewGeneration || day !== localDateYmd()) return;
      if (retained) {
        restoreReadinessForm(readinessDraft);
        setMessage('#readiness-message', 'Unsaved check-in restored. It has not been saved. Unsaved changes are kept while this app remains open.');
      } else {
        if (readinessLoadedDate !== day) return;
        reloadReadinessForm();
      }
      $('#readiness-sheet').classList.remove('hidden');
      requestAnimationFrame(() => $('#close-readiness').focus());
    }
    function handleReadinessDialogKeydown(event) {
      if ($('#readiness-sheet').classList.contains('hidden')) return;
      if (event.key === 'Escape' && !readinessSubmitting) { event.preventDefault(); closeReadinessSheet(); return; }
      if (event.key !== 'Tab') return;
      const focusable = [...$('#readiness-sheet').querySelectorAll('button:not([disabled]), select:not([disabled]), textarea:not([disabled]), input:not([disabled]):not([type="hidden"])')];
      if (!focusable.length) return;
      const first=focusable[0], last=focusable[focusable.length-1];
      if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      else if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    }
    function setReadinessBusy(busy) {
      readinessSubmitting=busy;
      document.querySelectorAll('[data-readiness-scale]').forEach(button => { button.disabled=busy; });
      ['#readiness-pain-status','#readiness-pain-note','#readiness-available-time','#readiness-intent','#save-readiness','#reload-readiness','#discard-readiness-draft'].forEach(id => { $(id).disabled=busy; });
    }
    function finishReadinessOperation(generation, day, epoch) {
      if (generation !== authViewGeneration || epoch !== readinessLifecycleEpoch) return;
      if (day !== localDateYmd()) eraseReadinessDraftState();
      setReadinessBusy(false);
    }
    function captureReadinessForm() {
      const ids=['#readiness-date','#readiness-sleep-quality','#readiness-energy','#readiness-soreness','#readiness-hunger','#readiness-stress','#readiness-pain-status','#readiness-pain-note','#readiness-available-time','#readiness-intent'];
      return {
        values:Object.fromEntries(ids.map(id => [id, $(id).value])),
        revisionId:readinessFormRevisionId,
        requestKey:readinessFormRequestKey,
        dirty:readinessDirty,
      };
    }
    function restoreReadinessForm(snapshot) {
      Object.entries(snapshot.values).forEach(([id, value]) => { $(id).value=value; });
      ['sleep-quality','energy','soreness','hunger','stress'].forEach(field => setReadinessScale(field, snapshot.values[`#readiness-${field}`], false));
      $('#readiness-pain-note-field').classList.toggle('hidden', snapshot.values['#readiness-pain-status'] !== 'present');
      readinessFormRevisionId=snapshot.revisionId;
      readinessFormRequestKey=snapshot.requestKey;
      readinessDirty=snapshot.dirty;
      syncReadinessDraftAffordance();
    }
    async function submitReadiness() {
      if (readinessSubmitting || logoutPending) return;
      hideReadinessCompletion();
      const generation=authViewGeneration;
      let lifecycleEpoch=readinessLifecycleEpoch;
      const formDay=$('#readiness-date').value;
      if ($('#readiness-date').value !== localDateYmd()) {
        // A prior-day draft is private stale state, not today's input. Erase it
        // before any asynchronous refresh can expose or retarget it.
        eraseReadinessDraftState();
        lifecycleEpoch=readinessLifecycleEpoch;
        setReadinessBusy(true);
        const currentDay=localDateYmd();
        try {
          if (await loadReadiness(generation, currentDay)) {
            if (!readinessOperationOwned(generation, currentDay, lifecycleEpoch)) return;
            reloadReadinessForm();
            $('#readiness-sheet').classList.remove('hidden');
            setMessage('#readiness-message', 'The date changed. Review today’s check-in before saving.');
            requestAnimationFrame(() => $('#close-readiness').focus());
          }
        } finally {
          finishReadinessOperation(generation, currentDay, lifecycleEpoch);
        }
        return;
      }
      setReadinessBusy(true);
      noteReadinessDraftInput();
      const value=id => $(id).value === '' ? null : Number($(id).value);
      const pain=$('#readiness-pain-status').value || null;
      const candidateBody={request_id:readinessFormRequestKey || readinessKey(),date:formDay,expected_revision_id:readinessFormRevisionId,
        sleep_quality:value('#readiness-sleep-quality'),energy:value('#readiness-energy'),soreness:value('#readiness-soreness'),hunger:value('#readiness-hunger'),stress:value('#readiness-stress'),pain_status:pain,
        pain_note:pain === 'present' ? $('#readiness-pain-note').value.trim() : '',available_time_minutes:value('#readiness-available-time'),intent:$('#readiness-intent').value || null};
      const body=readinessDraft?.body || candidateBody;
      readinessFormRequestKey=body.request_id;
      const submittedForm=captureReadinessForm();
      readinessDraft={...submittedForm,date:formDay,authGeneration:generation,body};
      try {
        const data=await api('/api/readiness',{method: 'PUT',body:JSON.stringify(body)});
        if(!readinessOperationOwned(generation, body.date, lifecycleEpoch)) return;
        discardReadinessDraft();
        renderReadiness(data, body.date); readinessDirty=false; closeReadinessSheet();
        showReadinessCompletion();
        refreshCoachNoteForVisibleToday(); refreshTodayPlanForVisibleToday();
      } catch(err) {
        if(!readinessOperationOwned(generation, body.date, lifecycleEpoch)) return;
        if (err.status === 409) {
          const latestLoaded = await loadReadiness(generation, body.date);
          if(!readinessOperationOwned(generation, body.date, lifecycleEpoch)) return;
          restoreReadinessForm(submittedForm);
          if (latestLoaded) {
            $('#reload-readiness').classList.remove('hidden');
            setMessage('#readiness-message', 'This check-in changed elsewhere. Your unsaved edits are kept while this app remains open. Reload and review the latest version before saving.', 'error');
          } else {
            $('#reload-readiness').classList.add('hidden');
            setMessage('#readiness-message', 'This check-in changed elsewhere, but the latest version could not be loaded. Your unsaved edits are kept while this app remains open. Reconnect and retry the readiness refresh.', 'error');
          }
        } else {
          restoreReadinessForm(readinessDraft);
          setMessage('#readiness-message', `${err.message} Your unsaved check-in is kept while this app remains open; retry to use the same request.`, 'error');
        }
      }
      finally { finishReadinessOperation(generation, body.date, lifecycleEpoch); }
    }
    // <<< READINESS

    function applyNutritionToForm(item) {
      setValue('#nutrition-date', item.date);
      setNumberValue('#calories', item.calories);
      setNumberValue('#protein-g', item.protein_g);
      setNumberValue('#carbs-g', item.carbs_g);
      setNumberValue('#fat-g', item.fat_g);
      setNumberValue('#fiber-g', item.fiber_g);
      setValue('#nutrition-notes', item.notes || '');
      dirtyForms.note('nutrition-form');
      switchTab('nutrition-panel');
      setMessage('#nutrition-message', `Editing nutrition for ${item.date}. Save to update.`);
    }

    let copyLatestNutritionRequestId = 0;
    async function copyLatestNutritionToForm() {
      const requestId = ++copyLatestNutritionRequestId;
      const formRevision = dirtyForms.revision('nutrition-form');
      const data = await api('/api/history?limit=8');
      if (requestId !== copyLatestNutritionRequestId || dirtyForms.revision('nutrition-form') !== formRevision) {
        setMessage('#nutrition-message', 'Copy skipped because you edited the form while it was loading. Your newer values are unchanged.');
        return;
      }
      latestHistory = data;
      const selectedDate = $('#nutrition-date').value || today;
      const entries = data.nutrition_days || [];
      const item = entries.find(row => row.date !== selectedDate) || entries[0];
      if (!item) throw new Error('No previous nutrition day to copy yet.');
      setValue('#nutrition-date', selectedDate);
      setNumberValue('#calories', item.calories);
      setNumberValue('#protein-g', item.protein_g);
      setNumberValue('#carbs-g', item.carbs_g);
      setNumberValue('#fat-g', item.fat_g);
      setNumberValue('#fiber-g', item.fiber_g);
      setValue('#nutrition-notes', item.notes || '');
      dirtyForms.note('nutrition-form');
      setMessage('#nutrition-message', `Copied ${item.date}. Adjust today’s totals, then Save nutrition.`);
    }

    let copyPreviewPlan = null;
    let copyReviewSequence = 0;
    let copySubmitting = false;
    let copySubmitted = false;

    function copyRequestBody() {
      const mode = $('#copy-mode').value === 'meal' ? 'meal' : 'day';
      const body = {
        mode,
        source_date: $('#copy-source-date').value,
        target_date: $('#copy-target-date').value || undefined,
      };
      if (mode === 'meal') {
        body.source_meal = $('#copy-source-meal').value;
        body.target_meal = $('#copy-target-meal').value;
      }
      return body;
    }

    function syncCopyMealFields() {
      const isMeal = $('#copy-mode').value === 'meal';
      document.querySelectorAll('.copy-meal-field').forEach(el => el.classList.toggle('hidden', !isMeal));
    }

    function resetCopyPreview() {
      if ((copySubmitting || copySubmitted) && !logoutPending) return;
      copyReviewSequence++;
      copyPreviewPlan = null; copySubmitted = false; copySubmitting = false;
      ['#copy-mode','#copy-source-date','#copy-target-date','#copy-source-meal','#copy-target-meal','#copy-preview-btn'].forEach(s => { if ($(s)) $(s).disabled = false; });
      $('#copy-preview').classList.add('hidden');
      $('#copy-preview').innerHTML = '';
      $('#copy-confirm-btn').classList.add('hidden');
    }

    async function previewCopy() {
      if (!$('#copy-source-date').value) throw new Error('Pick a date to copy from.');
      if (copySubmitting || copySubmitted || navigator.onLine === false || logoutPending) return;
      const body = copyRequestBody();
      const sequence = ++copyReviewSequence;
      const generation = authViewGeneration;
      copyPreviewPlan = null; $('#copy-confirm-btn').classList.add('hidden');
      const plan = await api('/api/nutrition/copy/preview', { method: 'POST', body: JSON.stringify(body) });
      if (sequence !== copyReviewSequence || generation !== authViewGeneration || logoutPending || JSON.stringify(body) !== JSON.stringify(copyRequestBody())) return;
      copyPreviewPlan = { ...body, target_date: plan.target.date, review_fingerprint: plan.review_fingerprint, idempotency_key: newIdempotencyKey() };
      const sourceLabel = plan.source.meal ? `${plan.source.meal} on ${plan.source.date}` : plan.source.date;
      const targetLabel = plan.target.meal ? `${plan.target.meal} on ${plan.target.date}` : plan.target.date;
      $('#copy-preview').innerHTML = `
        <div class="copy-preview-head"><span>${escapeHtml(sourceLabel)}</span><span aria-hidden="true">→</span><span>${escapeHtml(targetLabel)}</span></div>
        <p><strong>${plan.entry_count}</strong> entr${plan.entry_count === 1 ? 'y' : 'ies'} · ${escapeHtml(nutrientSummaryText(plan))}</p>
        <ul class="copy-preview-list">${plan.entries.map(e => `<li>${escapeHtml(e.food_name)} <span class="muted">${escapeHtml(e.meal)} · ${escapeHtml(nutrientSummaryText(e, ['calories']))}</span></li>`).join('')}</ul>`;
      $('#copy-preview').classList.remove('hidden');
      $('#copy-confirm-btn').classList.remove('hidden');
      setMessage('#copy-message', 'Review above, then Confirm copy to append these entries.');
    }

    async function confirmCopy() {
      if (!copyPreviewPlan || copySubmitting || logoutPending) return;
      if (navigator.onLine === false) { setMessage('#copy-message', 'Offline: nothing submitted. Reconnect, then explicitly confirm.'); return; }
      const plan = copyPreviewPlan;
      const generation = authViewGeneration;
      copySubmitting = true; copySubmitted = true;
      ['#copy-mode','#copy-source-date','#copy-target-date','#copy-source-meal','#copy-target-meal','#copy-preview-btn','#copy-confirm-btn'].forEach(s => { if ($(s)) $(s).disabled = true; });
      try {
        const result = await api('/api/nutrition/copy', { method: 'POST', body: JSON.stringify(plan) });
        if (copyPreviewPlan !== plan || generation !== authViewGeneration || logoutPending) return;
        copySubmitting = false; copySubmitted = false; resetCopyPreview();
        renderCorrectionContexts(result);
        setMessage('#copy-message', `${result.duplicate ? 'Already copied' : 'Copied'} ${result.copied} entries to ${result.target.date}.`, 'ok');
        loadStatus({skipNutrition:true}).catch(() => setMessage('#copy-message','Copy confirmed. Other views could not refresh; reload to reconcile.','error'));
      } catch (err) {
        if (copyPreviewPlan !== plan || generation !== authViewGeneration || logoutPending) return;
        copySubmitting = false;
        if ([400,409,422,428].includes(err.status)) { copySubmitted = false; resetCopyPreview(); }
        setMessage('#copy-message', copySubmitted ? 'Result not confirmed. Retry this unchanged copy safely.' : err.message, 'error');
      } finally {
        if (generation === authViewGeneration) $('#copy-confirm-btn').disabled = false;
      }
    }

    // >>> NUTRITION_REUSE_OPERATION_OWNER
    class ReuseOperationOwner {
      constructor(kind) { this.kind = kind; this.sequence = 0; this.attemptSequence = 0; this.review = null; this.operation = null; this.state = 'idle'; this.pendingSignature = null; }
      beginPreview(signature) { if (this.operation) return null; this.review = null; this.pendingSignature = signature; this.state = 'reviewing'; return ++this.sequence; }
      acknowledgePreview(token, signature, fingerprint) {
        if (token !== this.sequence || signature !== this.pendingSignature || !/^[a-f0-9]{64}$/.test(fingerprint || '')) return false;
        this.review = { signature, fingerprint }; this.state = 'reviewed'; return true;
      }
      confirmReady(signature) { return !this.operation && !!this.review && this.review.signature === signature; }
      invalidateReview() { ++this.sequence; this.review = null; this.pendingSignature = null; if (!this.operation) this.state = 'idle'; }
      freeze(signature, url, body) {
        if (this.operation || !this.confirmReady(signature) || body.review_fingerprint !== this.review.fingerprint || !body.idempotency_key) return false;
        this.operation = { state: 'submitted', url, frozenBody: JSON.stringify(body), key: body.idempotency_key, busy: false, attemptId: null };
        this.state = 'submitted'; return true;
      }
      beginAttempt() {
        if (!this.operation || this.operation.busy) return null;
        this.operation.busy = true; this.operation.state = 'submitted'; this.state = 'submitted';
        this.operation.attemptId = ++this.attemptSequence;
        return { attemptId: this.operation.attemptId, url: this.operation.url, frozenBody: this.operation.frozenBody, key: this.operation.key };
      }
      markAmbiguous() { if (!this.operation) return; this.operation.busy = false; this.operation.state = 'uncertain'; this.state = 'uncertain'; }
      markDefiniteFailure() { this.operation = null; this.invalidateReview(); this.state = 'idle'; }
      acceptSuccess(attemptId) {
        if (!this.operation || this.operation.attemptId !== attemptId) return false;
        this.operation = null; this.invalidateReview(); this.state = 'idle'; return true;
      }
      teardown() { ++this.sequence; this.operation = null; this.review = null; this.pendingSignature = null; this.state = 'idle'; }
    }
    // <<< NUTRITION_REUSE_OPERATION_OWNER

    // >>> NUTRITION_REUSE_OPERATIONS
    // Every frozen payload below carries the acknowledged review_fingerprint and
    // a fresh idempotency_key; retries reuse both fields byte-for-byte.
    class ReuseRefreshOwner {
      constructor() { this.sequence = 0; }
      begin(authGeneration, selectedDateEpoch, selectedDate) {
        return { sequence: ++this.sequence, authGeneration, selectedDateEpoch, selectedDate };
      }
      invalidate() { ++this.sequence; }
      owns(token, authGeneration, selectedDateEpoch, selectedDate) {
        return !!token && token.sequence === this.sequence && token.authGeneration === authGeneration
          && token.selectedDateEpoch === selectedDateEpoch && token.selectedDate === selectedDate;
      }
    }
    async function refreshReuseSupportingViews({ listRefresh, statusRefresh, owns, onFailure }) {
      try {
        const [, statusRefreshed] = await Promise.all([listRefresh(), statusRefresh()]);
        if (statusRefreshed === false) throw new Error('Status refresh failed');
        return true;
      } catch (_) {
        if (owns()) onFailure();
        return false;
      }
    }
    const savedMealOwner = new ReuseOperationOwner('saved-meal');
    const recipeLogOwner = new ReuseOperationOwner('recipe-log');
    const savedMealRefreshOwner = new ReuseRefreshOwner();
    const recipeLogRefreshOwner = new ReuseRefreshOwner();
    function setSavedMealMessage(message, type) {
      savedMealRefreshOwner.invalidate();
      setMessage('#saved-meal-message', message, type);
    }
    function setRecipeMessage(message, type) {
      recipeLogRefreshOwner.invalidate();
      setMessage('#recipe-message', message, type);
    }
    const DEFINITE_REUSE_ERRORS = [400, 404, 409, 422, 428];
    const REUSE_TIMEOUT_MS = 15000;
    let savedMealOperation = null;
    let recipeLogOperation = null;
    let savedMealPreviewSequence = 0;
    const renderedReuseResponses = new WeakSet();
    function reuseSignature(sourceId, date, meal, amount, notes) {
      return JSON.stringify({ sourceId: Number(sourceId), date, meal, amount: String(amount), notes, authGeneration: authViewGeneration });
    }
    function renderReuseContextsOnce(result) {
      if (!result || typeof result !== 'object' || renderedReuseResponses.has(result)) return false;
      renderedReuseResponses.add(result); renderCorrectionContexts(result); return true;
    }
    function reuseUncertainMessage() {
      return 'Result not confirmed. Retry sends this exact saved operation. No retry is sent automatically. Retry is available only until reload; after reload, check the dated diary before adding again.';
    }
    function reuseRefreshFailureMessage(action, date) {
      return `${action} on ${date}, but refresh failed. Do not add it again; reload to reconcile the dated totals.`;
    }
    function isAmbiguousReuseError(err) { return !Number.isInteger(err && err.status) || err.status >= 500; }
    // <<< NUTRITION_REUSE_OPERATIONS

    let activeMealTemplateId = null;
    let savedMealPreviewController = null;

    function savedMealSignature() {
      return reuseSignature(activeMealTemplateId, $('#apply-meal-date').value || today, $('#apply-meal-meal').value, 1, '');
    }
    function syncSavedMealOperationUi() {
      savedMealOperation = savedMealOwner.operation;
      const unresolved = !!savedMealOperation;
      ['#apply-meal-date', '#apply-meal-meal'].forEach(s => { if ($(s)) $(s).disabled = unresolved; });
      $('#apply-meal-confirm-btn').disabled = unresolved || !savedMealOwner.confirmReady(savedMealSignature());
      $('#apply-meal-retry-btn').classList.toggle('hidden', !savedMealOperation || savedMealOwner.state !== 'uncertain');
      document.querySelectorAll('#saved-meals-list button').forEach(button => { button.disabled = unresolved; });
    }
    function invalidateSavedMealReview() {
      if (savedMealOwner.operation) return false;
      if (savedMealPreviewController) { savedMealPreviewController.abort(); savedMealPreviewController = null; }
      savedMealPreviewSequence += 1; savedMealOwner.invalidateReview();
      $('#apply-meal-preview').innerHTML = ''; $('#apply-meal-operation-status').textContent = '';
      syncSavedMealOperationUi(); return true;
    }
    function clearSavedMealOperation() {
      if (savedMealPreviewController) savedMealPreviewController.abort();
      savedMealPreviewController = null; savedMealOwner.teardown(); savedMealRefreshOwner.invalidate(); savedMealOperation = null; activeMealTemplateId = null;
      $('#apply-meal-panel')?.classList.add('hidden'); $('#apply-meal-preview')?.replaceChildren();
      $('#apply-meal-retry-btn')?.classList.add('hidden');
    }

    function renderSavedMeals(templates) {
      const el = $('#saved-meals-list');
      if (!el) return;
      if (!templates.length) {
        el.innerHTML = '<p class="muted">No saved meals yet. Save a logged meal above to reuse it later.</p>';
        return;
      }
      el.innerHTML = templates.map(t => {
        const meta = `${t.item_count} item${t.item_count === 1 ? '' : 's'} · ${nutrientSummaryText(t)}`;
        const origin = t.source_meal && t.source_date ? ` · from ${escapeHtml(t.source_meal)} ${escapeHtml(t.source_date)}` : '';
        const uses = t.use_count ? ` · used ${t.use_count}×` : '';
        return `<article class="saved-meal-item${t.is_archived ? ' archived' : ''}">
          <div><strong>${escapeHtml(t.name)}</strong><span>${meta}${origin}${uses}</span></div>
          <div class="mini-actions">
            <button type="button" class="secondary compact" data-meal-action="add" data-online-required data-id="${t.id}" data-name="${escapeHtml(t.name)}">Add</button>
            <button type="button" class="secondary compact" data-meal-action="rename" data-server-write data-id="${t.id}" data-name="${escapeHtml(t.name)}">Rename</button>
            <button type="button" class="danger compact" data-meal-action="archive" data-server-write data-id="${t.id}" data-archived="${t.is_archived ? 1 : 0}">${t.is_archived ? 'Restore' : 'Archive'}</button>
          </div>
        </article>`;
      }).join('');
    }

    async function loadSavedMeals() {
      const requestId = ++savedMealsRequestId;
      const generation = authViewGeneration;
      const includeArchived = $('#saved-meals-archived').checked;
      const data = await api(`/api/meal-templates?include_archived=${includeArchived ? 'true' : 'false'}`);
      if (logoutPending || generation !== authViewGeneration || requestId !== savedMealsRequestId || savedMealOperation) return;
      renderSavedMeals(data.templates || []);
    }

    async function saveMealTemplate() {
      const name = $('#save-meal-name').value.trim();
      if (!name) throw new Error('Name your saved meal.');
      if (!$('#save-meal-date').value) throw new Error('Pick which day to save the meal from.');
      const body = { name, source_date: $('#save-meal-date').value, source_meal: $('#save-meal-meal').value };
      const result = await api('/api/meal-templates', { method: 'POST', body: JSON.stringify(body) });
      $('#save-meal-name').value = '';
      setSavedMealMessage(`Saved “${result.template.name}” (${result.template.item_count} item${result.template.item_count === 1 ? '' : 's'}).`, 'ok');
      await loadSavedMeals();
    }

    function closeApplyMealPanel(force = false) {
      if (savedMealOwner.operation && force !== true) {
        setMessage('#apply-meal-operation-status', 'Operation unresolved. Wait for the result or use Retry; closing could hide the only safe retry.', 'error');
        return false;
      }
      invalidateSavedMealReview(); activeMealTemplateId = null;
      $('#apply-meal-panel').classList.add('hidden'); $('#apply-meal-preview').innerHTML = '';
      return true;
    }

    async function previewMealTemplate() {
      if (!activeMealTemplateId || savedMealOwner.operation) return;
      invalidateSavedMealReview();
      const sourceId = Number(activeMealTemplateId), signature = savedMealSignature();
      const token = savedMealOwner.beginPreview(signature), sequence = ++savedMealPreviewSequence;
      const generation = authViewGeneration;
      const controller = ('AbortController' in window) ? new AbortController() : null;
      savedMealPreviewController = controller;
      const targetDate = $('#apply-meal-date').value || today, targetMeal = $('#apply-meal-meal').value;
      let plan;
      try {
        plan = await api(`/api/meal-templates/${sourceId}/preview?target_meal=${encodeURIComponent(targetMeal)}&target_date=${encodeURIComponent(targetDate)}`, controller ? { signal: controller.signal } : {});
      } catch (err) {
        if (err.name === 'AbortError' || sequence !== savedMealPreviewSequence) return;
        throw err;
      }
      if (generation !== authViewGeneration || logoutPending || sourceId !== Number(activeMealTemplateId) || signature !== savedMealSignature() || sequence !== savedMealPreviewSequence) return;
      if (!savedMealOwner.acknowledgePreview(token, signature, plan.review_fingerprint)) return;
      $('#apply-meal-preview').innerHTML = `
        <div class="copy-preview-head"><span>${escapeHtml(plan.template.name)}</span><span aria-hidden="true">→</span><span>${escapeHtml(plan.target.meal)} on ${escapeHtml(plan.target.date)}</span></div>
        <p><strong>${plan.entry_count}</strong> item${plan.entry_count === 1 ? '' : 's'} · ${escapeHtml(nutrientSummaryText(plan))}</p>
        <ul class="copy-preview-list">${plan.entries.map(e => `<li>${escapeHtml(e.food_name)} <span class="muted">${escapeHtml(e.serving || 'No serving')} · ${escapeHtml(nutrientSummaryText(e, ['calories']))}</span></li>`).join('')}</ul>`;
      setMessage('#apply-meal-operation-status', 'Review this exact dated addition, then confirm.'); syncSavedMealOperationUi();
    }

    function openApplyMealPanel(id, name) {
      if (savedMealOwner.operation) { setSavedMealMessage('Operation unresolved. Wait or Retry before choosing another saved meal.', 'error'); return; }
      savedMealRefreshOwner.invalidate(); invalidateSavedMealReview(); activeMealTemplateId = Number(id);
      $('#apply-meal-title').textContent = `Add “${name}”`; $('#apply-meal-date').value = $('#nutrition-date').value || today;
      $('#apply-meal-panel').classList.remove('hidden'); $('#apply-meal-panel').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      setSavedMealMessage('Pick a date and meal, review the preview, then Confirm add.');
      previewMealTemplate().catch(err => setSavedMealMessage(err.message, 'error'));
    }

    async function attemptSavedMealOperation() {
      const attempt = savedMealOwner.beginAttempt(); if (!attempt) return;
      savedMealOperation = savedMealOwner.operation; syncSavedMealOperationUi();
      setMessage('#apply-meal-operation-status', 'Submitting this reviewed saved meal…');
      const generation = authViewGeneration;
      const controller = ('AbortController' in window) ? new AbortController() : null;
      let timer;
      try {
        const request = api(attempt.url, { method: 'POST', body: attempt.frozenBody, ...(controller ? { signal: controller.signal } : {}) });
        const timeout = new Promise((_, reject) => { timer = setTimeout(() => { if (controller) controller.abort(); const err = new Error('Timed out'); err.ambiguous = true; reject(err); }, REUSE_TIMEOUT_MS); });
        const result = await Promise.race([request, timeout]);
        if (generation !== authViewGeneration || logoutPending || !savedMealOwner.acceptSuccess(attempt.attemptId)) return;
        savedMealOperation = null; renderReuseContextsOnce(result); closeApplyMealPanel(true);
        const action = `${result.duplicate ? 'Already added' : 'Added'} ${result.added} item${result.added === 1 ? '' : 's'}`;
        setSavedMealMessage(`${action} to ${result.target.meal} on ${result.target.date}.`, 'ok');
        const selectedDiaryDate = $('#nutrition-date').value;
        const refreshToken = savedMealRefreshOwner.begin(generation, selectedDiaryDateEpoch, selectedDiaryDate);
        await refreshReuseSupportingViews({
          listRefresh: () => loadSavedMeals(), statusRefresh: () => loadStatus({skipNutrition:true}),
          owns: () => !logoutPending && savedMealRefreshOwner.owns(refreshToken, authViewGeneration, selectedDiaryDateEpoch, $('#nutrition-date').value),
          onFailure: () => setSavedMealMessage(reuseRefreshFailureMessage(action, result.target.date), 'error'),
        });
      } catch (err) {
        if (generation !== authViewGeneration || logoutPending || !savedMealOwner.operation || savedMealOwner.operation.attemptId !== attempt.attemptId) return;
        if (DEFINITE_REUSE_ERRORS.includes(err.status) && !isAmbiguousReuseError(err)) {
          savedMealOwner.markDefiniteFailure(); savedMealOperation = null; invalidateSavedMealReview(); syncSavedMealOperationUi();
          setMessage('#apply-meal-operation-status', `${err.message} Change or reselect the destination to review again.`, 'error');
        } else {
          savedMealOwner.markAmbiguous(); savedMealOperation = savedMealOwner.operation; syncSavedMealOperationUi();
          setMessage('#apply-meal-operation-status', reuseUncertainMessage(), 'error');
        }
      } finally { clearTimeout(timer); }
    }

    function confirmApplyMeal() {
      if (!activeMealTemplateId) throw new Error('Pick a saved meal to add first.');
      const signature = savedMealSignature();
      if (!savedMealOwner.confirmReady(signature)) throw new Error('Review the current saved meal destination before confirming.');
      const body = { target_meal: $('#apply-meal-meal').value, target_date: $('#apply-meal-date').value || today,
        review_fingerprint: savedMealOwner.review.fingerprint, idempotency_key: newIdempotencyKey() };
      if (!savedMealOwner.freeze(signature, `/api/meal-templates/${activeMealTemplateId}/apply`, body)) return;
      savedMealOperation = savedMealOwner.operation; return attemptSavedMealOperation();
    }

    async function renameMealTemplate(id, currentName) {
      const name = window.prompt('Rename saved meal', currentName);
      if (name === null) return;
      if (!name.trim()) throw new Error('Name cannot be empty.');
      await api(`/api/meal-templates/${id}`, { method: 'PATCH', body: JSON.stringify({ name: name.trim() }) });
      setSavedMealMessage('Renamed saved meal.', 'ok');
      await loadSavedMeals();
    }

    async function archiveMealTemplate(id, archived) {
      await api(`/api/meal-templates/${id}`, { method: 'PATCH', body: JSON.stringify({ is_archived: !archived }) });
      if (Number(id) === Number(activeMealTemplateId)) closeApplyMealPanel();
      setSavedMealMessage(archived ? 'Restored saved meal.' : 'Archived saved meal.', 'ok');
      await loadSavedMeals();
    }

    // --- Pantry & shopping (v1): explicit inventory only ---------------------
    // Health OS does not read the nutrition diary here: current_quantity only
    // ever moves through an explicit Restock/Use/Set adjustment the user
    // confirms below. The low-stock list is derived server-side and read-only;
    // the shopping list is a separate manually typed list.
    // >>> PANTRY_UNIT_V76
    // One vocabulary and one formatter for every Pantry/shopping surface,
    // mirroring app/pantry.py exactly. A unit is now text the user can author,
    // so it is treated as untrusted data everywhere: this block only ever
    // returns plain text, and every caller escapes it (or uses textContent).
    //
    // Deliberately absent: any conversion. g/kg, ml/L and package/item never
    // touch each other, and a quantity is never rescaled for display.
    const PANTRY_UNIT_VOCABULARY = [
      { key: 'g', entryLabel: 'Grams (g)', one: 'g', many: 'g' },
      { key: 'kg', entryLabel: 'Kilograms (kg)', one: 'kg', many: 'kg' },
      { key: 'ml', entryLabel: 'Millilitres (mL)', one: 'mL', many: 'mL' },
      { key: 'l', entryLabel: 'Litres (L)', one: 'L', many: 'L' },
      { key: 'item', entryLabel: 'Items', one: 'item', many: 'items' },
      { key: 'serving', entryLabel: 'Servings', one: 'serving', many: 'servings' },
      { key: 'package', entryLabel: 'Packages', one: 'package', many: 'packages' },
    ];
    const PANTRY_UNITS = PANTRY_UNIT_VOCABULARY.map(entry => entry.key);
    const CUSTOM_UNIT_PREFIX = 'custom:';
    const CUSTOM_UNIT_OPTION = '__custom__';
    const CUSTOM_UNIT_MAX_LENGTH = 40;
    const BLANK_UNIT_DISPLAY = 'Unit not set — Pantry stocking unavailable.';

    function fmtPantryAmount(value) {
      const number = Number(value);
      if (!Number.isFinite(number)) return '0';
      if (Number.isInteger(number)) return String(number);
      return String(Math.round(number * 100) / 100);
    }

    // Plain text, never HTML. Custom text is verbatim and never pluralized —
    // only the user knows how their word inflects. An unrecognized key (blank,
    // or one authored by a newer release a rollback left behind) is rendered
    // raw rather than collapsed onto a canonical unit.
    function formatUnitLabel(unitKey, quantity) {
      if (typeof unitKey !== 'string' || !unitKey) return '';
      if (unitKey.startsWith(CUSTOM_UNIT_PREFIX)) return unitKey.slice(CUSTOM_UNIT_PREFIX.length);
      const spec = PANTRY_UNIT_VOCABULARY.find(entry => entry.key === unitKey);
      if (!spec) return unitKey;
      if (quantity == null) return spec.one;
      const amount = Number(quantity);
      return Number.isFinite(amount) && Math.abs(amount) === 1 ? spec.one : spec.many;
    }

    function formatQuantityWithUnit(quantity, unitKey) {
      const label = formatUnitLabel(unitKey, quantity);
      const amount = fmtPantryAmount(quantity);
      return label ? `${amount} ${label}` : amount;
    }

    // Same trim/collapse rule the domain applies, so what the user typed is what
    // gets stored; the server still validates and remains authoritative.
    function customUnitValue(text) {
      const collapsed = String(text ?? '').replace(/[\p{Z}\t\n\r]+/gu, ' ').replace(/^ +| +$/g, '');
      return collapsed ? `${CUSTOM_UNIT_PREFIX}${collapsed}` : '';
    }

    // '' means "not chosen yet" and is never sent as a Pantry unit.
    function selectedUnitValue(selectEl, customEl) {
      const chosen = selectEl ? selectEl.value : '';
      if (chosen === CUSTOM_UNIT_OPTION) return customUnitValue(customEl ? customEl.value : '');
      return chosen;
    }

    function customUnitControlState(selectedValue) {
      const custom = selectedValue === CUSTOM_UNIT_OPTION;
      return { visible: custom, required: custom, disabled: !custom };
    }
    // <<< PANTRY_UNIT_V76

    function pantryItemRowHtml(item) {
      const unitLabel = formatUnitLabel(item.unit);
      const amounts = `${fmtPantryAmount(item.current_quantity)} / ${formatQuantityWithUnit(item.target_quantity, item.unit)}`;
      const meta = [item.category, amounts].filter(Boolean);
      return `<div class="pantry-item-row" data-item-id="${item.id}">
        <div class="pantry-item-row-head"><strong>${escapeHtml(item.name)}</strong><span class="muted">${escapeHtml(meta.join(' · '))}</span></div>
        ${item.quality_notes ? `<p class="muted pantry-item-notes">${escapeHtml(item.quality_notes)}</p>` : ''}
        <div class="pantry-item-controls">
          <input type="number" class="pantry-adjust-amount" min="0" step="0.1" inputmode="decimal" value="1" aria-label="${escapeHtml(`Adjustment amount for ${item.name}${unitLabel ? ` in ${unitLabel}` : ''}`)}" />
          <button type="button" class="secondary compact" data-pantry-op="restock" data-server-write>Restock</button>
          <button type="button" class="secondary compact" data-pantry-op="use" data-server-write>Use</button>
          <button type="button" class="secondary compact" data-pantry-op="set" data-server-write>Set</button>
          <button type="button" class="secondary compact" data-pantry-op="archive" data-server-write>Archive</button>
        </div>
      </div>`;
    }

    function lowStockRowHtml(item) {
      const summary = `${formatQuantityWithUnit(item.current_quantity, item.unit)} on hand · reorder at ${formatQuantityWithUnit(item.reorder_threshold, item.unit)}`;
      return `<div class="pantry-item-row" data-item-id="${item.id}">
        <div class="pantry-item-row-head"><strong>${escapeHtml(item.name)}</strong><span class="muted">${escapeHtml(summary)}</span></div>
      </div>`;
    }

    function shoppingItemRowHtml(item) {
      const qty = formatQuantityWithUnit(item.quantity, item.unit);
      return `<div class="pantry-item-row" data-item-id="${item.id}" tabindex="-1">
        <div class="pantry-item-row-head"><strong>${escapeHtml(item.name)}</strong><span class="muted">${escapeHtml(qty)}</span></div>
        ${item.unit ? '' : `<p class="muted pantry-item-notes">${escapeHtml(BLANK_UNIT_DISPLAY)}</p>`}
        ${item.quality_notes ? `<p class="muted pantry-item-notes">${escapeHtml(item.quality_notes)}</p>` : ''}
        <div class="pantry-item-controls">
          <button type="button" class="secondary compact" data-shopping-op="purchase" data-online-required>Review purchase</button>
          <button type="button" class="secondary compact" data-shopping-op="remove" data-server-write>Remove</button>
        </div>
      </div>`;
    }

    function renderPantryCounts(counts) {
      const el = $('#pantry-shopping-counts');
      if (el) el.textContent = `${counts.open_shopping} to buy · ${counts.low_stock} low`;
    }

    function renderPantryView(data) {
      renderPantryCounts(data.counts);
      const lowStockStatus = $('#pantry-low-stock-status');
      if (lowStockStatus) lowStockStatus.textContent = data.low_stock.length ? '' : 'Nothing is low right now.';
      $('#pantry-low-stock-list').innerHTML = data.low_stock.map(lowStockRowHtml).join('');
      $('#shopping-list').innerHTML = data.shopping_list.length
        ? data.shopping_list.map(shoppingItemRowHtml).join('')
        : '<p class="muted">Nothing on the manual list.</p>';
      $('#pantry-item-list').innerHTML = data.pantry_items.length
        ? data.pantry_items.map(pantryItemRowHtml).join('')
        : '<p class="muted">No pantry items yet.</p>';
      setValue('#pantry-pref-animal', data.preferences.animal_product_preference);
      setValue('#pantry-pref-beef', data.preferences.beef_preference);
      setValue('#pantry-pref-organic', data.preferences.organic_preference);
      setValue('#pantry-pref-notes', data.preferences.notes);
    }

    async function loadPantry() {
      if (logoutPending) return;
      const requestId = ++pantryRequestId;
      const generation = authViewGeneration;
      clearTabState('#pantry-shopping-state');
      let data;
      try {
        data = await api('/api/pantry');
      } catch (err) {
        if (logoutPending || requestId !== pantryRequestId || generation !== authViewGeneration) return;
        throw err;
      }
      if (logoutPending || requestId !== pantryRequestId || generation !== authViewGeneration) return;
      renderPantryView(data);
    }

    async function addPantryItem() {
      const name = textOrEmpty($('#pantry-item-name').value);
      if (!name) { setMessage('#pantry-item-message', 'Enter a name', 'error'); return; }
      const unit = selectedUnitValue($('#pantry-item-unit'), $('#pantry-item-custom-unit'));
      if (!unit) { setMessage('#pantry-item-message', 'Choose a unit', 'error'); return; }
      try {
        await api('/api/pantry/items', {
          method: 'POST',
          body: JSON.stringify({
            name,
            category: textOrEmpty($('#pantry-item-category').value),
            unit,
            current_quantity: numberOrNull($('#pantry-item-current').value) ?? 0,
            reorder_threshold: numberOrNull($('#pantry-item-threshold').value) ?? 0,
            target_quantity: numberOrNull($('#pantry-item-target').value) ?? 0,
            quality_notes: textOrEmpty($('#pantry-item-notes').value),
          }),
        });
        setValue('#pantry-item-name', '');
        setValue('#pantry-item-category', '');
        setValue('#pantry-item-current', 0);
        setValue('#pantry-item-threshold', 0);
        setValue('#pantry-item-target', 0);
        setValue('#pantry-item-notes', '');
        setValue('#pantry-item-unit', '');
        setValue('#pantry-item-custom-unit', '');
        applyCustomUnitControlState('pantry');
        setMessage('#pantry-item-message', 'Pantry item added.', 'ok');
        await loadPantry();
      } catch (err) {
        setMessage('#pantry-item-message', err.message, 'error');
      }
    }

    async function adjustPantryItem(itemId, operation, amount) {
      const requestId = `pantry-adjust-${itemId}-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      try {
        await api(`/api/pantry/items/${itemId}/adjust`, {
          method: 'POST',
          body: JSON.stringify({ request_id: requestId, operation, amount, notes: '' }),
        });
        await loadPantry();
      } catch (err) {
        setMessage('#pantry-item-message', err.message, 'error');
      }
    }

    async function archivePantryItem(itemId) {
      try {
        await api(`/api/pantry/items/${itemId}/archive`, { method: 'POST' });
        setMessage('#pantry-item-message', 'Archived.', 'ok');
        await loadPantry();
      } catch (err) {
        setMessage('#pantry-item-message', err.message, 'error');
      }
    }

    function shoppingItemRowElement(item) {
      const qty = formatQuantityWithUnit(item.quantity, item.unit);
      const row = document.createElement('div');
      row.className = 'pantry-item-row';
      row.dataset.itemId = String(item.id);
      row.tabIndex = -1;

      const head = document.createElement('div');
      head.className = 'pantry-item-row-head';
      const name = document.createElement('strong');
      name.textContent = item.name;
      const amount = document.createElement('span');
      amount.className = 'muted';
      amount.textContent = qty;
      head.append(name, amount);
      row.append(head);

      if (!item.unit) {
        const unavailable = document.createElement('p');
        unavailable.className = 'muted pantry-item-notes';
        unavailable.textContent = BLANK_UNIT_DISPLAY;
        row.append(unavailable);
      }

      if (item.quality_notes) {
        const notes = document.createElement('p');
        notes.className = 'muted pantry-item-notes';
        notes.textContent = item.quality_notes;
        row.append(notes);
      }

      const controls = document.createElement('div');
      controls.className = 'pantry-item-controls';
      for (const [op, label] of [['purchase', 'Review purchase'], ['remove', 'Remove']]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'secondary compact';
        button.dataset.shoppingOp = op;
        if (op === 'purchase') button.dataset.onlineRequired = '';
        else button.dataset.serverWrite = '';
        button.textContent = label;
        controls.append(button);
      }
      row.append(controls);
      return row;
    }

    function renderCanonicalShoppingItem(item) {
      const list = $('#shopping-list');
      const selector = `.pantry-item-row[data-item-id="${item.id}"]`;
      const existing = list.querySelector(selector);
      const row = shoppingItemRowElement(item);
      if (existing) {
        existing.replaceWith(row);
      } else {
        if (!list.querySelector('.pantry-item-row')) list.replaceChildren();
        list.prepend(row);
      }
      return row;
    }

    async function addShoppingItem() {
      if (shoppingItemAddPending) return;
      const name = textOrEmpty($('#shopping-item-name').value);
      if (!name) { setMessage('#shopping-item-message', 'Enter a name', 'error'); return; }
      const unit = selectedUnitValue($('#shopping-item-unit'), $('#shopping-item-custom-unit'));
      if (!unit) { setMessage('#shopping-item-message', 'Choose a unit', 'error'); return; }
      const button = $('#shopping-item-add-btn');
      const details = $('#shopping-item-add-details');
      shoppingItemAddPending = true;
      button.disabled = true;
      button.setAttribute('aria-busy', 'true');
      try {
        const result = await api('/api/shopping/items', {
          method: 'POST',
          body: JSON.stringify({
            name,
            quantity: numberOrNull($('#shopping-item-quantity').value) ?? 1,
            unit,
            quality_notes: textOrEmpty($('#shopping-item-notes').value),
          }),
        });
        setValue('#shopping-item-name', '');
        setValue('#shopping-item-quantity', 1);
        setValue('#shopping-item-unit', '');
        setValue('#shopping-item-custom-unit', '');
        applyCustomUnitControlState('shopping');
        setValue('#shopping-item-notes', '');
        details.open = false;
        let savedRow = renderCanonicalShoppingItem(result.item);
        let refreshFailure = null;
        try {
          await loadPantry();
          savedRow = $(`#shopping-list .pantry-item-row[data-item-id="${result.item.id}"]`) || savedRow;
        } catch (refreshErr) {
          refreshFailure = refreshErr;
        }
        if (refreshFailure) {
          setMessage('#shopping-item-message', `Saved “${name}”. The list could not refresh; reload before adding it again.`, 'ok');
        } else {
          setMessage('#shopping-item-message', `Added “${name}” to the shopping list.`, 'ok');
        }
        if (savedRow) {
          savedRow.scrollIntoView({ block: 'nearest' });
          savedRow.focus({ preventScroll: true });
        }
      } catch (err) {
        setMessage('#shopping-item-message', err.message, 'error');
      } finally {
        shoppingItemAddPending = false;
        button.disabled = false;
        button.removeAttribute('aria-busy');
      }
    }

    // >>> PANTRY_PURCHASE_V75
    let purchaseReviewRequestId = 0;
    let purchaseReviewOwner = null;
    let purchaseSubmitPending = false;
    let purchaseReviewOpener = null;
    let purchaseInertNodes = [];

    function purchaseFocusable() {
      const sheet = $('#purchase-review-sheet');
      return [...sheet.querySelectorAll('button:not([disabled]), input:not([disabled])')].filter(node => !node.closest('.hidden'));
    }

    function setPurchaseBackgroundInert(inert) {
      const sheet = $('#purchase-review-sheet');
      if (inert) {
        purchaseInertNodes = [...appCard.children]
          .filter(node => node !== sheet && !node.hasAttribute('inert'))
          .map(node => ({ node, ariaHidden: node.getAttribute('aria-hidden') }));
        purchaseInertNodes.forEach(({ node }) => { node.inert = true; node.setAttribute('aria-hidden', 'true'); });
      } else {
        purchaseInertNodes.forEach(({ node, ariaHidden }) => {
          node.inert = false;
          node.removeAttribute('inert');
          if (ariaHidden == null) node.removeAttribute('aria-hidden');
          else node.setAttribute('aria-hidden', ariaHidden);
        });
        purchaseInertNodes = [];
      }
    }

    function trapPurchaseFocus(event) {
      if (event.key !== 'Tab' || $('#purchase-review-sheet').classList.contains('hidden')) return;
      const controls = purchaseFocusable();
      if (!controls.length) return;
      const first = controls[0]; const last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }

    function setPurchaseReviewLocked(locked) {
      purchaseSubmitPending = locked;
      const panel = $('#purchase-review-sheet .purchase-review-panel');
      panel.setAttribute('aria-busy', String(locked));
      $('#purchase-review-close').disabled = locked;
      const restockSelected = document.querySelector('input[name="purchase-action"]:checked')?.value === 'restock_existing';
      $('#purchase-action-options').querySelectorAll('input').forEach(input => {
        const unavailable = input.dataset.available === 'false';
        const inactiveTarget = input.name === 'purchase-target' && !restockSelected;
        input.disabled = locked || unavailable || inactiveTarget;
      });
      $('#purchase-review-confirm').disabled = locked || !purchaseSelection();
    }

    function purchaseSelection() {
      const action = document.querySelector('input[name="purchase-action"]:checked');
      if (!action) return null;
      if (action.value !== 'restock_existing') return { action: action.value };
      const target = document.querySelector('input[name="purchase-target"]:checked');
      return target ? { action: action.value, pantry_item_id: Number(target.value), pantry_review_fingerprint: target.dataset.fingerprint } : null;
    }

    function renderPurchaseReview(review) {
      const qty = review.shopping.unit
        ? formatQuantityWithUnit(review.shopping.quantity, review.shopping.unit)
        : `${fmtPantryAmount(review.shopping.quantity)} · ${BLANK_UNIT_DISPLAY}`;
      $('#purchase-review-snapshot').innerHTML = `<strong>${escapeHtml(review.shopping.name)}</strong><div class="muted">${escapeHtml(qty)}</div>${review.shopping.quality_notes ? `<p>${escapeHtml(review.shopping.quality_notes)}</p>` : ''}`;
      const actionInputs = $('#purchase-action-options').querySelectorAll('input[name="purchase-action"]');
      actionInputs.forEach(input => {
        const availability = review.actions[input.value];
        input.checked = false;
        input.dataset.available = String(availability.available);
        input.disabled = !availability.available;
        input.closest('label').title = availability.reason || '';
      });
      $('#purchase-restock-candidates').innerHTML = review.restock_candidates.length
        ? review.restock_candidates.map(candidate => `<label class="purchase-candidate"><input type="radio" name="purchase-target" value="${candidate.pantry_item.id}" data-fingerprint="${candidate.pantry_review_fingerprint}" disabled /><span><strong>${escapeHtml(candidate.pantry_item.name)}</strong><br><span class="muted">${escapeHtml(`${formatQuantityWithUnit(candidate.current_quantity, candidate.pantry_item.unit)} → ${formatQuantityWithUnit(candidate.resulting_quantity, candidate.pantry_item.unit)}`)}</span></span></label>`).join('')
        : `<p class="muted">${escapeHtml(review.actions.restock_existing.reason || 'No exact-unit pantry targets.')}</p>`;
      const add = review.add_new_preview;
      $('#purchase-add-new-preview').innerHTML = add
        ? `<span class="muted">Creates ${escapeHtml(add.name)} with ${escapeHtml(formatQuantityWithUnit(add.current_quantity, add.unit))} on hand, category left blank, reorder at ${escapeHtml(formatQuantityWithUnit(0, add.unit))}, target ${escapeHtml(formatQuantityWithUnit(add.target_quantity, add.unit))}, and ${add.quality_notes ? 'the listed quality notes' : 'no quality notes'}. Values come from this reviewed shopping item.</span>`
        : `<span class="muted">${escapeHtml(review.actions.add_new.reason || '')}</span>`;
      $('#purchase-review-loading').classList.add('hidden');
      $('#purchase-review-content').classList.remove('hidden');
      $('#purchase-review-confirm').disabled = true;
    }

    async function openPurchaseReview(itemId, opener) {
      if (purchaseSubmitPending) return;
      const token = ++purchaseReviewRequestId;
      const generation = authViewGeneration;
      const owner = { token, itemId, requestId: crypto.randomUUID() };
      purchaseReviewOwner = owner;
      purchaseReviewOpener = opener || null;
      $('#purchase-review-loading').classList.remove('hidden');
      $('#purchase-review-content').classList.add('hidden');
      $('#purchase-review-error').textContent = '';
      $('#purchase-review-sheet').classList.remove('hidden');
      setPurchaseBackgroundInert(true);
      $('#purchase-review-close').focus();
      try {
        const review = await api(`/api/shopping/items/${itemId}/purchase-review`);
        if (purchaseReviewOwner !== owner || token !== purchaseReviewRequestId || generation !== authViewGeneration || logoutPending) return;
        owner.review = review;
        renderPurchaseReview(review);
      } catch (err) {
        if (purchaseReviewOwner !== owner || token !== purchaseReviewRequestId || generation !== authViewGeneration || logoutPending) return;
        $('#purchase-review-loading').textContent = err.message;
        $('#purchase-review-loading').focus?.();
      }
    }

    function closePurchaseReview(force = false, restoreFocus = true) {
      if (purchaseSubmitPending && !force) return;
      if (force && purchaseSubmitPending) setPurchaseReviewLocked(false);
      ++purchaseReviewRequestId;
      purchaseReviewOwner = null;
      $('#purchase-review-sheet').classList.add('hidden');
      setPurchaseBackgroundInert(false);
      const opener = purchaseReviewOpener;
      purchaseReviewOpener = null;
      if (restoreFocus && opener && opener.isConnected) opener.focus();
    }

    function renderCanonicalPurchaseResult(result) {
      const receipt = result.receipt;
      const shoppingRow = $(`#shopping-list .pantry-item-row[data-item-id="${receipt.shopping_item_id}"]`);
      if (shoppingRow) shoppingRow.remove();
      const item = receipt.result_snapshot.pantry_item;
      let focusTarget = $('#shopping-item-message');
      if (item) {
        const list = $('#pantry-item-list');
        const current = list.querySelector(`.pantry-item-row[data-item-id="${item.id}"]`);
        const wrapper = document.createElement('div');
        wrapper.innerHTML = pantryItemRowHtml(item);
        const row = wrapper.firstElementChild;
        row.tabIndex = -1;
        if (current) current.replaceWith(row); else { if (!list.querySelector('.pantry-item-row')) list.replaceChildren(); list.prepend(row); }
        focusTarget = row;
      }
      renderPantryCounts({
        open_shopping: Math.max(0, $('#shopping-list').querySelectorAll('.pantry-item-row').length),
        low_stock: $('#pantry-low-stock-list').querySelectorAll('.pantry-item-row').length,
      });
      return focusTarget;
    }

    async function confirmPurchaseReview() {
      const owner = purchaseReviewOwner;
      const selection = purchaseSelection();
      const error = $('#purchase-review-error');
      if (!owner || !owner.review || !selection || purchaseSubmitPending) {
        error.textContent = 'Choose what this purchase should do and, for restock, choose one pantry item.';
        error.focus();
        return;
      }
      setPurchaseReviewLocked(true);
      error.textContent = '';
      try {
        const body = { request_id: owner.requestId, shopping_review_fingerprint: owner.review.shopping_review_fingerprint, ...selection };
        const result = await api(`/api/shopping/items/${owner.itemId}/purchase`, { method: 'POST', body: JSON.stringify(body) });
        if (purchaseReviewOwner !== owner || logoutPending) return;
        const focusTarget = renderCanonicalPurchaseResult(result);
        const actionText = result.receipt.action === 'mark_only' ? 'Marked purchased.' : 'Purchase saved and pantry updated.';
        setMessage('#shopping-item-message', actionText, 'ok');
        closePurchaseReview(true, false);
        focusTarget.focus?.({ preventScroll: true });
        focusTarget.scrollIntoView?.({ block: 'nearest' });
        try {
          await loadPantry();
          const pantryItem = result.receipt.result_snapshot.pantry_item;
          const refreshedTarget = pantryItem
            ? $(`#pantry-item-list .pantry-item-row[data-item-id="${pantryItem.id}"]`)
            : $('#shopping-item-message');
          refreshedTarget?.scrollIntoView?.({ block: 'nearest' });
          refreshedTarget?.focus?.({ preventScroll: true });
        } catch (_refreshErr) {
          setMessage('#shopping-item-message', `${actionText} The pantry could not refresh; reload to see the latest list.`, 'ok');
        }
      } catch (err) {
        if (purchaseReviewOwner !== owner || logoutPending) return;
        error.textContent = err.message;
        error.focus();
      } finally {
        if (purchaseReviewOwner === owner) setPurchaseReviewLocked(false);
      }
    }

    $('#purchase-action-options').addEventListener('change', event => {
      if (event.target.name === 'purchase-action') {
        $('#purchase-restock-candidates').querySelectorAll('input').forEach(input => { input.disabled = purchaseSubmitPending || event.target.value !== 'restock_existing'; });
      }
      $('#purchase-review-confirm').disabled = purchaseSubmitPending || !purchaseSelection();
    });
    $('#purchase-review-close').addEventListener('click', () => closePurchaseReview());
    $('#purchase-review-confirm').addEventListener('click', () => confirmPurchaseReview());
    $('#purchase-review-sheet').addEventListener('click', event => { if (event.target === $('#purchase-review-sheet') && !purchaseSubmitPending) closePurchaseReview(); });
    $('#purchase-review-sheet').addEventListener('keydown', event => {
      if (event.key === 'Escape') { event.preventDefault(); if (!purchaseSubmitPending) closePurchaseReview(); return; }
      trapPurchaseFocus(event);
    });
    // <<< PANTRY_PURCHASE_V75

    async function completeShoppingItem(itemId) {
      // Legacy API remains mark-only for existing clients; v75 UI always opens review.
      await api(`/api/shopping/items/${itemId}/complete`, { method: 'POST' });
    }

    async function removeShoppingItem(itemId) {
      try {
        await api(`/api/shopping/items/${itemId}/remove`, { method: 'POST' });
        await loadPantry();
      } catch (err) {
        setMessage('#shopping-item-message', err.message, 'error');
      }
    }

    async function savePantryPreferences() {
      try {
        await api('/api/pantry/shopping-preferences', {
          method: 'PUT',
          body: JSON.stringify({
            animal_product_preference: $('#pantry-pref-animal').value,
            beef_preference: $('#pantry-pref-beef').value,
            organic_preference: $('#pantry-pref-organic').value,
            notes: textOrEmpty($('#pantry-pref-notes').value),
          }),
        });
        setMessage('#pantry-preferences-message', 'Preferences saved.', 'ok');
      } catch (err) {
        setMessage('#pantry-preferences-message', err.message, 'error');
      }
    }

    // >>> PANTRY_UNIT_V76_CONTROLS
    function applyCustomUnitControlState(prefix) {
      const select = $(`#${prefix}-item-unit`);
      const field = $(`#${prefix}-item-custom-unit-field`);
      const input = $(`#${prefix}-item-custom-unit`);
      const state = customUnitControlState(select.value);
      field.classList.toggle('hidden', !state.visible);
      input.required = state.required;
      input.disabled = state.disabled;
      if (state.visible) input.focus();
      else input.value = '';
    }
    $('#pantry-item-unit').addEventListener('change', () => applyCustomUnitControlState('pantry'));
    $('#shopping-item-unit').addEventListener('change', () => applyCustomUnitControlState('shopping'));
    applyCustomUnitControlState('pantry');
    applyCustomUnitControlState('shopping');
    // <<< PANTRY_UNIT_V76_CONTROLS

    $('#pantry-item-add-btn').addEventListener('click', () => addPantryItem());
    $('#shopping-item-add-btn').addEventListener('click', () => addShoppingItem());
    $('#pantry-preferences-save-btn').addEventListener('click', () => savePantryPreferences());
    $('#pantry-item-list').addEventListener('click', event => {
      const row = event.target.closest('.pantry-item-row');
      const op = event.target.dataset.pantryOp;
      if (!row || !op) return;
      const itemId = Number(row.dataset.itemId);
      if (op === 'archive') { archivePantryItem(itemId); return; }
      const amountInput = row.querySelector('.pantry-adjust-amount');
      const amount = numberOrNull(amountInput ? amountInput.value : '');
      if (!Number.isFinite(amount)) { setMessage('#pantry-item-message', 'Enter a valid amount', 'error'); return; }
      adjustPantryItem(itemId, op, amount);
    });
    $('#shopping-list').addEventListener('click', event => {
      const row = event.target.closest('.pantry-item-row');
      const op = event.target.dataset.shoppingOp;
      if (!row || !op) return;
      const itemId = Number(row.dataset.itemId);
      if (op === 'purchase') openPurchaseReview(itemId, event.target);
      else if (op === 'remove') removeShoppingItem(itemId);
    });

    // --- Recipes: free-form compositions with portion scaling ----------------
    // A recipe is built from catalog foods + amounts and a positive total yield;
    // logging scales the whole-recipe totals to the chosen portion and appends an
    // immutable diary snapshot. Editing/archiving never rewrites past entries.
    let recipeIngredients = [];   // [{ food, quantity, unit, ingredientId? }] in the builder
    let editingRecipeId = null;   // recipe being edited (null = building a new one)
    let activeRecipeLogId = null; // recipe whose log panel is open
    let recipeSearchTimer = null;

    // Guards the recipe-log preview against out-of-order async responses (a stale
    // response must never overwrite a newer preview) and gates the Confirm button
    // so logged values always match the reviewed preview. Pure/no-DOM so it can be
    // unit-tested deterministically (tests/assets/recipe_preview_race_check.mjs).
    // >>> RECIPE_PREVIEW_GATE
    class RecipePreviewGate {
      constructor() { this.seq = 0; this.rendered = null; }
      begin() { this.rendered = null; return ++this.seq; }   // new request; invalidates any rendered preview
      isStale(token) { return token !== this.seq; }           // a newer request has superseded this one
      commit(token, signature) {                              // record a freshly rendered, non-stale preview
        if (this.isStale(token)) return false;
        this.rendered = signature;
        return true;
      }
      confirmReady(currentSignature) { return this.rendered != null && this.rendered === currentSignature; }
    }
    // <<< RECIPE_PREVIEW_GATE
    const recipePreviewGate = new RecipePreviewGate();
    let recipePreviewController = null;

    function recipeLogSignature() {
      return reuseSignature(activeRecipeLogId, $('#recipe-log-date').value || today, $('#recipe-log-meal').value,
        $('#recipe-log-portions').value, $('#recipe-log-notes').value.trim());
    }
    function setRecipeConfirmReady(ready) {
      const btn = $('#recipe-log-confirm-btn');
      btn.disabled = !ready || !!recipeLogOwner.operation;
      btn.setAttribute('aria-disabled', String(btn.disabled));
    }
    function syncRecipeLogOperationUi() {
      recipeLogOperation = recipeLogOwner.operation;
      const unresolved = !!recipeLogOperation;
      ['#recipe-log-date', '#recipe-log-meal', '#recipe-log-portions', '#recipe-log-notes'].forEach(s => { if ($(s)) $(s).disabled = unresolved; });
      $('#recipe-log-retry-btn').classList.toggle('hidden', !recipeLogOperation || recipeLogOwner.state !== 'uncertain');
      document.querySelectorAll('#recipes-list button').forEach(button => { button.disabled = unresolved; });
      setRecipeConfirmReady(!unresolved && recipeLogOwner.confirmReady(recipeLogSignature()) && recipePreviewGate.confirmReady(recipeLogSignature()));
    }
    function invalidateRecipeLogReview() {
      if (recipeLogOwner.operation) return false;
      if (recipePreviewController) { recipePreviewController.abort(); recipePreviewController = null; }
      recipeLogOwner.invalidateReview(); recipePreviewGate.begin();
      $('#recipe-log-preview').innerHTML = ''; $('#recipe-log-operation-status').textContent = '';
      syncRecipeLogOperationUi(); return true;
    }
    function clearRecipeLogOperation() {
      if (recipePreviewController) recipePreviewController.abort();
      recipePreviewController = null; recipeLogOwner.teardown(); recipeLogRefreshOwner.invalidate(); recipeLogOperation = null; activeRecipeLogId = null; recipePreviewGate.begin();
      $('#recipe-log-panel')?.classList.add('hidden'); $('#recipe-log-preview')?.replaceChildren(); $('#recipe-log-retry-btn')?.classList.add('hidden');
    }

    function recipeYieldUnit() { return $('#recipe-yield-unit').value === 'g' ? 'g' : 'serving'; }
    function ingredientGrams(ing) { return resolveGramsClient(ing.quantity, ing.unit, ing.food.serving_quantity_g); }

    function recipeBuilderTotals() {
      const totals = Object.fromEntries(Object.keys(NUTRIENT_UI).map(key => [key, 0]));
      const counts = Object.fromEntries(Object.keys(NUTRIENT_UI).map(key => [key, { known: 0, unknown: 0 }]));
      let grams = 0;
      recipeIngredients.forEach(ing => {
        const g = ingredientGrams(ing);
        const n = g == null ? {} : scaleNutrientsClient(ing.food, g);
        if (g != null) grams += g;
        Object.keys(totals).forEach(key => {
          if (nutrientNumber(n[key]) == null) counts[key].unknown += 1;
          else { totals[key] += n[key]; counts[key].known += 1; }
        });
      });
      Object.keys(totals).forEach(key => { totals[key] = key === 'calories' ? Math.round(totals[key]) : Math.round(totals[key] * 10) / 10; });
      const nutrient_knowledge = Object.fromEntries(Object.keys(totals).map(key => {
        const known = counts[key].known;
        const unknown = counts[key].unknown;
        const knownTotal = known ? totals[key] : null;
        return [key, { known_total: knownTotal, known_count: known, unknown_count: unknown,
          unverified_count: 0, value: known && !unknown ? knownTotal : null }];
      }));
      return { totals, nutrient_knowledge, grams: Math.round(grams * 10) / 10 };
    }

    function renderRecipeBuilderTotals() {
      const summary = recipeBuilderTotals();
      $('#recipe-builder-totals').innerHTML = recipeIngredients.length
        ? `<div class="totals-head"><span>Whole recipe · ${fmtNutrient(summary.grams)} g</span><strong>${escapeHtml(nutrientSummaryText(summary, ['calories']))}</strong></div><div class="muted">${escapeHtml(nutrientSummaryText(summary))}</div>`
        : '';
    }

    function ingredientRowMarkup(ing, index) {
      const hasServing = ing.food.serving_quantity_g != null && Number(ing.food.serving_quantity_g) > 0;
      const g = ingredientGrams(ing);
      return `<div class="recipe-ingredient-row">
        <div class="recipe-ingredient-main"><strong>${escapeHtml(ing.food.name)}</strong><span class="muted">${g == null ? 'set amount' : `${fmtNutrient(g)} g`}</span></div>
        <input class="recipe-ing-qty" type="number" min="0" step="0.1" inputmode="decimal" value="${escapeHtml(String(ing.quantity))}" data-index="${index}" aria-label="Amount of ${escapeHtml(ing.food.name)}" />
        <select class="recipe-ing-unit" data-index="${index}" aria-label="Unit for ${escapeHtml(ing.food.name)}"><option value="g"${ing.unit === 'g' ? ' selected' : ''}>g</option><option value="serving"${ing.unit === 'serving' ? ' selected' : ''}${hasServing ? '' : ' disabled'}>serving</option></select>
        <button type="button" class="danger compact recipe-ing-remove" data-index="${index}" aria-label="Remove ${escapeHtml(ing.food.name)}">×</button>
      </div>`;
    }

    function renderRecipeIngredients() {
      const el = $('#recipe-ingredient-list');
      el.innerHTML = recipeIngredients.length
        ? recipeIngredients.map(ingredientRowMarkup).join('')
        : '<p class="muted">No ingredients yet. Search your foods above and tap to add.</p>';
      renderRecipeBuilderTotals();
    }

    function addRecipeIngredient(food) {
      const hasServing = food.serving_quantity_g != null && Number(food.serving_quantity_g) > 0;
      recipeIngredients.push({ food, quantity: hasServing ? 1 : 100, unit: hasServing ? 'serving' : 'g' });
      renderRecipeIngredients();
    }

    async function runRecipeIngredientSearch(query) {
      const params = new URLSearchParams();
      if (query && query.trim()) params.set('q', query.trim());
      const data = await api(`/api/foods/search?${params.toString()}`);
      const el = $('#recipe-ingredient-results');
      el.__foods = data.foods || [];
      if (!el.__foods.length) {
        el.innerHTML = '<p class="muted">No matching foods. Add foods first via Search food or Scan barcode.</p>';
        return;
      }
      el.innerHTML = el.__foods.map((food, i) => `<button type="button" class="food-result" data-recipe-food-index="${i}">
        <span class="food-result-main"><strong>${escapeHtml(food.name)}</strong>${food.brand ? `<span class="muted"> · ${escapeHtml(food.brand)}</span>` : ''}</span>
        <span class="food-result-sub">${escapeHtml(catalogCalorieText(food))} · ${escapeHtml(sourceLabel(food.source))}</span>
      </button>`).join('');
    }

    function resetRecipeBuilder() {
      editingRecipeId = null;
      recipeIngredients = [];
      setValue('#recipe-name', '');
      setValue('#recipe-notes', '');
      $('#recipe-yield-qty').value = 1;
      $('#recipe-yield-unit').value = 'serving';
      setValue('#recipe-ingredient-search', '');
      $('#recipe-ingredient-results').innerHTML = '';
      $('#recipe-save-btn').textContent = 'Save recipe';
      $('#recipe-cancel-edit-btn').classList.add('hidden');
      renderRecipeIngredients();
    }

    function recipeIngredientPayload(ing) {
      const base = { quantity: Number(ing.quantity), unit: ing.unit };
      // Existing ingredients round-trip by id so the server preserves their stored
      // per-100 g snapshot (an unchanged edit never re-reads changed catalog data).
      if (ing.ingredientId != null) return { ...base, ingredient_id: ing.ingredientId };
      // New ingredients: prefer the catalog id; fall back to an inline snapshot so a
      // recipe can still gain an ingredient even if its catalog food was removed.
      if (ing.food.id != null) return { ...base, food_id: ing.food.id };
      const f = ing.food;
      return { ...base, food: {
        name: f.name, brand: f.brand || '',
        calories_kcal: f.calories_kcal, protein_g: f.protein_g, carbs_g: f.carbs_g, fat_g: f.fat_g,
        fiber_g: f.fiber_g, sugar_g: f.sugar_g, saturated_fat_g: f.saturated_fat_g, sodium_mg: f.sodium_mg,
        serving_quantity_g: f.serving_quantity_g, serving_label: f.serving_label || '',
      } };
    }

    async function saveRecipe() {
      const name = $('#recipe-name').value.trim();
      if (!name) throw new Error('Name your recipe.');
      if (!recipeIngredients.length) throw new Error('Add at least one ingredient.');
      const yieldQty = Number($('#recipe-yield-qty').value);
      if (!isFinite(yieldQty) || yieldQty <= 0) throw new Error('Set how much the recipe makes (a positive number).');
      const invalid = recipeIngredients.find(ing => ingredientGrams(ing) == null);
      if (invalid) throw new Error(`Set a valid amount for ${invalid.food.name}.`);
      const body = {
        name,
        yield_quantity: yieldQty,
        yield_unit: recipeYieldUnit(),
        notes: $('#recipe-notes').value.trim(),
        ingredients: recipeIngredients.map(recipeIngredientPayload),
      };
      const path = editingRecipeId ? `/api/recipes/${editingRecipeId}` : '/api/recipes';
      const method = editingRecipeId ? 'PUT' : 'POST';
      const wasEditing = !!editingRecipeId;
      const result = await api(path, { method, body: JSON.stringify(body) });
      const r = result.recipe;
      resetRecipeBuilder();
      await loadRecipes();
      setRecipeMessage(`${wasEditing ? 'Updated' : 'Saved'} “${r.name}” (${r.ingredient_count} ingredient${r.ingredient_count === 1 ? '' : 's'}, ${r.totals.calories} kcal total).`, 'ok');
    }

    function yieldText(qty, unit) {
      const n = fmtNutrient(qty);
      if (unit === 'g') return `makes ${n} g`;
      return `makes ${n} serving${Number(qty) === 1 ? '' : 's'}`;
    }

    function renderRecipes(recipes) {
      const el = $('#recipes-list');
      if (!el) return;
      if (!recipes.length) {
        el.innerHTML = '<p class="muted">No recipes yet. Build one above from your foods.</p>';
        return;
      }
      el.innerHTML = recipes.map(r => {
        const meta = `${r.ingredient_count} ingredient${r.ingredient_count === 1 ? '' : 's'} · ${yieldText(r.yield_quantity, r.yield_unit)} · ${nutrientSummaryText(r)} total`;
        const uses = r.use_count ? ` · logged ${r.use_count}×` : '';
        return `<article class="saved-meal-item${r.is_archived ? ' archived' : ''}">
          <div><strong>${escapeHtml(r.name)}</strong><span>${meta}${uses}</span></div>
          <div class="mini-actions">
            <button type="button" class="secondary compact" data-recipe-action="log" data-online-required data-id="${r.id}" data-name="${escapeHtml(r.name)}" data-yield-unit="${escapeHtml(r.yield_unit)}"${r.is_archived ? ' disabled' : ''}>Log</button>
            <button type="button" class="secondary compact" data-recipe-action="edit" data-online-required data-id="${r.id}">Edit</button>
            <button type="button" class="secondary compact" data-recipe-action="rename" data-server-write data-id="${r.id}" data-name="${escapeHtml(r.name)}">Rename</button>
            <button type="button" class="danger compact" data-recipe-action="archive" data-server-write data-id="${r.id}" data-archived="${r.is_archived ? 1 : 0}">${r.is_archived ? 'Restore' : 'Archive'}</button>
          </div>
        </article>`;
      }).join('');
    }

    async function loadRecipes() {
      const requestId = ++recipesRequestId;
      const generation = authViewGeneration;
      const includeArchived = $('#recipes-archived').checked;
      const data = await api(`/api/recipes?include_archived=${includeArchived ? 'true' : 'false'}`);
      if (logoutPending || generation !== authViewGeneration || requestId !== recipesRequestId || recipeLogOperation) return;
      renderRecipes(data.recipes || []);
    }

    async function editRecipe(id) {
      const data = await api(`/api/recipes/${id}`);
      const r = data.recipe;
      editingRecipeId = Number(id);
      recipeIngredients = (r.ingredients || []).map(ing => ({
        // Carry the ingredient row id so re-saving preserves this stored snapshot
        // server-side rather than re-reading (possibly changed) catalog nutrients.
        ingredientId: ing.id,
        food: {
          id: ing.food_id, name: ing.food_name,
          calories_kcal: ing.calories_kcal, protein_g: ing.protein_g, carbs_g: ing.carbs_g, fat_g: ing.fat_g,
          fiber_g: ing.fiber_g, sugar_g: ing.sugar_g, saturated_fat_g: ing.saturated_fat_g, sodium_mg: ing.sodium_mg,
          serving_quantity_g: ing.serving_quantity_g, serving_label: ing.serving_label, source: ing.source,
        },
        quantity: ing.quantity,
        unit: ing.unit === 'serving' ? 'serving' : 'g',
      }));
      setValue('#recipe-name', r.name);
      setValue('#recipe-notes', r.notes || '');
      $('#recipe-yield-qty').value = r.yield_quantity;
      $('#recipe-yield-unit').value = r.yield_unit === 'g' ? 'g' : 'serving';
      $('#recipe-save-btn').textContent = 'Update recipe';
      $('#recipe-cancel-edit-btn').classList.remove('hidden');
      renderRecipeIngredients();
      setRecipeMessage(`Editing “${r.name}”. Saving won’t change entries you already logged.`);
      $('#recipe-name').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }

    function closeRecipeLogPanel(force = false) {
      if (recipeLogOwner.operation && force !== true) {
        setMessage('#recipe-log-operation-status', 'Operation unresolved. Wait for the result or use Retry; closing could hide the only safe retry.', 'error');
        return false;
      }
      invalidateRecipeLogReview(); activeRecipeLogId = null;
      $('#recipe-log-panel').classList.add('hidden'); $('#recipe-log-preview').innerHTML = ''; return true;
    }

    async function previewRecipeLog() {
      if (!activeRecipeLogId || recipeLogOwner.operation) return;
      invalidateRecipeLogReview();
      const sourceId = Number(activeRecipeLogId), signature = recipeLogSignature();
      const token = recipePreviewGate.begin(), ownerToken = recipeLogOwner.beginPreview(signature), generation = authViewGeneration;
      setRecipeConfirmReady(false);
      const controller = ('AbortController' in window) ? new AbortController() : null; recipePreviewController = controller;
      const portions = Number($('#recipe-log-portions').value), preview = $('#recipe-log-preview');
      if (!isFinite(portions) || portions <= 0) { preview.innerHTML = '<p class="muted">Enter how much to log.</p>'; return; }
      const date = $('#recipe-log-date').value || today, meal = $('#recipe-log-meal').value, notes = $('#recipe-log-notes').value.trim();
      let data;
      try {
        data = await api(`/api/recipes/${sourceId}/preview?portions=${encodeURIComponent(portions)}&target_meal=${encodeURIComponent(meal)}&target_date=${encodeURIComponent(date)}&notes=${encodeURIComponent(notes)}`, controller ? { signal: controller.signal } : {});
      } catch (err) {
        if (err.name === 'AbortError' || recipePreviewGate.isStale(token)) return;
        throw err;
      }
      if (recipePreviewGate.isStale(token) || generation !== authViewGeneration || logoutPending || sourceId !== Number(activeRecipeLogId) || signature !== recipeLogSignature()) return;
      if (!recipeLogOwner.acknowledgePreview(ownerToken, signature, data.review_fingerprint)) return;
      const plan = data.plan;
      const amountText = plan.yield_unit === 'g' ? `${fmtNutrient(plan.portions)} g of ${fmtNutrient(plan.yield_quantity)} g`
        : `${fmtNutrient(plan.portions)} of ${fmtNutrient(plan.yield_quantity)} serving${Number(plan.yield_quantity) === 1 ? '' : 's'}`;
      preview.innerHTML = `
        <div class="copy-preview-head"><span>${escapeHtml(data.recipe.name)}</span><span aria-hidden="true">→</span><span>${escapeHtml(data.target.meal)} on ${escapeHtml(data.target.date)}</span></div>
        <div class="totals-head"><span>${amountText} · est. ${fmtNutrient(plan.portion_grams)} g</span><strong>${escapeHtml(nutrientSummaryText(plan, ['calories']))}</strong></div>
        <p class="muted">${escapeHtml(nutrientSummaryText(plan))}</p>
        <ul class="copy-preview-list">${plan.ingredients.map(i => `<li>${escapeHtml(i.food_name)} <span class="muted">${fmtNutrient(i.grams)} g · ${escapeHtml(nutrientSummaryText(i, ['calories']))}</span></li>`).join('')}</ul>`;
      recipePreviewGate.commit(token, signature); setMessage('#recipe-log-operation-status', 'Review this exact dated recipe log, then confirm.'); syncRecipeLogOperationUi();
    }

    function openRecipeLogPanel(id, name, unit) {
      if (recipeLogOwner.operation) { setRecipeMessage('Operation unresolved. Wait or Retry before choosing another recipe.', 'error'); return; }
      recipeLogRefreshOwner.invalidate(); invalidateRecipeLogReview(); activeRecipeLogId = Number(id);
      $('#recipe-log-title').textContent = `Log “${name}”`; $('#recipe-log-portions-label').firstChild.textContent = unit === 'g' ? 'Grams to log ' : 'Portions ';
      $('#recipe-log-portions').value = unit === 'g' ? 100 : 1; $('#recipe-log-date').value = $('#nutrition-date').value || today;
      $('#recipe-log-meal').value = defaultMealForNow(); $('#recipe-log-notes').value = '';
      $('#recipe-log-panel').classList.remove('hidden'); $('#recipe-log-panel').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      setRecipeConfirmReady(false); setRecipeMessage('Set the amount, date, meal, and notes; review the preview, then Confirm log.');
      previewRecipeLog().catch(err => setRecipeMessage(err.message, 'error'));
    }

    async function attemptRecipeLogOperation() {
      const attempt = recipeLogOwner.beginAttempt(); if (!attempt) return;
      recipeLogOperation = recipeLogOwner.operation; syncRecipeLogOperationUi(); setMessage('#recipe-log-operation-status', 'Submitting this reviewed recipe…');
      const generation = authViewGeneration, controller = ('AbortController' in window) ? new AbortController() : null; let timer;
      try {
        const request = api(attempt.url, { method: 'POST', body: attempt.frozenBody, ...(controller ? { signal: controller.signal } : {}) });
        const timeout = new Promise((_, reject) => { timer = setTimeout(() => { if (controller) controller.abort(); const err = new Error('Timed out'); err.ambiguous = true; reject(err); }, REUSE_TIMEOUT_MS); });
        const result = await Promise.race([request, timeout]);
        if (generation !== authViewGeneration || logoutPending || !recipeLogOwner.acceptSuccess(attempt.attemptId)) return;
        recipeLogOperation = null; renderReuseContextsOnce(result); closeRecipeLogPanel(true);
        const action = recipeReceiptAction(result);
        setRecipeMessage(`${action} to ${result.target.meal} on ${result.target.date}.`, 'ok');
        const selectedDiaryDate = $('#nutrition-date').value;
        const refreshToken = recipeLogRefreshOwner.begin(generation, selectedDiaryDateEpoch, selectedDiaryDate);
        await refreshReuseSupportingViews({
          listRefresh: () => loadRecipes(), statusRefresh: () => loadStatus({skipNutrition:true}),
          owns: () => !logoutPending && recipeLogRefreshOwner.owns(refreshToken, authViewGeneration, selectedDiaryDateEpoch, $('#nutrition-date').value),
          onFailure: () => setRecipeMessage(reuseRefreshFailureMessage(action, result.target.date), 'error'),
        });
      } catch (err) {
        if (generation !== authViewGeneration || logoutPending || !recipeLogOwner.operation || recipeLogOwner.operation.attemptId !== attempt.attemptId) return;
        if (DEFINITE_REUSE_ERRORS.includes(err.status) && !isAmbiguousReuseError(err)) {
          recipeLogOwner.markDefiniteFailure(); recipeLogOperation = null; invalidateRecipeLogReview(); syncRecipeLogOperationUi();
          setMessage('#recipe-log-operation-status', `${err.message} Change or reselect an input to review again.`, 'error');
        } else {
          recipeLogOwner.markAmbiguous(); recipeLogOperation = recipeLogOwner.operation; syncRecipeLogOperationUi();
          setMessage('#recipe-log-operation-status', reuseUncertainMessage(), 'error');
        }
      } finally { clearTimeout(timer); }
    }

    function confirmRecipeLog() {
      if (!activeRecipeLogId) throw new Error('Pick a recipe to log first.');
      const signature = recipeLogSignature();
      if (!recipePreviewGate.confirmReady(signature) || !recipeLogOwner.confirmReady(signature)) throw new Error('Review the updated preview, then Confirm log.');
      const portions = Number($('#recipe-log-portions').value); if (!isFinite(portions) || portions <= 0) throw new Error('Enter how much to log.');
      const body = { meal: $('#recipe-log-meal').value, portions, target_date: $('#recipe-log-date').value || today, notes: $('#recipe-log-notes').value.trim(),
        review_fingerprint: recipeLogOwner.review.fingerprint, idempotency_key: newIdempotencyKey() };
      if (!recipeLogOwner.freeze(signature, `/api/recipes/${activeRecipeLogId}/log`, body)) return;
      recipeLogOperation = recipeLogOwner.operation; return attemptRecipeLogOperation();
    }

    async function renameRecipe(id, currentName) {
      const name = window.prompt('Rename recipe', currentName);
      if (name === null) return;
      if (!name.trim()) throw new Error('Name cannot be empty.');
      await api(`/api/recipes/${id}`, { method: 'PATCH', body: JSON.stringify({ name: name.trim() }) });
      if (Number(id) === Number(editingRecipeId)) setValue('#recipe-name', name.trim());
      setRecipeMessage('Renamed recipe.', 'ok');
      await loadRecipes();
    }

    async function archiveRecipe(id, archived) {
      await api(`/api/recipes/${id}`, { method: 'PATCH', body: JSON.stringify({ is_archived: !archived }) });
      if (Number(id) === Number(activeRecipeLogId)) closeRecipeLogPanel();
      if (Number(id) === Number(editingRecipeId)) resetRecipeBuilder();
      setRecipeMessage(archived ? 'Restored recipe.' : 'Archived recipe.', 'ok');
      await loadRecipes();
    }

    function resetBodyMetricForm({ open = true } = {}) {
      bodyMetricFeedbackGeneration += 1;
      editingBodyMetricId = null;
      bodyMetricRevision = 0;
      setValue('#body-date', localDateYmd());
      setNumberValue('#weight-kg', null);
      setNumberValue('#body-fat-pct', null);
      setNumberValue('#waist-cm', null);
      setValue('#body-notes', '');
      setMessage('#body-message', '');
      const selectedDate = $('#body-date').value;
      $('#body-form-mode').textContent = `New body metric for ${selectedDate}`;
      $('#body-save').textContent = 'Save body metric';
      $('#body-cancel-edit').hidden = true;
      $('#body-entry-shortcut').textContent = 'Log body metric';
      // Explicit discard also invalidates UI ownership for an in-flight revision,
      // but the durable server operation remains retryable.
      dirtyForms.clear('body-form');
      if (open) openBodyMetricEntry();
    }

    $('#body-cancel-edit').addEventListener('click', () => resetBodyMetricForm());

    $('#body-date').addEventListener('change', () => {
      if (editingBodyMetricId === null) {
        const selectedDate = $('#body-date').value;
        $('#body-form-mode').textContent = `New body metric for ${selectedDate}`;
      }
    });

    function applyBodyToForm(item) {
      bodyMetricFeedbackGeneration += 1;
      editingBodyMetricId = item.id;
      bodyMetricRevision = Number.isInteger(item.revision) ? item.revision : 0;
      setValue('#body-date', item.date);
      setNumberValue('#weight-kg', item.weight_kg);
      setNumberValue('#body-fat-pct', item.body_fat_pct);
      setNumberValue('#waist-cm', item.waist_cm);
      setValue('#body-notes', item.notes || '');
      dirtyForms.note('body-form');
      $('#body-form-mode').textContent = `Editing body metric from ${item.date}`;
      $('#body-save').textContent = 'Save changes';
      $('#body-cancel-edit').hidden = false;
      $('#body-entry-shortcut').textContent = 'Continue editing body metric';
      openBodyMetricEntry();
      setMessage('#body-message', `Editing body metric from ${item.date}. Save to update.`);
    }

    function applyWorkoutToForm(workout) {
      editingWorkoutId = workout.id;
      editingWorkoutRevision = Number.isInteger(workout.revision) ? workout.revision : 0;
      historicalWorkoutSaveKey = workoutEditSaveKey();
      historicalWorkoutRetryBody = null;
      historicalWorkoutEdit = true;
      activeTemplateKey = null;
      setWorkoutActive(true, false);
      workoutStartTime = null;
      setValue('#workout-date', workout.date);
      setValue('#workout-title', workout.title);
      $('#active-workout-title').textContent = workout.title;
      $('#workout-date-label').textContent = formatDateOnlyLocal(workout.date, { day: 'numeric', month: 'short', year: 'numeric' });
      setValue('#workout-notes', workout.notes || '');
      suggestedTargets = {};
      $('#sets').innerHTML = '';
      const grouped = {};
      (workout.sets || []).forEach(item => { (grouped[item.exercise] ||= []).push(item); });
      Object.entries(grouped).forEach(([exercise, items]) => {
        addExerciseGroup(exercise, 0);
        const group = [...document.querySelectorAll('.exercise-block')].at(-1);
        items.forEach(item => addSetToGroup(group, exercise, { ...item, done: true }));
      });
      syncWorkoutEditorMode();
      switchTab('workouts-panel');
      saveWorkoutDraft();
      setMessage('#workout-message', `Editing workout ${workout.title}. Save to update.`);
    }

    async function refreshAfterMutation(message = 'Updated.') {
      setMessage('#workout-message', message);
      await loadStatus();
      if (!$('#trends-panel').classList.contains('hidden')) await loadHistory();
    }

    function formatSet(set) {
      if (!set || set.weight_kg == null || set.reps == null) return 'No set yet';
      const oneRepMax = set.estimated_1rm_kg == null ? '' : ` · est. 1RM ${workoutWeightFromKg(set.estimated_1rm_kg)} ${workoutWeightUnit}`;
      return `${workoutWeightFromKg(set.weight_kg)} ${workoutWeightUnit} × ${set.reps}${oneRepMax}`;
    }

    function renderExerciseProgression(items) {
      if (!items?.length) return '<p class="muted">Log a workout to see your recent best sets.</p>';
      return `<ul class="progression-list">${items.slice(0, 3).map(item => `
        <li>
          <strong>${escapeHtml(item.exercise)}</strong>
          <span>Latest: ${escapeHtml(formatSet(item.latest))}</span>
          <span>Best 90d: ${escapeHtml(formatSet(item.best))}</span>
        </li>`).join('')}</ul>`;
    }

    function renderStatus(data) {
      latestStatus = data;
      const nutrition = data.nutrition;
      const weight = data.latest_weight;
      const workout = data.latest_workout;
      const goals = data.goals || {};
      const trends = data.trends || {};
      const nutrition7d = trends.nutrition_7d || {};
      const weightTrend = trends.body_weight || {};
      const workouts7d = trends.workouts_7d || {};
      const exerciseProgression = trends.exercise_progression || [];
      const adherence = trends.goal_adherence_7d || {};
      const weightDelta = weightTrend.delta_kg;
      const weightDeltaText = weightDelta == null ? 'Need 2 weigh-ins' : `${weightDelta > 0 ? '+' : ''}${weightDelta} kg vs previous`;
      const adherenceBits = [
        adherence.calorie_pct == null ? null : `${adherence.calorie_pct}% kcal`,
        adherence.protein_pct == null ? null : `${adherence.protein_pct}% protein`,
        adherence.workouts_pct == null ? null : `${adherence.workouts_pct}% workouts`,
      ].filter(Boolean);
      const weightGoalText = adherence.weight_to_goal_kg == null ? null : `${adherence.weight_to_goal_kg > 0 ? '+' : ''}${adherence.weight_to_goal_kg} kg vs goal`;
      const nutrition7dIncomplete = Number(nutrition7d.incomplete_calorie_days || 0)
        + Number(nutrition7d.incomplete_protein_days || 0);
      const nutrition7dText = nutrition7d.days_logged
        ? Number.isFinite(nutrition7d.verified_avg_calories) && Number.isFinite(nutrition7d.verified_avg_protein_g)
          ? `${nutrition7d.verified_avg_calories} kcal / ${nutrition7d.verified_avg_protein_g}g protein verified avg (${nutrition7d.days_logged}d)`
          : `Verified average unavailable · ${nutrition7dIncomplete} incomplete nutrient-day values excluded`
        : 'No recent logs';
      statusSummary.innerHTML = `
        <article><span>Nutrition today</span><strong>${nutrition ? escapeHtml(nutrientSummaryText(nutrition, ['calories', 'protein_g'])) : 'Not logged'}</strong></article>
        <article><span>Goals</span><strong>${goals.calorie_target ? `${goals.calorie_target} kcal / ${goals.protein_target_g || '—'}g protein` : 'Not set'}</strong></article>
        <article><span>7-day nutrition</span><strong>${escapeHtml(nutrition7dText)}</strong></article>
        <article><span>Goal adherence 7d</span><strong>${adherenceBits.length ? adherenceBits.join(' / ') : 'Set goals + log data'}</strong></article>
        <article><span>Latest weight</span><strong>${weight?.weight_kg ? `${weight.weight_kg} kg (${weight.date})` : 'Not logged'}</strong></article>
        <article><span>Weight trend</span><strong>${weightGoalText || weightDeltaText}</strong></article>
        <article><span>Latest workout</span><strong>${workout?.title ? `${escapeHtml(workout.title)} (${workout.date})` : 'Not logged'}</strong></article>
        <article><span>Workouts 7d</span><strong>${workouts7d.count || 0}</strong></article>
        <article class="status-wide"><span>Exercise progress</span>${renderExerciseProgression(exerciseProgression)}</article>
      `;
    }

    // Compact current-day rail shown under the Now card. Uses only existing
    // /api/status fields (nutrition totals, goals, 7-day workout count, latest
    // weight) — never invented sleep, step, or recovery/device data.
    // Calories/protein become "amount left / on target / amount over"; training
    // compares the rolling 7-day count against the configured weekly target.
    function renderRailGoalValue(label, state, unit, decimals) {
      if (!state.hasTarget) {
        return {
          value: `${fmtNum(state.logged, decimals)} ${unit} logged`,
          detail: 'No target set',
          complete: false,
        };
      }
      const loggedText = `${fmtNum(state.logged, decimals)} / ${fmtNum(state.target, decimals)} ${unit}`;
      let value;
      if (state.onTarget) value = 'On target';
      else if (state.over) value = `${fmtNum(Math.abs(state.remaining), decimals)} over`;
      else value = `${fmtNum(state.remaining, decimals)} left`;
      return {
        value,
        detail: loggedText,
        complete: state.onTarget,
      };
    }
    function renderRailNutrient(record, key, target, unit, decimals, knownGoal = null) {
      const view = nutrientView(record, key);
      const goal = knownGoal || nutrientGoalView(record, key, target);
      if (!goal.available) return {
        value: view.text,
        detail: `${view.explanation} Remaining and target progress are unavailable.`,
        complete: false,
      };
      return renderRailGoalValue(NUTRIENT_UI[key].label,
        goalMetricState(goal.value, goal.target, decimals), unit, decimals);
    }
    function renderTrainingRailValue(count, target, workoutToday) {
      const safeCount = Math.max(0, Number(count) || 0);
      const state = goalMetricState(safeCount, target, 0);
      if (!state.hasTarget) {
        return {
          value: workoutToday ? 'Done today' : `${safeCount} in last 7 days`,
          detail: 'No weekly target set',
          complete: Boolean(workoutToday),
        };
      }
      const targetText = fmtNum(state.target, 0);
      let value;
      if (workoutToday) value = 'Done today';
      else if (state.onTarget) value = 'On target';
      else if (state.over) value = `${fmtNum(Math.abs(state.remaining), 0)} over`;
      else value = `${fmtNum(state.remaining, 0)} left`;
      const progressText = `${safeCount} / ${targetText} workouts · last 7 days`;
      return { value, detail: progressText, complete: Boolean(workoutToday) || state.onTarget };
    }
    function setRailRow(row, value, detail, complete = false) {
      const rowEl = $(`[data-loop-row="${row}"]`);
      const valueEl = $(`#today-${row === 'train' ? 'train' : row === 'weigh' ? 'weigh' : row}-status`);
      const detailEl = $(`#today-${row === 'train' ? 'train' : row === 'weigh' ? 'weigh' : row}-detail`);
      if (rowEl) rowEl.classList.toggle('is-complete', Boolean(complete));
      if (valueEl) valueEl.textContent = value || '';
      if (detailEl) detailEl.textContent = detail || '';
    }
    function clearTodayStatusError() {
      const error = $('#today-status-error');
      if (!error) return;
      error.classList.add('hidden');
      error.classList.remove('snapshot-offline');
      error.setAttribute('role', 'alert');
      $('#today-status-error-message').textContent = '';
      const retry = $('#today-status-retry');
      if (retry) retry.hidden = false;
    }
    function ownsTodayStatusRequest(requestId, generation, contextDate) {
      return !logoutPending && requestId === statusRequestId
        && generation === authViewGeneration && contextDate === localDateYmd();
    }
    function beginTodayRetryFocus(requestId, generation, contextDate) {
      const rail = $('#day-loop-rail');
      const status = $('#today-status-recovery');
      todayRetryFocusOwner = { requestId, generation, contextDate };
      status.textContent = 'Retrying today summary.';
      rail?.focus();
    }
    function finishTodayRetryFocus(requestId, generation, contextDate, recovered) {
      const owner = todayRetryFocusOwner;
      if (!owner || owner.requestId !== requestId || owner.generation !== generation
          || owner.contextDate !== contextDate) return;
      todayRetryFocusOwner = null;
      const status = $('#today-status-recovery');
      status.textContent = recovered ? 'Today summary refreshed.' : 'Today summary is still unavailable.';
      if (document.activeElement !== $('#day-loop-rail')) return;
      const todayControl = $('.tab-button[data-target="overview-panel"]') || $('.tab-button.active');
      if (todayControl && !todayControl.closest?.('[inert]') && !todayControl.closest?.('.hidden')) todayControl.focus();
    }
    function renderTodayStatus(data) {
      const el = $('#day-loop-rail');
      if (!el) return;
      el.removeAttribute('aria-busy');
      clearTodayStatusError();
      const nutrition = data && data.nutrition;
      const weight = data && data.latest_weight;
      const goals = (data && data.goals) || {};
      // The status read model currently exposes a rolling seven-day count, not
      // a calendar-week count. Label it honestly while comparing it with the
      // configured weekly target.
      const workouts7d = Number((((data && data.trends) || {}).workouts_7d || {}).count) || 0;
      const hasFood = Boolean(nutrition);
      const latestWorkout = data && data.latest_workout;
      const workoutToday = Boolean(latestWorkout && latestWorkout.date === data.today);
      const missingAnyGoal = !(goals.calorie_target && goals.protein_target_g && goals.workouts_per_week);
      // Empty means no food and no workout on the selected local day.
      const isEmptyDay = !hasFood && !workoutToday;
      // No target arithmetic is derived from incomplete or legacy nutrition.
      const calorieGoal = hasFood ? nutrientGoalView(nutrition, 'calories', goals.calorie_target) : null;
      const proteinGoal = hasFood ? nutrientGoalView(nutrition, 'protein_g', goals.protein_target_g) : null;
      const calories = hasFood ? renderRailNutrient(nutrition, 'calories', goals.calorie_target, 'kcal', 0, calorieGoal) : null;
      const protein = hasFood ? renderRailNutrient(nutrition, 'protein_g', goals.protein_target_g, 'g', 1, proteinGoal) : null;
      const foodValue = hasFood ? '' : 'Nothing logged yet today.';
      const foodDetail = hasFood
        ? nutrientPresentation(nutrition, ['calories', 'protein_g']).status
        : 'No food logged today';
      setRailRow('food', foodValue, foodDetail, Boolean(hasFood && calories.complete && protein.complete));
      if (hasFood) $('#today-food-status').innerHTML = compactNutrientMarkup(nutrition, ['calories', 'protein_g'], { status: false });
      const training = renderTrainingRailValue(workouts7d, goals.workouts_per_week, workoutToday);
      setRailRow('train', training.value, training.detail, training.complete);
      const weightToday = Boolean(weight && weight.date === data.today);
      const weightValue = weightToday && weight.weight_kg ? `${fmtNum(weight.weight_kg, 1)} kg logged` : 'No weigh-in today';
      const weightDetail = weight && weight.date ? `Latest ${fmtNum(weight.weight_kg, 1)} kg on ${weight.date}` : 'Open Trends to add a fresh entry';
      setRailRow('weigh', weightValue, weightDetail, weightToday);
      const goalsButton = $('#today-set-goals');
      if (goalsButton) goalsButton.remove();
      if (missingAnyGoal) {
        el.insertAdjacentHTML('beforeend', '<button type="button" id="today-set-goals" class="snapshot-goals-link">Set goals for actionable targets</button>');
      }
    }
    function renderTodayStatusLoading() {
      const el = $('#day-loop-rail');
      if (!el) return;
      el.setAttribute('aria-busy', 'true');
      clearTodayStatusError();
      setRailRow('food', 'Loading food...', '', false);
      setRailRow('train', 'Loading training...', '', false);
      setRailRow('weigh', 'Loading body...', '', false);
    }
    function renderTodayStatusOffline() {
      const el = $('#day-loop-rail');
      if (!el) return;
      el.removeAttribute('aria-busy');
      setRailRow('food', '', '', false);
      setRailRow('train', '', '', false);
      setRailRow('weigh', '', '', false);
      const state = $('#today-status-error');
      state.setAttribute('role', 'status');
      state.classList.add('snapshot-offline');
      $('#today-status-error-message').textContent = "Today's summary is unavailable offline.";
      const retry = $('#today-status-retry');
      if (retry) retry.hidden = true;
      state.classList.remove('hidden');
    }
    function exposeTodayStatusRetry() {
      const state = $('#today-status-error');
      if (!state || state.classList.contains('hidden') || !state.classList.contains('snapshot-offline')) return;
      $('#today-status-error-message').textContent = 'Connection restored. Retry to refresh.';
      const retry = $('#today-status-retry');
      if (retry) retry.hidden = false;
    }
    function renderTodayStatusError() {
      const el = $('#day-loop-rail');
      if (!el) return;
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        renderTodayStatusOffline();
        return;
      }
      el.removeAttribute('aria-busy');
      const state = $('#today-status-error');
      state.setAttribute('role', 'alert');
      state.classList.remove('snapshot-offline');
      setRailRow('food', "Couldn't load today's summary.", 'Retry below', false);
      setRailRow('train', "Couldn't load today's summary.", '', false);
      setRailRow('weigh', "Couldn't load today's summary.", '', false);
      $('#today-status-error-message').textContent = "Couldn't load today's summary.";
      const retry = $('#today-status-retry');
      if (retry) retry.hidden = false;
      state.classList.remove('hidden');
    }
    function concealCoachNote() {
      const el = $('#today-coach');
      if (!el) return;
      el.classList.add('hidden');
      el.setAttribute('hidden', '');
      el.innerHTML = '';
      renderedCoachSignature = '';
    }
    function hideCoachNote() {
      pendingCoachContext = null;
      concealCoachNote();
    }
    function reconcileTodayAdvice() {
      if (todayPlanAdviceState !== 'fallback' || !pendingCoachContext) {
        concealCoachNote();
        return;
      }
      renderCoachCandidate(pendingCoachContext);
    }
    function renderCoachNote(context) {
      pendingCoachContext = context || null;
      reconcileTodayAdvice();
    }
    function renderCoachCandidate(context) {
      const el = $('#today-coach');
      if (!el) return;
      // Hide rather than guess: the server only returns a note when there is a
      // grounded sentence to show, so an absent note means we stay silent.
      const note = context && typeof context.note === 'string' ? context.note.trim() : '';
      if (!note) { hideCoachNote(); return; }
      const provenance = context && context.provenance ? String(context.provenance) : '';
      const phase = context && typeof context.phase === 'string' ? context.phase : 'midday';
      const label = ({ morning: 'Morning coach', midday: 'Midday coach', evening: 'Evening coach' })[phase] || "Coach's note";
      const signature = `${label}\n${note}\n${provenance}`;
      // Avoid repeated unchanged aria-live announcements on refresh.
      if (signature === renderedCoachSignature && !el.hasAttribute('hidden')) return;
      el.innerHTML = `<p class="today-coach-label">${escapeHtml(label)}</p>`
        + `<p class="today-coach-body">${escapeHtml(note)}</p>`
        + (provenance ? `<p class="today-coach-provenance">${escapeHtml(provenance)}</p>` : '');
      el.removeAttribute('hidden');
      el.classList.remove('hidden');
      if (todayPlanAdviceState === 'fallback') renderNowCardFallback(context);
      renderedCoachSignature = signature;
    }
    function localCoachingPhase(now = new Date()) {
      const hour = now.getHours();
      if (hour < 11) return 'morning';
      if (hour < 17) return 'midday';
      return 'evening';
    }
    async function loadCoachNote(contextDate, generation = authViewGeneration) {
      if (logoutPending) return;
      // Latest request wins. Auth changes invalidate in-flight private content.
      const requestId = ++coachingRequestId;
      const phase = localCoachingPhase();
      try {
        const payload = await api(`/api/coaching/context?date=${encodeURIComponent(contextDate)}&phase=${encodeURIComponent(phase)}`);
        if (logoutPending || requestId !== coachingRequestId || generation !== authViewGeneration) return;
        renderCoachNote(payload && payload.context);
      } catch (_) {
        if (logoutPending || requestId !== coachingRequestId || generation !== authViewGeneration) return;
        hideCoachNote();
      }
    }
    function refreshCoachNoteForVisibleToday() {
      if (logoutPending) return;
      if (document.visibilityState && document.visibilityState !== 'visible') return;
      if (appCard.classList.contains('hidden')) return;
      const overview = $('#overview-panel');
      if (!overview || overview.classList.contains('hidden')) return;
      loadCoachNote(localDateYmd(), authViewGeneration);
    }
    function hideTodayPlan() {
      const el = $('#today-plan');
      if (!el) return;
      const disclosure = el.querySelector ? el.querySelector('.today-plan-secondary-disclosure') : null;
      if (disclosure) disclosure.removeAttribute('open');
      el.classList.add('hidden');
      el.setAttribute('hidden', '');
      el.innerHTML = '';
      renderedPlanSignature = '';
      renderedPlanGeneration = null;
    }
    function clearNowCard() {
      $('#today-now-freshness').textContent = 'Loading';
      $('#today-now-action').textContent = 'Checking today...';
      $('#today-now-why').textContent = 'Health OS is loading the current plan.';
      $('#today-now-cta').innerHTML = '';
      renderedNowFallbackGeneration = null;
    }
    function concealTodayPlan() {
      // Visually conceal (not clear) any previously rendered plan the instant
      // a refresh starts, so a stale prior-date plan can never stay visible
      // while the request is in flight. Unlike hideTodayPlan(), this keeps
      // the markup and renderedPlanSignature intact so an unchanged response
      // can restore visibility in renderTodayPlan() without rewriting the
      // aria-live region (avoiding a spurious screen-reader re-announcement).
      const el = $('#today-plan');
      if (!el) return;
      const disclosure = el.querySelector ? el.querySelector('.today-plan-secondary-disclosure') : null;
      if (disclosure) disclosure.removeAttribute('open');
      el.classList.add('hidden');
      el.setAttribute('hidden', '');
    }
    // >>> PLAN_ACTION_CTA_MARKUP
    function planFreshnessLabel(freshness) {
      const status = freshness && freshness.status;
      const signalDate = freshness && freshness.signal_date;
      const asOf = freshness && freshness.as_of;
      if (status === 'current') {
        // "current" means within the freshness window, not necessarily today —
        // e.g. a workout from yesterday still counts as current. Say so honestly.
        return (signalDate && asOf && signalDate !== asOf) ? `Current — from ${signalDate}` : 'Current — from today';
      }
      if (status === 'stale') return `Stale — last known ${signalDate ? signalDate : 'earlier'}`;
      return 'Unknown — not yet logged';
    }
    // Explicit allowlist of action ids that get a real, navigating CTA button.
    // Pure display data only (label text) — the actual route handlers live
    // with the delegated click listener below, so an unsupported/unknown id
    // simply renders no button at all instead of falling back to any guess.
    const PLAN_ACTION_CTA_LABELS = Object.freeze({
      nutrition_gap: 'Log food',
      nutrition_conflict_caution: 'Log food',
      training_gap: 'Choose workout',
      weight_data_caution: 'Log a re-weigh',
    });
    function nowActionCtaMarkup(actionId) {
      const ctaLabel = Object.hasOwn(PLAN_ACTION_CTA_LABELS, actionId) ? PLAN_ACTION_CTA_LABELS[actionId] : undefined;
      return ctaLabel
        ? `<button type="button" class="today-plan-cta" data-now-primary="true" data-plan-action="${escapeHtml(actionId)}">${escapeHtml(ctaLabel)}</button>`
        : '';
    }
    function renderNowCardFromPlan(item) {
      const action = item && item.action ? item.action : 'Day clear';
      const why = item && item.why ? item.why : 'No ranked action is available right now.';
      const freshness = (item && item.freshness) || {};
      renderedNowFallbackGeneration = null;
      $('#today-now-freshness').textContent = planFreshnessLabel(freshness);
      $('#today-now-action').textContent = action;
      $('#today-now-why').textContent = why;
      $('#today-now-cta').innerHTML = item ? nowActionCtaMarkup(item.id) : '';
    }
    function renderNowCardFallback(context) {
      renderedNowFallbackGeneration = authViewGeneration;
      $('#today-now-freshness').textContent = 'Start here';
      $('#today-now-action').textContent = 'Set today’s context';
      $('#today-now-why').textContent = 'Reviewing readiness lets Health OS rank the next action from today’s context.';
      $('#today-now-cta').innerHTML = '<button type="button" class="today-plan-cta" data-now-primary="true" data-now-fallback="readiness">Review check-in</button>';
    }
    function renderNowCardError() {
      renderedNowFallbackGeneration = null;
      $('#today-now-freshness').textContent = 'Plan unavailable';
      $('#today-now-action').textContent = "Couldn't load today's plan.";
      $('#today-now-why').textContent = 'Use the day-loop rows below while Health OS retries.';
      $('#today-now-cta').innerHTML = '';
    }
    function planActionMarkup(item) {
      const freshness = (item && item.freshness) || {};
      const confidence = (item && item.confidence) || {};
      const actionId = item && item.id;
      // Object.hasOwn guards against ids that collide with an inherited
      // Object.prototype member (constructor, toString, __proto__, …):
      // those must render no button, not an inherited/garbage value.
      const ctaLabel = Object.hasOwn(PLAN_ACTION_CTA_LABELS, actionId) ? PLAN_ACTION_CTA_LABELS[actionId] : undefined;
      const ctaMarkup = ctaLabel
        ? `<button type="button" class="today-plan-cta" data-plan-action="${escapeHtml(actionId)}">${escapeHtml(ctaLabel)}</button>`
        : '';
      return `<li class="today-plan-item">`
        + `<p class="today-plan-action">${escapeHtml(item && item.action || '')}</p>`
        + `<p class="today-plan-why">${escapeHtml(item && item.why || '')}</p>`
        + ctaMarkup
        + `<details class="today-plan-details"><summary>Why &amp; tradeoffs</summary>`
        + `<dl class="today-plan-meta">`
        + `<dt>Freshness</dt><dd>${escapeHtml(planFreshnessLabel(freshness))}</dd>`
        + `<dt>Confidence</dt><dd>${escapeHtml(confidence.level || 'unknown')} — ${escapeHtml(confidence.reason || '')}</dd>`
        + `<dt>Trade-off</dt><dd>${escapeHtml(item && item.tradeoff || '')}</dd>`
        + `<dt>Next check-in</dt><dd>${escapeHtml(item && item.next_feedback || '')}</dd>`
        + `</dl></details></li>`;
    }
    // <<< PLAN_ACTION_CTA_MARKUP
    function renderTodayPlan(actions) {
      const el = $('#today-plan');
      if (!el) return;
      // The server already caps at 4; slice defensively so a malformed
      // response can never overwhelm the phone screen.
      const list = Array.isArray(actions) ? actions.slice(0, 4) : [];
      if (!list.length) {
        todayPlanAdviceState = 'fallback';
        hideTodayPlan();
        renderNowCardFallback(pendingCoachContext);
        reconcileTodayAdvice();
        return;
      }
      const nowAction = list[0];
      const remaining = list.slice(1, 4);
      // The caller already validated this against the current auth
      // generation before reaching here; record it so a CTA tap can refuse
      // to act on a plan rendered under a since-superseded session.
      renderedPlanGeneration = authViewGeneration;
      const signature = JSON.stringify(list);
      if (signature === renderedPlanSignature) {
        // Same content already concealed for this refresh (or already on
        // screen): reveal it without rewriting the aria-live region, but
        // still restore 'shown' so a refresh that confirms nothing changed
        // doesn't leave the advice state machine stuck on 'pending'.
        el.removeAttribute('hidden');
        el.classList.remove('hidden');
        todayPlanAdviceState = 'shown';
        renderNowCardFromPlan(nowAction);
        return;
      }
      renderNowCardFromPlan(nowAction);
      if (remaining.length) {
        el.innerHTML = `<details class="today-plan-secondary-disclosure"><summary>Also today (${remaining.length})</summary><div class="today-plan-secondary-body"><ul class="today-plan-list">${remaining.map(planActionMarkup).join('')}</ul></div></details>`;
        el.removeAttribute('hidden');
        el.classList.remove('hidden');
      } else {
        el.innerHTML = '';
        el.setAttribute('hidden', '');
        el.classList.add('hidden');
      }
      renderedPlanSignature = signature;
      todayPlanAdviceState = 'shown';
      concealCoachNote();
    }
    async function loadTodayPlan(contextDate, generation = authViewGeneration) {
      if (logoutPending) return;
      // A new date/phase cycle must not fall back to a Coach candidate retained
      // from the previous cycle while the current Coach request is still in flight.
      pendingCoachContext = null;
      // Latest request wins. Auth changes invalidate in-flight private content.
      const requestId = ++planRequestId;
      todayPlanAdviceState = 'pending';
      clearNowCard();
      // Conceal (not clear) any previously rendered plan synchronously so a
      // stale date's advice can never be visible under "Today's plan" while
      // this request is in flight — e.g. across a midnight rollover or a
      // slow/hung refresh — while preserving its markup/signature so an
      // unchanged response can restore it without rewriting the aria-live
      // region.
      concealTodayPlan();
      concealCoachNote();
      try {
        const payload = await api(`/api/today/plan?date=${encodeURIComponent(contextDate)}`);
        if (logoutPending || requestId !== planRequestId || generation !== authViewGeneration) return;
        renderTodayPlan(payload && payload.actions);
      } catch (_) {
        if (logoutPending || requestId !== planRequestId || generation !== authViewGeneration) return;
        todayPlanAdviceState = 'fallback';
        hideTodayPlan();
        renderNowCardError();
        reconcileTodayAdvice();
      }
    }
    function refreshTodayPlanForVisibleToday() {
      if (logoutPending) return;
      if (document.visibilityState && document.visibilityState !== 'visible') return;
      if (appCard.classList.contains('hidden')) return;
      const overview = $('#overview-panel');
      if (!overview || overview.classList.contains('hidden')) return;
      loadTodayPlan(localDateYmd(), authViewGeneration);
    }
    function currentWorkoutDraftIsResumable() {
      let storage;
      try { storage = window.localStorage; } catch (_) { return false; }
      if (!storage) return false;
      return hasResumableWorkoutDraft(storage, workoutDraftKey);
    }
    function todayFoodDestination() {
      // An in-progress meal list owns its destination. Never silently replace
      // its custom date/meal just because the Today clock has moved on.
      const queued = !!(mealDraft.items.length && mealDraft.date && mealDraft.meal);
      return { date: queued ? mealDraft.date : localDateYmd(),
        meal: queued ? mealDraft.meal : defaultMealForNow(), queued };
    }
    function updateTodayActionLabels(date, meal) {
      const destination = todayFoodDestination();
      date ??= destination.date;
      meal ??= destination.meal;
      const mealWord = { Breakfast: 'breakfast', Lunch: 'lunch', Dinner: 'dinner', Snacks: 'snack' }[meal] || 'food';
      const foodTarget = $('#today-food-target');
      if (foodTarget) foodTarget.textContent = `${destination.queued ? 'Continue' : 'Log'} ${mealWord} · ${date}`;
      const resumable = currentWorkoutDraftIsResumable();
      const workoutAction = $('#today-workout-action-label');
      if (workoutAction) workoutAction.textContent = resumable ? 'Resume' : 'Open';
    }

    // >>> API_CLIENT
    // The request implementation lives in shared-primitives.js. app.js keeps
    // the `api` declaration every caller already uses, and stays the single
    // owner of the collaborators injected here: the live CSRF credential is
    // read back per request rather than captured, and the 401 teardown remains
    // this file's `expireSession`.
    const apiClient = createApiClient({
      fetch: (path, init) => fetch(path, init),
      sessionExpiry,
      getCsrfToken: () => csrfToken,
      onUnauthorized: path => { expireSession(path); },
      isOnline: () => typeof navigator === 'undefined' || navigator.onLine !== false,
    });
    async function api(path, options = {}) {
      return apiClient(path, options);
    }
    // <<< API_CLIENT

    async function loadStatus({ focusAfterRefresh = false, skipNutrition = false } = {}) {
      if (logoutPending) return;
      const requestId = ++statusRequestId;
      const contextDate = localDateYmd();
      const generation = authViewGeneration;
      const revealAfterHydration = appCard.classList.contains('hidden')
        || appCard.classList.contains('is-initial-hydrating');
      if (focusAfterRefresh) {
        beginTodayRetryFocus(requestId, generation, contextDate);
        renderTodayStatusLoading();
      }
      let authResponse;
      try {
        authResponse = await fetch('/api/auth/status', { credentials: 'same-origin' });
      } catch (err) {
        if (ownsTodayStatusRequest(requestId, generation, contextDate)) {
          if (!revealAfterHydration || !revealLoginAfterStatusFailure()) renderTodayStatusError();
          finishTodayRetryFocus(requestId, generation, contextDate, false);
        }
        return false;
      }
      if (!ownsTodayStatusRequest(requestId, generation, contextDate)) return;
      if (authResponse.status === 401) {
        // Cold start without a cookie stays silent; an expiry mid-session says so.
        if (!expireSession('/api/auth/status')) showLogin();
        return false;
      }
      if (!authResponse.ok) {
        if (!revealAfterHydration || !revealLoginAfterStatusFailure()) renderTodayStatusError();
        finishTodayRetryFocus(requestId, generation, contextDate, false);
        return false;
      }
      let auth;
      try {
        auth = await authResponse.json();
      } catch (err) {
        if (ownsTodayStatusRequest(requestId, generation, contextDate)) {
          if (!revealAfterHydration || !revealLoginAfterStatusFailure()) renderTodayStatusError();
          finishTodayRetryFocus(requestId, generation, contextDate, false);
        }
        return false;
      }
      if (!ownsTodayStatusRequest(requestId, generation, contextDate)) return;
      csrfToken = auth.csrf_token;
      // Refreshes keep the visible app interactive. On the first authenticated
      // reveal, hydrate the Today command center while it is still concealed so
      // independently resolving read models cannot make visible cards jump.
      if (revealAfterHydration) beginAppInitialHydration(auth.user.username, requestId, authViewGeneration);
      else showApp(auth.user.username);
      const readinessLoad = loadReadiness(authViewGeneration);
      const supportingLoads = [];
      if (!skipNutrition && !$('#nutrition-panel').classList.contains('hidden')) supportingLoads.push(loadNutritionDiary().catch(() => {}));
      updateTodayActionLabels();
      if (!focusAfterRefresh) renderTodayStatusLoading();
      let statusRefreshed = true;
      try {
        const data = await api(`/api/status?date=${encodeURIComponent(contextDate)}`);
        if (!ownsTodayStatusRequest(requestId, generation, contextDate)) return;
        renderStatus(data);
        renderTodayStatus(data);

        if (revealAfterHydration) {
          supportingLoads.push(
            loadCoachNote(contextDate, authViewGeneration),
            loadTodayPlan(contextDate, authViewGeneration),
            loadTodayWeeklyStrip(contextDate, authViewGeneration),
          );
        } else {
          loadCoachNote(contextDate, authViewGeneration);
          loadTodayPlan(contextDate, authViewGeneration);
          loadTodayWeeklyStrip(contextDate, authViewGeneration);
        }
        finishTodayRetryFocus(requestId, generation, contextDate, true);
      } catch (err) {
        statusRefreshed = false;
        if (!ownsTodayStatusRequest(requestId, generation, contextDate)) return;
        renderTodayStatusError();
        hideCoachNote();
        hideTodayPlan();
        clearTodayWeeklyStrip();
        finishTodayRetryFocus(requestId, generation, contextDate, false);
      }
      await Promise.allSettled(supportingLoads);
      if (revealAfterHydration) {
        await Promise.allSettled([readinessLoad, ...supportingLoads]);
        if (ownsTodayStatusRequest(requestId, generation, contextDate)) {
          finishAppInitialHydration();
          openBodyMetricEntryFromHash();
        }
      }
      return statusRefreshed;
    }

    function templateExercises(template) {
      return (template?.exercises || []).map(item => ({ name: item.name || item, sets: item.sets || 3 }));
    }

    function resetWorkoutTemplateLoadingGate() {
      if (workoutTemplateLoadStartWasDisabled === null) return;
      $('#start-workout').disabled = workoutTemplateLoadStartWasDisabled;
      workoutTemplateLoadStartWasDisabled = null;
    }

    async function loadWorkoutTemplates() {
      if (logoutPending) return;
      const requestId = ++workoutTemplatesRequestId;
      const generation = authViewGeneration;
      // Conceal stale chips while loading. An active workout still needs its
      // in-memory template snapshot for Finish/update-template comparisons.
      $('#template-strip').innerHTML = '';
      if (!workoutActive) {
        if (workoutTemplateLoadStartWasDisabled === null) {
          workoutTemplateLoadStartWasDisabled = $('#start-workout').disabled;
        }
        $('#start-workout').disabled = true;
      }
      const data = await api('/api/workout-templates');
      if (logoutPending || requestId !== workoutTemplatesRequestId || generation !== authViewGeneration) return;
      workoutTemplates = data.templates || [];
      renderTemplateChips();
      resetWorkoutTemplateLoadingGate();
      // Keep a live in-session workout untouched; otherwise offer an explicit
      // Resume/Discard prompt for a saved draft, and only fall back to a clean
      // first-template idle screen when there is nothing to resume.
      if (workoutActive) {
        /* active workout already rendered — do not rebuild or clobber it */
      } else if (maybePromptWorkoutResume()) {
        /* saved-draft prompt shown on the idle screen */
      } else if (!activeTemplateKey && workoutTemplates.length) {
        selectWorkoutTemplate(workoutTemplates[0].key);
      }
    }

    async function loadWorkoutTabData() {
      if (logoutPending) return;
      const requestId = ++workoutTabRequestId;
      const generation = authViewGeneration;
      renderTabState('#workout-tab-state', 'loading', 'Loading templates and history…');
      const [templates, history] = await Promise.allSettled([
        loadWorkoutTemplates(),
        loadHistory(),
        loadExerciseLibrary().catch(() => null),
      ]);
      if (logoutPending || requestId !== workoutTabRequestId || generation !== authViewGeneration) return;
      if (templates.status === 'rejected') setMessage('#workout-message', templates.reason.message, 'error');
      const historyUnavailable = history.status === 'rejected' && history.reason?.healthOsHistoryUnavailable !== false;
      if (historyUnavailable) setMessage('#workout-message', history.reason.message, 'error');
      if (templates.status === 'rejected' || historyUnavailable) {
        const message = templates.status === 'rejected' && historyUnavailable
          ? "Couldn't load workout templates or recent workout history."
          : templates.status === 'rejected'
            ? "Couldn't load workout templates."
            : "Couldn't load recent workout history.";
        renderTabState('#workout-tab-state', 'error', message, { retryId: 'workout-tab-retry', onRetry: () => loadWorkoutTabData() });
      } else {
        clearTabState('#workout-tab-state');
      }
    }

    function renderTemplateChips() {
      const strip = $('#template-strip');
      strip.innerHTML = workoutTemplates.map(template => `<button type="button" class="template-chip ${template.key === activeTemplateKey ? 'active' : ''}" data-template="${escapeHtml(template.key)}">${escapeHtml(template.title)}</button>`).join('');
      strip.querySelectorAll('.template-chip').forEach(button => button.addEventListener('click', () => selectWorkoutTemplate(button.dataset.template)));
    }

    function activeTemplate() {
      return workoutTemplates.find(template => template.key === activeTemplateKey) || null;
    }

    function selectWorkoutTemplate(templateKey) {
      if (historicalWorkoutSavePending()) return false;
      const template = workoutTemplates.find(item => item.key === templateKey) || workoutTemplates[0];
      if (!template) return;
      // Cold login resets the hidden form date after initial defaults run.
      // Never replace the date of a running or restored draft here.
      if (!workoutActive && !$('#workout-date').value) $('#workout-date').value = localDateYmd();
      activeTemplateKey = template.key;
      $('#workout-title').value = template.title;
      $('#active-workout-title').textContent = template.title;
      $('#workout-date-label').textContent = formatDateOnlyLocal($('#workout-date').value || today, { day: 'numeric', month: 'short', year: 'numeric' });
      templateBuilderExercises = templateExercises(template);
      dirtyForms.clear('template-editor');
      syncTemplateEditorText();
      renderTemplateBuilder();
      renderTemplateChips();
      if (!workoutActive) setMessage('#workout-message', `${template.title} selected. Tap Start workout when ready.`);
    }

    function applyWorkoutTemplate(templateKey) {
      if (historicalWorkoutSavePending()) return false;
      selectWorkoutTemplate(templateKey);
      const template = activeTemplate();
      if (!template) return;
      suggestedTargets = {};
      $('#sets').innerHTML = '';
      templateExercises(template).forEach(exercise => addExerciseGroup(exercise.name, exercise.sets || 3));
      updateWorkoutSummary();
      saveWorkoutDraft();
      refreshSuggestedTargets();
    }

    function syncTemplateEditorText() {
      $('#template-editor').value = templateBuilderExercises.map(exercise => `${exercise.name} x${exercise.sets || 3}`).join('\n');
    }

    function renderTemplateBuilder() {
      const builder = $('#template-builder');
      if (!builder) return;
      builder.innerHTML = templateBuilderExercises.length ? templateBuilderExercises.map((exercise, index) => `
        <article class="template-bubble" draggable="true" data-index="${index}">
          <button type="button" class="drag-handle" aria-label="Drag ${escapeHtml(exercise.name)}">☰</button>
          <div class="template-bubble-text"><strong>${escapeHtml(exercise.name)}</strong><span>${exercise.sets || 3} set${(exercise.sets || 3) === 1 ? '' : 's'}</span></div>
          <div class="template-reorder-controls" aria-label="Reorder exercise">
            <button type="button" data-template-action="move-up" aria-label="Move ${escapeHtml(exercise.name)} up">↑</button>
            <button type="button" data-template-action="move-down" aria-label="Move ${escapeHtml(exercise.name)} down">↓</button>
          </div>
          <button type="button" class="template-edit" data-template-action="rename" aria-label="Rename ${escapeHtml(exercise.name)}">Edit</button>
          <div class="template-set-stepper" aria-label="Template sets">
            <button type="button" data-template-action="sets-down" aria-label="Fewer sets">−</button>
            <span>${exercise.sets || 3}</span>
            <button type="button" data-template-action="sets-up" aria-label="More sets">+</button>
          </div>
          <button type="button" class="template-remove" data-template-action="remove" aria-label="Remove ${escapeHtml(exercise.name)}">×</button>
        </article>
      `).join('') : '<p class="template-empty muted">No exercises yet. Tap Add exercise to template.</p>';
      builder.querySelectorAll('.template-bubble').forEach(bubble => {
        bubble.addEventListener('dragstart', event => { draggedTemplateIndex = Number(bubble.dataset.index); bubble.classList.add('dragging'); event.dataTransfer.effectAllowed = 'move'; });
        bubble.addEventListener('dragend', () => { draggedTemplateIndex = null; bubble.classList.remove('dragging'); });
        bubble.addEventListener('dragover', event => { event.preventDefault(); bubble.classList.add('drag-over'); });
        bubble.addEventListener('dragleave', () => bubble.classList.remove('drag-over'));
        bubble.addEventListener('drop', event => {
          event.preventDefault();
          bubble.classList.remove('drag-over');
          const targetIndex = Number(bubble.dataset.index);
          if (draggedTemplateIndex == null || draggedTemplateIndex === targetIndex) return;
          const [moved] = templateBuilderExercises.splice(draggedTemplateIndex, 1);
          templateBuilderExercises.splice(targetIndex, 0, moved);
          dirtyForms.note('template-editor');
          syncTemplateEditorText();
          renderTemplateBuilder();
        });
        const handle = bubble.querySelector('.drag-handle');
        handle.addEventListener('pointerdown', event => {
          pointerDragIndex = Number(bubble.dataset.index);
          bubble.classList.add('dragging');
          handle.setPointerCapture?.(event.pointerId);
        });
        handle.addEventListener('pointerup', event => {
          const sourceIndex = pointerDragIndex;
          pointerDragIndex = null;
          bubble.classList.remove('dragging');
          const targetBubble = document.elementFromPoint(event.clientX, event.clientY)?.closest?.('.template-bubble');
          const targetIndex = Number(targetBubble?.dataset.index);
          if (!Number.isInteger(sourceIndex) || !Number.isInteger(targetIndex) || sourceIndex === targetIndex) return;
          const [moved] = templateBuilderExercises.splice(sourceIndex, 1);
          templateBuilderExercises.splice(targetIndex, 0, moved);
          dirtyForms.note('template-editor');
          syncTemplateEditorText();
          renderTemplateBuilder();
        });
        handle.addEventListener('pointercancel', () => { pointerDragIndex = null; bubble.classList.remove('dragging'); });
      });
    }

    function addTemplateExercise(name) {
      const cleanName = (name || '').trim();
      if (!cleanName) return;
      const existing = templateBuilderExercises.find(item => item.name.toLowerCase() === cleanName.toLowerCase());
      if (existing) {
        existing.sets = Math.min(12, (existing.sets || 3) + 1);
      } else {
        const libraryItem = exerciseLibrary.find(item => item.name.toLowerCase() === cleanName.toLowerCase());
        templateBuilderExercises.push({ name: cleanName, sets: libraryItem?.default_sets || 3 });
      }
      dirtyForms.note('template-editor');
      syncTemplateEditorText();
      renderTemplateBuilder();
      setMessage('#workout-message', `${cleanName} added to the template. Save edited template when ready.`);
    }

    function parseTemplateEditor() {
      const fromBuilder = templateBuilderExercises.map(item => ({ name: item.name.trim(), sets: Math.max(1, Math.min(12, Number(item.sets || 3))) })).filter(item => item.name);
      if (fromBuilder.length) return fromBuilder;
      return $('#template-editor').value.split('\n').map(line => line.trim()).filter(Boolean).map(line => {
        const match = line.match(/^(.*?)\s+x(\d+)$/i);
        return { name: (match ? match[1] : line).trim(), sets: match ? Math.max(1, Math.min(12, Number(match[2]))) : 3 };
      }).filter(item => item.name);
    }

    async function saveActiveTemplate() {
      const template = activeTemplate();
      if (!template) return;
      if (templateMutationPending) {
        setMessage('#workout-message', 'Wait for the current template change to finish before saving again.');
        return;
      }
      templateMutationPending = true;
      const wasDirty = dirtyForms.isDirty('template-editor');
      if (!wasDirty) dirtyForms.note('template-editor');
      const submittedFormRevision = dirtyForms.revision('template-editor');
      const submittedTemplates = workoutTemplates.map(item => item.key === template.key
        ? { ...item, exercises: parseTemplateEditor() }
        : item);
      try {
        const data = await api('/api/workout-templates', { method: 'PUT', body: JSON.stringify({ templates: submittedTemplates }) });
        workoutTemplates = data.templates || submittedTemplates;
        const savedCurrentRevision = dirtyForms.clearIfUnchanged('template-editor', submittedFormRevision);
        if (savedCurrentRevision) {
          selectWorkoutTemplate(template.key);
          if (!workoutActive) applyWorkoutTemplate(template.key);
        } else {
          renderTemplateChips();
        }
        await loadExerciseLibrary().catch(() => null);
        setMessage('#workout-message', savedCurrentRevision
          ? `${template.title} template saved as the new default.`
          : `${template.title} template saved. Newer edits remain unsaved.`);
      } catch (err) {
        if (!wasDirty) dirtyForms.clearIfUnchanged('template-editor', submittedFormRevision);
        throw err;
      } finally {
        templateMutationPending = false;
      }
    }

    function latestSetForExercise(exercise, index) {
      const libraryItem = exerciseLibrary.find(item => item.name.toLowerCase() === exercise.toLowerCase());
      return libraryItem?.latest_sets?.find(item => Number(item.set_index) === index) || libraryItem?.latest_sets?.[index - 1] || null;
    }

    function previousSetForExercise(exercise) {
      const rows = [...document.querySelectorAll('.set-row')].reverse();
      return rows.find(row => row.dataset.exercise.toLowerCase() === exercise.toLowerCase());
    }

    function roundWorkoutWeight(value, places = 3) {
      const number = Number(value);
      if (!Number.isFinite(number)) return null;
      const factor = 10 ** places;
      return Math.round((number + Number.EPSILON) * factor) / factor;
    }

    function formatWorkoutWeight(value) {
      const rounded = roundWorkoutWeight(value, workoutWeightUnit === 'lb' ? 1 : 3);
      return rounded == null ? '' : String(rounded);
    }

    function workoutWeightFromKg(value, unit = workoutWeightUnit) {
      if (value === null || value === undefined || String(value).trim() === '') return '';
      const kg = Number(value);
      if (!Number.isFinite(kg)) return '';
      const displayValue = unit === 'lb' ? kg * workoutLbPerKg : kg;
      const places = unit === 'lb' ? 1 : 3;
      const rounded = roundWorkoutWeight(displayValue, places);
      return rounded == null ? '' : String(rounded);
    }

    function workoutWeightToKg(value, unit = workoutWeightUnit) {
      if (value === null || value === undefined || String(value).trim() === '') return null;
      const displayValue = Number(value);
      if (!Number.isFinite(displayValue)) return null;
      return roundWorkoutWeight(unit === 'lb' ? displayValue / workoutLbPerKg : displayValue, 3);
    }

    function canonicalWorkoutWeightForInput(input, unit = workoutWeightUnit) {
      if (!input) return null;
      const display = String(input.value ?? '');
      if (input.dataset.weightDisplay === display && Object.hasOwn(input.dataset, 'weightKg')) {
        return numberOrNull(input.dataset.weightKg);
      }
      const weightKg = workoutWeightToKg(display, unit);
      input.dataset.weightKg = weightKg ?? '';
      input.dataset.weightDisplay = display;
      return weightKg;
    }

    function setWorkoutWeightInputFromKg(input, weightKg, unit = workoutWeightUnit) {
      if (!input) return;
      const normalizedKg = numberOrNull(weightKg);
      input.dataset.weightKg = normalizedKg ?? '';
      input.value = workoutWeightFromKg(normalizedKg, unit);
      input.dataset.weightDisplay = input.value;
    }

    function localizeWorkoutWeightText(text) {
      const value = String(text || '');
      if (workoutWeightUnit !== 'lb') return value;
      return value.replace(/(-?\d+(?:\.\d+)?)\s*kg\b/g, (_, kg) => `${workoutWeightFromKg(kg, 'lb')} lb`);
    }

    function syncWorkoutWeightUnitUi() {
      document.querySelectorAll('[data-workout-weight-unit]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.workoutWeightUnit === workoutWeightUnit));
      });
      document.querySelectorAll('.weight-unit-label').forEach(label => { label.textContent = workoutWeightUnit; });
      document.querySelectorAll('.set-weight').forEach(input => { input.setAttribute('aria-label', workoutWeightUnit); });
      document.querySelectorAll('.previous-value').forEach(button => {
        const weight = workoutWeightFromKg(button.dataset.weightKg);
        const reps = button.dataset.reps || '';
        button.textContent = weight || reps ? `${weight || 0} ${workoutWeightUnit} × ${reps || 0}` : '—';
        button.setAttribute('aria-label', weight || reps ? `Use previous ${weight || 0} ${workoutWeightUnit} for ${reps || 0} reps` : 'No previous set');
      });
      document.querySelectorAll('.exercise-block').forEach(renderSuggestedTargetInto);
      if (latestStatus) renderStatus(latestStatus);
      if (latestPostWorkoutReview) renderPostWorkoutReviewData(latestPostWorkoutReview);
      if ($('#exercise-picker-list')?.children.length) renderExercisePickerList();
      updateWorkoutSummary();
    }

    function setWorkoutWeightUnit(unit) {
      if (historicalWorkoutSavePending()) return false;
      if (unit !== 'kg' && unit !== 'lb') return false;
      const previousUnit = workoutWeightUnit;
      const inputs = [...document.querySelectorAll('.set-weight')];
      const canonicalWeights = inputs.map(input => canonicalWorkoutWeightForInput(input, previousUnit));
      workoutWeightUnit = unit;
      inputs.forEach((input, index) => setWorkoutWeightInputFromKg(input, canonicalWeights[index], unit));
      try { localStorage.setItem(workoutWeightUnitKey, unit); } catch (_) {}
      syncWorkoutWeightUnitUi();
      saveWorkoutDraft();
      return true;
    }

    function suggestedTargetLineHtml(target) {
      // Read-only "Suggested next" hint: it never renders an input or a control
      // that writes into a set, so it can inform without ever auto-filling.
      if (!target || target.available !== true) return '';
      const src = target.source || {};
      const dateText = typeof src.date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(src.date)
        ? formatDateOnlyLocal(src.date, { day: 'numeric', month: 'short' })
        : '';
      const count = Number(target.history_count) || 0;
      const sessions = `${count} compatible session${count === 1 ? '' : 's'}`;
      const provenance = dateText ? `Based on your top set from ${dateText} · ${sessions}` : `Based on ${sessions}`;
      return `<div class="suggested-next">`
        + `<span class="suggested-label">Suggested next</span>`
        + `<span class="suggested-body">`
        + `<strong class="suggested-target">${escapeHtml(localizeWorkoutWeightText(target.target_display || ''))}</strong>`
        + `<span class="suggested-rationale">${escapeHtml(localizeWorkoutWeightText(target.rationale || ''))} <span class="suggested-source">${escapeHtml(provenance)}</span></span>`
        + `</span></div>`;
    }

    function clearSuggestedTargets() {
      suggestedTargetsRequestId += 1;
      suggestedTargets = {};
      document.querySelectorAll('.suggested-next-slot').forEach(slot => { slot.innerHTML = ''; });
    }

    function renderSuggestedTargetInto(group) {
      if (!group) return;
      const head = group.querySelector('.exercise-head');
      if (!head) return;
      let slot = group.querySelector('.suggested-next-slot');
      if (!slot) {
        slot = document.createElement('div');
        slot.className = 'suggested-next-slot';
        slot.setAttribute('role', 'status');
        slot.setAttribute('aria-live', 'polite');
        slot.setAttribute('aria-atomic', 'true');
        head.insertAdjacentElement('afterend', slot);
      }
      const key = (group.dataset.exercise || '').trim().toLowerCase();
      const html = key && suggestedTargets[key] ? suggestedTargetLineHtml(suggestedTargets[key]) : '';
      // Do not repeatedly rewrite/announce an unchanged suggestion.
      if (slot.innerHTML !== html) slot.innerHTML = html;
    }

    async function refreshSuggestedTargets(generation = authViewGeneration) {
      // Fetch conservative, read-only top-set targets for the exercises now in
      // the active session. A non-blocking enhancement: any failure or a stale
      // response is dropped silently so it never delays or breaks the workout.
      const blocks = [...document.querySelectorAll('.exercise-block')];
      const names = [...new Set(blocks.map(block => (block.dataset.exercise || '').trim()).filter(Boolean))];
      if (!workoutActive || !names.length) { clearSuggestedTargets(); return; }
      const requestId = ++suggestedTargetsRequestId;
      const workoutDate = /^\d{4}-\d{2}-\d{2}$/.test($('#workout-date')?.value || '')
        ? $('#workout-date').value
        : localDateYmd();
      const query = names.map(name => `exercise=${encodeURIComponent(name)}`).join('&');
      let data;
      try {
        data = await api(`/api/workouts/targets?date=${encodeURIComponent(workoutDate)}&${query}`);
      } catch (error) {
        if (requestId !== suggestedTargetsRequestId || generation !== authViewGeneration) return;
        clearSuggestedTargets();
        // 401 teardown is the shared wrapper's job now; a duplicate showLogin()
        // here would overwrite the session-expiry explanation with a blank one.
        return;
      }
      if (requestId !== suggestedTargetsRequestId || generation !== authViewGeneration || !workoutActive) return;
      const map = {};
      (data.targets || []).forEach(target => {
        if (target && typeof target.exercise === 'string') map[target.exercise.toLowerCase()] = target;
      });
      suggestedTargets = map;
      document.querySelectorAll('.exercise-block').forEach(renderSuggestedTargetInto);
    }

    function addExerciseGroup(exercise, setCount = 3) {
      if (historicalWorkoutSavePending()) return;
      if (!exercise) return;
      const group = document.createElement('section');
      group.className = 'exercise-block';
      group.dataset.exercise = exercise;
      group.innerHTML = `
        <header class="exercise-head">
          <h3>${escapeHtml(exercise)}</h3>
          <div class="mini-actions"><button type="button" class="secondary compact rename-exercise">Edit</button><button type="button" class="secondary compact remove-exercise">Remove</button></div>
        </header>
        <div class="strong-table-head"><span>Set</span><span class="previous-column-label" aria-label="Previous"><span class="previous-label-wide" aria-hidden="true">Previous</span><span class="previous-label-compact" aria-hidden="true">Prev.</span></span><span class="weight-unit-label">${workoutWeightUnit}</span><span>Reps</span><span>✓</span><span></span></div>
        <div class="exercise-sets"></div>
        <button type="button" class="secondary add-set-wide">+ Add Set</button>
      `;
      group.querySelectorAll('.add-set-wide').forEach(button => button.addEventListener('click', () => addSetToGroup(group, exercise)));
      group.querySelector('.rename-exercise').addEventListener('click', () => renameExerciseEverywhere(exercise));
      group.querySelector('.remove-exercise').addEventListener('click', () => {
        if (historicalWorkoutSavePending()) return;
        group.remove();
        noteHistoricalWorkoutMutation();
        updateWorkoutSummary();
        saveWorkoutDraft();
      });
      $('#sets').appendChild(group);
      for (let i = 0; i < setCount; i += 1) addSetToGroup(group, exercise);
      renderSuggestedTargetInto(group);
    }

    function addSetToGroup(group, exercise, values = null) {
      if (historicalWorkoutSavePending()) return;
      const container = group.querySelector('.exercise-sets');
      const index = container.children.length + 1;
      const latest = latestSetForExercise(exercise, index);
      const previous = previousSetForExercise(exercise);
      const hasSuppliedWeight = values != null && Object.hasOwn(values, 'weight_kg');
      const previousWeightKg = hasSuppliedWeight ? values.weight_kg : latest?.weight_kg ?? canonicalWorkoutWeightForInput(previous?.querySelector('.set-weight'));
      const previousWeight = workoutWeightFromKg(previousWeightKg);
      const previousReps = values?.reps ?? latest?.reps ?? previous?.querySelector('.set-reps').value ?? '';
      const row = document.createElement('div');
      row.className = 'set-row strong-set-line';
      row.dataset.exercise = exercise;
      row.innerHTML = `
        <input class="set-exercise hidden" value="${escapeHtml(exercise)}" />
        <span class="set-index-pill" aria-label="Set ${index}">${index}</span>
        <input class="set-index hidden" value="${index}" />
        <button type="button" class="previous-value" data-weight-kg="${escapeHtml(previousWeightKg ?? '')}" data-reps="${escapeHtml(previousReps)}" aria-label="Use previous ${previousWeight || 0} ${workoutWeightUnit} for ${previousReps || 0} reps">${previousWeight || previousReps ? `${previousWeight || 0} ${workoutWeightUnit} × ${previousReps || 0}` : '—'}</button>
        <input class="set-weight workout-number" type="text" pattern="[0-9]*[.]?[0-9]*" value="${escapeHtml(previousWeight)}" inputmode="none" readonly aria-controls="workout-keypad" aria-label="${workoutWeightUnit}" />
        <input class="set-reps workout-number" type="text" pattern="[0-9]*" value="${escapeHtml(previousReps)}" inputmode="none" readonly aria-controls="workout-keypad" aria-label="Reps" />
        <button type="button" class="done-set" aria-label="Complete set">✓</button>
        <button type="button" class="remove-set" aria-label="Remove set">−</button>
        <input class="set-rpe hidden" value="${escapeHtml(values?.rpe ?? '')}" />
        <input class="set-notes hidden" value="${escapeHtml(values?.notes ?? '')}" />
      `;
      setWorkoutWeightInputFromKg(row.querySelector('.set-weight'), previousWeightKg);
      if (values?.done) row.classList.add('set-done');
      row.querySelector('.done-set').addEventListener('click', () => {
        if (historicalWorkoutSavePending()) return;
        row.classList.toggle('set-done');
        noteHistoricalWorkoutMutation();
        startRestTimer(120);
        updateWorkoutSummary();
        saveWorkoutDraft();
      });
      row.querySelector('.previous-value').addEventListener('click', () => {
        if (historicalWorkoutSavePending()) return;
        const prev = row.querySelector('.previous-value');
        if (!prev.dataset.weightKg && !prev.dataset.reps) return;
        setWorkoutWeightInputFromKg(row.querySelector('.set-weight'), prev.dataset.weightKg);
        row.querySelector('.set-reps').value = prev.dataset.reps || '';
        noteHistoricalWorkoutMutation();
        updateWorkoutSummary();
        saveWorkoutDraft();
      });
      row.querySelector('.remove-set').addEventListener('click', () => {
        if (historicalWorkoutSavePending()) return;
        row.remove();
        noteHistoricalWorkoutMutation();
        renumberSets(group);
        updateWorkoutSummary();
        saveWorkoutDraft();
      });
      row.querySelectorAll('input').forEach(input => input.addEventListener('input', () => { if (input.classList.contains('set-weight')) canonicalWorkoutWeightForInput(input); noteHistoricalWorkoutMutation(); updateWorkoutSummary(); saveWorkoutDraft(); }));
      row.querySelectorAll('.workout-number').forEach(input => {
        input.addEventListener('focus', () => showWorkoutKeypad(input));
        input.addEventListener('click', () => selectWorkoutInput(input));
      });
      container.appendChild(row);
      updateWorkoutSummary();
      saveWorkoutDraft();
    }

    function addExercise(name = '') {
      if (historicalWorkoutSavePending()) return;
      const exercise = (name || $('#exercise-name').value).trim();
      if (!exercise) return;
      const libraryItem = exerciseLibrary.find(item => item.name.toLowerCase() === exercise.toLowerCase());
      addExerciseGroup(exercise, libraryItem?.default_sets || 3);
      $('#exercise-name').value = '';
      renderExerciseSuggestions();
      updateWorkoutSummary();
      saveWorkoutDraft();
      refreshSuggestedTargets();
    }

    function workoutSets() {
      return [...document.querySelectorAll('.set-row')].map(row => ({
        exercise: row.querySelector('.set-exercise').value.trim(),
        set_index: Number(row.querySelector('.set-index').value),
        reps: Number(row.querySelector('.set-reps').value || 0),
        weight_kg: canonicalWorkoutWeightForInput(row.querySelector('.set-weight')),
        rpe: row.querySelector('.set-rpe').value === '' ? null : Number(row.querySelector('.set-rpe').value),
        notes: row.querySelector('.set-notes').value,
        done: row.classList.contains('set-done'),
      })).filter(item => item.exercise);
    }

    function workoutSummaryHtml() {
      const sets = workoutSets();
      const totalSets = sets.length;
      const doneSets = sets.filter(item => item.done).length;
      const volume = Math.round(sets.reduce((sum, item) => sum + (Number(item.weight_kg || 0) * Number(item.reps || 0)), 0));
      const exercises = [...new Set(sets.map(item => item.exercise))];
      const exerciseList = exercises.map(escapeHtml).join(' · ');
      return `<div class="summary-grid"><article><span>Exercises</span><strong>${exercises.length}</strong></article><article><span>Sets</span><strong>${doneSets}/${totalSets}</strong></article><article><span>Volume</span><strong>${workoutWeightFromKg(volume)} ${workoutWeightUnit}</strong></article></div><p class="muted">${exerciseList || 'Add exercises to build the session.'}</p>`;
    }

    function updateWorkoutSummary() {
      const el = $('#workout-summary');
      if (!el) return;
      el.innerHTML = `<h3>Workout summary</h3>${workoutSummaryHtml()}`;
    }

    function renumberSets(group) {
      group.querySelectorAll('.set-row').forEach((row, index) => { row.querySelector('.set-index').value = index + 1; row.querySelector('.set-index-pill').textContent = index + 1; });
    }

    let workoutInputFullySelected = false;

    function selectWorkoutInput(input) {
      if (historicalWorkoutSavePending()) return;
      if (!input) return;
      input.select();
      input.setSelectionRange?.(0, input.value.length);
      workoutInputFullySelected = true;
    }

    function showWorkoutKeypad(input) {
      if (historicalWorkoutSavePending()) return;
      activeWorkoutInput = input;
      $('#workout-keypad')?.classList.remove('hidden');
      document.body.classList.add('keypad-open');
      setTimeout(() => input.scrollIntoView({ behavior: 'smooth', block: 'center' }), 40);
      selectWorkoutInput(input);
    }

    // >>> WORKOUT_VIEWPORT_LIFECYCLE_HELPERS
    function dismissWorkoutKeypad() {
      $('#workout-keypad')?.classList.add('hidden');
      document.body.classList.remove('keypad-open');
      activeWorkoutInput?.blur?.();
      activeWorkoutInput = null;
      workoutInputFullySelected = false;
    }
    // <<< WORKOUT_VIEWPORT_LIFECYCLE_HELPERS

    function hideWorkoutKeypadIfOutside(event) {
      if (!activeWorkoutInput) return;
      if (event.target.closest?.('.workout-keypad') || event.target === activeWorkoutInput) return;
      if (event.target.closest?.('.workout-number')) return;
      dismissWorkoutKeypad();
    }

    // >>> WORKOUT_FOCUS_HELPERS
    function isFocusableVisible(element) {
      return !!(element && typeof element.focus === 'function' && !element.disabled && !element.closest?.('.hidden'));
    }
    function workoutFocusTargetSelector() {
      if (isFocusableVisible($('#start-workout'))) return '#start-workout';
      // A saved-draft idle screen offers Resume before any active-workout control.
      if (isFocusableVisible($('#resume-workout'))) return '#resume-workout';
      return ['#finish-workout', '#open-workout-exercise-picker', '.done-set', '.set-weight']
        .find(selector => isFocusableVisible(document.querySelector(selector))) || null;
    }
    function focusWorkoutEntryPoint() {
      document.querySelector('.strong-workout-card')?.scrollIntoView({ block: 'start' });
      const selector = workoutFocusTargetSelector();
      if (selector) document.querySelector(selector)?.focus();
      return selector;
    }
    // <<< WORKOUT_FOCUS_HELPERS

    function setWorkoutInputValue(input, value) {
      if (!input) return;
      const cleaned = input.classList.contains('set-reps')
        ? String(value).replace(/\D/g, '')
        : String(value).replace(/[^0-9.]/g, '').replace(/(\..*)\./g, '$1');
      input.value = cleaned;
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }

    function keypadStep(input, direction) {
      const current = Number(input.value || 0);
      const step = input.classList.contains('set-reps') ? 1 : 2.5;
      const next = Math.max(0, current + (direction * step));
      setWorkoutInputValue(input, input.classList.contains('set-reps') ? String(Math.round(next)) : String(Number(next.toFixed(1))));
      selectWorkoutInput(input);
    }

    function focusNextWorkoutInput() {
      const inputs = [...document.querySelectorAll('.workout-number')];
      const index = inputs.indexOf(activeWorkoutInput);
      const next = inputs[index + 1] || inputs[0];
      next?.focus();
    }

    function handleWorkoutKeypad(key) {
      if (historicalWorkoutSavePending()) return;
      if (!activeWorkoutInput) return;
      if (key === 'next') { focusNextWorkoutInput(); return; }
      if (key === 'plus') { keypadStep(activeWorkoutInput, 1); return; }
      if (key === 'minus') { keypadStep(activeWorkoutInput, -1); return; }
      // A fully selected prefilled value behaves like a real input: the first
      // key replaces it instead of appending, matching the visible selection.
      const replacing = workoutInputFullySelected;
      const base = replacing ? '' : activeWorkoutInput.value;
      if (key === 'backspace') {
        setWorkoutInputValue(activeWorkoutInput, replacing ? '' : base.slice(0, -1));
        workoutInputFullySelected = false;
        return;
      }
      if (key === '.' && activeWorkoutInput.classList.contains('set-reps')) return;
      if (key === '.' && base.includes('.')) return;
      // Replacing straight to "." would leave a bare, not-a-number-looking
      // transient; "0." is the same valid entry point without that glitch.
      const nextValue = key === '.' && base === '' ? '0.' : `${base}${key}`;
      setWorkoutInputValue(activeWorkoutInput, nextValue);
      workoutInputFullySelected = false;
    }

    function updateExerciseNameInDom(oldName, newName) {
      document.querySelectorAll('.exercise-block').forEach(group => {
        if (group.dataset.exercise.toLowerCase() !== oldName.toLowerCase()) return;
        group.dataset.exercise = newName;
        group.querySelector('h3').textContent = newName;
        group.querySelectorAll('.set-row').forEach(row => {
          row.dataset.exercise = newName;
          row.querySelector('.set-exercise').value = newName;
        });
        const addButton = group.querySelector('.add-set-wide');
        addButton.replaceWith(addButton.cloneNode(true));
        group.querySelector('.add-set-wide').addEventListener('click', () => addSetToGroup(group, newName));
        const renameButton = group.querySelector('.rename-exercise');
        renameButton.replaceWith(renameButton.cloneNode(true));
        group.querySelector('.rename-exercise').addEventListener('click', () => renameExerciseEverywhere(newName));
      });
    }

    async function renameExerciseEverywhere(oldName) {
      if (historicalWorkoutSavePending()) return;
      if (templateMutationPending) {
        setMessage('#workout-message', 'Wait for the current template change to finish before renaming.');
        return;
      }
      const newName = window.prompt('Edit exercise name', oldName)?.trim();
      if (!newName || newName === oldName) return;
      // Serialize template writes: this endpoint is not revisioned, so allowing
      // overlapping renames would let response order diverge from user intent.
      templateMutationPending = true;
      clearSuggestedTargets();
      const hadUnsavedTemplate = dirtyForms.isDirty('template-editor');
      dirtyForms.note('template-editor');
      const submittedFormRevision = dirtyForms.revision('template-editor');
      try {
        const data = await api('/api/exercises/rename', { method: 'PUT', body: JSON.stringify({ old_name: oldName, new_name: newName }) });
        workoutTemplates = data.templates || workoutTemplates;
        exerciseLibrary = exerciseLibrary.map(item => item.name.toLowerCase() === oldName.toLowerCase() ? { ...item, name: newName } : item);
        templateBuilderExercises = templateBuilderExercises.map(item => item.name.toLowerCase() === oldName.toLowerCase() ? { ...item, name: newName } : item);
        updateExerciseNameInDom(oldName, newName);
        syncTemplateEditorText();
        renderTemplateBuilder();
        renderTemplateChips();
        renderExercisePickerList();
        saveWorkoutDraft();
        if (!hadUnsavedTemplate) dirtyForms.clearIfUnchanged('template-editor', submittedFormRevision);
        setMessage('#workout-message', `Renamed ${oldName} to ${newName}.`);
        await loadExerciseLibrary().catch(() => null);
        refreshSuggestedTargets();
      } catch (err) {
        if (!hadUnsavedTemplate) dirtyForms.clearIfUnchanged('template-editor', submittedFormRevision);
        throw err;
      } finally {
        templateMutationPending = false;
      }
    }

    async function loadExerciseLibrary() {
      const data = await api('/api/exercises');
      exerciseLibrary = data.exercises || [];
      $('#exercise-library-list').innerHTML = exerciseLibrary.map(item => `<option value="${escapeHtml(item.name)}"></option>`).join('');
      renderExerciseSuggestions();
    }

    function renderExerciseSuggestions() {
      const el = $('#exercise-suggestions');
      if (!el) return;
      const query = $('#exercise-name').value.trim().toLowerCase();
      const matches = exerciseLibrary.filter(item => !query || item.name.toLowerCase().includes(query)).slice(0, 8);
      el.innerHTML = matches.map(item => `<button type="button" class="quick-exercise" data-exercise="${escapeHtml(item.name)}">${escapeHtml(item.name)}${item.latest_weight_kg != null || item.latest_reps != null ? ` <span>${item.latest_weight_kg ?? 0}kg × ${item.latest_reps ?? 0}</span>` : ''}</button>`).join('');
      el.querySelectorAll('.quick-exercise').forEach(button => button.addEventListener('click', () => addExercise(button.dataset.exercise)));
    }

    function openExercisePicker(mode = 'workout', invoker = document.activeElement) {
      if (mode === 'workout' && historicalWorkoutSavePending()) return false;
      if (mode !== 'workout' && mode !== 'template') return false;
      const modal = $('#exercise-picker-modal');
      const draft = exercisePickerDrafts[mode];
      exercisePickerMode = mode;
      exercisePickerInvokers[mode] = invoker && typeof invoker.focus === 'function' ? invoker : exercisePickerInvokers[mode];
      selectedExerciseName = '';
      $('#exercise-picker-title').textContent = mode === 'template' ? 'Add to Template' : 'Add Exercise';
      $('#confirm-exercise-picker').disabled = true;
      $('#confirm-exercise-picker').classList.add('muted-action');
      $('#exercise-picker-search').value = '';
      $('#body-part-filter').textContent = pickerBodyPart;
      $('#category-filter').textContent = pickerCategory;
      $('#sort-exercises').textContent = pickerSort === 'name' ? 'A→Z' : 'Recent';
      $('#new-exercise-name').value = draft.name;
      $('#new-exercise-name').removeAttribute('aria-invalid');
      $('#new-exercise-name-error').textContent = '';
      $('#new-exercise-form').classList.toggle('hidden', !draft.visible);
      renderExercisePickerList();
      setExercisePickerBackgroundInert();
      modal.classList.remove('hidden');
      const openGeneration = ++exercisePickerGeneration;
      const authGeneration = authViewGeneration;
      setTimeout(() => {
        if (openGeneration !== exercisePickerGeneration || authGeneration !== authViewGeneration
            || logoutPending || modal.classList.contains('hidden')) return;
        $('#exercise-picker-search').focus();
      }, 80);
      return true;
    }

    function setExercisePickerBackgroundInert() {
      if (exercisePickerInertedElements.length) return;
      const modal = $('#exercise-picker-modal');
      const candidates = [...appCard.children, document.querySelector('.tab-nav')]
        .filter((element, index, all) => element && element !== modal && all.indexOf(element) === index);
      exercisePickerInertedElements = candidates.filter(element => !element.hasAttribute('inert'));
      exercisePickerInertedElements.forEach(element => element.setAttribute('inert', ''));
      document.body.classList.add('exercise-picker-open');
    }

    function clearExercisePickerBackgroundInert() {
      exercisePickerInertedElements.forEach(element => element.removeAttribute('inert'));
      exercisePickerInertedElements = [];
      document.body.classList.remove('exercise-picker-open');
    }

    function exercisePickerFocusableElements() {
      const modal = $('#exercise-picker-modal');
      if (!modal || modal.classList.contains('hidden')) return [];
      return [...modal.querySelectorAll('button, input, select, textarea, [href], [tabindex]')]
        .filter(element => !element.disabled && element.getAttribute('tabindex') !== '-1'
          && !element.hidden && !element.closest('.hidden') && !element.closest('[hidden]')
          && !element.closest('[inert]')
          && (typeof getComputedStyle !== 'function'
            || (getComputedStyle(element).display !== 'none' && getComputedStyle(element).visibility !== 'hidden')));
    }

    function trapExercisePickerFocus(event) {
      const modal = $('#exercise-picker-modal');
      if (!modal || modal.classList.contains('hidden')) return false;
      if (event.key === 'Escape') {
        event.preventDefault();
        closeExercisePicker();
        return true;
      }
      if (event.key !== 'Tab') return false;
      const focusable = exercisePickerFocusableElements();
      event.preventDefault();
      if (!focusable.length) { modal.focus(); return true; }
      const current = focusable.indexOf(document.activeElement);
      const next = event.shiftKey
        ? (current <= 0 ? focusable.length - 1 : current - 1)
        : (current < 0 || current === focusable.length - 1 ? 0 : current + 1);
      focusable[next].focus();
      return true;
    }

    function focusExercisePickerFallback(mode) {
      const primary = mode === 'template' ? '#open-template-exercise-picker' : '#open-workout-exercise-picker';
      const candidates = [exercisePickerInvokers[mode], $(primary), $('.tab-button[data-target="workouts-panel"]')];
      const target = candidates.find(element => element && typeof element.focus === 'function'
        && document.body.contains(element) && !element.disabled && !element.closest('.hidden') && !element.closest('[inert]'));
      target?.focus();
    }

    function clearExercisePickerDraft(mode = null) {
      const modes = mode ? [mode] : ['workout', 'template'];
      modes.forEach(key => { exercisePickerDrafts[key] = { name: '', visible: false }; });
      if (!mode || mode === exercisePickerMode) {
        $('#new-exercise-name').value = '';
        $('#new-exercise-form').classList.add('hidden');
      }
      dirtyForms.clear('new-exercise-form');
    }

    function closeExercisePicker({ restoreFocus = true, clearDraft = false, authTeardown = false } = {}) {
      const modal = $('#exercise-picker-modal');
      const mode = exercisePickerMode;
      if (!clearDraft && !authTeardown) {
        exercisePickerDrafts[mode] = {
          name: $('#new-exercise-name').value,
          visible: !$('#new-exercise-form').classList.contains('hidden'),
        };
      } else {
        clearExercisePickerDraft(authTeardown ? null : mode);
      }
      exercisePickerGeneration += 1;
      modal.classList.add('hidden');
      $('#new-exercise-name').removeAttribute('aria-invalid');
      $('#new-exercise-name-error').textContent = '';
      clearExercisePickerBackgroundInert();
      if (restoreFocus && !authTeardown) focusExercisePickerFallback(mode);
      return true;
    }

    function selectPickerExercise(name) {
      selectedExerciseName = name;
      $('#confirm-exercise-picker').disabled = false;
      $('#confirm-exercise-picker').classList.remove('muted-action');
      renderExercisePickerList();
    }

    function confirmPickerExercise(name = selectedExerciseName) {
      const modal = $('#exercise-picker-modal');
      if (modal.classList.contains('hidden')) return false;
      if (exercisePickerMode === 'workout' && historicalWorkoutSavePending()) return false;
      const cleanName = (name || '').trim();
      if (!cleanName) {
        if (!$('#new-exercise-form').classList.contains('hidden')) {
          $('#new-exercise-name').setAttribute('aria-invalid', 'true');
          $('#new-exercise-name-error').textContent = 'Enter an exercise name.';
          $('#new-exercise-name').focus();
        }
        return false;
      }
      if (exercisePickerMode === 'template') addTemplateExercise(cleanName);
      else addExercise(cleanName);
      // The transient name is now represented in the protected workout/template
      // draft, so this helper form no longer contains unique unsaved work.
      dirtyForms.clear('new-exercise-form');
      closeExercisePicker({ clearDraft: true });
      return true;
    }

    function exerciseBodyPart(name) {
      const value = name.toLowerCase();
      if (/bench|press|fly|crossover|chest|pec/.test(value)) return 'Chest';
      if (/row|pulldown|pull-up|deadlift|lat|back/.test(value)) return 'Back';
      if (/curl|triceps|pressdown|extension|hammer/.test(value)) return 'Arms';
      if (/squat|leg|lunge|calf|hamstring|quad/.test(value)) return 'Legs';
      if (/shoulder|lateral|raise|rear delt/.test(value)) return 'Shoulders';
      if (/crunch|plank|abs|core/.test(value)) return 'Core';
      return 'Other';
    }

    function exerciseCategory(name) {
      const value = name.toLowerCase();
      if (/barbell/.test(value)) return 'Barbell';
      if (/dumbbell|\bdb\b/.test(value)) return 'Dumbbell';
      if (/cable|pulldown|pressdown|crossover/.test(value)) return 'Cable';
      if (/machine|smith/.test(value)) return 'Machine';
      if (/bodyweight|pull-up|push-up|dip|plank/.test(value)) return 'Bodyweight';
      return 'Other';
    }

    function cyclePickerFilter(kind) {
      const options = kind === 'body' ? bodyPartOptions : categoryOptions;
      const current = kind === 'body' ? pickerBodyPart : pickerCategory;
      const next = options[(options.indexOf(current) + 1) % options.length];
      if (kind === 'body') {
        pickerBodyPart = next;
        $('#body-part-filter').textContent = next;
      } else {
        pickerCategory = next;
        $('#category-filter').textContent = next;
      }
      renderExercisePickerList();
    }

    function togglePickerSort() {
      pickerSort = pickerSort === 'name' ? 'recent' : 'name';
      $('#sort-exercises').textContent = pickerSort === 'name' ? 'A→Z' : 'Recent';
      renderExercisePickerList();
    }

    function renderExercisePickerList() {
      const list = $('#exercise-picker-list');
      const query = $('#exercise-picker-search').value.trim().toLowerCase();
      const source = exerciseLibrary.length ? exerciseLibrary : templateBuilderExercises.map(item => ({ name: item.name, default_sets: item.sets }));
      const known = new Map();
      [...source, ...templateBuilderExercises.map(item => ({ name: item.name, default_sets: item.sets }))].forEach(item => {
        if (item?.name && !known.has(item.name.toLowerCase())) known.set(item.name.toLowerCase(), item);
      });
      const matches = [...known.values()]
        .filter(item => !query || item.name.toLowerCase().includes(query))
        .filter(item => pickerBodyPart === 'Any Body Part' || exerciseBodyPart(item.name) === pickerBodyPart)
        .filter(item => pickerCategory === 'Any Category' || exerciseCategory(item.name) === pickerCategory)
        .sort((a, b) => pickerSort === 'recent'
          ? String(b.latest_date || '').localeCompare(String(a.latest_date || '')) || a.name.localeCompare(b.name)
          : a.name.localeCompare(b.name))
        .slice(0, 80);
      let currentLetter = '';
      list.innerHTML = matches.length ? matches.map(item => {
        const letter = item.name[0]?.toUpperCase() || '#';
        const heading = letter !== currentLetter ? `<div class="picker-letter">${escapeHtml(letter)}</div>` : '';
        currentLetter = letter;
        const selected = selectedExerciseName.toLowerCase() === item.name.toLowerCase();
        const meta = item.latest_weight_kg != null || item.latest_reps != null ? `${workoutWeightFromKg(item.latest_weight_kg ?? 0)} ${workoutWeightUnit} × ${item.latest_reps ?? 0}` : `${item.default_sets || 3} sets`;
        return `${heading}<button type="button" class="exercise-picker-row ${selected ? 'selected' : ''}" data-exercise="${escapeHtml(item.name)}"><span class="exercise-thumb">${escapeHtml(item.name.slice(0, 1).toUpperCase())}</span><span class="exercise-info"><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(meta)}</small></span><span class="exercise-row-action">${selected ? '✓' : '+'}</span></button>`;
      }).join('') : `<div class="picker-empty"><p>No matching exercise.</p><button type="button" class="secondary" data-create-from-query="${escapeHtml($('#exercise-picker-search').value.trim())}">Create “${escapeHtml($('#exercise-picker-search').value.trim() || 'new exercise')}”</button></div>`;
      list.querySelectorAll('.exercise-picker-row').forEach(row => row.addEventListener('click', () => selectPickerExercise(row.dataset.exercise)));
      list.querySelectorAll('[data-create-from-query]').forEach(button => button.addEventListener('click', () => {
        const name = button.dataset.createFromQuery || $('#exercise-picker-search').value.trim();
        if (name) confirmPickerExercise(name);
      }));
    }

    function syncWorkoutEditorMode() {
      const editing = workoutActive && historicalWorkoutEdit;
      const mode = $('#workout-editor-mode');
      mode.textContent = editing
        ? `Editing completed workout from ${formatDateOnlyLocal($('#workout-date').value, { day: 'numeric', month: 'short', year: 'numeric' })}`
        : '';
      mode.classList.toggle('hidden', !editing);
      $('#save-workout').textContent = editing ? 'Save changes' : 'Save current workout';
      $('#cancel-workout').textContent = editing ? 'Cancel edit' : 'Cancel Workout';
      document.querySelector('.strong-topbar').classList.toggle('hidden', !workoutActive || editing);
    }

    function workoutEditSaveKey() {
      const raw = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
      return `workout-edit-${raw}`.replace(/[^A-Za-z0-9._~-]/g, '-').slice(0, 200);
    }

    function historicalWorkoutSavePending() {
      return Boolean(workoutSaveOperation?.historicalWorkoutEdit);
    }

    function noteHistoricalWorkoutMutation() {
      if (!historicalWorkoutEdit || !historicalWorkoutRetryBody) return;
      historicalWorkoutSaveKey = workoutEditSaveKey();
      historicalWorkoutRetryBody = null;
    }

    function syncWorkoutSavePending() {
      const pending = Boolean(workoutSaveOperation);
      const historicalPending = historicalWorkoutSavePending();
      const form = $('#workout-form');
      if (pending) form?.setAttribute('aria-busy', 'true');
      else form?.removeAttribute('aria-busy');
      form?.toggleAttribute('inert', pending);
      $('#workouts-panel')?.toggleAttribute('inert', historicalPending);
      if (historicalPending) dismissWorkoutKeypad();
      ['#save-workout', '#cancel-workout', '#cancel-workout-top', '#finish-workout'].forEach(selector => {
        const control = $(selector);
        if (control) control.disabled = pending;
      });
    }

    function beginWorkoutSaveOperation() {
      if (workoutSaveOperation) return null;
      const operation = {
        id: ++workoutSaveSequence,
        editingWorkoutId,
        historicalWorkoutEdit,
        authViewGeneration,
      };
      workoutSaveOperation = operation;
      syncWorkoutSavePending();
      return operation;
    }

    function ownsWorkoutSaveOperation(operation) {
      return workoutSaveOperation === operation
        && operation.editingWorkoutId === editingWorkoutId
        && operation.historicalWorkoutEdit === historicalWorkoutEdit
        && operation.authViewGeneration === authViewGeneration;
    }

    function endWorkoutSaveOperation(operation) {
      if (workoutSaveOperation !== operation) return;
      workoutSaveOperation = null;
      syncWorkoutSavePending();
    }

    function invalidateWorkoutSaveOperation() {
      workoutSaveSequence += 1;
      workoutSaveOperation = null;
      syncWorkoutSavePending();
    }

    function beginWorkoutEditLoad(workoutId) {
      const operation = {
        id: ++workoutEditLoadSequence,
        workoutId: String(workoutId),
        authViewGeneration,
      };
      workoutEditLoadOperation = operation;
      return operation;
    }

    function ownsWorkoutEditLoad(operation) {
      return workoutEditLoadOperation === operation
        && operation.id === workoutEditLoadSequence
        && operation.authViewGeneration === authViewGeneration
        && !logoutPending
        && !workoutActive
        && !currentWorkoutDraftIsResumable();
    }

    function invalidateWorkoutEditLoad() {
      workoutEditLoadSequence += 1;
      workoutEditLoadOperation = null;
    }

    function setWorkoutActive(active, resetStart = true) {
      invalidateWorkoutEditLoad();
      workoutActive = active;
      if (!active) clearSuggestedTargets();
      // A freshly started or resumed session invalidates the previous finish's
      // review, so hide it until the next Finish computes a new one.
      if (active) {
        latestPostWorkoutReview = null;
        $('#post-workout-review')?.classList.add('hidden');
      }
      // State honesty: the elapsed timer, rest pill, Finish, and Cancel live in
      // .strong-topbar and only make sense once a workout is actually running.
      $('#workout-form').classList.toggle('hidden', !active);
      $('#workout-start-panel').classList.toggle('hidden', active);
      if (!active) { document.querySelector('.rest-pill').classList.add('hidden'); restEndTime = null; restSecondsRemaining = 0; clearInterval(restTimerId); }
      $('#finish-workout').disabled = !active;
      if (active && resetStart) workoutStartTime = Date.now();
      if (!active) workoutStartTime = null;
      syncWorkoutEditorMode();
      updateElapsed();
    }

    function serializeWorkoutDraft() {
      return {
        active: workoutActive,
        startTime: workoutStartTime,
        activeTemplateKey,
        editingWorkoutId,
        editingWorkoutRevision,
        historicalWorkoutEdit,
        historicalWorkoutSaveKey,
        historicalWorkoutRetryBody,
        date: $('#workout-date').value,
        title: $('#workout-title').value,
        notes: $('#workout-notes').value,
        sets: workoutSets(),
        restEndTime,
      };
    }

    function saveWorkoutDraft() {
      if (!workoutActive) return false;
      try {
        const raw = localStorage.getItem(workoutDraftKey);
        const existing = raw ? JSON.parse(raw) : null;
        if (raw && (!existing || existing.active !== true || !Array.isArray(existing.sets))) return false;
        localStorage.setItem(workoutDraftKey, JSON.stringify({
          ...serializeWorkoutDraft(),
          ...(existing?.newWorkoutPost ? { newWorkoutPost: existing.newWorkoutPost } : {}),
        }));
        return true;
      } catch (_) { return false; }
    }
    const uncertainWorkoutText = 'This workout may have been saved. Do not submit or discard it again. Check workout history (read only); a missing match does not authorize another save. Your draft remains on this device.';
    let newWorkoutPostMemoryLock = false;
    function showUncertainWorkout() {
      $('#workout-check-history').classList.remove('hidden');
      setMessage('#workout-message', uncertainWorkoutText, 'error');
    }
    function storedNewWorkoutPost() {
      // Unknown storage state is a lock, never permission to create again.
      if (newWorkoutPostMemoryLock) return { unknown: true };
      try {
        const raw = localStorage.getItem(workoutDraftKey);
        const draft = raw && JSON.parse(raw);
        if (!draft || draft.active !== true || !Array.isArray(draft.sets)) return { unknown: true };
        return draft.newWorkoutPost || null;
      } catch (_) { return { unknown: true }; }
    }
    function writeNewWorkoutPost(marker, savedId = null) {
      try {
        const raw = localStorage.getItem(workoutDraftKey);
        const draft = raw && JSON.parse(raw);
        if (!draft || draft.active !== true || !Array.isArray(draft.sets)) return false;
        const updated = { ...serializeWorkoutDraft() };
        if (marker) updated.newWorkoutPost = marker;
        if (savedId !== null) updated.editingWorkoutId = Number(savedId);
        localStorage.setItem(workoutDraftKey, JSON.stringify(updated));
        const verified = JSON.parse(localStorage.getItem(workoutDraftKey));
        const matches = JSON.stringify(verified?.newWorkoutPost || null) === JSON.stringify(marker)
          && verified.active === true && Array.isArray(verified.sets)
          && (savedId === null || verified.editingWorkoutId === Number(savedId));
        if (matches) newWorkoutPostMemoryLock = Boolean(marker);
        return matches;
      } catch (_) { return false; }
    }

    function clearWorkoutDraft() {
      try {
        localStorage.removeItem(workoutDraftKey);
        return localStorage.getItem(workoutDraftKey) === null;
      } catch (_) { return false; }
    }

    function clearHistoricalWorkoutDraft() {
      let draft = null;
      try { draft = readWorkoutDraft(window.localStorage, workoutDraftKey); } catch (_) { /* no storage */ }
      if (!historicalWorkoutEdit && draft?.historicalWorkoutEdit !== true) return true;
      return clearWorkoutDraft();
    }

    function showWorkoutResumePrompt(draft) {
      const prompt = $('#workout-resume-prompt');
      if (!prompt) return;
      $('#workout-resume-summary').textContent = describeWorkoutDraft(draft);
      const ymd = draft && validWorkoutDate(draft.date) ? draft.date : '';
      $('#workout-resume-date').textContent = ymd
        ? `Workout date ${formatDateOnlyLocal(ymd, { day: 'numeric', month: 'short', year: 'numeric' })}`
        : 'Workout date unknown — review and select a date before saving.';
      if (draft?.newWorkoutPost) {
        $('#workout-resume-date').textContent += ` ${uncertainWorkoutText}`;
        showUncertainWorkout();
      }
      prompt.classList.remove('hidden');
      // Starting fresh or editing a template could overwrite/confuse the saved
      // draft, so unrelated workout-building controls wait for this decision.
      $('#workout-start-panel').classList.add('hidden');
      $('#template-strip').setAttribute('inert', '');
      document.querySelector('.template-editor-card').setAttribute('inert', '');
    }

    function hideWorkoutResumePrompt() {
      $('#workout-resume-prompt')?.classList.add('hidden');
      $('#template-strip')?.removeAttribute('inert');
      document.querySelector('.template-editor-card')?.removeAttribute('inert');
      if (!workoutActive) $('#workout-start-panel').classList.remove('hidden');
    }

    function maybePromptWorkoutResume() {
      // A live in-memory workout already owns the draft. Returning to this tab
      // must never offer Resume/Discard for the workout that is currently open.
      if (workoutActive) { hideWorkoutResumePrompt(); return false; }
      // Honest idle state: a saved workout is offered as an explicit Resume vs
      // Discard choice rather than silently reopening (and mis-timing) an old
      // session. Returns true when a prompt is shown so the caller leaves the
      // clean idle screen alone instead of auto-selecting a template.
      let storage;
      try { storage = window.localStorage; } catch (_) { return false; }
      const draft = readWorkoutDraft(storage, workoutDraftKey);
      if (!draft || draft.active !== true) { hideWorkoutResumePrompt(); return false; }
      showWorkoutResumePrompt(draft);
      return true;
    }

    function restoreWorkoutDraft() {
      let storage;
      try { storage = window.localStorage; } catch (_) { return false; }
      const draft = readWorkoutDraft(storage, workoutDraftKey);
      // Validate the complete shape before changing DOM or in-memory state. A
      // malformed draft remains available for explicit discard; Resume must
      // never silently delete it.
      if (!draft || draft.active !== true || !Array.isArray(draft.sets)) return false;
      try {
        const sets = draft.sets.map(item => {
          if (!item || typeof item !== 'object' || Array.isArray(item) || typeof item.exercise !== 'string' || !item.exercise.trim()) throw new Error('Invalid workout draft set');
          return { ...item, exercise: item.exercise.trim() };
        });
        // Legacy blank/malformed dates cannot be inferred from today's date.
        const date = validWorkoutDate(draft.date) ? draft.date : '';
        const grouped = new Map();
        sets.forEach(item => {
          if (!grouped.has(item.exercise)) grouped.set(item.exercise, []);
          grouped.get(item.exercise).push(item);
        });
        activeTemplateKey = typeof draft.activeTemplateKey === 'string' ? draft.activeTemplateKey : null;
        editingWorkoutId = Number.isInteger(draft.editingWorkoutId) ? draft.editingWorkoutId : null;
        historicalWorkoutEdit = draft.historicalWorkoutEdit === true
          || (editingWorkoutId !== null && activeTemplateKey === null && !Object.hasOwn(draft, 'historicalWorkoutEdit'));
        editingWorkoutRevision = historicalWorkoutEdit && Number.isInteger(draft.editingWorkoutRevision)
          ? draft.editingWorkoutRevision
          : historicalWorkoutEdit ? 0 : null;
        const restoredSaveKey = historicalWorkoutEdit
          && typeof draft.historicalWorkoutSaveKey === 'string'
          && /^workout-edit-[A-Za-z0-9._~-]+$/.test(draft.historicalWorkoutSaveKey)
          && draft.historicalWorkoutSaveKey.length <= 200
          ? draft.historicalWorkoutSaveKey
          : null;
        historicalWorkoutSaveKey = historicalWorkoutEdit ? restoredSaveKey || workoutEditSaveKey() : null;
        historicalWorkoutRetryBody = restoredSaveKey && typeof draft.historicalWorkoutRetryBody === 'string'
          ? draft.historicalWorkoutRetryBody
          : null;
        setValue('#workout-date', date);
        $('#workout-date-choice').value = '';
        $('#workout-date-review').classList.toggle('hidden', Boolean(date));
        setValue('#workout-title', typeof draft.title === 'string' && draft.title.trim() ? draft.title : activeTemplate()?.title || 'Workout');
        setValue('#workout-notes', typeof draft.notes === 'string' ? draft.notes : '');
        $('#active-workout-title').textContent = $('#workout-title').value || 'Workout';
        $('#workout-date-label').textContent = date
          ? formatDateOnlyLocal(date, { day: 'numeric', month: 'short', year: 'numeric' }) : 'Workout date unknown';
        suggestedTargets = {};
        $('#sets').innerHTML = '';
        grouped.forEach((items, exercise) => {
          addExerciseGroup(exercise, 0);
          const group = [...document.querySelectorAll('.exercise-block')].at(-1);
          items.forEach(item => addSetToGroup(group, exercise, item));
        });
        workoutStartTime = draft.startTime != null && Number.isFinite(Number(draft.startTime)) ? Number(draft.startTime) : Date.now();
        restEndTime = draft.restEndTime != null && Number.isFinite(Number(draft.restEndTime)) ? Number(draft.restEndTime) : null;
        setWorkoutActive(true, false);
        hideWorkoutResumePrompt();
        if (restEndTime && restEndTime > Date.now()) resumeRestTimer();
        renderTemplateChips();
        updateWorkoutSummary();
        refreshSuggestedTargets();
        setMessage('#workout-message', date
          ? 'Restored your in-progress workout from this device.'
          : 'Restored your sets. Select the workout date before saving or finishing.');
        if (draft.newWorkoutPost) showUncertainWorkout();
        return true;
      } catch (_) {
        setWorkoutActive(false);
        showWorkoutResumePrompt(draft);
        return false;
      }
    }

    function workoutTemplateShapeFromSets(sets) {
      const grouped = new Map();
      sets.forEach(item => {
        const key = item.exercise.toLowerCase();
        if (!grouped.has(key)) grouped.set(key, { name: item.exercise, sets: 0 });
        grouped.get(key).sets += 1;
      });
      return [...grouped.values()].filter(item => item.name);
    }

    function workoutDiffersFromTemplate(sets = workoutSets()) {
      const template = activeTemplate();
      if (!template) return false;
      const current = workoutTemplateShapeFromSets(sets);
      const expected = templateExercises(template);
      if (current.length !== expected.length) return true;
      return current.some((item, index) => item.name.toLowerCase() !== expected[index].name.toLowerCase() || Number(item.sets || 0) !== Number(expected[index].sets || 3));
    }

    async function updateActiveTemplateFromShape(shape) {
      const template = activeTemplate();
      if (!template || !shape.length) return false;
      template.exercises = shape.map(item => ({ name: item.name, sets: Math.max(1, Math.min(12, Number(item.sets || 3))) }));
      const data = await api('/api/workout-templates', { method: 'PUT', body: JSON.stringify({ templates: workoutTemplates }) });
      workoutTemplates = data.templates || workoutTemplates;
      templateBuilderExercises = templateExercises(activeTemplate());
      syncTemplateEditorText();
      renderTemplateBuilder();
      renderTemplateChips();
      await loadExerciseLibrary().catch(() => null);
      return true;
    }

    function currentWorkoutIsFullTemplate() {
      const template = activeTemplate();
      if (!template) return false;
      const sets = workoutSets();
      const doneByExercise = {};
      sets.filter(item => item.done).forEach(item => { doneByExercise[item.exercise.toLowerCase()] = (doneByExercise[item.exercise.toLowerCase()] || 0) + 1; });
      return templateExercises(template).every(item => (doneByExercise[item.name.toLowerCase()] || 0) >= (item.sets || 3));
    }

    async function saveWorkout({ finish = false } = {}) {
      if (workoutSaveOperation) return false;
      if (!editingWorkoutId && storedNewWorkoutPost()) {
        showUncertainWorkout();
        return false;
      }
      if (!validWorkoutDate($('#workout-date').value)) {
        $('#workout-date-review').classList.remove('hidden');
        setMessage('#workout-message', 'Select the workout date before saving or finishing. Your draft and sets are kept.', 'error');
        $('#workout-date-choice').focus();
        return false;
      }
      const submittedFormRevision = dirtyForms.revision('workout-form');
      const rawSets = workoutSets();
      const performedSets = rawSets.filter(item => item.done);
      const setsToSave = performedSets.map(({ done, ...item }) => item);
      if (!setsToSave.length) throw new Error('No completed sets to save yet.');
      const wasHistoricalEdit = historicalWorkoutEdit;
      const templateChanged = finish && !wasHistoricalEdit && workoutDiffersFromTemplate(rawSets);
      const templateShape = workoutTemplateShapeFromSets(rawSets);
      let path = editingWorkoutId ? `/api/workouts/${editingWorkoutId}` : '/api/workouts';
      const method = editingWorkoutId ? 'PUT' : 'POST';
      const payload = {
        date: $('#workout-date').value,
        title: $('#workout-title').value.trim(),
        notes: textOrEmpty($('#workout-notes').value),
        sets: setsToSave,
      };
      const serializedPayload = JSON.stringify(payload);
      let requestBody = serializedPayload;
      if (wasHistoricalEdit) {
        if (historicalWorkoutRetryBody && historicalWorkoutRetryBody !== serializedPayload) {
          historicalWorkoutSaveKey = workoutEditSaveKey();
          historicalWorkoutRetryBody = null;
        }
        historicalWorkoutSaveKey ||= workoutEditSaveKey();
        requestBody = historicalWorkoutRetryBody || serializedPayload;
        historicalWorkoutRetryBody = requestBody;
        path = `/api/workouts/${editingWorkoutId}?expected_revision=${editingWorkoutRevision ?? 0}&idempotency_key=${encodeURIComponent(historicalWorkoutSaveKey)}`;
        saveWorkoutDraft();
      }
      const operation = beginWorkoutSaveOperation();
      if (!operation) return false;
      if (method === 'POST' && !writeNewWorkoutPost({ path, method, body: requestBody })) {
        newWorkoutPostMemoryLock = true;
        endWorkoutSaveOperation(operation);
        setMessage('#workout-message', 'The exact workout request could not be saved on this device. No request was sent; your draft is kept.', 'error');
        return false;
      }
      setMessage('#workout-message', wasHistoricalEdit ? 'Saving workout changes…' : 'Saving workout…');
      let result;
      try {
        result = await api(path, { method, body: requestBody });
      } catch (error) {
        if (!ownsWorkoutSaveOperation(operation)) return false;
        endWorkoutSaveOperation(operation);
        if (method === 'POST' && (error.status !== 422 || !writeNewWorkoutPost(null))) {
          showUncertainWorkout();
          return false;
        }
        // Pydantic's structured 422 detail is an array, which the shared API
        // wrapper currently stringifies as "[object Object]". Keep this local
        // to workout saves; do not change other callers' error contracts.
        if (error.status === 422 && Array.isArray(error.detail)) {
          const messages = error.detail.map(issue => issue && typeof issue.msg === 'string' ? issue.msg : '').filter(Boolean);
          error.message = messages.length ? messages.join('; ') : 'Check the workout details and try again.';
        }
        throw error;
      }
      if (!ownsWorkoutSaveOperation(operation)) return false;
      endWorkoutSaveOperation(operation);
      if (method === 'POST' && (!result || result.ok !== true || !Number.isSafeInteger(Number(result.id)) || Number(result.id) < 1)) {
        showUncertainWorkout();
        return false;
      }
      // Never release the create marker before the returned ID is durable.
      // A later draft write may fail, but reload must then resume via PUT.
      if (method === 'POST' && !finish && !writeNewWorkoutPost(null, result.id)) {
        newWorkoutPostMemoryLock = true;
        showUncertainWorkout();
        return false;
      }
      dirtyForms.clearIfUnchanged('workout-form', submittedFormRevision);
      const fullTemplate = !wasHistoricalEdit && currentWorkoutIsFullTemplate();
      const savedWorkoutId = result.id ?? editingWorkoutId;
      editingWorkoutId = finish || wasHistoricalEdit ? null : (result.id ?? editingWorkoutId);
      if (wasHistoricalEdit) {
        const draftCleared = clearWorkoutDraft();
        historicalWorkoutEdit = false;
        editingWorkoutRevision = null;
        historicalWorkoutSaveKey = null;
        historicalWorkoutRetryBody = null;
        setWorkoutActive(false);
        $('#sets').innerHTML = '';
        $('#workout-summary').classList.add('hidden');
        dismissWorkoutKeypad();
        setMessage('#workout-message', draftCleared
          ? 'Workout changes saved. Template unchanged.'
          : 'Workout changes saved, but the on-device edit draft could not be deleted. Retry Discard before editing again.',
          draftCleared ? 'ok' : 'error');
      } else if (finish) {
        let templateUpdated = false;
        if (templateChanged && window.confirm('This workout setup changed from the template. Update the template to match it?')) {
          templateUpdated = await updateActiveTemplateFromShape(templateShape);
        }
        const draftCleared = clearWorkoutDraft();
        if (method === 'POST') newWorkoutPostMemoryLock = !draftCleared;
        historicalWorkoutEdit = false;
        setWorkoutActive(false);
        $('#sets').innerHTML = '';
        setMessage('#workout-message', draftCleared
          ? `${fullTemplate ? 'Finished and saved full template' : `Finished and saved ${setsToSave.length} performed set${setsToSave.length === 1 ? '' : 's'}`}.${templateUpdated ? ' Template updated.' : ' Template unchanged.'}`
          : 'Workout saved, but the on-device draft could not be deleted. Retry Discard before starting another workout.',
          draftCleared ? 'ok' : 'error');
        if (!draftCleared && method === 'POST') showUncertainWorkout();
        await renderPostWorkoutReview(savedWorkoutId);
      } else {
        saveWorkoutDraft();
        setMessage('#workout-message', 'Saved current workout.');
      }
      await loadStatus();
      await loadExerciseLibrary().catch(() => null);
      if (!$('#trends-panel').classList.contains('hidden')) await loadHistory();
    }

    const REVIEW_MARKS = { pr: '★', progress: '↑', stall: '=', regression: '↓', first_time: '•' };

    function reviewSetLine(set) {
      if (!set) return '';
      // A positive weight is loaded; null or an explicit 0 is bodyweight.
      const loaded = set.weight_kg != null && set.weight_kg > 0;
      const load = loaded ? `${workoutWeightFromKg(set.weight_kg)} ${workoutWeightUnit} × ${set.reps}` : `${set.reps} reps`;
      const e1rm = set.e1rm_kg != null ? ` · e1RM ${workoutWeightFromKg(set.e1rm_kg)} ${workoutWeightUnit}` : '';
      return `${load}${e1rm}`;
    }

    function renderReviewExercise(item) {
      const mark = REVIEW_MARKS[item.observation] || '•';
      const previous = item.previous
        ? `Last (${escapeHtml(formatDateOnlyLocal(item.previous.date, { day: 'numeric', month: 'short' }))}): ${escapeHtml(reviewSetLine(item.previous))}`
        : 'First time logged';
      const count = item.this_session.set_count;
      return `<article class="review-exercise">
        <div class="review-exercise-head"><strong>${escapeHtml(item.exercise)}</strong><span class="review-mark">${mark} ${escapeHtml(item.observation_label)}</span></div>
        <p class="muted review-line">This: ${escapeHtml(reviewSetLine(item.this_session))} · ${count} set${count === 1 ? '' : 's'}</p>
        <p class="muted review-line">${previous}</p>
        <p class="review-suggestion">Next: ${escapeHtml(localizeWorkoutWeightText(item.suggestion))}</p>
      </article>`;
    }

    function renderPostWorkoutReviewData(review) {
      const el = $('#post-workout-review');
      if (!el) return;
      const items = (review && review.exercises) || [];
      if (!items.length) { el.classList.add('hidden'); return; }
      const headline = review.summary && review.summary.headline
        ? `<p class="muted">${escapeHtml(localizeWorkoutWeightText(review.summary.headline))}</p>`
        : '';
      el.innerHTML = `<h3>Session review</h3>${headline}${items.map(renderReviewExercise).join('')}<p class="muted review-provenance">${escapeHtml(localizeWorkoutWeightText(review.provenance || ''))}</p>`;
      el.classList.remove('hidden');
    }

    // Deterministic post-workout review (issue #27). A non-blocking enhancement
    // shown after Finish: it must never break the save flow, so it swallows its
    // own errors and simply stays hidden when there is nothing to show.
    async function renderPostWorkoutReview(workoutId) {
      const el = $('#post-workout-review');
      if (!el) return;
      if (!workoutId) { latestPostWorkoutReview = null; el.classList.add('hidden'); return; }
      try {
        latestPostWorkoutReview = (await api(`/api/workouts/${workoutId}/review`)).review;
      } catch (_) {
        latestPostWorkoutReview = null;
        el.classList.add('hidden');
        return;
      }
      renderPostWorkoutReviewData(latestPostWorkoutReview);
    }

    function formatRest(seconds) {
      if (!seconds) return '0:00';
      const mins = String(Math.floor(seconds / 60));
      const secs = String(seconds % 60).padStart(2, '0');
      return `${mins}:${secs}`;
    }

    function updateRestDisplay() {
      $('#rest-time').textContent = formatRest(Math.max(0, restSecondsRemaining));
      document.querySelector('.rest-pill').classList.toggle('hidden', !workoutActive || restSecondsRemaining <= 0);
    }

    function resumeRestTimer() {
      clearInterval(restTimerId);
      const tick = () => {
        restSecondsRemaining = Math.max(0, Math.ceil(((restEndTime || 0) - Date.now()) / 1000));
        updateRestDisplay();
        if (restSecondsRemaining <= 0) {
          clearInterval(restTimerId);
          restEndTime = null;
          navigator.vibrate?.(200);
          setMessage('#workout-message', 'Rest done. Next set.');
          saveWorkoutDraft();
        }
      };
      tick();
      if (restSecondsRemaining > 0) restTimerId = setInterval(tick, 1000);
    }

    function startRestTimer(seconds = 120) {
      restEndTime = Date.now() + (seconds * 1000);
      resumeRestTimer();
      saveWorkoutDraft();
    }

    function adjustRestTimer(deltaSeconds) {
      if (!restEndTime || restSecondsRemaining <= 0) startRestTimer(Math.max(15, 120 + deltaSeconds));
      else {
        restEndTime = Date.now() + Math.max(15, restSecondsRemaining + deltaSeconds) * 1000;
        resumeRestTimer();
        saveWorkoutDraft();
      }
    }

    function updateElapsed() {
      if (!workoutActive || !workoutStartTime) { $('#workout-elapsed').textContent = '0:00'; return; }
      const seconds = Math.floor((Date.now() - workoutStartTime) / 1000);
      $('#workout-elapsed').textContent = formatRest(seconds);
    }


    async function handleLoginSubmit(event) {
      event.preventDefault();
      if (loginAttempt?.pending) return;
      const attemptId = ++loginAttemptSequence;
      loginAttempt = { id: attemptId, pending: true };
      loginError.textContent = '';
      syncLoginPending(true, 'Signing in…');
      const credentials = {
        username: usernameInput.value,
        password: passwordInput.value,
      };
      try {
        if (navigator.onLine === false) {
          const error = new Error('login blocked offline');
          error.code = 'OFFLINE_WRITE_BLOCKED';
          error.loginReconciliation = loginReconciliationRequired;
          throw error;
        }
        let data;
        if (loginReconciliationRequired) {
          const reconciliation = await reconcileLoginSession(attemptId);
          if (!ownsLoginAttempt(attemptId) || reconciliation.stale) return;
          if (reconciliation.authenticated) data = reconciliation.auth;
          else loginReconciliationRequired = false;
        }
        if (!data) {
          syncLoginPending(true, 'Signing in…');
          data = await api('/api/auth/login', {
            method: 'POST',
            body: JSON.stringify(credentials),
          });
        }
        if (!ownsLoginAttempt(attemptId)) return;
        if (!data?.csrf_token) throw new Error('login response uncertain');
        csrfToken = data.csrf_token;
        passwordInput.value = '';
        loginReconciliationRequired = false;
        await loadStatus();
        if (!ownsLoginAttempt(attemptId)) return;
        if (!loginCard.classList.contains('hidden')) throw new Error('login status uncertain');
        loginAttempt = null;
        syncLoginPending(false);
      } catch (err) {
        finishLoginFailure(attemptId, err);
      }
    }
    loginForm.addEventListener('submit', handleLoginSubmit);

    $('#open-settings').addEventListener('click', () => switchTab('settings-panel'));
    $('#open-readiness').addEventListener('click', openReadinessSheet);
    $('#dismiss-readiness-completion').addEventListener('click', () => hideReadinessCompletion(true));
    $('#retry-readiness').addEventListener('click', () => loadReadiness(authViewGeneration));
    $('#close-readiness').addEventListener('click', closeReadinessSheet);
    $('#reload-readiness').addEventListener('click', reloadReadinessForm);
    $('#discard-readiness-draft').addEventListener('click', discardReadinessDraftAndRestore);
    $('#readiness-sheet').addEventListener('keydown', handleReadinessDialogKeydown);
    document.querySelectorAll('[data-readiness-scale]').forEach(button => button.addEventListener('click', () => setReadinessScale(button.dataset.readinessScale, button.dataset.value)));
    $('#readiness-form').addEventListener('input', noteReadinessDraftInput);
    $('#readiness-form').addEventListener('change', noteReadinessDraftInput);
    $('#readiness-pain-status').addEventListener('change', () => {
      const present=$('#readiness-pain-status').value === 'present';
      $('#readiness-pain-note-field').classList.toggle('hidden', !present);
      if(!present) $('#readiness-pain-note').value='';
    });
    $('#readiness-form').addEventListener('submit', event => { event.preventDefault(); submitReadiness(); });

    $('#logout').addEventListener('click', async () => {
      clearCatalogAdd(true);
      clearEntryCorrection();
      clearMealDraft();
      barcodeLookupGuard.invalidate();
      labelPhotoSelectionGuard.invalidate();
      mealPhotoSelectionGuard.invalidate();
      clearLocalLabelMedia('LOGOUT');
      clearLocalMealPhoto('LOGOUT');
      clearCatalogAdd(true);
      $('#food-finder-modal').classList.add('hidden');
      $('#food-review-modal').classList.add('hidden');
      clearFoodCaptureBackgroundInert();
      foodCaptureFocus.closeFinder();
      foodCaptureFocus.closeReview();
      // Hide the full private app immediately, before the network round-trip.
      logoutPending = true;
      // End the session epoch up front so a private read already in flight can
      // never resolve into the screen the user just left.
      sessionExpiry.invalidate();
      authViewGeneration += 1;
      coachingRequestId += 1;
      planRequestId += 1;
      statusRequestId += 1;
      coachingProfileRequestId += 1;
      weeklyEligibilityRequestId += 1;
      weeklyRecommendationRequestId += 1;
      todayWeeklyStripRequestId += 1;
      readinessRequestId += 1;
      nutritionDiaryRequestId += 1;
      savedMealsRequestId += 1;
      recipesRequestId += 1;
      nutritionInitialHydrationComplete = false;
      nutritionInitialHydrationRequestId += 1;
      appHydrationRetryFocusPending = false;
      nutritionHydrationRetryFocusPending = false;
      finishNutritionInitialHydration();
      pantryRequestId += 1;
      goalsRequestId += 1;
      workoutTemplatesRequestId += 1;
      workoutTabRequestId += 1;
      hideCoachNote();
      hideTodayPlan();
      clearNowCard();
      clearCoachingProfile();
      clearCurrentSplitAudit();
      clearFourWeekTrainingProposal();
      clearWeeklyReview();
      clearWeeklyEligibility();
      clearWeeklyRecommendation();
      clearRecommendationFollowthrough();
      clearTodayWeeklyStrip();
      clearReadiness();
      clearSuggestedTargets();
      clearHistory();
      renderNutritionDiary({ meals: {}, totals: {} });
      renderGoals({});
      workoutTemplates = [];
      renderTemplateChips();
      appCard.classList.add('hidden');
      document.body.classList.remove('signed-in');
      // Drop the write credential before the round-trip; hand this one call the
      // token it still needs so the server-side session is genuinely destroyed.
      const logoutHeaders = csrfToken ? { 'X-CSRF-Token': csrfToken } : {};
      csrfToken = null;
      await api('/api/auth/logout', { method: 'POST', headers: logoutHeaders }).catch(() => null);
      logoutPending = false;
      showLogin();
    });

    function newBodyOperationKey() {
      return `body-${crypto.randomUUID()}`;
    }

    function bodyOperationRequest() {
      const targetId = editingBodyMetricId;
      const body = {
        date: $('#body-date').value,
        weight_kg: numberOrNull($('#weight-kg').value),
        body_fat_pct: numberOrNull($('#body-fat-pct').value),
        waist_cm: numberOrNull($('#waist-cm').value),
        notes: textOrEmpty($('#body-notes').value),
        idempotency_key: newBodyOperationKey(),
      };
      if (targetId !== null) body.expected_revision = bodyMetricRevision;
      return {
        path: targetId === null ? '/api/body-metrics' : `/api/body-metrics/${targetId}`,
        method: targetId === null ? 'POST' : 'PUT',
        body: JSON.stringify(body),
        targetId,
        formRevision: dirtyForms.revision('body-form'),
        feedbackGeneration: ++bodyMetricFeedbackGeneration,
        authGeneration: authViewGeneration,
        state: 'submitting',
        attemptId: null,
      };
    }

    function syncBodyOperationUi() {
      const active = bodyMetricOperation !== null;
      $('#body-save').disabled = active;
      $('#body-retry-save').hidden = !active || bodyMetricOperation.state !== 'uncertain';
      $('#body-retry-save').disabled = !active || bodyMetricOperation.state === 'submitting';
    }

    async function attemptBodyOperation(operation) {
      if (bodyMetricOperation !== operation || operation.attemptId !== null) return;
      operation.state = 'submitting';
      operation.attemptId = ++bodyMetricOperationSequence;
      const attemptId = operation.attemptId;
      const controller = new AbortController();
      let timeoutId;
      try {
        syncBodyOperationUi();
        const timeout = new Promise((_, reject) => {
          timeoutId = setTimeout(() => {
            controller.abort();
            const error = new Error('Save result not confirmed');
            error.ambiguous = true;
            reject(error);
          }, 15000);
        });
        await Promise.race([
          api(operation.path, { method: operation.method, body: operation.body, signal: controller.signal }),
          timeout,
        ]);
      } catch (err) {
        if (bodyMetricOperation !== operation || operation.attemptId !== attemptId) return;
        if (err.staleSession || operation.authGeneration !== authViewGeneration) {
          bodyMetricOperation = null;
          syncBodyOperationUi();
          return;
        }
        const ownsDraft = operation.feedbackGeneration === bodyMetricFeedbackGeneration
          && editingBodyMetricId === operation.targetId;
        const ambiguous = err.ambiguous || !Number.isInteger(err.status) || err.status >= 500;
        if (ambiguous) {
          operation.state = 'uncertain';
          operation.attemptId = null;
          syncBodyOperationUi();
          if (ownsDraft) setMessage('#body-message', 'Save result not confirmed. This retry is available only until reload; Retry save uses the same operation.', 'error');
          return;
        }
        bodyMetricOperation = null;
        syncBodyOperationUi();
        if (!ownsDraft) return;
        const newerDraft = dirtyForms.revision('body-form') !== operation.formRevision;
        const detail = err.status === 409
          ? `${err.message} Reload and review the current record before saving again.`
          : err.message;
        setMessage('#body-message', newerDraft ? `${detail} Newer edits remain unsaved.` : detail, 'error');
        return;
      } finally {
        if (timeoutId) clearTimeout(timeoutId);
      }
      if (bodyMetricOperation !== operation || operation.attemptId !== attemptId
          || operation.authGeneration !== authViewGeneration) return;
      bodyMetricOperation = null;
      syncBodyOperationUi();
      // The mutation has been acknowledged by the server. Clear only this
      // form now—not on submit—so failed or in-flight saves remain protected
      // from an update reload while a completed save can safely proceed.
      const ownsSubmission = operation.feedbackGeneration === bodyMetricFeedbackGeneration
        && editingBodyMetricId === operation.targetId;
      const savedCurrentRevision = ownsSubmission && dirtyForms.clearIfUnchanged('body-form', operation.formRevision);
      if (savedCurrentRevision) resetBodyMetricForm({ open: false });
      if (ownsSubmission && (savedCurrentRevision || dirtyForms.isDirty('body-form'))) {
        setMessage('#body-message', savedCurrentRevision
          ? 'Saved body metric.'
          : 'Saved submitted body metric. Newer edits remain unsaved.');
      }
      // A successful reset advances ownership; this refresh inherits that owner.
      const refreshFeedbackGeneration = bodyMetricFeedbackGeneration;
      const refreshFormRevision = dirtyForms.revision('body-form');
      const refreshBodyMetricId = editingBodyMetricId;
      const ownsSaveFeedback = ownsSubmission && (savedCurrentRevision || (dirtyForms.isDirty('body-form')
        && editingBodyMetricId === operation.targetId));
      try {
        const statusRefreshed = await loadStatus();
        if (statusRefreshed === false) throw new Error('Body metric supporting refresh failed.');
        if (!$('#trends-panel').classList.contains('hidden')) await loadHistory();
      } catch (err) {
        const newerDraft = dirtyForms.revision('body-form') !== refreshFormRevision;
        if (err.staleSession || !ownsSaveFeedback || refreshFeedbackGeneration !== bodyMetricFeedbackGeneration
            || (newerDraft && (!dirtyForms.isDirty('body-form')
            || editingBodyMetricId !== refreshBodyMetricId))) return;
        setMessage('#body-message', 'Saved submitted body metric. Could not refresh the displayed data. Try refreshing again.'
          + (dirtyForms.isDirty('body-form') ? ' Newer edits remain unsaved.' : ''), 'error');
      }
    }

    async function submitBodyMetric(options) {
      options = options || {};
      const retry = options.retry === true;
      if (bodyMetricOperation) {
        if (retry && bodyMetricOperation.state === 'uncertain') return attemptBodyOperation(bodyMetricOperation);
        return;
      }
      const operation = bodyOperationRequest();
      bodyMetricOperation = operation;
      syncBodyOperationUi();
      return attemptBodyOperation(operation);
    }

    $('#body-form').addEventListener('submit', event => {
      event.preventDefault();
      submitBodyMetric();
    });
    $('#body-retry-save').addEventListener('click', () => submitBodyMetric({ retry: true }));

    // >>> NUTRITION_DAY_PAYLOAD
    function nutritionDayPayload(values) {
      const payload = {
        date: values.date,
        calories: Number(values.calories),
        protein_g: Number(values.protein_g),
        carbs_g: Number(values.carbs_g),
        fat_g: Number(values.fat_g),
        notes: values.notes,
      };
      if (String(values.fiber_g ?? '').trim() !== '') payload.fiber_g = Number(values.fiber_g);
      return payload;
    }
    // <<< NUTRITION_DAY_PAYLOAD

    $('#nutrition-form').addEventListener('submit', async event => {
      event.preventDefault();
      const submittedFormRevision = dirtyForms.revision('nutrition-form');
      const date = $('#nutrition-date').value;
      try {
        await api(`/api/nutrition/${date}`, { method: 'PUT', body: JSON.stringify(nutritionDayPayload({
          date,
          calories: $('#calories').value,
          protein_g: $('#protein-g').value,
          carbs_g: $('#carbs-g').value,
          fat_g: $('#fat-g').value,
          fiber_g: $('#fiber-g').value,
          notes: textOrEmpty($('#nutrition-notes').value),
        })) });
        dirtyForms.clearIfUnchanged('nutrition-form', submittedFormRevision);
        setMessage('#nutrition-message', 'Saved nutrition day.');
        await loadStatus();
        if (!$('#trends-panel').classList.contains('hidden')) await loadHistory();
      } catch (err) { setMessage('#nutrition-message', err.message, 'error'); }
    });

    $('#copy-latest-nutrition').addEventListener('click', () => {
      copyLatestNutritionToForm().catch(err => setMessage('#nutrition-message', err.message, 'error'));
    });

    $('#copy-mode').addEventListener('change', () => { syncCopyMealFields(); resetCopyPreview(); });
    ['#copy-source-date', '#copy-target-date', '#copy-source-meal', '#copy-target-meal'].forEach(selector => {
      $(selector).addEventListener('change', resetCopyPreview);
    });
    $('#copy-preview-btn').addEventListener('click', () => {
      resetCopyPreview();
      previewCopy().catch(err => setMessage('#copy-message', err.message, 'error'));
    });
    $('#copy-confirm-btn').addEventListener('click', () => {
      confirmCopy().catch(err => setMessage('#copy-message', err.message, 'error'));
    });

    $('#save-meal-btn').addEventListener('click', () => saveMealTemplate().catch(err => setSavedMealMessage(err.message, 'error')));
    $('#saved-meals-archived').addEventListener('change', () => loadSavedMeals().catch(err => setSavedMealMessage(err.message, 'error')));
    ['#apply-meal-date', '#apply-meal-meal'].forEach(selector => {
      $(selector).addEventListener('change', () => { invalidateSavedMealReview(); previewMealTemplate().catch(err => setSavedMealMessage(err.message, 'error')); });
    });
    $('#apply-meal-confirm-btn').addEventListener('click', () => confirmApplyMeal().catch(err => setSavedMealMessage(err.message, 'error')));
    $('#apply-meal-retry-btn').addEventListener('click', attemptSavedMealOperation);
    $('#apply-meal-cancel-btn').addEventListener('click', () => closeApplyMealPanel());
    $('#saved-meals-list').addEventListener('click', event => {
      const button = event.target.closest('button[data-meal-action]');
      if (!button) return;
      const id = button.dataset.id;
      const action = button.dataset.mealAction;
      if (action === 'add') { openApplyMealPanel(id, button.dataset.name); return; }
      if (action === 'rename') { renameMealTemplate(id, button.dataset.name).catch(err => setSavedMealMessage(err.message, 'error')); return; }
      if (action === 'archive') { archiveMealTemplate(id, button.dataset.archived === '1').catch(err => setSavedMealMessage(err.message, 'error')); return; }
    });

    // --- Recipe builder + log wiring ---
    const recipeErr = err => setRecipeMessage(err.message, 'error');
    $('#recipe-save-btn').addEventListener('click', () => saveRecipe().catch(recipeErr));
    $('#recipe-cancel-edit-btn').addEventListener('click', () => { resetRecipeBuilder(); setRecipeMessage('Edit cancelled.'); });
    $('#recipes-archived').addEventListener('change', () => loadRecipes().catch(recipeErr));
    $('#recipe-ingredient-search').addEventListener('input', event => {
      clearTimeout(recipeSearchTimer);
      const query = event.target.value;
      recipeSearchTimer = setTimeout(() => runRecipeIngredientSearch(query).catch(recipeErr), 180);
    });
    $('#recipe-ingredient-results').addEventListener('click', event => {
      const button = event.target.closest('button[data-recipe-food-index]');
      if (!button) return;
      const foods = $('#recipe-ingredient-results').__foods || [];
      const food = foods[Number(button.dataset.recipeFoodIndex)];
      if (!food) return;
      addRecipeIngredient(food);
      setValue('#recipe-ingredient-search', '');
      $('#recipe-ingredient-results').innerHTML = '';
    });
    function handleRecipeIngredientEdit(event) {
      const field = event.target.closest('.recipe-ing-qty, .recipe-ing-unit');
      if (!field) return;
      const index = Number(field.dataset.index);
      const ing = recipeIngredients[index];
      if (!ing) return;
      if (field.classList.contains('recipe-ing-qty')) ing.quantity = field.value;
      else ing.unit = field.value === 'serving' ? 'serving' : 'g';
      const row = field.closest('.recipe-ingredient-row');
      const grams = ingredientGrams(ing);
      const label = row && row.querySelector('.recipe-ingredient-main .muted');
      if (label) label.textContent = grams == null ? 'set amount' : `${fmtNutrient(grams)} g`;
      renderRecipeBuilderTotals();
    }
    $('#recipe-ingredient-list').addEventListener('input', handleRecipeIngredientEdit);
    $('#recipe-ingredient-list').addEventListener('change', handleRecipeIngredientEdit);
    $('#recipe-ingredient-list').addEventListener('click', event => {
      const remove = event.target.closest('.recipe-ing-remove');
      if (!remove) return;
      recipeIngredients.splice(Number(remove.dataset.index), 1);
      renderRecipeIngredients();
    });
    $('#recipes-list').addEventListener('click', event => {
      const button = event.target.closest('button[data-recipe-action]');
      if (!button) return;
      const id = button.dataset.id;
      const action = button.dataset.recipeAction;
      if (action === 'log') { openRecipeLogPanel(id, button.dataset.name, button.dataset.yieldUnit); return; }
      if (action === 'edit') { editRecipe(id).catch(recipeErr); return; }
      if (action === 'rename') { renameRecipe(id, button.dataset.name).catch(recipeErr); return; }
      if (action === 'archive') { archiveRecipe(id, button.dataset.archived === '1').catch(recipeErr); return; }
    });
    ['#recipe-log-date', '#recipe-log-meal', '#recipe-log-portions', '#recipe-log-notes'].forEach(selector => {
      const eventName = selector === '#recipe-log-portions' || selector === '#recipe-log-notes' ? 'input' : 'change';
      $(selector).addEventListener(eventName, () => { invalidateRecipeLogReview(); previewRecipeLog().catch(recipeErr); });
    });
    $('#recipe-log-confirm-btn').addEventListener('click', () => confirmRecipeLog().catch(recipeErr));
    $('#recipe-log-retry-btn').addEventListener('click', attemptRecipeLogOperation);
    $('#recipe-log-cancel-btn').addEventListener('click', () => closeRecipeLogPanel());

    document.querySelectorAll('.tab-button').forEach(button => {
      button.addEventListener('click', () => switchTab(button.dataset.target));
    });
    $('#body-entry-shortcut').addEventListener('click', event => {
      event.preventDefault();
      openBodyMetricEntry();
    });
    $('#app-hydration-retry').addEventListener('click', retryAppInitialHydration);
    $('#nutrition-hydration-retry').addEventListener('click', () => {
      nutritionInitialHydrationComplete = false;
      focusHydrationRetryStatus('nutrition');
      switchTab('nutrition-panel');
    });

    document.querySelectorAll('[data-workout-weight-unit]').forEach(button => {
      button.addEventListener('click', () => setWorkoutWeightUnit(button.dataset.workoutWeightUnit));
    });
    syncWorkoutWeightUnitUi();

    $('#save-template').addEventListener('click', () => saveActiveTemplate().catch(err => setMessage('#workout-message', err.message, 'error')));
    $('#finish-workout').addEventListener('click', () => {
      if (workoutSaveOperation || (!editingWorkoutId && storedNewWorkoutPost())) {
        if (!workoutSaveOperation) showUncertainWorkout();
        return;
      }
      if (!validWorkoutDate($('#workout-date').value)) {
        saveWorkout({ finish: true });
        return;
      }
      const performedCount = workoutSets().filter(item => item.done).length;
      if (!window.confirm(`Finish workout and save ${performedCount} performed set${performedCount === 1 ? '' : 's'}? Unchecked rows will be ignored.`)) return;
      saveWorkout({ finish: true }).catch(err => setMessage('#workout-message', err.message, 'error'));
    });
    $('#start-workout').addEventListener('click', () => {
      if (maybePromptWorkoutResume()) { $('#resume-workout').focus(); return; }
      historicalWorkoutEdit = false;
      // The idle screen may have stayed open across midnight. A new session
      // uses the day it starts; Resume restores its own saved date instead.
      $('#workout-date').value = localDateYmd();
      $('#workout-date-review').classList.add('hidden');
      $('#workout-date-choice').value = '';
      $('#workout-date-label').textContent = formatDateOnlyLocal($('#workout-date').value, { day: 'numeric', month: 'short', year: 'numeric' });
      setWorkoutActive(true);
      applyWorkoutTemplate(activeTemplateKey || workoutTemplates[0]?.key);
      $('#workout-summary').classList.remove('hidden');
      setMessage('#workout-message', 'Workout started. Draft saves on this device until you finish.');
    });

    $('#workout-date-choice').addEventListener('change', () => {
      const date = $('#workout-date-choice').value;
      if (!validWorkoutDate(date)) return;
      $('#workout-date').value = date;
      $('#workout-date-label').textContent = formatDateOnlyLocal(date, { day: 'numeric', month: 'short', year: 'numeric' });
      saveWorkoutDraft();
      setMessage('#workout-message', `Workout date selected: ${date}. Review your sets before finishing.`);
    });
    $('#resume-workout').addEventListener('click', () => {
      // Explicit resume of the saved draft into the live workout (rebuilds sets,
      // starts the topbar/timer, and restores any rest countdown).
      if (!restoreWorkoutDraft()) {
        setMessage('#workout-message', 'This saved workout could not be restored. You can retry or explicitly discard it.', 'error');
        $('#resume-workout').focus();
        return;
      }
      $('#workout-summary').classList.remove('hidden');
      updateTodayActionLabels();
      focusWorkoutEntryPoint();
    });

    $('#discard-workout-draft').addEventListener('click', () => {
      if (storedNewWorkoutPost() && !historicalWorkoutEdit) { showUncertainWorkout(); return; }
      // Explicit discard: the missing idle-state counterpart to Cancel Workout.
      if (!window.confirm('Discard this saved workout? The on-device draft will be deleted.')) return;
      if (!clearWorkoutDraft()) {
        setMessage('#workout-message', 'Could not delete the saved workout. Nothing was discarded; please retry.', 'error');
        $('#discard-workout-draft').focus();
        return;
      }
      editingWorkoutId = null;
      historicalWorkoutEdit = false;
      hideWorkoutResumePrompt();
      $('#sets').innerHTML = '';
      setWorkoutActive(false);
      if (workoutTemplates.length) selectWorkoutTemplate(activeTemplateKey || workoutTemplates[0].key);
      setMessage('#workout-message', 'Saved workout discarded. Draft cleared.');
      updateTodayActionLabels();
      $('#start-workout').focus();
    });

    $('#workout-check-history').addEventListener('click', () => {
      // Inspection is GET-only; even an empty history never unlocks POST.
      switchTab('trends-panel');
    });
    $('#template-builder').addEventListener('click', event => {
      const button = event.target.closest('button[data-template-action]');
      if (!button) return;
      const bubble = button.closest('.template-bubble');
      const index = Number(bubble?.dataset.index);
      if (!Number.isInteger(index) || !templateBuilderExercises[index]) return;
      const action = button.dataset.templateAction;
      if (action === 'remove') templateBuilderExercises.splice(index, 1);
      if (action === 'rename') { renameExerciseEverywhere(templateBuilderExercises[index].name).catch(err => setMessage('#workout-message', err.message, 'error')); return; }
      if (action === 'move-up' && index > 0) {
        [templateBuilderExercises[index - 1], templateBuilderExercises[index]] = [templateBuilderExercises[index], templateBuilderExercises[index - 1]];
      }
      if (action === 'move-down' && index < templateBuilderExercises.length - 1) {
        [templateBuilderExercises[index + 1], templateBuilderExercises[index]] = [templateBuilderExercises[index], templateBuilderExercises[index + 1]];
      }
      if (action === 'sets-down') templateBuilderExercises[index].sets = Math.max(1, (templateBuilderExercises[index].sets || 3) - 1);
      if (action === 'sets-up') templateBuilderExercises[index].sets = Math.min(12, (templateBuilderExercises[index].sets || 3) + 1);
      dirtyForms.note('template-editor');
      syncTemplateEditorText();
      renderTemplateBuilder();
    });

    $('#open-workout-exercise-picker').addEventListener('click', event => openExercisePicker('workout', event.currentTarget));
    $('#open-template-exercise-picker').addEventListener('click', event => openExercisePicker('template', event.currentTarget));
    $('#close-exercise-picker').addEventListener('click', closeExercisePicker);
    $('#exercise-picker-modal').addEventListener('click', event => { if (event.target.id === 'exercise-picker-modal') closeExercisePicker(); });
    $('#exercise-picker-modal').addEventListener('keydown', trapExercisePickerFocus);
    document.addEventListener('focusin', event => {
      const modal = $('#exercise-picker-modal');
      if (modal.classList.contains('hidden') || modal.contains(event.target)) return;
      const target = exercisePickerFocusableElements()[0] || modal;
      target.focus();
    });
    $('#exercise-picker-search').addEventListener('input', renderExercisePickerList);
    $('#body-part-filter').addEventListener('click', () => cyclePickerFilter('body'));
    $('#category-filter').addEventListener('click', () => cyclePickerFilter('category'));
    $('#sort-exercises').addEventListener('click', togglePickerSort);
    $('#confirm-exercise-picker').addEventListener('click', () => confirmPickerExercise());
    $('#show-new-exercise').addEventListener('click', () => {
      const form = $('#new-exercise-form');
      const showing = form.classList.contains('hidden');
      form.classList.toggle('hidden', !showing);
      exercisePickerDrafts[exercisePickerMode].visible = showing;
      if (showing && !exercisePickerDrafts[exercisePickerMode].name) {
        exercisePickerDrafts[exercisePickerMode].name = $('#exercise-picker-search').value.trim();
        $('#new-exercise-name').value = exercisePickerDrafts[exercisePickerMode].name;
      }
      if (showing) setTimeout(() => {
        if (!$('#exercise-picker-modal').classList.contains('hidden') && exercisePickerDrafts[exercisePickerMode].visible) {
          $('#new-exercise-name').focus();
        }
      }, 40);
    });
    $('#new-exercise-name').addEventListener('input', event => {
      exercisePickerDrafts[exercisePickerMode] = { name: event.currentTarget.value, visible: true };
      event.currentTarget.removeAttribute('aria-invalid');
      $('#new-exercise-name-error').textContent = '';
      dirtyForms.note('new-exercise-form');
    });
    $('#new-exercise-form').addEventListener('reset', () => clearExercisePickerDraft(exercisePickerMode));
    $('#new-exercise-form').addEventListener('submit', event => {
      event.preventDefault();
      confirmPickerExercise($('#new-exercise-name').value);
    });
    $('#workout-keypad').addEventListener('pointerdown', event => event.preventDefault());
    $('#workout-keypad').addEventListener('click', event => {
      const button = event.target.closest('button[data-key]');
      if (button) handleWorkoutKeypad(button.dataset.key);
    });
    document.addEventListener('click', hideWorkoutKeypadIfOutside);
    $('#cancel-workout').addEventListener('click', cancelActiveWorkout);
    $('#cancel-workout-top').addEventListener('click', cancelActiveWorkout);

    function cancelActiveWorkout() {
      if (!workoutActive || workoutSaveOperation) return;
      if (!historicalWorkoutEdit && storedNewWorkoutPost()) { showUncertainWorkout(); return; }
      const wasHistoricalEdit = historicalWorkoutEdit;
      const prompt = wasHistoricalEdit
        ? 'Cancel editing? Your saved workout will stay unchanged.'
        : 'Cancel this workout and delete the on-device draft?';
      if (!window.confirm(prompt)) return;
      if (!clearWorkoutDraft()) {
        setMessage('#workout-message', wasHistoricalEdit
          ? 'Could not delete the on-device edit draft. Edit was not cancelled; please retry.'
          : 'Could not delete the on-device draft. Workout was not cancelled; please retry.', 'error');
        return;
      }
      editingWorkoutId = null;
      historicalWorkoutEdit = false;
      setWorkoutActive(false);
      $('#sets').innerHTML = '';
      $('#workout-summary').classList.add('hidden');
      $('#workout-keypad')?.classList.add('hidden');
      document.body.classList.remove('keypad-open');
      activeWorkoutInput = null;
      if (activeTemplateKey) selectWorkoutTemplate(activeTemplateKey);
      setMessage('#workout-message', wasHistoricalEdit ? 'Edit cancelled. Saved workout unchanged.' : 'Workout cancelled. Draft cleared.');
    }

    $('#nutrition-date').addEventListener('change', () => {
      advanceSelectedDiaryDateEpoch($('#nutrition-date').value);
      savedMealRefreshOwner.invalidate(); recipeLogRefreshOwner.invalidate();
      loadNutritionDiary().catch(err => setMessage('#nutrition-message', err.message, 'error'));
    });
    $('#nutrition-diary').addEventListener('click', async event => {
      const repeatButton = event.target.closest('button[data-action="repeat-nutrition-entry"]');
      if (repeatButton) {
        // Repeat skips the finder/search but never appends on the first tap: it
        // opens a review sheet with the stored serving, meal, and date so the
        // write only happens after an explicit Add.
        openRepeatReview(repeatButton.dataset.id, repeatButton).catch(err => setMessage('#nutrition-message', err.message, 'error'));
        return;
      }
      const button = event.target.closest('button[data-action]');
      const actions = { 'edit-nutrition-entry': 'edit', 'delete-nutrition-entry': 'delete', 'undo-nutrition-entry': 'restore' };
      if (button && actions[button.dataset.action]) openEntryCorrection(button.dataset.id, actions[button.dataset.action], button)
        .catch(err => setMessage('#nutrition-message', err.message, 'error'));
    });
    $('#rest-minus').addEventListener('click', () => adjustRestTimer(-15));
    $('#rest-plus').addEventListener('click', () => adjustRestTimer(15));

    // >>> BODY_DELETE_UNDO
    const BODY_CORRECTION_UNCERTAIN_MS = 15000;
    // This state is deliberately memory-only. A reload/auth teardown discards all
    // operation identities; reconnect only re-enables explicit Retry controls.
    function bodyCorrectionRequest(action, metricId, expectedRevision, fingerprint) {
      const payload = Object.freeze({
        action,
        expected_revision: expectedRevision,
        review_fingerprint: fingerprint,
        idempotency_key: `body-correction-${crypto.randomUUID()}`,
      });
      return {
        action, metricId, expectedRevision, fingerprint,
        path: `/api/body-metrics/${metricId}/correction`,
        body: JSON.stringify(payload),
        authGeneration: authViewGeneration,
        state: 'submitted', attemptId: null,
      };
    }

    function bodyReviewValue(value, suffix = '') {
      return value === null || value === undefined || value === '' ? 'Not recorded' : `${value}${suffix}`;
    }

    function setBodyReviewInert(active) {
      const modal = $('#body-delete-review');
      const panel = $('#trends-panel');
      if (!modal || !panel) return;
      Array.from(panel.children).forEach(child => {
        if (child !== modal) {
          if (active) child.setAttribute('inert', '');
          else child.removeAttribute('inert');
        }
      });
    }

    function syncBodyCorrectionUi() {
      const operation = bodyCorrectionOperation;
      const reviewOpen = !$('#body-delete-review').classList.contains('hidden');
      const pendingDelete = operation && operation.action === 'delete';
      $('#body-delete-confirm').disabled = Boolean(operation);
      $('#body-delete-cancel').disabled = Boolean(operation);
      $('#body-delete-retry').hidden = !(pendingDelete && operation.state === 'uncertain');
      $('#body-delete-retry').disabled = !pendingDelete || operation.state !== 'uncertain';
      $('#body-undo').disabled = Boolean(operation) || !bodyUndoState;
      $('#body-undo-retry').hidden = !(operation && operation.action === 'restore' && operation.state === 'uncertain');
      $('#body-undo-retry').disabled = !(operation && operation.action === 'restore' && operation.state === 'uncertain');
      if (reviewOpen) syncOnlineRequiredActions();
      if (operation && operation.focusedState !== operation.state) {
        operation.focusedState = operation.state;
        const target = operation.state === 'submitted'
          ? $('#body-delete-review-message')
          : operation.state === 'uncertain'
            ? (operation.action === 'restore' ? $('#body-undo-retry') : $('#body-delete-retry'))
            : null;
        if (target && !target.hidden && !target.disabled) requestAnimationFrame(() => target.focus({ preventScroll: true }));
      }
    }

    async function openBodyDeleteReview(metricId, opener) {
      if (bodyCorrectionOperation) return;
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        setConnectivityBanner(OFFLINE_ACTION_MESSAGE, 'error');
        return;
      }
      const requestId = ++bodyDeleteReviewSequence;
      const authGeneration = authViewGeneration;
      const scrollY = window.scrollY;
      const review = await api(`/api/body-metrics/${metricId}/delete-review`);
      if (requestId !== bodyDeleteReviewSequence || authGeneration !== authViewGeneration) return;
      bodyDeleteReviewState = { review, opener, scrollY, authGeneration };
      const item = review.body_metric;
      const fields = [
        ['Date', bodyReviewValue(item.date)],
        ['Weight', bodyReviewValue(item.weight_kg, ' kg')],
        ['Body fat', bodyReviewValue(item.body_fat_pct, '%')],
        ['Waist', bodyReviewValue(item.waist_cm, ' cm')],
        ['Notes', bodyReviewValue(item.notes)],
      ];
      $('#body-delete-review-fields').innerHTML = fields.map(([label, value]) => `<dt>${label}</dt><dd>${escapeHtml(String(value))}</dd>`).join('');
      setMessage('#body-delete-review-message', '');
      $('#body-delete-review').classList.remove('hidden');
      setBodyReviewInert(true);
      syncBodyCorrectionUi();
      window.scrollTo(0, scrollY);
      $('#body-delete-cancel').focus({ preventScroll: true });
    }

    function closeBodyDeleteReview(options = {}) {
      if (bodyCorrectionOperation && !options.force) return;
      const state = bodyDeleteReviewState;
      $('#body-delete-review').classList.add('hidden');
      setBodyReviewInert(false);
      $('#body-delete-review-fields').innerHTML = '';
      setMessage('#body-delete-review-message', '');
      bodyDeleteReviewState = null;
      if (state) {
        window.scrollTo(0, state.scrollY);
        if (options.restoreFocus !== false && state.opener?.isConnected) state.opener.focus({ preventScroll: true });
      }
    }

    function expireBodyUndo() {
      if (!bodyUndoState) return;
      if (bodyUndoTimer) clearTimeout(bodyUndoTimer);
      bodyUndoTimer = null;
      bodyUndoState = null;
      $('#body-undo').hidden = true;
      $('#body-undo-retry').hidden = true;
      $('#body-undo-region').classList.remove('hidden');
      setMessage('#body-correction-status', 'Undo window expired. This measurement remains deleted.', 'error');
    }

    async function refreshAfterBodyCorrection(scrollY) {
      await Promise.allSettled([loadHistory(), loadStatus()]);
      window.scrollTo(0, scrollY);
    }

    function finishBodyCorrection(operation, result, transportElapsedMs = 0) {
      const scrollY = bodyDeleteReviewState?.scrollY ?? window.scrollY;
      bodyCorrectionOperation = null;
      $('#body-metric-entry').open = true;
      if (operation.action === 'delete') {
        const serverRemainingMs = (Number(result.undo_expires_at) - Number(result.server_time)) * 1000;
        const remainingMs = Math.max(0, serverRemainingMs - transportElapsedMs);
        closeBodyDeleteReview({ force: true, restoreFocus: false });
        bodyUndoState = {
          metricId: operation.metricId,
          expectedRevision: result.revision,
          fingerprint: result.restore_review_fingerprint,
          authGeneration: operation.authGeneration,
          scrollY,
        };
        $('#body-undo').hidden = remainingMs <= 0;
        $('#body-undo-region').classList.remove('hidden');
        setMessage(
          '#body-correction-status',
          remainingMs > 0
            ? 'Measurement deleted. Undo is available for up to 10 minutes.'
            : 'Undo window expired. This measurement remains deleted.',
          remainingMs > 0 ? '' : 'error',
        );
        if (bodyUndoTimer) clearTimeout(bodyUndoTimer);
        bodyUndoTimer = remainingMs > 0 ? setTimeout(expireBodyUndo, remainingMs) : null;
        if (remainingMs <= 0) bodyUndoState = null;
        syncBodyCorrectionUi();
        (bodyUndoState ? $('#body-undo') : $('#body-history-heading')).focus({ preventScroll: true });
        refreshAfterBodyCorrection(scrollY);
      } else {
        if (bodyUndoTimer) clearTimeout(bodyUndoTimer);
        bodyUndoTimer = null;
        bodyUndoState = null;
        $('#body-undo-region').classList.add('hidden');
        setMessage('#body-correction-status', '');
        syncBodyCorrectionUi();
        $('#body-history-heading').focus({ preventScroll: true });
        refreshAfterBodyCorrection(scrollY);
      }
    }

    async function attemptBodyCorrection(operation) {
      if (bodyCorrectionOperation !== operation || operation.attemptId !== null) return;
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        syncBodyCorrectionUi();
        return;
      }
      operation.state = 'submitted';
      operation.attemptId = ++bodyCorrectionOperationSequence;
      const attemptId = operation.attemptId;
      operation.attemptStartedAt = typeof performance !== 'undefined' && performance.now
        ? performance.now()
        : Date.now();
      syncBodyCorrectionUi();
      let result;
      let timeoutId;
      try {
        // The deadline never aborts the original request. This attempt stops
        // owning the operation, so its late result cannot render or clear state.
        const request = api(operation.path, { method: 'POST', body: operation.body });
        const deadline = new Promise((_, reject) => {
          timeoutId = setTimeout(() => {
            const error = new Error('Body correction result not confirmed before the retry deadline.');
            error.code = 'BODY_CORRECTION_UNCERTAIN';
            reject(error);
          }, BODY_CORRECTION_UNCERTAIN_MS);
        });
        result = await Promise.race([request, deadline]);
      } catch (error) {
        if (bodyCorrectionOperation !== operation || operation.attemptId !== attemptId || operation.authGeneration !== authViewGeneration) return;
        operation.attemptId = null;
        if (!error.status || error.status >= 500) {
          operation.state = 'uncertain';
          const message = `${operation.action === 'delete' ? 'Delete' : 'Undo'} result not confirmed. Retry uses the exact same operation.`;
          setMessage(operation.action === 'delete' ? '#body-delete-review-message' : '#body-correction-status', message, 'error');
          syncBodyCorrectionUi();
          return;
        }
        bodyCorrectionOperation = null;
        syncBodyCorrectionUi();
        if (error.status === 410 && operation.action === 'restore') expireBodyUndo();
        else setMessage(operation.action === 'delete' ? '#body-delete-review-message' : '#body-correction-status', error.message, 'error');
        return;
      } finally {
        if (timeoutId) clearTimeout(timeoutId);
      }
      if (bodyCorrectionOperation !== operation || operation.attemptId !== attemptId || operation.authGeneration !== authViewGeneration) return;
      const completedAt = typeof performance !== 'undefined' && performance.now
        ? performance.now()
        : Date.now();
      finishBodyCorrection(operation, result, Math.max(0, completedAt - operation.attemptStartedAt));
    }

    function confirmBodyMetricDelete() {
      if (!bodyDeleteReviewState || bodyCorrectionOperation) return;
      const review = bodyDeleteReviewState.review;
      bodyCorrectionOperation = bodyCorrectionRequest('delete', review.metric_id, review.revision, review.review_fingerprint);
      syncBodyCorrectionUi();
      attemptBodyCorrection(bodyCorrectionOperation);
    }

    function undoBodyMetric() {
      if (!bodyUndoState || bodyCorrectionOperation) return;
      const undo = bodyUndoState;
      if (undo.authGeneration !== authViewGeneration) return;
      bodyCorrectionOperation = bodyCorrectionRequest('restore', undo.metricId, undo.expectedRevision, undo.fingerprint);
      syncBodyCorrectionUi();
      attemptBodyCorrection(bodyCorrectionOperation);
    }

    function clearBodyCorrection(options = {}) {
      bodyDeleteReviewSequence += 1;
      bodyCorrectionOperationSequence += 1;
      bodyCorrectionOperation = null;
      if (bodyUndoTimer) clearTimeout(bodyUndoTimer);
      bodyUndoTimer = null;
      bodyUndoState = null;
      closeBodyDeleteReview({ force: true, restoreFocus: !options.authTeardown });
      $('#body-undo-region').classList.add('hidden');
      $('#body-undo').hidden = false;
      $('#body-undo-retry').hidden = true;
      setMessage('#body-correction-status', '');
      syncBodyCorrectionUi();
    }

    function handleBodyDeleteDialogKeydown(event) {
      const modal = $('#body-delete-review');
      if (modal.classList.contains('hidden')) return false;
      if (event.key === 'Escape' && !bodyCorrectionOperation) {
        event.preventDefault();
        closeBodyDeleteReview();
        return true;
      }
      if (event.key !== 'Tab') return false;
      const focusable = Array.from(modal.querySelectorAll('button:not([hidden]):not([disabled])'));
      if (!focusable.length) {
        event.preventDefault();
        $('#body-delete-review-message').focus({ preventScroll: true });
        return true;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (!focusable.includes(document.activeElement)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus({ preventScroll: true });
        return true;
      }
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); return true; }
      if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); return true; }
      return false;
    }
    // Marker consumed by update-safety contract: blocked-body-correction.
    // <<< BODY_DELETE_UNDO

    // >>> WORKOUT_DELETE_UNDO
    const WORKOUT_CORRECTION_UNCERTAIN_MS = 15000;
    const WORKOUT_UNDO_MAX_MS = 600000;
    // Memory-only like body corrections: reload, auth teardown, and pagehide drop
    // every operation identity; reconnect only re-enables explicit Retry controls.
    let workoutReviewInerted = [];

    function workoutCorrectionRequest(action, workoutId, expectedRevision, fingerprint) {
      return {
        request: Object.freeze({
          action, workoutId, expectedRevision, fingerprint,
          path: `/api/workouts/${workoutId}/correction`,
          body: JSON.stringify({
            action,
            expected_revision: expectedRevision,
            review_fingerprint: fingerprint,
            idempotency_key: `workout-correction-${crypto.randomUUID()}`,
          }),
          authGeneration: authViewGeneration,
        }),
        state: 'submitted', attemptId: null, attempts: 0, focusedState: null,
      };
    }

    // Presentation only: the server remaining interval minus this attempt's
    // transport age, never longer than the server's 10-minute window.
    function workoutUndoRemainingMs(result, transportElapsedMs) {
      const serverRemainingMs = (Number(result.undo_expires_at) - Number(result.server_time)) * 1000;
      if (!Number.isFinite(serverRemainingMs)) return 0;
      const elapsedMs = Math.max(0, Number(transportElapsedMs) || 0);
      return Math.max(0, Math.min(WORKOUT_UNDO_MAX_MS, serverRemainingMs) - elapsedMs);
    }

    function workoutReviewValue(value) {
      return value === null || value === undefined || value === '' ? 'Not recorded' : String(value);
    }

    function workoutReviewSetText(set) {
      const weight = set.weight_kg == null ? 'no weight' : `${set.weight_kg} kg`;
      const rpe = set.rpe == null ? '' : ` · RPE ${set.rpe}`;
      const notes = set.notes ? ` · ${set.notes}` : '';
      return `${set.exercise} · set ${set.set_index} · ${set.reps} reps · ${weight}${rpe}${notes}`;
    }

    function setWorkoutReviewInert(active) {
      workoutReviewInerted.forEach(element => element.removeAttribute('inert'));
      const modal = $('#workout-delete-review');
      workoutReviewInerted = active
        ? [...appCard.children].filter(element => element !== modal && !element.hasAttribute('inert'))
        : [];
      workoutReviewInerted.forEach(element => element.setAttribute('inert', ''));
    }

    function focusVisibleWorkoutTarget(target) {
      if (!target?.isConnected) return;
      const panel = target.closest('.tab-panel');
      if (panel?.classList.contains('hidden')) switchTab(panel.id);
      const disclosure = target.closest('details');
      if (disclosure) disclosure.open = true;
      const rect = target.getBoundingClientRect();
      const nav = document.querySelector('.tab-nav')?.getBoundingClientRect();
      const bottom = nav && nav.top > 0 && nav.top < window.innerHeight ? nav.top : window.innerHeight;
      if (rect.top < 0 || rect.bottom > bottom) target.scrollIntoView({ block: 'center' });
      target.focus({ preventScroll: true });
    }

    function syncWorkoutCorrectionUi() {
      const operation = workoutCorrectionOperation;
      const action = operation?.request.action;
      const uncertain = operation?.state === 'uncertain';
      $('#workout-delete-confirm').disabled = Boolean(operation);
      $('#workout-delete-cancel').disabled = Boolean(operation);
      $('#workout-delete-retry').hidden = !(action === 'delete' && uncertain);
      $('#workout-delete-retry').disabled = !(action === 'delete' && uncertain);
      $('#workout-undo').disabled = Boolean(operation) || !workoutUndoState;
      $('#workout-undo-retry').hidden = !(action === 'restore' && uncertain);
      $('#workout-undo-retry').disabled = !(action === 'restore' && uncertain);
      if (!$('#workout-delete-review').classList.contains('hidden')) syncOnlineRequiredActions();
      if (operation && operation.focusedState !== operation.state) {
        operation.focusedState = operation.state;
        const target = uncertain
          ? $(action === 'restore' ? '#workout-undo-retry' : '#workout-delete-retry')
          : $(action === 'restore' ? '#workout-correction-status' : '#workout-delete-review-message');
        if (!target.hidden && !target.disabled) target.focus({ preventScroll: true });
      }
    }

    function workoutIsOpenForEditing(workoutId) {
      if (editingWorkoutId === workoutId) return true;
      try {
        return readWorkoutDraft(window.localStorage, workoutDraftKey)?.editingWorkoutId === workoutId;
      } catch (_) {
        return false;
      }
    }

    async function openWorkoutDeleteReview(workoutId, opener) {
      if (workoutCorrectionOperation) return;
      if (workoutUndoState) {
        setMessage('#workout-correction-status', 'Use the current workout Undo or wait for its window to expire before deleting another workout.');
        focusVisibleWorkoutTarget($('#workout-undo'));
        return;
      }
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        setConnectivityBanner(OFFLINE_ACTION_MESSAGE, 'error');
        return;
      }
      // Saving an open editor for a deleted session would silently create a new one.
      if (workoutIsOpenForEditing(workoutId)) throw new Error('Finish or discard the open workout before deleting it.');
      const requestId = ++workoutDeleteReviewSequence;
      const authGeneration = authViewGeneration;
      const scrollY = window.scrollY;
      const review = await api(`/api/workouts/${workoutId}/delete-review`);
      if (requestId !== workoutDeleteReviewSequence || authGeneration !== authViewGeneration || workoutCorrectionOperation) return;
      const anchor = opener.closest('#workout-history, #history-lists') || $('#workout-history');
      workoutDeleteReviewState = { review, opener, anchor, scrollY, authGeneration };
      const item = review.workout;
      $('#workout-delete-review-fields').innerHTML = [
        ['Date', item.date], ['Title', item.title], ['Notes', item.notes], ['Sets', review.sets.length],
      ].map(([label, value]) => `<dt>${label}</dt><dd>${escapeHtml(workoutReviewValue(value))}</dd>`).join('');
      $('#workout-delete-review-sets').innerHTML = review.sets.length
        ? review.sets.map(set => `<li>${escapeHtml(workoutReviewSetText(set))}</li>`).join('')
        : '<li>No sets recorded.</li>';
      setMessage('#workout-delete-review-message', '');
      $('#workout-delete-review').classList.remove('hidden');
      setWorkoutReviewInert(true);
      syncWorkoutCorrectionUi();
      window.scrollTo(0, scrollY);
      $('#workout-delete-cancel').focus({ preventScroll: true });
    }

    function closeWorkoutDeleteReview(options = {}) {
      if (workoutCorrectionOperation && !options.force) return;
      const state = workoutDeleteReviewState;
      $('#workout-delete-review').classList.add('hidden');
      setWorkoutReviewInert(false);
      $('#workout-delete-review-fields').innerHTML = '';
      $('#workout-delete-review-sets').innerHTML = '';
      setMessage('#workout-delete-review-message', '');
      workoutDeleteReviewState = null;
      if (state) {
        window.scrollTo(0, state.scrollY);
        if (options.restoreFocus !== false) focusVisibleWorkoutTarget(state.opener?.isConnected ? state.opener : state.anchor);
      }
    }

    function expireWorkoutUndo() {
      if (!workoutUndoState) return;
      if (workoutCorrectionOperation?.request.action === 'restore') {
        // Expiry cannot determine whether an already submitted restore committed.
        // Keep its anchor and exact retry until the server resolves the operation.
        workoutUndoState.deadlinePassed = true;
        workoutUndoTimer = null;
        setMessage('#workout-correction-status', 'Undo deadline passed. Wait for the result or retry the unchanged Undo.');
        return;
      }
      const region = $('#workout-undo-region');
      const hadFocus = region.contains(document.activeElement);
      const { anchor } = workoutUndoState;
      if (workoutUndoTimer) clearTimeout(workoutUndoTimer);
      workoutUndoTimer = null;
      workoutUndoState = null;
      $('#workout-undo').hidden = true;
      $('#workout-undo-retry').hidden = true;
      region.classList.remove('hidden');
      setMessage('#workout-correction-status', 'Undo window expired. This workout remains deleted.', 'error');
      syncWorkoutCorrectionUi();
      if (hadFocus) focusVisibleWorkoutTarget(anchor);
    }

    function refreshAfterWorkoutCorrection() {
      Promise.allSettled([loadHistory(), loadStatus()]);
    }

    function finishWorkoutCorrection(operation, result, transportElapsedMs = 0) {
      const { request } = operation;
      workoutCorrectionOperation = null;
      const region = $('#workout-undo-region');
      if (request.action === 'delete') {
        const anchor = workoutDeleteReviewState?.anchor || $('#workout-history');
        const remainingMs = workoutUndoRemainingMs(result, transportElapsedMs);
        closeWorkoutDeleteReview({ force: true, restoreFocus: false });
        if (workoutUndoTimer) clearTimeout(workoutUndoTimer);
        workoutUndoTimer = remainingMs > 0 ? setTimeout(expireWorkoutUndo, remainingMs) : null;
        workoutUndoState = remainingMs > 0 ? {
          workoutId: request.workoutId,
          expectedRevision: result.revision,
          fingerprint: result.restore_review_fingerprint,
          authGeneration: request.authGeneration,
          anchor,
        } : null;
        anchor.before(region);
        region.classList.remove('hidden');
        $('#workout-undo').hidden = !workoutUndoState;
        setMessage(
          '#workout-correction-status',
          workoutUndoState ? 'Workout deleted. Undo is available for up to 10 minutes.' : 'Undo window expired. This workout remains deleted.',
          workoutUndoState ? '' : 'error',
        );
        syncWorkoutCorrectionUi();
        focusVisibleWorkoutTarget(workoutUndoState ? $('#workout-undo') : anchor);
      } else {
        // Focus stable visible history before hiding Undo or starting refresh work.
        focusVisibleWorkoutTarget(workoutUndoState?.anchor || $('#workout-history'));
        if (workoutUndoTimer) clearTimeout(workoutUndoTimer);
        workoutUndoTimer = null;
        workoutUndoState = null;
        region.classList.add('hidden');
        setMessage('#workout-correction-status', '');
        syncWorkoutCorrectionUi();
      }
      refreshAfterWorkoutCorrection();
    }

    async function attemptWorkoutCorrection(operation) {
      const { request } = operation;
      if (workoutCorrectionOperation !== operation || request.authGeneration !== authViewGeneration) return;
      if (operation.attemptId !== null && operation.state === 'submitted') return;
      const messageSelector = request.action === 'delete' ? '#workout-delete-review-message' : '#workout-correction-status';
      const noun = request.action === 'delete' ? 'Delete' : 'Undo';
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        if (!operation.attempts) {
          // Nothing was sent, so there is no outcome to reconcile.
          workoutCorrectionOperation = null;
          setMessage(messageSelector, `Offline. ${noun} was not sent.`, 'error');
        }
        syncWorkoutCorrectionUi();
        return;
      }
      const attemptId = ++workoutCorrectionOperationSequence;
      const startedAt = performance.now();
      operation.attemptId = attemptId;
      operation.attempts += 1;
      operation.state = 'submitted';
      syncWorkoutCorrectionUi();
      const owns = () => workoutCorrectionOperation === operation
        && operation.attemptId === attemptId
        && request.authGeneration === authViewGeneration;
      // The deadline changes presentation only. The request is never aborted and
      // keeps ownership until it settles or an explicit unchanged Retry replaces it.
      const timeoutId = setTimeout(() => {
        if (!owns() || operation.state !== 'submitted') return;
        operation.state = 'uncertain';
        setMessage(messageSelector, `${noun} result not confirmed yet. Retry uses the exact same operation.`, 'error');
        syncWorkoutCorrectionUi();
      }, WORKOUT_CORRECTION_UNCERTAIN_MS);
      let result;
      try {
        result = await api(request.path, { method: 'POST', body: request.body });
      } catch (error) {
        if (!owns()) return;
        operation.attemptId = null;
        if (!error.status || error.status >= 500) {
          operation.state = 'uncertain';
          setMessage(messageSelector, `${noun} result not confirmed. Retry uses the exact same operation.`, 'error');
          syncWorkoutCorrectionUi();
          return;
        }
        workoutCorrectionOperation = null;
        syncWorkoutCorrectionUi();
        if (request.action === 'restore' && (error.status === 410 || workoutUndoState?.deadlinePassed)) expireWorkoutUndo();
        else setMessage(messageSelector, error.message, 'error');
        return;
      } finally {
        clearTimeout(timeoutId);
      }
      if (!owns()) return;
      finishWorkoutCorrection(operation, result, Math.max(0, performance.now() - startedAt));
    }

    function confirmWorkoutDelete() {
      const state = workoutDeleteReviewState;
      if (!state || workoutCorrectionOperation || state.authGeneration !== authViewGeneration) return;
      const { review } = state;
      workoutCorrectionOperation = workoutCorrectionRequest('delete', review.workout_id, review.revision, review.review_fingerprint);
      syncWorkoutCorrectionUi();
      attemptWorkoutCorrection(workoutCorrectionOperation);
    }

    function undoWorkoutDelete() {
      const undo = workoutUndoState;
      if (!undo || workoutCorrectionOperation || undo.authGeneration !== authViewGeneration) return;
      workoutCorrectionOperation = workoutCorrectionRequest('restore', undo.workoutId, undo.expectedRevision, undo.fingerprint);
      syncWorkoutCorrectionUi();
      attemptWorkoutCorrection(workoutCorrectionOperation);
    }

    function retryWorkoutCorrection(action) {
      const operation = workoutCorrectionOperation;
      if (operation?.request.action === action && operation.state === 'uncertain') attemptWorkoutCorrection(operation);
    }

    function clearWorkoutCorrection(options = {}) {
      workoutDeleteReviewSequence += 1;
      workoutCorrectionOperationSequence += 1;
      workoutCorrectionOperation = null;
      if (workoutUndoTimer) clearTimeout(workoutUndoTimer);
      workoutUndoTimer = null;
      workoutUndoState = null;
      closeWorkoutDeleteReview({ force: true, restoreFocus: !options.authTeardown });
      $('#workout-undo-region').classList.add('hidden');
      $('#workout-undo').hidden = false;
      $('#workout-undo-retry').hidden = true;
      setMessage('#workout-correction-status', '');
      syncWorkoutCorrectionUi();
    }
    // Marker consumed by update-safety contract: blocked-workout-correction.
    // <<< WORKOUT_DELETE_UNDO

    // >>> NUTRITION_SUMMARY_DELETE_UNDO
    const NUTRITION_SUMMARY_CORRECTION_UNCERTAIN_MS = 15000;
    const NUTRITION_SUMMARY_UNDO_MAX_MS = 600000;
    // Memory-only like body corrections: reload, auth teardown, and pagehide drop
    // every operation identity; reconnect only re-enables explicit Retry controls.
    let nutritionSummaryReviewInerted = [];

    function nutritionSummaryCorrectionRequest(action, entryDate, expectedRevision, fingerprint) {
      return {
        request: Object.freeze({
          action, entryDate, expectedRevision, fingerprint,
          path: `/api/nutrition/${entryDate}/correction`,
          body: JSON.stringify({
            action,
            expected_revision: expectedRevision,
            review_fingerprint: fingerprint,
            idempotency_key: `nutrition-summary-correction-${crypto.randomUUID()}`,
          }),
          authGeneration: authViewGeneration,
        }),
        state: 'submitted', attemptId: null, attempts: 0, focusedState: null, startedAt: null,
      };
    }

    // Presentation only: subtract the full operation age because receipt times
    // are immutable across retries. Never extend the server's 10-minute window.
    function nutritionSummaryUndoRemainingMs(result, transportElapsedMs) {
      const serverRemainingMs = (Number(result.undo_expires_at) - Number(result.server_time)) * 1000;
      if (!Number.isFinite(serverRemainingMs)) return 0;
      const elapsedMs = Math.max(0, Number(transportElapsedMs) || 0);
      return Math.max(0, Math.min(NUTRITION_SUMMARY_UNDO_MAX_MS, serverRemainingMs) - elapsedMs);
    }

    function nutritionSummaryReviewValue(value) {
      return value === null || value === undefined || value === '' ? 'Not recorded' : String(value);
    }

    function setNutritionSummaryReviewInert(active) {
      nutritionSummaryReviewInerted.forEach(element => element.removeAttribute('inert'));
      const modal = $('#nutrition-summary-delete-review');
      nutritionSummaryReviewInerted = active
        ? [...appCard.children].filter(element => element !== modal && !element.hasAttribute('inert'))
        : [];
      nutritionSummaryReviewInerted.forEach(element => element.setAttribute('inert', ''));
    }

    function focusVisibleNutritionSummaryTarget(target) {
      if (!target?.isConnected) return;
      const panel = target.closest('.tab-panel');
      if (panel?.classList.contains('hidden')) switchTab(panel.id);
      const disclosure = target.closest('details');
      if (disclosure) disclosure.open = true;
      const rect = target.getBoundingClientRect();
      const nav = document.querySelector('.tab-nav')?.getBoundingClientRect();
      const bottom = nav && nav.top > 0 && nav.top < window.innerHeight ? nav.top : window.innerHeight;
      if (rect.top < 0 || rect.bottom > bottom) target.scrollIntoView({ block: 'center' });
      target.focus({ preventScroll: true });
    }

    function syncNutritionSummaryCorrectionUi() {
      const operation = nutritionSummaryCorrectionOperation;
      const action = operation?.request.action;
      const uncertain = operation?.state === 'uncertain';
      $('#nutrition-summary-delete-confirm').disabled = Boolean(operation);
      $('#nutrition-summary-delete-cancel').disabled = Boolean(operation);
      $('#nutrition-summary-delete-retry').hidden = !(action === 'delete' && uncertain);
      $('#nutrition-summary-delete-retry').disabled = !(action === 'delete' && uncertain);
      $('#nutrition-summary-undo').disabled = Boolean(operation) || !nutritionSummaryUndoState;
      $('#nutrition-summary-undo-retry').hidden = !(action === 'restore' && uncertain);
      $('#nutrition-summary-undo-retry').disabled = !(action === 'restore' && uncertain);
      if (!$('#nutrition-summary-delete-review').classList.contains('hidden')) syncOnlineRequiredActions();
      if (operation && operation.focusedState !== operation.state) {
        operation.focusedState = operation.state;
        const target = uncertain
          ? $(action === 'restore' ? '#nutrition-summary-undo-retry' : '#nutrition-summary-delete-retry')
          : $(action === 'restore' ? '#nutrition-summary-correction-status' : '#nutrition-summary-delete-review-message');
        if (!target.hidden && !target.disabled) target.focus({ preventScroll: true });
      }
    }

    async function openNutritionSummaryDeleteReview(entryDate, opener) {
      if (nutritionSummaryCorrectionOperation) return;
      if (nutritionSummaryUndoState) {
        setMessage('#nutrition-summary-correction-status', 'Use the current summary Undo or wait for its window to expire before deleting another summary.');
        focusVisibleNutritionSummaryTarget($('#nutrition-summary-undo'));
        return;
      }
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        setConnectivityBanner(OFFLINE_ACTION_MESSAGE, 'error');
        return;
      }
      const requestId = ++nutritionSummaryDeleteReviewSequence;
      const authGeneration = authViewGeneration;
      const scrollY = window.scrollY;
      const ownsReview = () => requestId === nutritionSummaryDeleteReviewSequence
        && authGeneration === authViewGeneration && !nutritionSummaryCorrectionOperation;
      let review;
      try {
        review = await api(`/api/nutrition/${entryDate}/delete-review`);
      } catch (error) {
        if (!ownsReview()) return;
        throw error;
      }
      if (!ownsReview()) return;
      const anchor = opener.closest('#history-lists') || $('#history-lists');
      nutritionSummaryDeleteReview = { review, opener, anchor, scrollY, authGeneration };
      const item = review.summary;
      $('#nutrition-summary-delete-review-fields').innerHTML = [
        ['Date', item.date], ['Stored calories (kcal)', item.calories],
        ['Stored protein (g)', item.protein_g], ['Stored carbs (g)', item.carbs_g],
        ['Stored fat (g)', item.fat_g], ['Stored fiber (g)', item.fiber_g],
        ['Notes', item.notes], ['Last updated', item.updated_at],
      ].map(([label, value]) => `<dt>${label}</dt><dd>${escapeHtml(nutritionSummaryReviewValue(value))}</dd>`).join('');
      $('#nutrition-summary-delete-review-knowledge').innerHTML = Object.entries(review.nutrient_knowledge).map(([key, fact]) => {
        const label = key.replaceAll('_', ' ');
        const text = fact.value != null ? `Complete: ${fact.value}`
          : fact.unverified_count ? 'Unverified — completeness unknown'
          : `Unknown${fact.known_total != null ? ` (known subtotal: ${fact.known_total})` : ''}`;
        return `<li>${escapeHtml(label)}: ${escapeHtml(text)}</li>`;
      }).join('');
      setMessage('#nutrition-summary-delete-review-message', '');
      $('#nutrition-summary-delete-review').classList.remove('hidden');
      setNutritionSummaryReviewInert(true);
      syncNutritionSummaryCorrectionUi();
      window.scrollTo(0, scrollY);
      $('#nutrition-summary-delete-cancel').focus({ preventScroll: true });
    }

    function closeNutritionSummaryDeleteReview(options = {}) {
      if (nutritionSummaryCorrectionOperation && !options.force) return;
      nutritionSummaryDeleteReviewSequence += 1;
      const state = nutritionSummaryDeleteReview;
      $('#nutrition-summary-delete-review').classList.add('hidden');
      setNutritionSummaryReviewInert(false);
      $('#nutrition-summary-delete-review-fields').innerHTML = '';
      $('#nutrition-summary-delete-review-knowledge').innerHTML = '';
      setMessage('#nutrition-summary-delete-review-message', '');
      nutritionSummaryDeleteReview = null;
      if (state) {
        window.scrollTo(0, state.scrollY);
        if (options.restoreFocus !== false) focusVisibleNutritionSummaryTarget(state.opener?.isConnected ? state.opener : state.anchor);
      }
    }

    function expireNutritionSummaryUndo() {
      if (!nutritionSummaryUndoState) return;
      if (nutritionSummaryCorrectionOperation?.request.action === 'restore') {
        // Expiry cannot determine whether an already submitted restore committed.
        // Keep its anchor and exact retry until the server resolves the operation.
        nutritionSummaryUndoState.deadlinePassed = true;
        nutritionSummaryUndoTimer = null;
        setMessage('#nutrition-summary-correction-status', 'Undo deadline passed. Wait for the result or retry the unchanged Undo.');
        return;
      }
      const region = $('#nutrition-summary-undo-region');
      const hadFocus = region.contains(document.activeElement);
      const { anchor } = nutritionSummaryUndoState;
      if (nutritionSummaryUndoTimer) clearTimeout(nutritionSummaryUndoTimer);
      nutritionSummaryUndoTimer = null;
      nutritionSummaryUndoState = null;
      $('#nutrition-summary-undo').hidden = true;
      $('#nutrition-summary-undo-retry').hidden = true;
      region.classList.remove('hidden');
      setMessage('#nutrition-summary-correction-status', 'Undo window expired. This summary remains deleted.', 'error');
      syncNutritionSummaryCorrectionUi();
      if (hadFocus) focusVisibleNutritionSummaryTarget(anchor);
    }

    function refreshAfterNutritionSummaryCorrection() {
      Promise.allSettled([loadHistory(), loadStatus()]);
    }

    function finishNutritionSummaryCorrection(operation, result, transportElapsedMs = 0) {
      const { request } = operation;
      nutritionSummaryCorrectionOperation = null;
      const region = $('#nutrition-summary-undo-region');
      if (request.action === 'delete') {
        const anchor = nutritionSummaryDeleteReview?.anchor || $('#history-lists');
        const remainingMs = nutritionSummaryUndoRemainingMs(result, transportElapsedMs);
        closeNutritionSummaryDeleteReview({ force: true, restoreFocus: false });
        if (nutritionSummaryUndoTimer) clearTimeout(nutritionSummaryUndoTimer);
        nutritionSummaryUndoTimer = remainingMs > 0 ? setTimeout(expireNutritionSummaryUndo, remainingMs) : null;
        nutritionSummaryUndoState = remainingMs > 0 ? {
          entryDate: request.entryDate,
          expectedRevision: result.revision,
          fingerprint: result.restore_review_fingerprint,
          authGeneration: request.authGeneration,
          anchor,
        } : null;
        anchor.before(region);
        region.classList.remove('hidden');
        $('#nutrition-summary-undo').hidden = !nutritionSummaryUndoState;
        setMessage(
          '#nutrition-summary-correction-status',
          nutritionSummaryUndoState ? 'Summary deleted. Undo is available for up to 10 minutes.' : 'Undo window expired. This summary remains deleted.',
          nutritionSummaryUndoState ? '' : 'error',
        );
        syncNutritionSummaryCorrectionUi();
        focusVisibleNutritionSummaryTarget(nutritionSummaryUndoState ? $('#nutrition-summary-undo') : anchor);
      } else {
        // Focus stable visible history before hiding Undo or starting refresh work.
        const focusTarget = nutritionSummaryUndoState?.anchor || $('#history-lists');
        focusVisibleNutritionSummaryTarget(focusTarget);
        if (nutritionSummaryUndoTimer) clearTimeout(nutritionSummaryUndoTimer);
        nutritionSummaryUndoTimer = null;
        nutritionSummaryUndoState = null;
        region.classList.add('hidden');
        setMessage('#nutrition-summary-correction-status', '');
        syncNutritionSummaryCorrectionUi();
        // If the browser rejected focus while the old Undo owner was active,
        // reassert it after teardown and still before any refresh can run.
        if (document.activeElement !== focusTarget) focusVisibleNutritionSummaryTarget(focusTarget);
      }
      refreshAfterNutritionSummaryCorrection();
    }

    async function attemptNutritionSummaryCorrection(operation) {
      const { request } = operation;
      if (nutritionSummaryCorrectionOperation !== operation || request.authGeneration !== authViewGeneration) return;
      if (operation.attemptId !== null && operation.state === 'submitted') return;
      const messageSelector = request.action === 'delete' ? '#nutrition-summary-delete-review-message' : '#nutrition-summary-correction-status';
      const noun = request.action === 'delete' ? 'Delete' : 'Undo';
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        if (!operation.attempts) {
          // Nothing was sent, so there is no outcome to reconcile.
          nutritionSummaryCorrectionOperation = null;
          setMessage(messageSelector, `Offline. ${noun} was not sent.`, 'error');
        }
        syncNutritionSummaryCorrectionUi();
        return;
      }
      const attemptId = ++nutritionSummaryCorrectionOperationSequence;
      if (operation.startedAt === null) operation.startedAt = performance.now();
      operation.attemptId = attemptId;
      operation.attempts += 1;
      operation.state = 'submitted';
      syncNutritionSummaryCorrectionUi();
      const owns = () => nutritionSummaryCorrectionOperation === operation
        && operation.attemptId === attemptId
        && request.authGeneration === authViewGeneration;
      // The deadline changes presentation only. The request is never aborted and
      // keeps ownership until it settles or an explicit unchanged Retry replaces it.
      const timeoutId = setTimeout(() => {
        if (!owns() || operation.state !== 'submitted') return;
        operation.state = 'uncertain';
        setMessage(messageSelector, `${noun} result not confirmed yet. Retry uses the exact same operation.`, 'error');
        syncNutritionSummaryCorrectionUi();
      }, NUTRITION_SUMMARY_CORRECTION_UNCERTAIN_MS);
      let result;
      try {
        result = await api(request.path, { method: 'POST', body: request.body });
      } catch (error) {
        if (!owns()) return;
        operation.attemptId = null;
        if (!error.status || error.status >= 500) {
          operation.state = 'uncertain';
          setMessage(messageSelector, `${noun} result not confirmed. Retry uses the exact same operation.`, 'error');
          syncNutritionSummaryCorrectionUi();
          return;
        }
        nutritionSummaryCorrectionOperation = null;
        syncNutritionSummaryCorrectionUi();
        if (request.action === 'restore' && (error.status === 410 || nutritionSummaryUndoState?.deadlinePassed)) expireNutritionSummaryUndo();
        else setMessage(messageSelector, error.message, 'error');
        return;
      } finally {
        clearTimeout(timeoutId);
      }
      if (!owns()) return;
      finishNutritionSummaryCorrection(operation, result, Math.max(0, performance.now() - operation.startedAt));
    }

    function confirmNutritionSummaryDelete() {
      const state = nutritionSummaryDeleteReview;
      if (!state || nutritionSummaryCorrectionOperation || state.authGeneration !== authViewGeneration) return;
      const { review } = state;
      nutritionSummaryCorrectionOperation = nutritionSummaryCorrectionRequest('delete', review.entry_date, review.revision, review.review_fingerprint);
      syncNutritionSummaryCorrectionUi();
      attemptNutritionSummaryCorrection(nutritionSummaryCorrectionOperation);
    }

    function undoNutritionSummaryDelete() {
      const undo = nutritionSummaryUndoState;
      if (!undo || nutritionSummaryCorrectionOperation || undo.authGeneration !== authViewGeneration) return;
      nutritionSummaryCorrectionOperation = nutritionSummaryCorrectionRequest('restore', undo.entryDate, undo.expectedRevision, undo.fingerprint);
      syncNutritionSummaryCorrectionUi();
      attemptNutritionSummaryCorrection(nutritionSummaryCorrectionOperation);
    }

    function retryNutritionSummaryCorrection(action) {
      const operation = nutritionSummaryCorrectionOperation;
      if (operation?.request.action === action && operation.state === 'uncertain') attemptNutritionSummaryCorrection(operation);
    }

    function clearNutritionSummaryCorrection(options = {}) {
      nutritionSummaryDeleteReviewSequence += 1;
      nutritionSummaryCorrectionOperationSequence += 1;
      nutritionSummaryCorrectionOperation = null;
      if (nutritionSummaryUndoTimer) clearTimeout(nutritionSummaryUndoTimer);
      nutritionSummaryUndoTimer = null;
      nutritionSummaryUndoState = null;
      closeNutritionSummaryDeleteReview({ force: true, restoreFocus: !options.authTeardown });
      $('#nutrition-summary-undo-region').classList.add('hidden');
      $('#nutrition-summary-undo').hidden = false;
      $('#nutrition-summary-undo-retry').hidden = true;
      setMessage('#nutrition-summary-correction-status', '');
      syncNutritionSummaryCorrectionUi();
    }
    // Marker consumed by update-safety contract: blocked-nutrition-summary-correction.
    // <<< NUTRITION_SUMMARY_DELETE_UNDO

    async function handleHistoryAction(event) {
      const button = event.target.closest('button[data-action]');
      if (!button) return;
      const action = button.dataset.action;
      try {
        if (action === 'open-nutrition-diary') {
          setValue('#nutrition-date', button.dataset.date);
          await switchTab('nutrition-panel');
          $('#nutrition-date').focus();
          return;
        }
        if (action === 'edit-nutrition') {
          const item = latestHistory.nutrition_days.find(row => row.date === button.dataset.date);
          if (item && item.source === 'summary') applyNutritionToForm(item);
          return;
        }
        if (action === 'edit-body') {
          const item = latestHistory.body_metrics.find(row => String(row.id) === button.dataset.id);
          if (item) applyBodyToForm(item);
          return;
        }
        if (action === 'delete-body') {
          await openBodyDeleteReview(Number(button.dataset.id), button);
          return;
        }
        if (action === 'edit-workout') {
          if (workoutActive) {
            setMessage('#workout-message', 'Finish or cancel your current workout before editing a completed workout.');
            return;
          }
          if (currentWorkoutDraftIsResumable()) {
            setMessage('#workout-message', 'Resume or discard your saved workout before editing a completed workout.');
            return;
          }
          const operation = beginWorkoutEditLoad(button.dataset.id);
          let data;
          try {
            data = await api(`/api/workouts/${operation.workoutId}`);
          } catch (err) {
            if (!ownsWorkoutEditLoad(operation)) return;
            workoutEditLoadOperation = null;
            throw err;
          }
          if (!ownsWorkoutEditLoad(operation)) return;
          workoutEditLoadOperation = null;
          applyWorkoutToForm(data.workout);
          return;
        }
        if (action === 'delete-workout') {
          try {
            await openWorkoutDeleteReview(Number(button.dataset.id), button);
          } catch (err) {
            if (!button.closest('#workout-history')) throw err;
            setMessage('#workout-message', err.message, 'error');
          }
          return;
        }
        if (action === 'delete-nutrition') {
          if (latestHistory.nutrition_days.some(row => row.date === button.dataset.date && row.source === 'summary')) {
            await openNutritionSummaryDeleteReview(button.dataset.date, button);
          }
          return;
        }
        await loadHistory();
        await loadStatus();
      } catch (err) {
        historyLists.insertAdjacentHTML('afterbegin', `<p class="error">${escapeHtml(err.message)}</p>`);
      }
    }

    historyLists.addEventListener('click', handleHistoryAction);
    $('#body-history').addEventListener('click', handleHistoryAction);
    $('#workout-history').addEventListener('click', handleHistoryAction);
    $('#body-delete-cancel').addEventListener('click', () => closeBodyDeleteReview());
    $('#body-delete-confirm').addEventListener('click', confirmBodyMetricDelete);
    $('#body-delete-retry').addEventListener('click', () => {
      if (bodyCorrectionOperation?.action === 'delete' && bodyCorrectionOperation.state === 'uncertain') attemptBodyCorrection(bodyCorrectionOperation);
    });
    $('#body-undo').addEventListener('click', undoBodyMetric);
    $('#body-undo-retry').addEventListener('click', () => {
      if (bodyCorrectionOperation?.action === 'restore' && bodyCorrectionOperation.state === 'uncertain') attemptBodyCorrection(bodyCorrectionOperation);
    });
    $('#workout-delete-cancel').addEventListener('click', () => closeWorkoutDeleteReview());
    $('#workout-delete-confirm').addEventListener('click', confirmWorkoutDelete);
    $('#workout-delete-retry').addEventListener('click', () => retryWorkoutCorrection('delete'));
    $('#workout-undo').addEventListener('click', undoWorkoutDelete);
    $('#workout-undo-retry').addEventListener('click', () => retryWorkoutCorrection('restore'));
    $('#nutrition-summary-delete-cancel').addEventListener('click', () => closeNutritionSummaryDeleteReview());
    $('#nutrition-summary-delete-confirm').addEventListener('click', confirmNutritionSummaryDelete);
    $('#nutrition-summary-delete-retry').addEventListener('click', () => retryNutritionSummaryCorrection('delete'));
    $('#nutrition-summary-undo').addEventListener('click', undoNutritionSummaryDelete);
    $('#nutrition-summary-undo-retry').addEventListener('click', () => retryNutritionSummaryCorrection('restore'));


    $('#exercise-name')?.addEventListener('input', renderExerciseSuggestions);

    $('#duplicate-latest-workout')?.addEventListener('click', async () => {
      try {
        const data = await api('/api/workouts/duplicate-latest', { method: 'POST', body: JSON.stringify({ date: $('#workout-date').value || today }) });
        setMessage('#workout-message', `Duplicated ${data.workout.title} for ${data.workout.date}.`);
        await loadStatus();
        if (!$('#trends-panel').classList.contains('hidden')) await loadHistory();
      } catch (err) { setMessage('#workout-message', err.message, 'error'); }
    });

    $('#workout-form').addEventListener('submit', async event => {
      event.preventDefault();
      try {
        await saveWorkout();
      } catch (err) { setMessage('#workout-message', err.message, 'error'); }
    });

    $('#goals-form').addEventListener('submit', async event => {
      event.preventDefault();
      const submittedFormRevision = dirtyForms.revision('goals-form');
      try {
        const data = await api('/api/goals', { method: 'PUT', body: JSON.stringify({
          calorie_target: numberOrNull($('#goal-calories').value),
          protein_target_g: numberOrNull($('#goal-protein').value),
          body_weight_target_kg: numberOrNull($('#goal-weight').value),
          workouts_per_week: $('#goal-workouts').value === '' ? null : Number($('#goal-workouts').value),
          notes: textOrEmpty($('#goal-notes').value),
        }) });
        const savedCurrentRevision = dirtyForms.clearIfUnchanged('goals-form', submittedFormRevision);
        if (savedCurrentRevision) renderGoals(data.goals);
        setMessage('#goals-message', savedCurrentRevision
          ? 'Saved goals.'
          : 'Saved submitted goals. Newer edits remain unsaved.');
        await loadStatus();
      } catch (err) { setMessage('#goals-message', err.message, 'error'); }
    });

    $('#coaching-profile-form').addEventListener('submit', event => {
      // Explicit submit only — there is no autosave anywhere in this form.
      event.preventDefault();
      submitCoachingProfile();
    });
    $('#coaching-profile-form').addEventListener('input', () => {
      coachingProfileDirty = true;
      syncCoachingProfileConditionalFields();
    });
    $('#coaching-profile-form').addEventListener('change', () => {
      coachingProfileDirty = true;
      syncCoachingProfileConditionalFields();
    });

    $('#password-form').addEventListener('submit', async event => {
      event.preventDefault();
      try {
        await api('/api/auth/change-password', { method: 'POST', body: JSON.stringify({
          current_password: $('#current-password').value,
          new_password: $('#new-password').value,
        }) });
        csrfToken = null;
        setMessage('#password-message', 'Password changed. Please sign in again with the new password.');
        showLogin('Password changed. Please sign in again.');
      } catch (err) { setMessage('#password-message', err.message, 'error'); }
    });

    // ---------------------------------------------------------------------
    // Food capture: search catalog, scan/enter barcode, review, add to diary.
    // ---------------------------------------------------------------------
    let reviewFood = null;      // food object currently under review
    let reviewCustom = false;   // custom/edit form vs catalog read-only view
    let reviewEditing = false;  // persisted catalog correction mode
    let reviewFromLabel = false;
    let reviewCnf = false;
    let cnfOperationKey = null;
    let activeCnfReview = null;
    let cnfFinderReturnScrollTop = 0;
    let labelOperationKey = null;
    let reviewSubmitting = false;
    // Legacy diary routes have no server receipt/idempotency key. This marker
    // contains no food, date, or destination and survives a same-tab reload.
    const LEGACY_DIARY_PENDING = 'health-os-legacy-diary-pending';
    let legacyDiaryBusy = false;
    let legacyDiaryNeedsNewReview = false;
    function legacyDiaryWarning() {
      setMessage('#review-message', 'Add not confirmed. Check the diary for this entry before starting a new reviewed intent; do not retry this Add.', 'error');
      $('#legacy-diary-new-intent').classList.remove('hidden');
    }
    function acknowledgeLegacyDiaryIntent() {
      if (legacyDiaryBusy) return;
      try { sessionStorage.removeItem(LEGACY_DIARY_PENDING); }
      catch (_) { setMessage('#review-message', 'Session storage unavailable. Cannot start a new diary Add.', 'error'); return; }
      legacyDiaryNeedsNewReview = false;
      $('#legacy-diary-new-intent').classList.add('hidden');
      closeFoodReview(); // A repeated food must be opened and reviewed anew.
    }
    let activeLabelReview = null;
    let foodSearchTimer = null;
    let currentFinderMode = 'search';
    // >>> FINDER_SEARCH_GUARD
    class FinderSearchGuard {
      constructor() { this.generation = 0; this.current = null; }
      begin(state) {
        this.generation += 1;
        this.current = { generation: this.generation, ...state };
        return this.current;
      }
      isCurrent(token, state) {
        return !!token && token === this.current && token.generation === this.generation
          && token.authGeneration === state.authGeneration
          && token.mode === state.mode && token.query === state.query;
      }
      invalidate() { this.generation += 1; this.current = null; }
    }
    // <<< FINDER_SEARCH_GUARD
    const finderSearchGuard = new FinderSearchGuard();

    // >>> CNF_ADD_SESSION
    class CnfAddSession {
      constructor() { this.generation = 0; this.key = null; this.submitting = false; this.complete = false; }
      begin(key) { this.generation += 1; this.key = key; this.submitting = false; this.complete = false; return this.generation; }
      requestAdd() { if (!this.key || this.submitting || this.complete) return null; this.submitting = true; return this.generation; }
      fail(token) { if (token !== this.generation || !this.submitting || this.complete) return false; this.submitting = false; return true; }
      succeed(token) { if (token !== this.generation || !this.submitting || this.complete) return false; this.submitting = false; this.complete = true; return true; }
      discard() { this.generation += 1; this.key = null; this.submitting = false; this.complete = false; }
    }
    // <<< CNF_ADD_SESSION
    const cnfAddSession = new CnfAddSession();
    const localLabelMedia = new window.LabelCapture.LocalLabelMedia($('#label-photo-input'), $('#label-preview-canvas'));
    const labelReviewSession = new window.LabelCapture.LabelReviewSession();
    const barcodeLookupGuard = new window.LabelCapture.LatestRequestGuard();
    const labelPhotoSelectionGuard = new window.LabelCapture.LabelPhotoSelectionGuard();
    let labelPhotoSelectionOwner = null;
    const labelCanvasHome = $('#label-preview-canvas').parentElement;
    // Plate-reference media (issue #25) owns its own object, guard, and phase.
    // It deliberately does not share LabelCapture state: a plate photo has no
    // review or Add path, so it must never be able to reach a submitting phase.
    const localMealPhoto = new window.MealPhoto.LocalMealPhoto($('#plate-photo-input'), $('#plate-preview-canvas'));
    const mealPhotoSelectionGuard = new window.MealPhoto.MealPhotoSelectionGuard();
    let mealPhotoSelectionOwner = null;
    const visionConfirmation = new window.VisionReview.VisionConfirmation();
    const visionRequestGuard = new window.VisionReview.VisionRequestGuard();
    const visionReviewSession = new window.VisionReview.VisionReviewSession();
    let visionConfirmationToken = null;
    let visionAbortController = null;
    let labelVisionAvailable = false;
    let plateVisionAvailable = false;
    // Live camera scanning state lives in HealthOSScanner (app/static/scanner.js).

    const REVIEW_CUSTOM_MAP = [
      ['#review-cal-input', 'calories_kcal'],
      ['#review-protein-input', 'protein_g'],
      ['#review-carbs-input', 'carbs_g'],
      ['#review-fat-input', 'fat_g'],
      ['#review-fiber-input', 'fiber_g'],
      ['#review-sugar-input', 'sugar_g'],
      ['#review-satfat-input', 'saturated_fat_g'],
      ['#review-sodium-input', 'sodium_mg'],
      ['#review-servingg-input', 'serving_quantity_g'],
    ];

    function fmtNutrient(value) {
      if (value == null || value === '' || isNaN(Number(value))) return null;
      const num = Number(value);
      return Number.isInteger(num) ? String(num) : String(Math.round(num * 10) / 10);
    }
    function sourceLabel(source) {
      if (source === 'off') return 'Open Food Facts';
      if (source === 'usda') return 'USDA';
      if (source === 'cnf') return 'CNF 2026';
      if (source === 'local') return 'Local database';
      return 'Custom';
    }
    function defaultMealForNow() {
      const h = new Date().getHours();
      if (h < 11) return 'Breakfast';
      if (h < 15) return 'Lunch';
      if (h < 20) return 'Dinner';
      return 'Snacks';
    }
    // Client-side mirror of the server serving math, used only for live preview.
    function resolveGramsClient(quantity, unit, servingG) {
      const amount = Number(quantity);
      if (!isFinite(amount) || amount <= 0) return null;
      if (unit === 'serving') {
        const s = Number(servingG);
        if (!isFinite(s) || s <= 0) return null;
        return amount * s;
      }
      return amount;
    }
    function scaleNutrientsClient(food, grams) {
      const factor = grams / 100;
      const scale = (v, dp) => (v == null || v === '' || isNaN(Number(v))) ? null : (dp === 0 ? Math.round(Number(v) * factor) : Math.round(Number(v) * factor * 10) / 10);
      return {
        calories: scale(food.calories_kcal, 0),
        protein_g: scale(food.protein_g, 1),
        carbs_g: scale(food.carbs_g, 1),
        fat_g: scale(food.fat_g, 1),
        fiber_g: scale(food.fiber_g, 1),
        sugar_g: scale(food.sugar_g, 1),
        saturated_fat_g: scale(food.saturated_fat_g, 1),
        sodium_mg: scale(food.sodium_mg, 1),
      };
    }

    function setLabelPhotoReady(ready) {
      $('#label-discard').disabled = !ready;
      $('#label-review-manually').disabled = !ready;
      $('#label-analyse').disabled = !ready || !labelVisionAvailable;
    }
    function updateLabelTranscriptionUi() {
      if (!reviewFromLabel || reviewSubmitting) return;
      const basis = $('#label-value-basis').value;
      const unit = $('#label-energy-unit').value;
      $('#review-energy-label').textContent = window.LabelCapture.labelEnergyHeading(true, basis, unit);
      const structured = readStructuredLabelReview();
      $('#confirm-food-review').disabled = !structured.valid;
      $('#review-add-button').disabled = !structured.valid;
      updateReviewTotals();
    }
    function labelFinderIsActive() {
      return !logoutPending
        && !$('#app-card').classList.contains('hidden')
        && !$('#food-finder-modal').classList.contains('hidden')
        && !$('#finder-label-mode').classList.contains('hidden');
    }
    function beginLabelPhotoSelection() {
      clearLocalLabelMedia('RETAKE');
      labelPhotoSelectionOwner = labelPhotoSelectionGuard.begin(authViewGeneration);
    }
    function clearStaleLabelPhotoInput() {
      $('#label-photo-input').value = '';
    }
    async function handleLabelPhotoSelected() {
      const owner = labelPhotoSelectionOwner;
      if (!labelPhotoSelectionGuard.isCurrent(owner, authViewGeneration, labelFinderIsActive())) {
        clearStaleLabelPhotoInput();
        return;
      }
      setLabelPhotoReady(false);
      setMessage('#label-photo-message', 'Cleaning photo metadata on this device…');
      try {
        const ready = await localLabelMedia.sanitizeSelected();
        if (!labelPhotoSelectionGuard.isCurrent(owner, authViewGeneration, labelFinderIsActive())) {
          clearStaleLabelPhotoInput();
          return;
        }
        if (!ready) return;
        setLabelPhotoReady(true);
        setMessage('#label-photo-message', labelVisionAvailable
          ? 'Local cleaned preview ready. Review manually or explicitly send it once to OpenAI.'
          : 'Local cleaned preview ready. Copy the values manually; no upload occurred.');
      } catch (error) {
        if (!labelPhotoSelectionGuard.isCurrent(owner, authViewGeneration, labelFinderIsActive())) {
          clearStaleLabelPhotoInput();
          return;
        }
        setMessage('#label-photo-message', error.message || 'Could not safely prepare this photo.', 'error');
      }
    }
    function discardLabelPhoto() {
      clearLocalLabelMedia('DISCARD');
      setMessage('#label-photo-message', 'Photo discarded from Health OS memory.');
    }
    // --- Plate photo reference (issue #25; analysis off) ---------------------
    // Local-only capture. There is no upload, no extraction, and no Add path:
    // the photo exists so the plate can be logged item by item from measured
    // catalog foods while it is still in front of you.
    function setPlatePhotoReady(ready) {
      $('#plate-discard').disabled = !ready;
      $('#plate-analyse').disabled = !ready || !plateVisionAvailable;
    }
    function plateCaptureIsActive() {
      return !logoutPending
        && !$('#app-card').classList.contains('hidden')
        && !$('#food-finder-modal').classList.contains('hidden')
        && !$('#finder-search-mode').classList.contains('hidden')
        && $('#plate-reference').open;
    }
    function clearLocalMealPhoto(eventType = 'DISCARD') {
      clearVisionSession(eventType);
      mealPhotoSelectionGuard.invalidate();
      mealPhotoSelectionOwner = null;
      localMealPhoto.clear(eventType);
      setPlatePhotoReady(false);
      setMessage('#plate-photo-message', '');
    }
    function beginPlatePhotoSelection() {
      clearLocalMealPhoto('RETAKE');
      mealPhotoSelectionOwner = mealPhotoSelectionGuard.begin(authViewGeneration);
    }
    async function handlePlatePhotoSelected() {
      const owner = mealPhotoSelectionOwner;
      if (!mealPhotoSelectionGuard.isCurrent(owner, authViewGeneration, plateCaptureIsActive())) {
        $('#plate-photo-input').value = '';
        return;
      }
      setPlatePhotoReady(false);
      setMessage('#plate-photo-message', 'Cleaning photo metadata on this device…');
      try {
        const ready = await localMealPhoto.sanitizeSelected();
        if (!mealPhotoSelectionGuard.isCurrent(owner, authViewGeneration, plateCaptureIsActive())) {
          $('#plate-photo-input').value = '';
          return;
        }
        if (!ready) return;
        setPlatePhotoReady(true);
        setMessage('#plate-photo-message', plateVisionAvailable
          ? 'Local cleaned reference ready. Log manually or explicitly send it once to OpenAI for an estimate.'
          : 'Reference ready on this device. Nothing was uploaded or analysed — log each item using search above.');
      } catch (error) {
        if (!mealPhotoSelectionGuard.isCurrent(owner, authViewGeneration, plateCaptureIsActive())) {
          $('#plate-photo-input').value = '';
          return;
        }
        setMessage('#plate-photo-message', error.message || 'Could not safely prepare this photo.', 'error');
      }
    }
    function discardPlatePhoto() {
      clearLocalMealPhoto('DISCARD');
      setMessage('#plate-photo-message', 'Photo discarded from Health OS memory.');
    }
    // The disabled-analysis claim is the server's, not the client's: whatever
    // the endpoint reports is what the panel says, and an unreachable or
    // unexpected answer falls back to "off" rather than implying capability.
    async function loadMealPhotoCapabilities() {
      const generation = authViewGeneration;
      let capabilities = null;
      try {
        capabilities = await api('/api/nutrition/meal-photo-capability');
      } catch (error) {
        capabilities = null;
      }
      if (logoutPending || generation !== authViewGeneration) return;
      const gate = window.VisionReview.describeVisionGate(capabilities);
      plateVisionAvailable = gate.available;
      const described = window.MealPhoto.describeMealPhotoAnalysis(capabilities);
      $('#plate-analysis-headline').textContent = gate.available ? 'Optional OpenAI estimate is available.' : described.headline;
      $('#plate-analysis-detail').textContent = gate.available
        ? 'The cleaned derivative stays local unless you explicitly confirm one transmission. Results are estimates and never auto-log.'
        : described.detail;
      $('#plate-analysis-controls').classList.toggle('hidden', !gate.available);
      setPlatePhotoReady(localMealPhoto.state.phase === 'local_preview');
    }

    async function loadLabelVisionCapabilities() {
      const generation = authViewGeneration;
      let capabilities = null;
      try { capabilities = await api('/api/nutrition-label/capabilities'); } catch (_) {}
      if (logoutPending || generation !== authViewGeneration) return;
      const gate = window.VisionReview.describeVisionGate(capabilities);
      labelVisionAvailable = gate.available;
      $('#label-analysis-headline').textContent = gate.available
        ? 'Optional OpenAI label reading is available.'
        : 'The photo stays on this device.';
      $('#label-analysis-detail').textContent = gate.available
        ? 'The cleaned derivative stays local unless you explicitly confirm one transmission. Every returned value remains editable.'
        : 'Automatic reading is off. No upload occurs. Manually copy the label into editable Review.';
      $('#label-analysis-controls').classList.toggle('hidden', !gate.available);
      setLabelPhotoReady(localLabelMedia.state.phase === 'local_preview');
    }

    function clearVisionSession(eventType = 'DISCARD') {
      visionConfirmation.invalidate();
      visionConfirmationToken = null;
      visionRequestGuard.invalidate();
      visionReviewSession.discard();
      if (visionAbortController) visionAbortController.abort();
      visionAbortController = null;
      $('#label-confirm').classList.add('hidden');
      $('#plate-confirm').classList.add('hidden');
      $('#label-vision-warnings').replaceChildren();
      $('#label-vision-warnings').classList.add('hidden');
      $('#plate-estimate').classList.add('hidden');
      $('#plate-estimate-components').replaceChildren();
      $('#plate-estimate-assumptions').replaceChildren();
      return eventType;
    }

    function requestVisionConfirmation(purpose) {
      const media = purpose === 'label' ? localLabelMedia : localMealPhoto;
      const available = purpose === 'label' ? labelVisionAvailable : plateVisionAvailable;
      if (!available || media.state.phase !== 'local_preview' || !media.sanitizedBlob) return;
      visionConfirmationToken = visionConfirmation.request(media.generation);
      $(`#${purpose === 'label' ? 'label' : 'plate'}-confirm`).classList.remove('hidden');
    }

    function cancelVisionConfirmation(purpose) {
      visionConfirmation.invalidate();
      visionConfirmationToken = null;
      $(`#${purpose === 'label' ? 'label' : 'plate'}-confirm`).classList.add('hidden');
    }

    function applyLabelVisionDraft(payload) {
      const draft = payload && payload.review_draft && typeof payload.review_draft === 'object'
        ? payload.review_draft : {};
      const food = {
        name: draft.name || '', brand: draft.brand || '', barcode: '', source: 'user',
        serving_label: draft.servingLabel || '', serving_quantity_g: draft.servingGrams,
        calories_kcal: draft.energyUnit === 'kcal' ? draft.energy : null,
        protein_g: draft.protein, carbs_g: draft.carbs, fat_g: draft.fat,
        fiber_g: draft.fiber, sugar_g: draft.sugar,
        saturated_fat_g: draft.saturatedFat, sodium_mg: draft.sodium,
      };
      openReview(food, { custom: true, fromLabel: true, meal: $('#finder-meal').value,
        labelProvenance: 'openai', message: 'OpenAI draft loaded. Check every value before Add.' });
      $('#review-food-name').textContent = food.name || 'Review label draft';
      $('#review-food-brand').textContent = food.brand || '';
      $('#label-value-basis').value = draft.basis === 'per_serving' ? 'per_serving' : 'per_100g';
      $('#label-energy-unit').value = draft.energyUnit === 'kj' ? 'kj' : 'kcal';
      setValue('#review-cal-input', draft.energy == null ? '' : draft.energy);
      setValue('#review-salt-input', draft.salt == null ? '' : draft.salt);
      const warningRoot = $('#label-vision-warnings');
      warningRoot.replaceChildren();
      window.VisionReview.warningLabels(payload.warnings).forEach(text => {
        const item = document.createElement('li'); item.textContent = text; warningRoot.appendChild(item);
      });
      warningRoot.classList.toggle('hidden', warningRoot.children.length === 0);
      updateLabelTranscriptionUi();
    }

    function renderPlateEstimate(payload) {
      const componentRoot = $('#plate-estimate-components');
      const assumptionRoot = $('#plate-estimate-assumptions');
      componentRoot.replaceChildren();
      assumptionRoot.replaceChildren();
      $('#plate-estimate-total').textContent = window.VisionReview.formatCalorieRange(payload);
      (Array.isArray(payload.components) ? payload.components : []).forEach(component => {
        const item = document.createElement('li'); item.className = 'vision-component';
        const name = document.createElement('input'); name.type = 'text'; name.maxLength = 80;
        name.value = component.name || ''; name.setAttribute('aria-label', 'Estimated food component');
        const portion = document.createElement('input'); portion.type = 'text'; portion.maxLength = 40;
        portion.value = window.VisionReview.formatPortion(component); portion.setAttribute('aria-label', 'Estimated portion');
        const confidence = document.createElement('span');
        confidence.textContent = window.VisionReview.confidenceLabel(component.confidence);
        const find = document.createElement('button'); find.type = 'button'; find.dataset.onlineRequired = ''; find.textContent = 'Find this food';
        find.addEventListener('click', () => {
          $('#food-search-input').value = name.value;
          runFoodSearch(name.value).catch(() => setMessage('#plate-photo-message', 'Could not search for that component.', 'error'));
          $('#food-search-input').focus();
        });
        item.append(name, portion, confidence, find); componentRoot.appendChild(item);
      });
      window.VisionReview.assumptionLabels(payload.assumptions).forEach(text => {
        const item = document.createElement('li'); item.textContent = text; assumptionRoot.appendChild(item);
      });
      window.VisionReview.warningLabels(payload.warnings).forEach(text => {
        const item = document.createElement('li'); item.textContent = text; assumptionRoot.appendChild(item);
      });
      $('#plate-estimate').classList.remove('hidden');
    }

    async function sendConfirmedVisionPhoto(purpose, confirmedToken) {
      const media = purpose === 'label' ? localLabelMedia : localMealPhoto;
      const mediaGeneration = media.generation;
      const authGeneration = authViewGeneration;
      if (!visionConfirmation.isCurrent(confirmedToken, mediaGeneration) || !media.sanitizedBlob) return;
      const owner = visionRequestGuard.begin(mediaGeneration, authGeneration);
      if (!owner || !visionConfirmation.consume(confirmedToken)) return;
      visionConfirmationToken = null;
      visionAbortController = new AbortController();
      const prefix = purpose === 'label' ? 'label' : 'plate';
      $(`#${prefix}-confirm`).classList.add('hidden');
      $(`#${prefix}-analyse`).disabled = true;
      setMessage(`#${prefix}-photo-message`, 'Sending the cleaned derivative to OpenAI once…');
      try {
        const imageBase64 = await window.VisionReview.sanitizedJpegBase64(media.sanitizedBlob);
        if (!visionRequestGuard.isCurrent(owner, media.generation, authViewGeneration)) return;
        const endpoint = purpose === 'label' ? '/api/nutrition-label/analyze' : '/api/nutrition/meal-photo/analyze';
        const payload = await api(endpoint, {
          method: 'POST', credentials: 'same-origin', signal: visionAbortController.signal,
          body: JSON.stringify({ request_key: window.VisionReview.visionRequestKey(), provider_confirmed: true,
            image_mime_type: 'image/jpeg', image_base64: imageBase64 }),
        });
        if (!visionRequestGuard.isCurrent(owner, media.generation, authViewGeneration)) return;
        visionReviewSession.open();
        if (purpose === 'label') applyLabelVisionDraft(payload);
        else renderPlateEstimate(payload);
        setMessage(`#${prefix}-photo-message`, purpose === 'label'
          ? 'Draft ready. Review every field before Add.'
          : 'Estimate ready. Edit it, then use Find this food to log through the normal review flow.');
      } catch (error) {
        if (!visionRequestGuard.isCurrent(owner, media.generation, authViewGeneration)) return;
        if (error && error.name === 'AbortError') return;
        const errorCode = error && error.detail && error.detail.code || error && error.message;
        setMessage(`#${prefix}-photo-message`, window.VisionReview.analysisErrorMessage(errorCode), 'error');
      } finally {
        visionRequestGuard.settle(owner);
        if (visionRequestGuard.isCurrent(owner, media.generation, authViewGeneration)) {
          $(`#${prefix}-analyse`).disabled = false;
        }
        visionAbortController = null;
      }
    }

    // >>> MEAL_DRAFT
    // Ephemeral catalog snapshots only. A submitted body is immutable until its
    // outcome is known; reconnect never invokes submission.
    let mealDraft = { items: [], date: '', meal: '', review: null, key: null, submitted: null, busy: false, revision: 0 };
    let mealDraftEditIndex = null;
    let mealFinderOpener = null;
    let mealFinderLaunch = null;
    let mealFinderScroll = 0;
    function rememberMealFinder() {
      if (mealDraftEditIndex !== null) return;
      mealFinderLaunch ||= foodCaptureFocus.finderOpener || foodCaptureFocus.reviewOpener || null;
      mealFinderOpener = document.activeElement;
      mealFinderScroll = $('#finder-search-mode').scrollTop;
    }
    function invalidateMealDraftReview() {
      mealDraft.revision += 1;
      mealDraft.review = null;
      mealDraft.key = null;
      $('#meal-draft-totals').innerHTML = '';
    }
    function clearMealDraft() {
      const revision = mealDraft.revision + 1;
      mealDraft = { items: [], date: '', meal: '', review: null, key: null, submitted: null, busy: false, revision };
      mealDraftEditIndex = null;
      mealFinderOpener = null;
      mealFinderLaunch = null;
      mealFinderScroll = 0;
      $('#meal-draft-items').innerHTML = '';
      $('#meal-draft-totals').innerHTML = '';
      $('#meal-draft-message').textContent = '';
      $('#meal-draft-date').value = '';
      $('#meal-draft-meal').value = 'Lunch';
      $('#meal-draft-panel').classList.add('hidden');
      syncMealDraft();
    }
    function syncMealDraft() {
      const count = mealDraft.items.length;
      $('#review-meal-draft').textContent = `Review ${count} food${count === 1 ? '' : 's'}`;
      $('#review-meal-draft').disabled = !count || mealDraft.busy;
      $('#meal-draft-count').textContent = count ? `${count} foods in this draft. Reload loses this list.` : '';
      $('#meal-draft-submit').textContent = mealDraft.submitted ? 'Retry logging this meal' : `Log ${count} food${count === 1 ? '' : 's'}`;
      $('#meal-draft-submit').disabled = mealDraft.busy || !mealDraft.review || navigator.onLine === false;
      $('#meal-draft-panel').setAttribute('aria-busy', String(mealDraft.busy));
      const locked = mealDraft.busy || !!mealDraft.submitted;
      ['#meal-draft-date', '#meal-draft-meal', '#meal-draft-back', '#meal-draft-refresh', '#meal-draft-discard'].forEach(s => { $(s).disabled = locked; });
      $('#close-food-finder').disabled = mealDraft.busy;
      $('#meal-draft-items').querySelectorAll('button').forEach(button => { button.disabled = locked; });
      if (!logoutPending && !$('#app-card').classList.contains('hidden')) updateTodayActionLabels();
    }
    function mealDraftNutrients(totals) {
      return nutrientSummaryText(totals, Object.keys(NUTRIENT_UI));
    }
    function renderMealDraftItems(entries = null) {
      const allKeys = Object.keys(NUTRIENT_UI);
      $('#meal-draft-items').innerHTML = mealDraft.items.map((item, index) => {
        const entry = entries?.[index];
        const food = item.food;
        return `<article class="meal-draft-item"><div class="meal-draft-content"><strong>${escapeHtml(food.name)}</strong>
          <p>${escapeHtml(entry?.serving || `${item.quantity} ${item.unit}`)} · ${escapeHtml(sourceLabel(food.source))}</p>
          ${item.notes ? `<p>${escapeHtml(item.notes)}</p>` : ''}
          ${entry ? `${compactNutrientMarkup(entry, ['calories', 'protein_g'], { statusKeys: allKeys })}${nutrientDisclosureMarkup(entry, allKeys, `${food.name} nutrient details`)}` : ''}</div>
          <div class="mini-actions"><button type="button" class="secondary" data-meal-edit="${index}" aria-label="Edit ${escapeHtml(food.name)}">Edit</button>
          <button type="button" class="secondary" data-meal-remove="${index}" aria-label="Remove ${escapeHtml(food.name)}">Remove</button></div></article>`;
      }).join('');
      syncMealDraft();
    }
    function returnMealDraftFinder() {
      if (mealDraft.busy || mealDraft.submitted) return;
      $('#meal-draft-panel').classList.add('hidden');
      $('#finder-mode-tabs').classList.remove('hidden');
      $('#finder-search-mode').classList.toggle('hidden', currentFinderMode !== 'search');
      $('#finder-scan-mode').classList.toggle('hidden', currentFinderMode !== 'scan');
      $('#finder-label-mode').classList.toggle('hidden', currentFinderMode !== 'label');
      $('#finder-manual-mode').classList.toggle('hidden', currentFinderMode !== 'manual');
      foodCaptureFocus.openFinder(mealFinderLaunch);
      $('#food-finder-modal').classList.remove('hidden');
      setFoodCaptureActiveModal($('#food-finder-modal'));
      const scroller = $('#finder-search-mode');
      scroller.scrollTop = mealFinderScroll;
      (mealFinderOpener || $('#food-search-input')).focus({ preventScroll: true });
      scroller.scrollTop = mealFinderScroll;
      syncMealDraft();
    }
    function addReviewToMealDraft() {
      if (catalogAdd?.submitted) return;
      if (mealDraft.busy || mealDraft.submitted || reviewSubmitting) return;
      if (reviewCustom || reviewEditing || reviewCnf || reviewFromLabel || !reviewFood?.id || !reviewFood.review_fingerprint) return;
      if (mealDraft.items.length >= 20 && mealDraftEditIndex === null) {
        setMessage('#review-message', 'A meal list can contain at most 20 foods.', 'error'); return;
      }
      const quantity = Number($('#review-quantity').value);
      const unit = $('#review-unit').value;
      const grams = resolveGramsClient(quantity, unit, reviewFood.serving_quantity_g);
      const date = $('#review-date').value;
      const meal = $('#review-meal').value;
      if (!date || !['Breakfast','Lunch','Dinner','Snacks'].includes(meal) || !Number.isFinite(grams) || grams <= 0 || grams > 100000) {
        setMessage('#review-message', 'Choose a date, meal and valid portion.', 'error'); return;
      }
      if (mealDraft.items.length && (date !== mealDraft.date || meal !== mealDraft.meal)) {
        setMessage('#review-message', `This list is for ${mealDraft.meal} on ${mealDraft.date}. Change its destination in the final review.`, 'error'); return;
      }
      const item = { food: structuredClone(reviewFood), food_id: reviewFood.id, quantity, unit,
        notes: $('#review-notes-input').value, catalog_fingerprint: reviewFood.review_fingerprint };
      if (mealDraftEditIndex === null) mealDraft.items.push(item);
      else mealDraft.items[mealDraftEditIndex] = item;
      mealDraftEditIndex = null;
      mealDraft.date = date; mealDraft.meal = meal;
      invalidateMealDraftReview();
      closeFoodReview({ restoreFocus: false });
      returnMealDraftFinder();
    }
    function editMealDraftItem(index) {
      if (mealDraft.busy || mealDraft.submitted || !mealDraft.items[index]) return;
      mealDraftEditIndex = index;
      const item = mealDraft.items[index];
      openReview(item.food, { meal: mealDraft.meal });
      $('#review-date').value = mealDraft.date;
      $('#review-quantity').value = item.quantity;
      $('#review-unit').value = item.unit;
      $('#review-notes-input').value = item.notes;
      if (typeof updateReviewTotals === 'function') updateReviewTotals();
    }
    function removeMealDraftItem(index) {
      if (mealDraft.busy || mealDraft.submitted || !mealDraft.items[index]) return;
      mealDraft.items.splice(index, 1);
      if (!mealDraft.items.length) {
        // The final removal ends this destination. Otherwise a future Today
        // handoff advertises today but review silently reuses the old date.
        mealDraft.date = '';
        mealDraft.meal = '';
      }
      invalidateMealDraftReview();
      renderMealDraftItems();
      $('#meal-draft-refresh').focus();
    }
    function mealDraftPayload() {
      return { meal: mealDraft.meal, items: mealDraft.items.map(({ food, ...item }) => item) };
    }
    async function showMealDraftReview() {
      if (mealDraft.busy || !mealDraft.items.length) return;
      stopScanner();
      foodCaptureFocus.openFinder(mealFinderLaunch);
      $('#food-finder-modal').classList.remove('hidden');
      setFoodCaptureActiveModal($('#food-finder-modal'));
      ['#finder-mode-tabs','#finder-search-mode','#finder-scan-mode','#finder-label-mode','#finder-manual-mode'].forEach(s => $(s).classList.add('hidden'));
      $('#meal-draft-panel').classList.remove('hidden');
      $('#meal-draft-date').value = mealDraft.date;
      $('#meal-draft-meal').value = mealDraft.meal;
      renderMealDraftItems(mealDraft.review?.entries);
      $('#meal-draft-title').focus();
      if (mealDraft.submitted) { syncMealDraft(); return; }
      if (navigator.onLine === false) {
        setMessage('#meal-draft-message', 'Offline: draft only. Reconnect, then review and explicitly log.'); return;
      }
      invalidateMealDraftReview();
      const revision = mealDraft.revision;
      const generation = authViewGeneration;
      mealDraft.busy = true; syncMealDraft();
      setMessage('#meal-draft-message', 'Checking the foods and calculating your meal…');
      try {
        const reviewed = await api(`/api/nutrition/${mealDraft.date}/batch-review`, { method: 'POST', body: JSON.stringify(mealDraftPayload()) });
        if (logoutPending || generation !== authViewGeneration || revision !== mealDraft.revision) return;
        mealDraft.review = reviewed;
        mealDraft.key = newIdempotencyKey();
        renderMealDraftItems(reviewed.entries);
        $('#meal-draft-totals').innerHTML = `<strong>Meal total</strong>${compactNutrientMarkup(reviewed, ['calories', 'protein_g'], { statusKeys: Object.keys(NUTRIENT_UI) })}${nutrientDisclosureMarkup(reviewed, Object.keys(NUTRIENT_UI), 'Meal total nutrient details')}`;
        setMessage('#meal-draft-message', `Reviewed for ${mealDraft.meal} on ${mealDraft.date}. Check each food before logging.`);
      } catch (error) {
        if (logoutPending || generation !== authViewGeneration || revision !== mealDraft.revision) return;
        setMessage('#meal-draft-message', error.message, 'error');
      } finally {
        if (generation === authViewGeneration && revision === mealDraft.revision) { mealDraft.busy = false; syncMealDraft(); }
      }
    }
    async function submitMealDraft() {
      if (mealDraft.busy || !mealDraft.review || logoutPending) return;
      if (navigator.onLine === false) { setMessage('#meal-draft-message', 'Offline: draft only. Nothing submitted.'); return; }
      const generation = authViewGeneration;
      const revision = mealDraft.revision;
      const date = mealDraft.date;
      mealDraft.submitted ||= { ...mealDraftPayload(), idempotency_key: mealDraft.key, review_fingerprint: mealDraft.review.review_fingerprint };
      mealDraft.busy = true; syncMealDraft();
      setMessage('#meal-draft-message', 'Logging your reviewed meal…');
      try {
        const result = await api(`/api/nutrition/${date}/batch`, { method: 'POST', body: JSON.stringify(mealDraft.submitted) });
        if (logoutPending || generation !== authViewGeneration || revision !== mealDraft.revision) return;
        if (result.diary?.date !== date) throw new Error('Logged meal returned the wrong date. Please retry this unchanged meal.');
        const count = result.ids.length;
        clearMealDraft();
        $('#food-finder-modal').classList.add('hidden');
        if (typeof clearFoodCaptureBackgroundInert === 'function') clearFoodCaptureBackgroundInert();
        const opener = foodCaptureFocus.closeFinder();
        setValue('#nutrition-date', date);
        setMessage('#nutrition-message', `${result.duplicate ? 'Already logged' : 'Logged'} ${count} foods on ${date}.`);
        if (opener) opener.focus();
        if (!$('#nutrition-panel').classList.contains('hidden')) {
          clearTabState('#nutrition-diary-state');
          renderNutritionDiary(result.diary);
          loadNutritionDiary().catch(error => setMessage('#nutrition-message', error.message, 'error'));
        }
        loadStatus().catch(() => {});
      } catch (error) {
        if (logoutPending || generation !== authViewGeneration || revision !== mealDraft.revision) return;
        mealDraft.busy = false;
        if (error.status === 409 || error.status === 422) {
          mealDraft.submitted = null;
          invalidateMealDraftReview();
          setMessage('#meal-draft-message', `${error.message} Remove the changed item and choose it again in the finder.`, 'error');
        } else {
          setMessage('#meal-draft-message', 'The result is not confirmed. Retry this unchanged meal to resolve it safely.', 'error');
        }
        syncMealDraft();
        $('#meal-draft-submit').focus();
      }
    }
    // <<< MEAL_DRAFT

    function newLabelOperationKey() {
      if (window.crypto && typeof crypto.randomUUID === 'function') return `label-${crypto.randomUUID()}`;
      const bytes = new Uint8Array(16);
      crypto.getRandomValues(bytes);
      return 'label-' + Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    }

    function newCnfOperationKey() {
      if (window.crypto && typeof crypto.randomUUID === 'function') return `cnf-${crypto.randomUUID()}`;
      const bytes = new Uint8Array(16);
      crypto.getRandomValues(bytes);
      return 'cnf-' + Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    }

    function openFoodFinder(mode = 'search', opener = null, selectedMeal = null) {
      // Remember what launched the sheet so focus returns there on close or
      // after a terminal finder -> review -> add flow.
      finderSearchGuard.invalidate();
      clearCnfResults();
      foodCaptureFocus.openFinder(opener);
      if (mealDraft.submitted) { showMealDraftReview(); return; }
      $('#meal-draft-panel').classList.add('hidden');
      $('#finder-mode-tabs').classList.remove('hidden');
      syncMealDraft();
      $('#food-finder-modal').classList.remove('hidden');
      setFoodCaptureActiveModal($('#food-finder-modal'));
      $('#finder-meal').value = selectedMeal || defaultMealForNow();
      setFinderMode(mode);
      $('#finder-search-mode').scrollTop = 0;
    }
    function closeFoodFinder() {
      if (mealDraft.busy) return;
      finderSearchGuard.invalidate();
      clearCnfResults();
      barcodeLookupGuard.invalidate();
      stopScanner();
      clearLocalLabelMedia('DISCARD');
      clearLocalMealPhoto('FINDER_CLOSED');
      $('#plate-reference').open = false;
      $('#food-finder-modal').classList.add('hidden');
      clearFoodCaptureBackgroundInert();
      const opener = foodCaptureFocus.closeFinder();
      if (opener) opener.focus();
    }
    function setFinderMode(mode) {
      finderSearchGuard.invalidate();
      clearCnfResults();
      currentFinderMode = mode;
      barcodeLookupGuard.invalidate();
      const leavingLabel = mode !== 'label' && !$('#finder-label-mode').classList.contains('hidden');
      if (leavingLabel) clearLocalLabelMedia('DISCARD');
      // The plate reference only makes sense beside the search results it is
      // being logged through, so leaving Search ends that capture session.
      if (window.MealPhoto.shouldClearMealPhotoForMode(localMealPhoto.state.phase, mode === 'search')) {
        clearLocalMealPhoto('MODE_LEFT');
      }
      const search = mode === 'search';
      const scan = mode === 'scan';
      const label = mode === 'label';
      const manual = mode === 'manual';
      $('#finder-mode-search').classList.toggle('active', search);
      $('#finder-mode-search').setAttribute('aria-selected', String(search));
      $('#finder-mode-scan').classList.toggle('active', scan);
      $('#finder-mode-scan').setAttribute('aria-selected', String(scan));
      $('#finder-mode-label').classList.toggle('active', label);
      $('#finder-mode-label').setAttribute('aria-selected', String(label));
      $('#finder-mode-manual').classList.toggle('active', manual);
      $('#finder-mode-manual').setAttribute('aria-selected', String(manual));
      $('#finder-search-mode').classList.toggle('hidden', !search);
      $('#finder-scan-mode').classList.toggle('hidden', !scan);
      $('#finder-label-mode').classList.toggle('hidden', !label);
      $('#finder-manual-mode').classList.toggle('hidden', !manual);
      if (search) {
        stopScanner();
        dispatchFinderTextSearch($('#food-search-input').value);
        setTimeout(() => $('#food-search-input').focus(), 60);
      } else if (scan) {
        $('#usda-fallback').classList.add('hidden');
        $('#usda-fallback').innerHTML = '';
        prepareScanMode();
      } else if (label) {
        stopScanner();
        $('#usda-fallback').classList.add('hidden');
        $('#usda-fallback').innerHTML = '';
        if (typeof loadLabelVisionCapabilities === 'function') loadLabelVisionCapabilities();
        setTimeout(() => $('#label-photo-input').focus(), 60);
      } else {
        stopScanner();
        $('#usda-fallback').classList.add('hidden');
        $('#usda-fallback').innerHTML = '';
        setTimeout(() => $('#finder-manual-start').focus(), 60);
      }
    }

    function finderSearchState(query = $('#food-search-input').value) {
      return {
        authGeneration: authViewGeneration,
        mode: currentFinderMode,
        query: String(query || '').trim().toLocaleLowerCase(),
      };
    }

    function dispatchFinderTextSearch(query) {
      finderSearchGuard.invalidate();
      clearCnfResults();
      $('#usda-fallback').classList.add('hidden');
      $('#usda-fallback').innerHTML = '';
      const state = finderSearchState(query);
      const token = finderSearchGuard.begin(state);
      runFoodSearch(query, token).catch(err => {
        if (finderSearchGuard.isCurrent(token, finderSearchState())) {
          setMessage('#food-search-results', err.message || 'Unable to search your foods.', 'error');
        }
      });
      runCnfSearch(query, token).catch(() => {
        if (finderSearchGuard.isCurrent(token, finderSearchState())) renderCnfSearchError();
      });
      updateUsdaFallback(query);
    }

    async function runFoodSearch(query, token = null) {
      const params = new URLSearchParams();
      if (query && query.trim()) params.set('q', query.trim());
      params.set('meal', $('#finder-meal').value);
      const data = await api(`/api/foods/search?${params.toString()}`);
      if (token && !finderSearchGuard.isCurrent(token, finderSearchState())) return;
      renderFoodResults(data.foods || []);
    }

    // >>> CNF_FINDER_RENDER
    function cnfAttributionMarkup(candidate) {
      return `<p class="cnf-attribution">${escapeHtml(candidate.attribution || '')} <a href="${escapeHtml(candidate.source_url || '')}" target="_blank" rel="noopener noreferrer">CNF source</a> · <a href="${escapeHtml(candidate.licence_url || '')}" target="_blank" rel="noopener noreferrer">Licence</a></p>`;
    }
    function cnfResultMarkup(candidate, index) {
      const calories = fmtNutrient((candidate.nutrients || {}).calories_kcal);
      const unavailable = candidate.addable === false;
      return `<div class="food-result-row cnf-result-row"><button type="button" class="food-result${unavailable ? ' food-result-reference-only' : ''}" data-cnf-index="${index}"><span class="food-result-main"><strong>${escapeHtml(candidate.name_en)}</strong> <span class="source-badge source-cnf">CNF 2026</span></span><span class="food-result-sub">${candidate.name_fr ? `${escapeHtml(candidate.name_fr)} · ` : ''}${calories == null ? 'Calories unavailable' : `${calories} kcal/100g`}${unavailable ? ' · Reference only — review unavailable data' : ' · Review before adding'}</span></button></div>`;
    }
    function renderCnfSearchLoading() {
      const el = $('#cnf-search-results');
      el.__cnf = [];
      el.innerHTML = '<section class="food-result-section cnf-section"><h3>CNF 2026</h3><p class="muted" role="status">Searching local Canadian foods…</p></section>';
    }
    function renderCnfSearchMessage(message) {
      const el = $('#cnf-search-results');
      el.__cnf = [];
      el.innerHTML = `<section class="food-result-section cnf-section"><h3>CNF 2026</h3><p class="muted">${escapeHtml(message)}</p></section>`;
    }
    function renderCnfSearchError() {
      const el = $('#cnf-search-results');
      el.__cnf = [];
      el.innerHTML = '<section class="food-result-section cnf-section"><h3>CNF 2026</h3><p role="alert">CNF search failed. <button type="button" id="cnf-search-retry" class="secondary" data-online-required>Retry</button></p></section>';
    }
    function renderCnfSearchOffline() {
      const el = $('#cnf-search-results');
      el.__cnf = [];
      el.innerHTML = '<section class="food-result-section cnf-section"><h3>CNF 2026</h3><p class="muted" role="status">CNF search is unavailable offline. Reconnect to search current results.</p></section>';
    }
    function clearCnfResults() {
      const el = $('#cnf-search-results');
      if (!el) return;
      el.__cnf = [];
      el.innerHTML = '';
    }
    function renderCnfSearchResults(data) {
      if (!data || data.reason === 'query_too_short') { clearCnfResults(); return; }
      if (!data.available && data.reason === 'not_imported') { renderCnfSearchMessage('CNF 2026 reference data is not imported on this server.'); return; }
      const candidates = data.foods || [];
      const el = $('#cnf-search-results');
      el.__cnf = candidates;
      if (!candidates.length) { renderCnfSearchMessage('No CNF 2026 matches.'); el.__cnf = []; return; }
      const attribution = candidates[0];
      el.innerHTML = `<section class="food-result-section cnf-section"><h3>CNF 2026 · Canadian reference foods</h3>${candidates.map((candidate, index) => cnfResultMarkup(candidate, index)).join('')}${cnfAttributionMarkup(attribution)}</section>`;
    }
    // <<< CNF_FINDER_RENDER

    async function runCnfSearch(query, token = null) {
      const q = String(query || '').trim();
      if (q.length < 2) { clearCnfResults(); return; }
      if (!navigator.onLine) { if (!token || finderSearchGuard.isCurrent(token, finderSearchState())) renderCnfSearchOffline(); return; }
      if (!token) token = finderSearchGuard.begin(finderSearchState(q));
      if (!finderSearchGuard.isCurrent(token, finderSearchState())) return;
      renderCnfSearchLoading();
      const data = await api('/api/foods/cnf/search?q=' + encodeURIComponent(q));
      if (!finderSearchGuard.isCurrent(token, finderSearchState())) return;
      renderCnfSearchResults(data);
    }

    // --- USDA generic-food fallback (local results always come first) ----------
    let usdaResults = [];
    function usdaReasonText(reason) {
      if (reason === 'not_configured') return 'USDA generic-food search isn’t set up on this server. Showing your foods only.';
      if (reason === 'rate_limited') return 'USDA is rate-limited right now. Try again shortly — your foods still work.';
      if (reason === 'query_too_short') return '';
      return 'USDA is unavailable right now. Showing your foods only.';
    }
    function updateUsdaFallback(query) {
      const el = $('#usda-fallback');
      const q = (query || '').trim();
      usdaResults = [];
      if (q.length < 3) { el.classList.add('hidden'); el.innerHTML = ''; return; }
      el.classList.remove('hidden');
      el.innerHTML = `<button type="button" id="usda-search-btn" class="secondary full" data-online-required>Also search USDA generic foods for “${escapeHtml(q)}”</button>`;
    }
    function usdaResultMarkup(food, index) {
      return `<div class="food-result-row">
        <button type="button" class="food-result" data-usda-index="${index}">
          <span class="food-result-main"><strong>${escapeHtml(food.name)}</strong>${food.brand ? `<span class="muted"> · ${escapeHtml(food.brand)}</span>` : ''} <span class="source-badge source-usda">USDA</span></span>
          <span class="food-result-sub">${escapeHtml(catalogCalorieText(food))} · Review before adding</span>
        </button>
      </div>`;
    }
    async function runUsdaSearch(query) {
      const q = (query || '').trim();
      if (q.length < 3) return;
      const token = finderSearchGuard.current;
      if (!token || !finderSearchGuard.isCurrent(token, finderSearchState(q))) return;
      const el = $('#usda-fallback');
      el.classList.remove('hidden');
      el.innerHTML = '<p class="muted">Searching USDA generic foods…</p>';
      let data;
      try {
        data = await api(`/api/foods/usda/search?q=${encodeURIComponent(q)}`);
      } catch (err) {
        if (!finderSearchGuard.isCurrent(token, finderSearchState())) return;
        el.innerHTML = `<p class="error">${escapeHtml(err.message)}</p>`;
        return;
      }
      if (!finderSearchGuard.isCurrent(token, finderSearchState())) return;
      if (!data.available) {
        const text = usdaReasonText(data.reason);
        el.innerHTML = text ? `<p class="muted">${escapeHtml(text)}</p>` : '';
        return;
      }
      usdaResults = data.foods || [];
      usdaResults.forEach(food => { food.search_query = q; });
      if (!usdaResults.length) {
        el.innerHTML = '<p class="muted">No matching generic foods in USDA.</p>';
        return;
      }
      el.innerHTML = `<section class="food-result-section usda-section">
        <h3>USDA generic foods</h3>
        ${usdaResults.map((food, index) => usdaResultMarkup(food, index)).join('')}
        <p class="usda-attribution">${escapeHtml(data.attribution || '')}</p>
      </section>`;
    }
    async function selectUsdaFood(food) {
      // Search candidates remain ephemeral. Persist only after the user reviews
      // amount/nutrients and presses Add in the confirmation sheet.
      openReview(food, { custom: false, meal: $('#finder-meal').value });
    }
    function selectCnfFood(candidate, opener) {
      cnfFinderReturnScrollTop = $('#finder-search-mode').scrollTop;
      const portion = (candidate.portions || [])[0] || null;
      const food = {
        ...candidate.nutrients,
        name: candidate.name_en,
        brand: candidate.name_fr || '',
        source: 'cnf',
        source_version: candidate.source_version || '2026',
        source_updated_at: candidate.source_updated_date,
        serving_quantity_g: portion ? portion.gram_weight : null,
        serving_label: portion ? portion.label_en : '',
        cnf_candidate: candidate,
      };
      openReview(food, { custom: false, cnf: true, meal: $('#finder-meal').value, opener });
    }
    function debounceFoodSearch(query) {
      clearTimeout(foodSearchTimer);
      finderSearchGuard.invalidate();
      clearCnfResults();
      $('#usda-fallback').classList.add('hidden');
      $('#usda-fallback').innerHTML = '';
      foodSearchTimer = setTimeout(() => dispatchFinderTextSearch(query), 180);
    }
    function foodResultMarkup(food, index) {
      return `<div class="food-result-row">
        <button type="button" class="food-result" data-food-index="${index}">
          <span class="food-result-main"><strong>${escapeHtml(food.name)}</strong>${food.brand ? `<span class="muted"> · ${escapeHtml(food.brand)}</span>` : ''}</span>
          <span class="food-result-sub">${escapeHtml(catalogCalorieText(food))} · ${escapeHtml(sourceLabel(food.source))}</span>
        </button>
        <button type="button" class="favorite-toggle" data-favorite-index="${index}" data-server-write aria-label="${food.is_favorite ? 'Remove from favorites' : 'Add to favorites'}" aria-pressed="${food.is_favorite}">${food.is_favorite ? '★' : '☆'}</button>
      </div>`;
    }
    function renderFoodResults(foods) {
      const el = $('#food-search-results');
      el.__foods = foods;
      if (!foods.length) {
        el.innerHTML = '<p class="muted">No saved foods yet. Scan a barcode or add one manually.</p>';
        return;
      }
      const favorites = foods.map((food, index) => ({ food, index })).filter(item => item.food.is_favorite);
      const recent = foods.map((food, index) => ({ food, index })).filter(item => !item.food.is_favorite);
      el.innerHTML = `${favorites.length ? `<section class="food-result-section"><h3>Favorites</h3>${favorites.map(item => foodResultMarkup(item.food, item.index)).join('')}</section>` : ''}
        <section class="food-result-section"><h3>Recent${$('#finder-meal').value ? ` · ${escapeHtml($('#finder-meal').value)}` : ''}</h3>${recent.length ? recent.map(item => foodResultMarkup(item.food, item.index)).join('') : '<p class="muted">All shown foods are favorites.</p>'}</section>`;
    }

    async function toggleFavorite(food, index) {
      const data = await api(`/api/foods/${food.id}/favorite`, {
        method: 'PUT', body: JSON.stringify({ is_favorite: !food.is_favorite })
      });
      const foods = $('#food-search-results').__foods || [];
      foods[index] = { ...food, ...data.food };
      renderFoodResults(foods);
    }

    async function lookupBarcode(code) {
      const clean = String(code || '').replace(/\D/g, '');
      if (clean.length < 8) { setMessage('#scan-message', 'Enter a valid 8–14 digit barcode.', 'error'); return; }
      const owner = barcodeLookupGuard.begin();
      setMessage('#scan-message', 'Looking up…');
      let response;
      try {
        response = await fetch(`/api/foods/barcode/${clean}`, { credentials: 'same-origin' });
      } catch (_) {
        if (!barcodeLookupGuard.isCurrent(owner)) return;
        setMessage('#scan-message', 'Network error. Type the details manually.', 'error');
        return;
      }
      if (response.status === 401) { expireSession(`/api/foods/barcode/${clean}`); return; }
      if (!barcodeLookupGuard.isCurrent(owner)) return;
      if (response.ok) {
        const data = await response.json();
        if (!barcodeLookupGuard.isCurrent(owner)) return;
        dirtyForms.clear('barcode-manual-form');
        setMessage('#scan-message', '');
        openReview(data.food, { custom: false });
        return;
      }
      let detail = 'Lookup failed.';
      try { detail = (await response.json()).detail || detail; } catch (_) {}
      if (!barcodeLookupGuard.isCurrent(owner)) return;
      if (response.status === 404) {
        dirtyForms.clear('barcode-manual-form');
        openReview({ name: '', brand: '', barcode: clean, source: 'user' }, { custom: true, message: detail });
        return;
      }
      setMessage('#scan-message', detail, 'error');
    }

    // Live scanning now runs through the vendored ZXing engine (scanner.js), so
    // iPhone Safari is supported. Manual barcode entry below is the permanent
    // fallback for every unsupported/denied/failed path.
    function scannerSupported() {
      return !!(window.HealthOSScanner && HealthOSScanner.isSupported());
    }
    function scannerErrorText(reason) {
      switch (reason) {
        case 'permission': return 'Camera permission denied. Type the barcode below instead.';
        case 'nocamera': return 'No camera found. Type the barcode below instead.';
        case 'busy': return 'The camera is busy in another app. Type the barcode below instead.';
        case 'decoder': return 'Scanner failed to load. Type the barcode below — lookup works the same.';
        case 'unsupported': return 'Live scanning needs camera access over HTTPS. Type the barcode below.';
        default: return 'Camera unavailable. Type the barcode below instead.';
      }
    }
    function resetScanUi() {
      $('#scanner-stage')?.classList.add('hidden');
      $('#stop-scan')?.classList.add('hidden');
      $('#start-scan')?.classList.toggle('hidden', !scannerSupported());
    }
    function prepareScanMode() {
      stopScanner();
      const supported = scannerSupported();
      resetScanUi();
      $('#scan-permission-denied')?.classList.add('hidden');
      $('#scan-help').textContent = supported
        ? 'Tap Start camera and hold the barcode inside the frame, or type the number below.'
        : 'Live scanning needs camera access over HTTPS. Type the barcode below — lookup works the same.';
      setMessage('#scan-message', '');
      // Only auto-focus the manual field when live scanning is unavailable, so we
      // don't pop the keyboard over the camera preview on supported devices.
      if (!supported) setTimeout(() => $('#barcode-input').focus(), 60);
    }
    function startScanner() {
      if (!scannerSupported()) { prepareScanMode(); return; }
      $('#scan-permission-denied')?.classList.add('hidden');
      $('#scanner-stage').classList.remove('hidden');
      $('#start-scan').classList.add('hidden');
      $('#stop-scan').classList.remove('hidden');
      setMessage('#scan-message', 'Point the camera at a barcode…');
      HealthOSScanner.start({
        video: $('#scanner-video'),
        onStatus: state => { if (state === 'scanning') setMessage('#scan-message', 'Point the camera at a barcode…'); },
        onDetected: code => { resetScanUi(); lookupBarcode(code); },
        onError: reason => {
          resetScanUi();
          if (reason === 'permission') {
            // Explicit, distinct state: retrying live scanning cannot succeed
            // until the browser/site permission itself changes, so this is
            // not just another generic scan-message error — manual barcode
            // entry directly below remains permanently available.
            setMessage('#scan-message', '');
            $('#scan-permission-denied')?.classList.remove('hidden');
          } else {
            setMessage('#scan-message', scannerErrorText(reason), 'error');
          }
        },
      });
    }
    function stopScanner() {
      if (window.HealthOSScanner) HealthOSScanner.stop();
      resetScanUi();
    }

    function readReviewCustomFood() {
      const food = {
        name: $('#review-name-input').value.trim(),
        brand: $('#review-brand-input').value.trim(),
        barcode: $('#review-barcode-input').value.replace(/\D/g, ''),
        serving_label: $('#review-serving-label-input').value.trim(),
        source: 'user',
      };
      REVIEW_CUSTOM_MAP.forEach(([selector, key]) => { food[key] = numberOrNull($(selector).value); });
      return food;
    }
    function validateReviewCustomFood(food, { requireCalories = false } = {}) {
      if (requireCalories && (food.calories_kcal == null || !Number.isFinite(food.calories_kcal) || food.calories_kcal < 0)) {
        return 'Enter valid nonnegative calories per 100 g.';
      }
      if (food.serving_quantity_g != null && (!Number.isFinite(food.serving_quantity_g) || food.serving_quantity_g <= 0)) {
        return 'Serving grams must be a finite number greater than zero.';
      }
      const nutrientValues = REVIEW_CUSTOM_MAP
        .map(([, key]) => key)
        .filter(key => key !== 'serving_quantity_g' && (!requireCalories || key !== 'calories_kcal'))
        .map(key => food[key])
        .filter(value => value != null);
      if (nutrientValues.some(value => !Number.isFinite(value) || value < 0)) {
        return 'Nutrients must be finite, nonnegative numbers.';
      }
      return '';
    }
    function readLabelDraft() {
      return {
        name: $('#review-name-input').value,
        brand: $('#review-brand-input').value,
        barcode: $('#review-barcode-input').value,
        servingLabel: $('#review-serving-label-input').value,
        servingGrams: $('#review-servingg-input').value,
        basis: $('#label-value-basis').value,
        energyUnit: $('#label-energy-unit').value,
        energy: $('#review-cal-input').value,
        protein: $('#review-protein-input').value,
        carbs: $('#review-carbs-input').value,
        fat: $('#review-fat-input').value,
        fiber: $('#review-fiber-input').value,
        sugar: $('#review-sugar-input').value,
        saturatedFat: $('#review-satfat-input').value,
        sodium: $('#review-sodium-input').value,
        salt: $('#review-salt-input').value,
      };
    }
    function readStructuredLabelReview() {
      return window.LabelCapture.buildStructuredLabel(readLabelDraft());
    }
    function labelPreviewFood() {
      const draft = readLabelDraft();
      const parse = window.LabelCapture.parseLocaleNumber;
      const servingG = parse(draft.servingGrams);
      const factor = draft.basis === 'per_serving' && servingG > 0 ? 100 / servingG : 1;
      const scaled = value => { const parsed = parse(value); return parsed == null ? null : parsed * factor; };
      const energy = scaled(draft.energy);
      const sodium = parse(draft.sodium) != null ? scaled(draft.sodium) : (parse(draft.salt) == null ? null : scaled(draft.salt) * 400);
      return {
        name: draft.name.trim(), brand: draft.brand.trim(), barcode: draft.barcode.trim(),
        serving_label: draft.servingLabel.trim(), serving_quantity_g: servingG,
        calories_kcal: energy == null ? null : (draft.energyUnit === 'kj' ? energy / 4.184 : energy),
        protein_g: scaled(draft.protein), carbs_g: scaled(draft.carbs), fat_g: scaled(draft.fat),
        fiber_g: scaled(draft.fiber), sugar_g: scaled(draft.sugar), saturated_fat_g: scaled(draft.saturatedFat),
        sodium_mg: sodium,
      };
    }
    function currentReviewFood() {
      if (reviewFromLabel) return labelPreviewFood();
      return reviewCustom ? readReviewCustomFood() : reviewFood;
    }
    function syncReviewCommitContext() {
      const name = catalogAdd?.review?.entries?.[0]?.food_name || currentReviewFood()?.name?.trim() || 'New food';
      const quantity = $('#review-quantity').value || '—';
      const unit = $('#review-unit').value === 'g' ? 'g' : 'serving';
      $('#review-commit-name').textContent = name;
      $('#review-commit-amount').textContent = `${quantity} ${unit}`;
      $('#review-commit-destination').textContent = `${$('#review-meal').value} · ${$('#review-date').value || 'Choose a date'}`;
    }
    function applySelectedCnfPortion() {
      if (!reviewCnf || !reviewFood || !reviewFood.cnf_candidate) return;
      const portionId = Number($('#review-cnf-portion').value);
      const portion = (reviewFood.cnf_candidate.portions || []).find(item => Number(item.portion_id) === portionId);
      if (!portion) return;
      reviewFood.serving_quantity_g = portion.gram_weight;
      reviewFood.serving_label = portion.label_en;
      renderReviewPer100(reviewFood);
      updateReviewTotals();
    }
    function renderReviewPer100(food) {
      const record = catalogNutrientRecord(food);
      const rows = Object.keys(NUTRIENT_UI).map(key => [NUTRIENT_UI[key].label, nutrientView(record, key)]);
      $('#review-per100').innerHTML = `<caption>Per 100 g${food.serving_label ? ` · serving ${escapeHtml(food.serving_label)}` : ''}</caption>` +
        rows.map(([label, view]) => `<tr><th>${escapeHtml(label)}</th><td>${escapeHtml(view.text)}${view.state === 'known' ? '' : `<small>${escapeHtml(view.explanation)}</small>`}</td></tr>`).join('');
    }
    function totalPill(label, value, unit) {
      return `<span class="total-pill"><span>${label}</span><strong>${value == null ? '—' : `${fmtNutrient(value)}${unit}`}</strong></span>`;
    }
    // >>> CATALOG_ADD
    // This owner never borrows or changes mealDraft. Only an acknowledged outcome
    // releases a submitted body; a retry uses the exact serialized bytes and URL.
    const CATALOG_ADD_PRIMARY = $('#confirm-food-review');
    const CATALOG_ADD_SECONDARY = $('#review-add-button');
    const reviewPer100 = $('#review-per100');
    const reviewEditFood = $('#review-edit-food');
    const reviewCatalogDetails = $('#review-catalog-details');
    function restoreReviewLayout() {
      reviewCatalogDetails.open = false;
      reviewCatalogDetails.classList.add('hidden');
      $('#review-portion-controls').before(reviewPer100, reviewEditFood);
      $('#review-message').before($('#review-totals'));
    }
    function configureCatalogReviewLayout() {
      reviewCatalogDetails.append(reviewPer100, reviewEditFood);
      reviewCatalogDetails.open = false;
      reviewCatalogDetails.classList.remove('hidden');
      $('#review-destination-controls').before($('#review-totals'));
    }
    const CATALOG_ADD_UNCERTAIN_MS = 15000;
    let catalogAdd = null;
    function clearCatalogAdd(privateState = false) {
      if (catalogAdd?.deadlineTimer) clearTimeout(catalogAdd.deadlineTimer);
      if (privateState) {
        if (catalogAdd) reviewFood = null;
        ['#review-food-name','#review-food-brand','#review-source-badge','#review-per100'].forEach(s => { $(s).textContent = ''; });
        ['#review-quantity','#review-unit','#review-date','#review-meal','#review-notes-input'].forEach(s => { $(s).value = ''; });
      }
      catalogAdd = null;
      $('#food-review-modal').classList.remove('catalog-add-review');
      $('#review-totals').textContent = '';
      $('#review-message').textContent = '';
      restoreReviewLayout();
      $('#review-refresh-catalog').classList.add('hidden');
      $('#confirm-food-review').textContent = 'Add';
      $('#review-add-button').textContent = 'Add to diary';
      $('#review-totals').setAttribute('aria-busy', 'false');
    }
    function catalogAddInput() {
      return { date: $('#review-date').value, meal: $('#review-meal').value,
        items: [{ food_id: reviewFood.id, quantity: Number($('#review-quantity').value),
          unit: $('#review-unit').value, notes: $('#review-notes-input').value,
          catalog_fingerprint: reviewFood.review_fingerprint }] };
    }
    function ownsCatalogAdd(owner) {
      return catalogAdd === owner && !logoutPending && owner.generation === authViewGeneration;
    }
    function syncCatalogAdd() {
      const owner = catalogAdd;
      if (!owner) return;
      syncReviewCommitContext();
      const locked = owner.busy || !!owner.submitted;
      ['#review-quantity','#review-unit','#review-date','#review-meal','#review-notes-input',
        '#review-edit-food','#review-queue-button','#close-food-review'].forEach(s => { $(s).disabled = locked; });
      const disabled = owner.busy || !owner.review || navigator.onLine === false;
      CATALOG_ADD_PRIMARY.disabled = disabled;
      CATALOG_ADD_SECONDARY.disabled = disabled;
      CATALOG_ADD_PRIMARY.textContent = owner.busy ? 'Adding…' : owner.submitted ? 'Retry Add' : 'Add';
      CATALOG_ADD_SECONDARY.textContent = owner.busy ? 'Adding…' : owner.submitted ? 'Retry unchanged Add' : 'Add to diary';
      // Keep the live status outside the busy region so Adding is announced
      // immediately rather than deferred until the network settles.
      $('#review-totals').setAttribute('aria-busy', String(owner.busy || owner.pending));
      $('#review-refresh-catalog').classList.toggle('hidden', !!owner.review || owner.pending || locked);
      $('#review-refresh-catalog').disabled = navigator.onLine === false;
    }
    function renderCatalogAdd(review) {
      const entry = review.entries[0];
      $('#review-food-name').textContent = entry.food_name;
      $('#review-source-badge').textContent = sourceLabel(entry.source);
      // The batch-review response is the only source for this outcome. All
      // presentation markup escapes values before inserting them into the DOM.
      $('#review-totals').innerHTML = `<p class="reviewed-portion"><strong>Reviewed portion:</strong> ${escapeHtml(entry.serving)}</p>
        ${compactNutrientMarkup(review, ['calories', 'protein_g'], { statusKeys: Object.keys(NUTRIENT_UI) })}
        ${nutrientDisclosureMarkup(review, Object.keys(NUTRIENT_UI), 'Full nutrient facts')}`;
    }
    async function reviewCatalogAdd(force = false) {
      const owner = catalogAdd;
      if (!owner || owner.submitted || owner.busy) return;
      const input = catalogAddInput();
      const signature = JSON.stringify(input);
      if (!force && signature === owner.signature) return;
      owner.signature = signature;
      owner.review = null;
      owner.pending = false;
      const revision = ++owner.revision;
      $('#review-totals').textContent = '';
      const item = input.items[0];
      if (!/^\d{4}-\d{2}-\d{2}$/.test(input.date) || !Number.isFinite(item.quantity) || item.quantity <= 0 || item.quantity > 100000) {
        setMessage('#review-message', 'Choose a date and valid amount before Add.', 'error');
        syncCatalogAdd(); return;
      }
      if (navigator.onLine === false) {
        setMessage('#review-message', 'Offline. Nothing submitted. Reconnect, then choose Review again.');
        syncCatalogAdd(); return;
      }
      owner.pending = true;
      syncCatalogAdd();
      setMessage('#review-message', 'Checking this food, portion and destination…');
      const owns = () => ownsCatalogAdd(owner) && revision === owner.revision
        && signature === JSON.stringify(catalogAddInput());
      try {
        const { date, ...payload } = input;
        const review = await api(`/api/nutrition/${date}/batch-review`, { method: 'POST', body: JSON.stringify(payload) });
        if (!owns()) return;
        const entry = review.entries?.[0];
        if (review.date !== date || review.meal !== input.meal || review.entries.length !== 1
          || entry.food_id !== item.food_id || entry.notes !== item.notes
          || entry.portion?.quantity !== item.quantity || entry.portion?.unit !== item.unit
          || !/^[a-f0-9]{64}$/.test(review.review_fingerprint)) throw new Error('The food review did not match. Review again before Add.');
        owner.review = review;
        renderCatalogAdd(review);
        setMessage('#review-message', `Reviewed for ${review.meal} on ${date}. Ready to Add.`);
      } catch (error) {
        if (!owns()) return;
        setMessage('#review-message', error.message, 'error');
      } finally {
        if (owns()) { owner.pending = false; syncCatalogAdd(); }
      }
    }
    async function submitCatalogAdd() {
      const owner = catalogAdd;
      if (!owner || !ownsCatalogAdd(owner) || owner.busy || !owner.review || navigator.onLine === false) return;
      if (!owner.submitted && owner.signature !== JSON.stringify(catalogAddInput())) { reviewCatalogAdd(); return; }
      if (!owner.submitted) {
        const { date, ...payload } = JSON.parse(owner.signature);
        owner.submitted = { date, body: JSON.stringify({ ...payload,
          idempotency_key: newIdempotencyKey(), review_fingerprint: owner.review.review_fingerprint }) };
      }
      owner.busy = true;
      owner.uncertain = false;
      const attempt = (owner.attempt || 0) + 1;
      owner.attempt = attempt;
      syncCatalogAdd();
      setMessage('#review-message', 'Adding the reviewed food…');
      $('#review-message').focus({ preventScroll: true });
      owner.deadlineTimer = setTimeout(() => {
        if (!ownsCatalogAdd(owner) || attempt !== owner.attempt || !owner.busy) return;
        owner.deadlineTimer = null;
        owner.busy = false;
        owner.uncertain = true;
        setMessage('#review-message', 'The result is not confirmed after 15 seconds. Retry this unchanged Add to resolve it safely. Reload loses this retry; check the diary before adding again.', 'error');
        syncCatalogAdd();
        $('#review-add-button').focus();
      }, CATALOG_ADD_UNCERTAIN_MS);
      try {
        const result = await api(`/api/nutrition/${owner.submitted.date}/batch`, { method: 'POST', body: owner.submitted.body });
        if (!ownsCatalogAdd(owner) || attempt !== owner.attempt) return;
        if (owner.deadlineTimer) clearTimeout(owner.deadlineTimer);
        owner.deadlineTimer = null;
        if (result.diary?.date !== owner.submitted.date || result.ids?.length !== 1) throw new Error('Unconfirmed Add response');
        const date = result.diary.date;
        const name = owner.review.entries[0].food_name;
        const meal = owner.review.meal;
        closeFoodReview({ restoreFocus: false, force: true });
        setValue('#nutrition-date', date);
        setMessage('#nutrition-message', `${result.duplicate ? 'Add already recorded for' : 'Added'} ${name} · ${meal} on ${date}.`);
        $('#open-food-search').focus();
        // One paired, date/auth-owned refresh; never render a receipt's older diary
        // followed by a second render, or paint a historical summary into Today.
        loadNutritionDiary().catch(() => {});
        loadStatus({ skipNutrition: true }).catch(() => {});
      } catch (error) {
        if (!ownsCatalogAdd(owner) || attempt !== owner.attempt) return;
        if (owner.deadlineTimer) clearTimeout(owner.deadlineTimer);
        owner.deadlineTimer = null;
        owner.busy = false;
        owner.uncertain = true;
        if (error.status === 409 || error.status === 422) {
          owner.submitted = null;
          owner.uncertain = false;
          owner.review = null;
          owner.signature = null;
          $('#review-totals').textContent = '';
          setMessage('#review-message', `${error.message} Return to the finder and choose the food again.`, 'error');
        } else {
          setMessage('#review-message', 'The result is not confirmed. Retry this unchanged Add to resolve it safely. Reload loses this retry; check the diary before adding again.', 'error');
        }
        syncCatalogAdd();
        (owner.submitted ? $('#review-add-button') : $('#review-message')).focus();
      }
    }
    // <<< CATALOG_ADD

    function updateReviewTotals() {
      const food = currentReviewFood() || {};
      const servingOption = $('#review-unit').querySelector('option[value="serving"]');
      const hasServing = food.serving_quantity_g != null && Number(food.serving_quantity_g) > 0;
      servingOption.disabled = !hasServing;
      if (!hasServing && $('#review-unit').value === 'serving') $('#review-unit').value = 'g';
      syncReviewCommitContext();
      if (catalogAdd) { reviewCatalogAdd(); return; }
      const grams = resolveGramsClient($('#review-quantity').value, $('#review-unit').value, food.serving_quantity_g);
      const el = $('#review-totals');
      if (grams == null) { el.innerHTML = '<p class="muted">Enter a valid amount (grams, or a serving size).</p>'; return; }
      const totals = scaleNutrientsClient(food, grams);
      const summary = nutrientRecordFromValues(totals);
      el.innerHTML = `
        <div class="totals-head"><span>For ${fmtNutrient(grams)} g</span></div>
        ${compactNutrientMarkup(summary)}
        ${nutrientDisclosureMarkup(summary, Object.keys(NUTRIENT_UI), 'Full nutrient facts')}`;
    }
    function focusFoodReviewDialog() {
      const target = catalogAdd ? $('#food-review-title') : reviewCustom
        ? $('#review-name-input')
        : reviewCnf ? $('#close-food-review') : $('#review-quantity');
      target?.focus({ preventScroll: true });
    }
    function openReview(food, options = {}) {
      if (catalogAdd?.submitted || legacyDiaryBusy) return;
      clearCatalogAdd();
      rememberMealFinder();
      barcodeLookupGuard.invalidate();
      const enteringLabel = !!options.fromLabel;
      if (window.LabelCapture.shouldClearLabelMediaForReview(
        localLabelMedia.state.phase, reviewFromLabel, enteringLabel
      )) clearLocalLabelMedia('DISCARD');
      reviewCustom = !!options.custom;
      reviewCnf = !!options.cnf;
      reviewFromLabel = enteringLabel;
      reviewEditing = false;
      reviewSubmitting = false;
      if (reviewFromLabel) {
        labelOperationKey = newLabelOperationKey();
        activeLabelReview = labelReviewSession.begin(labelOperationKey);
        localLabelMedia.transition({ type: 'START_MANUAL_REVIEW', operationKey: labelOperationKey });
      } else {
        labelOperationKey = null;
        activeLabelReview = null;
      }
      if (reviewCnf) {
        cnfOperationKey = newCnfOperationKey();
        activeCnfReview = cnfAddSession.begin(cnfOperationKey);
      } else {
        cnfAddSession.discard();
        cnfOperationKey = null;
        activeCnfReview = null;
      }
      reviewFood = { ...food };
      stopScanner();
      // Advancing to review transfers focus ownership without restoring focus to
      // the original opener during the transition.
      foodCaptureFocus.transitionToReview(options.opener || null);
      $('#food-finder-modal').classList.add('hidden');
      $('#review-food-name').textContent = food.name || (reviewCustom ? 'New custom food' : 'Food');
      $('#review-food-brand').textContent = food.brand || '';
      const badge = $('#review-source-badge');
      badge.textContent = sourceLabel(food.source);
      badge.className = `source-badge source-${food.source || 'user'}`;
      const cnfFields = $('#review-cnf-fields');
      cnfFields.classList.toggle('hidden', !reviewCnf);
      if (reviewCnf) {
        const candidate = reviewFood.cnf_candidate;
        const portions = candidate.portions || [];
        $('#review-cnf-portion').innerHTML = portions.map(portion => `<option value="${portion.portion_id}" data-grams="${portion.gram_weight}">${escapeHtml(portion.label_en)}${portion.label_fr ? ` · ${escapeHtml(portion.label_fr)}` : ''}</option>`).join('');
        $('#review-cnf-attribution').innerHTML = cnfAttributionMarkup(candidate);
        $('#review-cnf-limitation').classList.add('hidden');
        $('#review-cnf-limitation').textContent = '';
      } else {
        $('#review-cnf-portion').innerHTML = '';
        $('#review-cnf-attribution').innerHTML = '';
        $('#review-cnf-limitation').classList.add('hidden');
        $('#review-cnf-limitation').textContent = '';
      }
      $('#review-custom-fields').classList.toggle('hidden', !reviewCustom);
      $('#label-review-provenance').classList.toggle('hidden', !reviewFromLabel);
      $('#label-review-provenance').textContent = options.labelProvenance === 'openai'
        ? 'Source: OpenAI draft. A cleaned derivative was sent once to OpenAI. Health OS did not store the photo, prompt, or raw answer, and requested store:false for application state. OpenAI may retain abuse-monitoring content for up to 30 days. Every value remains editable and must be reviewed before Add.'
        : 'Source: local cleaned label preview. Automatic reading is disabled: no photo is uploaded or sent to a provider. Every value is editable and user-reviewed. All eight nutrients are required because this diary cannot safely store Unknown as zero.';
      $('#label-review-canvas-host').classList.toggle('hidden', !reviewFromLabel);
      $('#label-transcription-options').classList.toggle('hidden', !reviewFromLabel);
      $('#label-transcription-hint').classList.toggle('hidden', !reviewFromLabel);
      $('#manual-per100-hint').classList.toggle('hidden', reviewFromLabel);
      $('#review-salt-field').classList.toggle('hidden', !reviewFromLabel);
      if (reviewFromLabel) {
        $('#label-review-canvas-host').appendChild($('#label-preview-canvas'));
        $('#label-value-basis').value = 'per_100g';
        $('#label-energy-unit').value = 'kcal';
        setValue('#review-salt-input', '');
      }
      $('#review-energy-label').textContent = window.LabelCapture.labelEnergyHeading(
        reviewFromLabel, $('#label-value-basis').value, $('#label-energy-unit').value
      );
      $('#review-per100').classList.toggle('hidden', reviewCustom);
      $('#review-edit-food').classList.toggle('hidden', reviewCustom || reviewCnf || food.id == null);
      $('#review-edit-actions').classList.add('hidden');
      $('#review-add-button').classList.remove('hidden');
      $('#confirm-food-review').classList.remove('hidden');
      $('#review-readonly-spacer').classList.add('hidden');
      if (reviewCustom) {
        setValue('#review-name-input', food.name || '');
        setValue('#review-brand-input', food.brand || '');
        setValue('#review-barcode-input', food.barcode || '');
        setValue('#review-serving-label-input', food.serving_label || '');
        REVIEW_CUSTOM_MAP.forEach(([selector, key]) => setValue(selector, food[key] == null ? '' : food[key]));
      } else {
        renderReviewPer100(food);
      }
      const hasServing = food.serving_quantity_g != null && Number(food.serving_quantity_g) > 0;
      // Prefer the amount + unit last logged for this food so repeat logging is
      // just tap → Add. Fall back to a sensible default (1 serving, else 100 g).
      let unit = hasServing ? 'serving' : 'g';
      let quantity = hasServing ? 1 : 100;
      let prefilledFromHistory = false;
      const lastQuantity = Number(food.last_quantity);
      const lastUnit = food.last_unit;
      if (isFinite(lastQuantity) && lastQuantity > 0 &&
          (lastUnit === 'g' || (lastUnit === 'serving' && hasServing))) {
        unit = lastUnit;
        quantity = lastQuantity;
        prefilledFromHistory = true;
      }
      $('#review-unit').value = unit;
      if (reviewCnf) $('#review-unit').value = 'serving';
      $('#review-unit').disabled = reviewCnf;
      $('#review-quantity').value = quantity;
      $('#review-meal').value = options.meal || mealDraft.meal || $('#finder-meal').value || defaultMealForNow();
      $('#review-date').value = mealDraft.date || $('#nutrition-date').value || today;
      syncReviewCommitContext();
      setValue('#review-notes-input', '');
      if (!reviewCustom && !reviewCnf && !reviewFromLabel && food.id != null && mealDraftEditIndex === null) {
        catalogAdd = { generation: authViewGeneration, revision: 0, signature: null, review: null, submitted: null, pending: false, busy: false, uncertain: false, attempt: 0, deadlineTimer: null };
        $('#food-review-modal').classList.add('catalog-add-review');
        configureCatalogReviewLayout();
      }
      const prefillHint = prefilledFromHistory ? 'Prefilled your usual portion — adjust if needed, then Add.' : '';
      setMessage('#review-message', options.message || prefillHint);
      $('#legacy-diary-new-intent').classList.add('hidden');
      if (!catalogAdd && !reviewCnf && !reviewFromLabel) {
        try { if (sessionStorage.getItem(LEGACY_DIARY_PENDING) || legacyDiaryNeedsNewReview) legacyDiaryWarning(); }
        catch (_) { setMessage('#review-message', 'Session storage unavailable. Cannot add to diary.', 'error'); }
      }
      updateReviewTotals();
      if (reviewFromLabel) updateLabelTranscriptionUi();
      setReviewSubmitting(false);
      if (reviewCnf && reviewFood.cnf_candidate.addable === false) {
        $('#confirm-food-review').disabled = true;
        $('#review-add-button').disabled = true;
        $('#confirm-food-review').classList.add('hidden');
        $('#review-add-button').classList.add('hidden');
        $('#review-readonly-spacer').classList.remove('hidden');
        $('#review-cnf-limitation').textContent = 'Reference only — required nutrient or portion data is unavailable, so this food cannot be added.';
        $('#review-cnf-limitation').classList.remove('hidden');
      }
      $('#food-review-modal').classList.remove('hidden');
      setFoodCaptureActiveModal($('#food-review-modal'));
      const canQueue = !reviewCustom && !reviewCnf && !reviewFromLabel && food.id != null && !!food.review_fingerprint;
      $('#review-queue-button').classList.toggle('hidden', !canQueue);
      $('#review-queue-button').textContent = mealDraftEditIndex === null ? 'Add to list' : 'Save portion to list';
      if (mealDraftEditIndex !== null) {
        $('#review-edit-food').classList.add('hidden');
        $('#review-add-button').classList.add('hidden');
        $('#confirm-food-review').classList.add('hidden');
      }
      focusFoodReviewDialog();
    }
    function setReviewSubmitting(submitting) {
      reviewSubmitting = submitting;
      window.LabelCapture.setReviewControlsSubmitting($('#food-review-modal'), submitting);
      if (!submitting) {
        $('#review-unit').disabled = reviewCnf;
        updateReviewTotals();
        if (reviewFromLabel) updateLabelTranscriptionUi();
      }
      if (catalogAdd) syncCatalogAdd();
    }
    function clearLocalLabelMedia(eventType = 'DISCARD') {
      clearVisionSession(eventType);
      labelPhotoSelectionGuard.invalidate();
      labelPhotoSelectionOwner = null;
      if ($('#label-preview-canvas').parentElement !== labelCanvasHome) labelCanvasHome.appendChild($('#label-preview-canvas'));
      setReviewSubmitting(false);
      localLabelMedia.clear(eventType);
      labelReviewSession.discard();
      labelOperationKey = null;
      activeLabelReview = null;
      setLabelPhotoReady(false);
    }
    function handleLabelPageHide() {
      const action = window.LabelCapture.labelPageLifecycleAction(
        reviewFromLabel, $('#food-review-modal').classList.contains('hidden')
      );
      if (action === 'close_review') {
        closeFoodReview({ restoreFocus: false, force: true });
      } else {
        clearLocalLabelMedia('PAGEHIDE');
      }
    }
    function closeFoodReview({ restoreFocus = true, force = false } = {}) {
      if (catalogAdd?.submitted && !force) return false;
      if ((reviewSubmitting || legacyDiaryBusy) && !force) return false;
      clearCatalogAdd();
      const wasLabel = reviewFromLabel;
      const wasCnf = reviewCnf;
      reviewFromLabel = false;
      reviewCnf = false;
      setReviewSubmitting(false);
      $('#food-review-modal').classList.add('hidden');
      clearFoodCaptureBackgroundInert();
      const opener = foodCaptureFocus.closeReview();
      if (wasLabel) clearLocalLabelMedia('DISCARD');
      if (wasCnf) {
        cnfAddSession.discard();
        cnfOperationKey = null;
        activeCnfReview = null;
        if (restoreFocus) {
          $('#food-finder-modal').classList.remove('hidden');
          setFoodCaptureActiveModal($('#food-finder-modal'));
          const finderScroller = $('#finder-search-mode');
          finderScroller.scrollTop = cnfFinderReturnScrollTop;
          if (opener) opener.focus({ preventScroll: true });
          finderScroller.scrollTop = cnfFinderReturnScrollTop;
        }
      }
      if (restoreFocus && mealDraftEditIndex !== null) {
        mealDraftEditIndex = null;
        showMealDraftReview();
      } else if (restoreFocus && mealDraft.items.length && !wasCnf) {
        returnMealDraftFinder();
      } else if (restoreFocus && opener && !wasCnf) opener.focus();
      return true;
    }

    function startFoodEdit() {
      if (catalogAdd?.submitted) return;
      clearCatalogAdd();
      if (!reviewFood || reviewFood.id == null) return;
      reviewEditing = true;
      reviewCustom = true;
      $('#review-queue-button').classList.add('hidden');
      setValue('#review-name-input', reviewFood.name || '');
      setValue('#review-brand-input', reviewFood.brand || '');
      setValue('#review-barcode-input', reviewFood.barcode || '');
      setValue('#review-serving-label-input', reviewFood.serving_label || '');
      REVIEW_CUSTOM_MAP.forEach(([selector, key]) => setValue(selector, reviewFood[key] == null ? '' : reviewFood[key]));
      $('#review-custom-fields').classList.remove('hidden');
      $('#review-per100').classList.add('hidden');
      $('#review-edit-food').classList.add('hidden');
      $('#review-add-button').classList.add('hidden');
      $('#confirm-food-review').classList.add('hidden');
      $('#review-edit-actions').classList.remove('hidden');
      setMessage('#review-message', 'Correct the catalog values. Existing diary entries will not change.');
      updateReviewTotals();
      $('#review-name-input').focus();
    }

    function cancelFoodEdit() {
      if (reviewEditing && reviewFood) openReview(reviewFood, { custom: false, message: 'Correction cancelled.' });
    }

    async function saveFoodEdit() {
      if (!reviewEditing || !reviewFood || reviewFood.id == null) return;
      const corrected = readReviewCustomFood();
      if (!corrected.name) { setMessage('#review-message', 'Enter a food name.', 'error'); return; }
      const validationError = validateReviewCustomFood(corrected);
      if (validationError) { setMessage('#review-message', validationError, 'error'); return; }
      setMessage('#review-message', 'Saving correction…');
      try {
        const data = await api(`/api/foods/${reviewFood.id}`, { method: 'PUT', body: JSON.stringify(corrected) });
        reviewFood = data.food;
        openReview(data.food, { custom: false, message: 'Correction saved. Future scans will use these values.' });
      } catch (err) { setMessage('#review-message', err.message, 'error'); }
    }

    async function submitReview() {
      const reviewGeneration = authViewGeneration;
      if (logoutPending) return;
      const reviewIsCurrent = () => !logoutPending && reviewGeneration === authViewGeneration;
      if (mealDraftEditIndex !== null) return;
      if (catalogAdd) return submitCatalogAdd();
      // A dismissed catalog review has no remaining intent. In particular, a
      // queued activation after success must never fall back to legacy Add.
      if (!reviewCustom && !reviewCnf && !reviewFromLabel && reviewFood?.id != null
        && $('#food-review-modal').classList.contains('hidden')) return;
      if (!reviewCnf && !reviewFromLabel) {
        if (legacyDiaryBusy || legacyDiaryNeedsNewReview || $('#food-review-modal').classList.contains('hidden')) return;
        try { if (sessionStorage.getItem(LEGACY_DIARY_PENDING)) { legacyDiaryWarning(); return; } }
        catch (_) { setMessage('#review-message', 'Session storage unavailable. Cannot add to diary.', 'error'); return; }
      }
      const date = $('#review-date').value;
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) { setMessage('#review-message', 'Choose a diary date before Add.', 'error'); return; }
      const meal = $('#review-meal').value;
      const unit = $('#review-unit').value;
      const quantity = Number($('#review-quantity').value);
      if (!isFinite(quantity) || quantity <= 0) { setMessage('#review-message', 'Enter a valid amount.', 'error'); return; }
      const payload = { meal, quantity, unit, notes: textOrEmpty($('#review-notes-input').value) };
      let logEndpoint = `/api/nutrition/${date}/log-food`;
      if (reviewCnf) {
        const candidate = reviewFood && reviewFood.cnf_candidate;
        if (!candidate || candidate.addable === false) {
          setMessage('#review-message', 'Reference only — this food is missing data required by the diary and cannot be added.', 'error');
          return;
        }
        const portionId = Number($('#review-cnf-portion').value);
        if (!candidate || !Number.isSafeInteger(portionId) || portionId < 1) {
          setMessage('#review-message', 'Choose a valid CNF portion.', 'error');
          return;
        }
        const token = cnfAddSession.requestAdd();
        if (token == null || token !== activeCnfReview || reviewSubmitting) return;
        setReviewSubmitting(true);
        setMessage('#review-message', 'Adding reviewed CNF food…');
        try {
          const data = await api(`/api/nutrition/${date}/log-cnf-food`, {
            method: 'POST',
            body: JSON.stringify({
              schema_version: 1,
              idempotency_key: cnfOperationKey,
              reference_food_id: candidate.reference_food_id,
              review_fingerprint: candidate.review_fingerprint,
              portion_id: portionId,
              meal,
              quantity,
              unit: 'serving',
              notes: payload.notes,
            }),
          });
          if (token !== activeCnfReview || !cnfAddSession.succeed(token)) return;
          closeFoodReview({ restoreFocus: false, force: true });
          setValue('#nutrition-date', date);
          loadNutritionDiary().catch(() => {});
          setMessage('#nutrition-message', `${data.duplicate ? 'Already added' : 'Added'} ${data.food ? data.food.name : 'CNF food'} to ${meal}.`);
          // Stable post-success focus target; diary rows also expose data-action="repeat-nutrition-entry".
          document.getElementById('open-food-search')?.focus();
          loadStatus().catch(() => {});
        } catch (err) {
          if (token !== activeCnfReview || !cnfAddSession.fail(token)) return;
          setReviewSubmitting(false);
          setMessage('#review-message', err.message, 'error');
          $('#review-add-button').focus();
        }
        return;
      }
      if (reviewFromLabel) {
        const structured = readStructuredLabelReview();
        if (!structured.label.name) { setMessage('#review-message', 'Enter a food name.', 'error'); return; }
        if (!structured.valid) { setMessage('#review-message', structured.reason, 'error'); return; }
        const token = labelReviewSession.requestAdd();
        if (token == null || token !== activeLabelReview || reviewSubmitting) return;
        const operationKey = labelOperationKey;
        setReviewSubmitting(true);
        setMessage('#review-message', 'Adding reviewed label…');
        try {
          const data = await api(`/api/nutrition/${date}/label-add`, {
            method: 'POST',
            body: JSON.stringify({ schema_version: 1, idempotency_key: operationKey, ...payload, label: structured.label }),
          });
          if (token !== activeLabelReview || !labelReviewSession.succeed(token)) return;
          clearLocalLabelMedia('ADD_SUCCEEDED');
          reviewFromLabel = false;
          closeFoodReview({ restoreFocus: true, force: true });
          setValue('#nutrition-date', date);
          loadNutritionDiary().catch(() => {});
          setMessage('#nutrition-message', `${data.duplicate ? 'Already added' : 'Added'} ${data.food ? data.food.name : 'food'} to ${meal}.`);
          loadStatus().catch(() => {});
        } catch (err) {
          if (token !== activeLabelReview || !labelReviewSession.fail(token)) return;
          setReviewSubmitting(false);
          setMessage('#review-message', err.message, 'error');
          $('#review-add-button').focus();
        }
        return;
      }
      if (reviewCustom) {
        const food = readReviewCustomFood();
        if (!food.name) { setMessage('#review-message', 'Enter a food name.', 'error'); return; }
        const validationError = validateReviewCustomFood(food, { requireCalories: true });
        if (validationError) { setMessage('#review-message', validationError, 'error'); return; }
        payload.food = food;
      } else {
        if (reviewFood && reviewFood.source === 'off' && reviewFood.id == null) {
          const barcode = String(reviewFood.barcode || '');
          if (!/^\d{8,14}$/.test(barcode)) { setMessage('#review-message', 'This barcode is invalid.', 'error'); return; }
          setMessage('#review-message', 'Adding reviewed barcode food…');
          payload.food = { ...reviewFood };
          logEndpoint = `/api/nutrition/${date}/log-off-food`;
        }
        if (reviewFood && reviewFood.source === 'usda' && reviewFood.id == null) {
          const fdcId = Number(reviewFood.source_id);
          if (!Number.isSafeInteger(fdcId) || fdcId < 1) { setMessage('#review-message', 'This USDA food has an invalid id.', 'error'); return; }
          setMessage('#review-message', 'Saving reviewed USDA food…');
          legacyDiaryBusy = true;
          setReviewSubmitting(true);
          try {
            const cached = await api('/api/foods/usda/cache', {
              method: 'POST',
              body: JSON.stringify({ fdc_id: fdcId, query: reviewFood.search_query || '' }),
            });
            if (!reviewIsCurrent()) return;
            reviewFood = cached.food;
          } catch (err) {
            if (!reviewIsCurrent()) return;
            legacyDiaryBusy = false;
            setReviewSubmitting(false);
            setMessage('#review-message', err.message, 'error');
            return;
          }
        }
        if (!payload.food) {
          if (!reviewFood || reviewFood.id == null) { legacyDiaryBusy = false; setReviewSubmitting(false); setMessage('#review-message', 'This food is missing an id.', 'error'); return; }
          payload.food_id = reviewFood.id;
        }
      }
      // Freeze the reviewed destination and body before crossing the POST boundary.
      // Storage must succeed first; without a receipt an ambiguous response is not retryable.
      const request = { url: logEndpoint, body: JSON.stringify(payload) };
      legacyDiaryBusy = true;
      setReviewSubmitting(true);
      try {
        sessionStorage.setItem(LEGACY_DIARY_PENDING, 'pending');
      } catch (_) {
        legacyDiaryBusy = false;
        setReviewSubmitting(false);
        setMessage('#review-message', 'Session storage unavailable. Cannot add to diary.', 'error');
        return;
      }
      let data;
      try {
        data = await api(request.url, { method: 'POST', body: request.body });
        if (!reviewIsCurrent()) return;
      } catch (err) {
        if (!reviewIsCurrent()) return;
        legacyDiaryBusy = false;
        setReviewSubmitting(false);
        // A validation response precedes the write. Every other response may
        // conceal a committed row, including a lost response after a server 200.
        if (err.status === 422) {
          try { sessionStorage.removeItem(LEGACY_DIARY_PENDING); }
          catch (_) { legacyDiaryNeedsNewReview = true; legacyDiaryWarning(); return; }
          setMessage('#review-message', err.message, 'error');
        } else {
          legacyDiaryNeedsNewReview = true;
          legacyDiaryWarning();
        }
        return;
      }
      legacyDiaryBusy = false;
      if (!data || data.ok !== true || !Number.isSafeInteger(Number(data.id)) || Number(data.id) < 1) {
        legacyDiaryNeedsNewReview = true;
        legacyDiaryWarning();
        return;
      }
      try { sessionStorage.removeItem(LEGACY_DIARY_PENDING); }
      catch (_) { legacyDiaryNeedsNewReview = true; }
      closeFoodReview({ restoreFocus: false, force: true });
      setValue('#nutrition-date', date);
      setMessage('#nutrition-message', `Added ${data.food ? data.food.name : 'food'} to ${meal}.`);
      try {
        await loadNutritionDiary();
        if (!reviewIsCurrent()) return;
        await loadStatus();
      } catch (_) {
        if (!reviewIsCurrent()) return;
        setMessage('#nutrition-message', 'Food was added. Diary refresh failed; check the diary before adding again.', 'error');
      }
    }

    // >>> ENTRY_CORRECTION
    let entryCorrection = null;
    let entryCorrectionSequence = 0;
    let entryCorrectionInert = [];
    const entryNutrients = ['calories','protein_g','carbs_g','fat_g','fiber_g','sugar_g','saturated_fat_g','sodium_mg'];

    function clearEntryCorrection() {
      entryCorrectionSequence++;
      entryCorrection = null;
      $('#entry-correction-modal').classList.add('hidden');
      entryCorrectionInert.forEach(el => el.removeAttribute('inert'));
      entryCorrectionInert = [];
      ['#entry-date','#entry-meal','#entry-notes','#entry-quantity','#entry-unit','#entry-replacement-name','#entry-replacement-serving', ...entryNutrients.map(k => `#entry-replacement-${k}`)].forEach(s => { $(s).value = ''; });
      ['#entry-correction-name','#entry-correction-source','#entry-portion-help','#entry-correction-preview','#entry-correction-message'].forEach(s => { $(s).textContent = ''; $(s).innerHTML = ''; });
      $('#entry-correction-save').disabled = true;
    }
    function closeEntryCorrection(force = false) {
      if (entryCorrection?.busy && !force) return;
      const opener = entryCorrection?.opener;
      clearEntryCorrection();
      (opener && document.contains(opener) ? opener : $('#open-food-search'))?.focus();
    }
    function syncEntryCorrection() {
      const state = entryCorrection;
      const locked = !!state?.busy || !!state?.submitted;
      $('#entry-correction-fields').disabled = locked || state?.action !== 'edit';
      $('#entry-correction-review').disabled = locked;
      $('#entry-correction-review').classList.toggle('hidden', !!state?.review);
      $('#entry-correction-save').disabled = !!state?.busy || !state?.review;
      $('#entry-correction-save').classList.toggle('hidden', !state?.review);
      $('#entry-correction-close').disabled = !!state?.busy;
      $('#entry-correction-save').textContent = state?.submitted ? 'Retry unchanged request' : state?.action === 'delete' ? 'Delete reviewed entry' : state?.action === 'restore' ? 'Undo deletion' : 'Save reviewed change';
      const replace = $('#entry-method').value === 'replace';
      $('#entry-portion-controls').classList.toggle('hidden', replace);
      $('#entry-replacement-controls').classList.toggle('hidden', !replace);
      $('#entry-portion-controls').querySelectorAll('input,select,textarea').forEach(el => { el.disabled = replace; });
      $('#entry-replacement-controls').querySelectorAll('input,select,textarea').forEach(el => { el.disabled = !replace; });
    }
    async function openEntryCorrection(id, action = 'edit', opener = null) {
      if (logoutPending || entryCorrection?.busy || document.querySelectorAll('[role="dialog"]:not(.hidden)').length) return;
      const sequence = ++entryCorrectionSequence;
      const generation = authViewGeneration;
      const entry = await api(`/api/nutrition/entries/${id}/edit`);
      if (sequence !== entryCorrectionSequence || generation !== authViewGeneration || logoutPending) return;
      if (document.querySelectorAll('[role="dialog"]:not(.hidden)').length) return;
      entryCorrection = { entry, action, opener, busy: false, review: null, submitted: null, generation };
      $('#entry-correction-title').textContent = action === 'delete' ? 'Delete logged entry' : action === 'restore' ? 'Undo deletion' : 'Edit logged entry';
      $('#entry-correction-name').textContent = entry.food_name;
      $('#entry-correction-source').textContent = `Original source: ${entry.source}. ${entry.user_corrected ? 'User corrected.' : ''}`;
      $('#entry-date').value = entry.date; $('#entry-meal').value = entry.meal; $('#entry-notes').value = entry.notes;
      $('#entry-method').value = 'portion';
      $('#entry-quantity').value = entry.portion ? entry.amount.quantity : entry.amount.multiplier;
      $('#entry-unit').value = entry.amount.unit || 'g';
      $('#entry-unit-label').classList.toggle('hidden', !entry.portion);
      $('#entry-portion-help').textContent = entry.portion
        ? `Uses the frozen logged nutrient basis and serving definition. Original: ${entry.portion.quantity} ${entry.portion.unit} (${entry.portion.grams} g).`
        : `Multiplier of the original stored portion: ${entry.original_serving || entry.serving}. 1 restores that stored portion. No serving text is converted to grams.`;
      $('#entry-replacement-name').value = entry.food_name;
      $('#entry-replacement-serving').value = entry.serving;
      entryNutrients.forEach(k => { $(`#entry-replacement-${k}`).value = ''; });
      $('#entry-edit-controls').classList.toggle('hidden', action !== 'edit');
      setMessage('#entry-correction-message', action === 'delete' ? `Delete ${entry.food_name} from ${entry.meal} on ${entry.date}? Undo is available for 10 minutes. The correction audit is retained.` : action === 'restore' ? 'Review the original entry before restoring it to its original date and meal.' : 'Review your changes before saving. Drafts stay in memory and are lost on reload.');
      $('#entry-correction-preview').innerHTML = '';
      $('#entry-correction-modal').classList.remove('hidden');
      entryCorrectionInert = [...appCard.children].filter(el => el !== $('#entry-correction-modal') && !el.hasAttribute('inert'));
      entryCorrectionInert.forEach(el => el.setAttribute('inert',''));
      syncEntryCorrection(); $('#entry-correction-title').focus();
    }
    function entryCorrectionBody() {
      const state = entryCorrection;
      const replace = state.action === 'edit' && $('#entry-method').value === 'replace';
      const body = { action: replace ? 'replace' : state.action, expected_revision: state.entry.revision,
        date: $('#entry-date').value, meal: $('#entry-meal').value, notes: $('#entry-notes').value };
      if (replace) {
        body.replacement = { food_name: $('#entry-replacement-name').value, serving: $('#entry-replacement-serving').value };
        entryNutrients.forEach(k => {
          const value = $(`#entry-replacement-${k}`).value;
          if (value === '' || !Number.isFinite(Number(value))) throw new Error('Enter all eight reviewed nutrient totals, including explicit zeros.');
          body.replacement[k] = Number(value);
        });
      } else if (state.entry.portion) {
        body.quantity = Number($('#entry-quantity').value); body.unit = $('#entry-unit').value;
      } else body.multiplier = Number($('#entry-quantity').value);
      return body;
    }
    function invalidateEntryCorrection() {
      if (!entryCorrection || entryCorrection.busy || entryCorrection.submitted) return;
      entryCorrection.review = null; $('#entry-correction-preview').innerHTML = ''; syncEntryCorrection();
    }
    async function reviewEntryCorrection() {
      const state = entryCorrection;
      if (!state || state.busy || state.submitted || logoutPending) return;
      if (navigator.onLine === false) { setMessage('#entry-correction-message','Offline: draft only. Reconnect, then explicitly review and save.'); return; }
      state.busy = true; state.review = null; syncEntryCorrection();
      try {
        const body = entryCorrectionBody();
        const review = await api(`/api/nutrition/entries/${state.entry.id}/correction-review`, { method:'POST', body:JSON.stringify(body) });
        if (entryCorrection !== state || state.generation !== authViewGeneration || logoutPending) return;
        state.review = { ...body, review_fingerprint: review.review_fingerprint, idempotency_key:newIdempotencyKey() };
        $('#entry-correction-preview').innerHTML = `<p><strong>${escapeHtml(review.after.food_name)}</strong> · ${escapeHtml(review.after.date)} · ${escapeHtml(review.after.meal)}</p><p>${escapeHtml(review.after.serving)}</p><p>${escapeHtml(nutrientSummaryText(correctionPreviewRecord(review), Object.keys(NUTRIENT_UI)))}</p><p>${escapeHtml(review.after.notes)}</p>`;
        setMessage('#entry-correction-message','Review these exact values, then confirm. Only this entry changes.');
      } catch (err) {
        if (entryCorrection === state) setMessage('#entry-correction-message',err.message,'error');
      } finally {
        if (entryCorrection === state) { state.busy = false; syncEntryCorrection(); if (state.review) $('#entry-correction-save').focus(); }
      }
    }
    function renderCorrectionContexts(result) {
      const selected = $('#nutrition-date').value;
      const context = result.contexts?.[selected];
      if (!context || context.diary.date !== selected) return;
      $('#nutrition-selected-heading').textContent = `Nutrition · ${selected}`;
      $('#nutrition-diary-heading').textContent = `Food diary · ${selected}`;
      ++nutritionDiaryRequestId; // Reject paired reads started before this commit.
      clearTabState('#nutrition-diary-state');
      renderNutritionDiary(context.diary);
      renderNutritionDashboard({ nutrition: context.summary, goals: context.goals || {} });
    }
    async function submitEntryCorrection() {
      const state = entryCorrection;
      if (!state || state.busy || !state.review || logoutPending) return;
      if (navigator.onLine === false) { setMessage('#entry-correction-message','Offline: nothing submitted. Reconnect, then explicitly retry.'); return; }
      state.submitted ||= state.review;
      state.busy = true; syncEntryCorrection();
      try {
        const result = await api(`/api/nutrition/entries/${state.entry.id}/correction`, { method:'POST', body:JSON.stringify(state.submitted) });
        if (entryCorrection !== state || state.generation !== authViewGeneration || logoutPending) return;
        renderCorrectionContexts(result);
        const message = state.action === 'delete' ? 'Entry deleted. Undo is available for 10 minutes below the diary.' : state.action === 'restore' ? 'Entry restored.' : `Saved correction for ${state.submitted.date}.`;
        closeEntryCorrection(true); setMessage('#nutrition-message',message);
        const generation = authViewGeneration;
        loadStatus({skipNutrition:true}).catch(() => {
          if (generation === authViewGeneration && !logoutPending) setMessage('#nutrition-message', `${message} The diary shows the confirmed result; other views could not refresh. Reload to reconcile.`, 'error');
        });
      } catch (err) {
        if (entryCorrection !== state || state.generation !== authViewGeneration || logoutPending) return;
        state.busy = false;
        if ([409,422,428].includes(err.status)) { state.submitted = null; state.review = null; }
        setMessage('#entry-correction-message', state.submitted ? 'Result not confirmed. Retry this unchanged request safely. Do not create another correction.' : `${err.message} Close and reopen this entry to review its current revision.`, 'error');
        syncEntryCorrection(); $('#entry-correction-save').focus();
      }
    }
    // <<< ENTRY_CORRECTION
    $('#entry-correction-form').addEventListener('submit', event => { event.preventDefault(); reviewEntryCorrection(); });
    $('#entry-correction-form').addEventListener('input', invalidateEntryCorrection);
    $('#entry-correction-form').addEventListener('change', invalidateEntryCorrection);
    $('#entry-correction-save').addEventListener('click', submitEntryCorrection);
    $('#entry-correction-close').addEventListener('click', () => closeEntryCorrection());
    $('#entry-correction-modal').addEventListener('keydown', event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeEntryCorrection(); }
      if (event.key !== 'Tab') return;
      const items = [...$('#entry-correction-modal').querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled)')].filter(el => !el.closest('.hidden'));
      const first = items[0], last = items.at(-1);
      if (event.shiftKey && (document.activeElement === first || document.activeElement === $('#entry-correction-title'))) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    });

    // >>> REPEAT_REVIEW
    // Review Repeat: tapping Repeat on a diary row opens this sheet showing the
    // exact stored snapshot (serving is read-only — legacy entries store no
    // quantity/unit/grams to reconstruct) and lets the target meal/date be
    // reviewed before an explicit Add writes anything. The confirm carries a
    // per-open idempotency key so an ambiguous retry can't append a duplicate.
    let repeatOpenSequence = 0;
    let repeatReview = null;         // { sourceId, key, submitting, opener }
    let repeatReviewOpener = null;   // element to restore focus to on close
    let repeatInertedElements = [];

    function setRepeatBackgroundInert(inert) {
      const modal = $('#repeat-review-modal');
      if (inert) {
        repeatInertedElements = [...appCard.children].filter(element => element !== modal && !element.hasAttribute('inert'));
        repeatInertedElements.forEach(element => element.setAttribute('inert', ''));
      } else {
        repeatInertedElements.forEach(element => element.removeAttribute('inert'));
        repeatInertedElements = [];
      }
    }

    function repeatFocusableElements() {
      return [...$('#repeat-review-modal').querySelectorAll('button:not([disabled]), select:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])')]
        .filter(element => !element.closest('.hidden'));
    }

    function trapRepeatFocus(event) {
      if (event.key !== 'Tab' || $('#repeat-review-modal').classList.contains('hidden')) return false;
      const focusable = repeatFocusableElements();
      if (!focusable.length) { event.preventDefault(); return true; }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      return true;
    }

    function newIdempotencyKey() {
      if (window.crypto && typeof crypto.randomUUID === 'function') return `repeat-${crypto.randomUUID()}`;
      const bytes = new Uint8Array(16);
      if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(bytes);
      else for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
      return 'repeat-' + Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
    }

    function repeatTargetLabel() {
      const meal = $('#repeat-review-meal').value;
      const date = $('#repeat-review-date').value || today;
      return `Adds to ${meal} on ${date}.`;
    }
    function updateRepeatTarget() {
      $('#repeat-review-target').textContent = repeatTargetLabel();
    }

    async function openRepeatReview(entryId, opener = null) {
      if (logoutPending || document.querySelectorAll('[role="dialog"]:not(.hidden)').length) return;
      const sequence = ++repeatOpenSequence;
      const generation = authViewGeneration;
      repeatReviewOpener = opener && typeof opener.focus === 'function' ? opener : null;
      // A read-only preview: fetch the exact stored snapshot; append nothing.
      const data = await api(`/api/nutrition/entries/${entryId}/repeat/preview`);
      if (sequence !== repeatOpenSequence || generation !== authViewGeneration || logoutPending || document.querySelectorAll('[role="dialog"]:not(.hidden)').length) return;
      const p = data.preview;
      // A fresh idempotency key per opened review = one intended Add. Retrying
      // the same Add reuses it (idempotent); a new review makes a new key.
      repeatReview = { revision: p.revision, submitted: null, sourceId: String(p.source_entry_id), key: newIdempotencyKey(), submitting: false };
      $('#repeat-review-name').textContent = p.food_name || 'Food';
      $('#repeat-review-serving').textContent = p.serving || 'No serving';
      const badge = $('#repeat-review-source');
      badge.textContent = sourceLabel(p.source);
      badge.className = `source-badge source-${p.source || 'user'}`;
      renderRepeatTotals(p.serving, p);
      // Default target: the currently displayed diary date and the source meal.
      $('#repeat-review-meal').value = p.default_meal || defaultMealForNow();
      $('#repeat-review-date').value = $('#nutrition-date').value || p.default_date || today;
      updateRepeatTarget();
      setMessage('#repeat-review-message', '');
      setRepeatSubmitting(false);
      $('#repeat-review-modal').classList.remove('hidden');
      setRepeatBackgroundInert(true);
      $('#repeat-review-add').focus();
    }

    function renderRepeatTotals(serving, p) {
      $('#repeat-review-totals').innerHTML = `
        <div class="totals-head"><span>For ${escapeHtml(serving || 'this serving')}</span></div>
        <p>${escapeHtml(nutrientSummaryText(p, Object.keys(NUTRIENT_UI)))}</p>`;
    }

    function setRepeatSubmitting(submitting) {
      if (repeatReview) repeatReview.submitting = submitting;
      ['#repeat-review-add', '#confirm-repeat-review', '#close-repeat-review', '#repeat-review-meal', '#repeat-review-date']
        .forEach(selector => { $(selector).disabled = submitting; });
      $('#repeat-review-modal').classList.toggle('is-submitting', submitting);
    }

    function closeRepeatReview({ restoreFocus = true, force = false } = {}) {
      if (repeatReview?.submitting && !force) return false;
      ++repeatOpenSequence;
      $('#repeat-review-modal').classList.add('hidden');
      setRepeatBackgroundInert(false);
      repeatReview = null;
      const opener = repeatReviewOpener;
      repeatReviewOpener = null;
      // Restore focus to the tapped Repeat button when it still exists, else a
      // stable fallback so focus never lands on a detached node.
      if (restoreFocus) {
        if (opener && document.contains(opener)) opener.focus();
        else $('#open-food-search')?.focus();
      }
    }

    async function confirmRepeatReview() {
      if (!repeatReview || repeatReview.submitting) return;
      const activeReview = repeatReview;
      if (navigator.onLine === false) { setMessage('#repeat-review-message', 'Offline: nothing submitted. Reconnect, then explicitly Duplicate.'); return; }
      const meal = $('#repeat-review-meal').value;
      const date = $('#repeat-review-date').value || today;
      setRepeatSubmitting(true);
      activeReview.submitted ||= { idempotency_key: activeReview.key, expected_revision: activeReview.revision, target_date: date, target_meal: meal };
      setMessage('#repeat-review-message', 'Adding…');
      try {
        const result = await api(`/api/nutrition/entries/${activeReview.sourceId}/repeat`, {
          method: 'POST',
          body: JSON.stringify(activeReview.submitted),
        });
        if (repeatReview !== activeReview) return;
        const newId = result.id;
        closeRepeatReview({ restoreFocus: false, force: true });
        // Show the day the entry landed on so the result is visible + focusable.
        setValue('#nutrition-date', result.date || date);
        if (result.contexts) renderCorrectionContexts(result);
        setMessage('#nutrition-message', result.duplicate ? 'Already logged — no duplicate added.' : 'Logged food again.');
        // Move focus to the resulting row's Repeat button (focus follows result),
        // falling back to the primary capture entry when it is not on screen.
        const landed = $(`button[data-action="repeat-nutrition-entry"][data-id="${newId}"]`);
        (landed || $('#open-food-search'))?.focus();
        // Refresh the Today snapshot without letting a status hiccup re-enter the
        // (now closed) repeat error surface — matches the copy/confirm flow.
        loadStatus({ skipNutrition: true }).catch(() => setMessage('#nutrition-message', 'Duplicate confirmed. Other views could not refresh; reload to reconcile.', 'error'));
      } catch (err) {
        // Keep the owned sheet open, re-enable Add, and let the same key retry.
        if (repeatReview !== activeReview) return;
        setRepeatSubmitting(false);
        if ([409,422,428].includes(err.status)) {
          activeReview.submitted = null;
          $('#repeat-review-add').disabled = true; $('#confirm-repeat-review').disabled = true;
          setMessage('#repeat-review-message', `${err.message} Close and reopen Duplicate to review the current entry.`, 'error');
        } else {
          $('#repeat-review-meal').disabled = true; $('#repeat-review-date').disabled = true;
          setMessage('#repeat-review-message', 'Result not confirmed. Retry this unchanged Duplicate safely.', 'error');
        }
        $('#repeat-review-add').focus();
      }
    }
    // <<< REPEAT_REVIEW

    $('#open-food-search').addEventListener('click', () => openFoodFinder('search', $('#open-food-search')));
    // Rail affordances: quiet goals shortcut and a retry after a load error.
    // Both only navigate or reload status — no mutation.
    $('#day-loop-rail').addEventListener('click', event => {
      if (event.target.closest('#today-set-goals')) { switchTab('settings-panel'); return; }
      if (event.target.closest('#today-status-retry')) {
        loadStatus({ focusAfterRefresh: true });
      }
    });
    // Today command center → highest-frequency actions reuse the existing flows.
    $('#today-log-food').addEventListener('click', () => {
      if (logoutPending || $('#app-card').classList.contains('hidden')) return;
      // Refresh the meal label at activation in case a meal boundary passed while
      // Today stayed open. Logging still goes through finder → review → confirm.
      const { date, meal } = todayFoodDestination();
      updateTodayActionLabels(date, meal);
      setValue('#nutrition-date', date);
      openFoodFinder('search', $('#today-log-food'), meal);
    });
    $('#today-start-workout').addEventListener('click', async () => {
      // Move to the existing Workout experience at its start area. This never
      // starts or logs a workout — Start/Finish stays explicit in that flow.
      const ready = switchTab('workouts-panel');
      // The local draft gate is synchronous; focus it immediately rather than
      // leaving focus on the now-hidden Today button during network loading.
      focusWorkoutEntryPoint();
      await ready.catch(() => null);
      // Async template/draft restoration may finish after the user navigates
      // elsewhere; never steal focus back into a now-hidden Workout panel.
      if (!$('#workouts-panel').classList.contains('hidden')
          && $('[data-target="workouts-panel"]')?.getAttribute('aria-current') === 'page') {
        focusWorkoutEntryPoint();
      }
    });
    $('#today-log-weigh').addEventListener('click', planActionLogReweigh);

    // >>> PLAN_ACTION_CTAS
    // Today Plan CTAs (issue #65): each route only navigates to an existing
    // flow for the visible Today date — never writes/mutates on tap. Finder
    // review->confirm, workout Start/Finish, and body-metric Save all stay
    // explicit and untouched.
    function planActionLogFood(trigger) {
      updateTodayActionLabels();
      setValue('#nutrition-date', localDateYmd());
      openFoodFinder('search', trigger || null);
    }
    async function planActionChooseWorkout() {
      // Identical navigation path to #today-start-workout above: switch to
      // Workouts and focus its existing Resume/Start entry point.
      const ready = switchTab('workouts-panel');
      focusWorkoutEntryPoint();
      await ready.catch(() => null);
      if (!$('#workouts-panel').classList.contains('hidden')
          && $('[data-target="workouts-panel"]')?.getAttribute('aria-current') === 'page') {
        focusWorkoutEntryPoint();
      }
    }
    function planActionLogReweigh() {
      resetBodyMetricForm();
    }
    // Explicit allowlisted action-id -> handler map. A data-plan-action value
    // that isn't a key here (unknown/unsupported id, or a tampered/synthetic
    // attribute) resolves to undefined and is a deliberate no-op — never an
    // interpolated/evaluated handler string.
    const PLAN_ACTION_HANDLERS = Object.freeze({
      nutrition_gap: planActionLogFood,
      nutrition_conflict_caution: planActionLogFood,
      training_gap: planActionChooseWorkout,
      weight_data_caution: planActionLogReweigh,
    });
    function todayPlanCtaAllowed() {
      if (logoutPending) return false;
      // Refuse to act on a plan rendered under a since-superseded auth
      // generation (e.g. logout/login race) even if the DOM is still visible.
      if (renderedPlanGeneration !== authViewGeneration) return false;
      return true;
    }
    function nowFallbackCtaAllowed() {
      if (logoutPending) return false;
      if (renderedNowFallbackGeneration !== authViewGeneration) return false;
      if (appCard.classList.contains('hidden')) return false;
      const overview = $('#overview-panel');
      if (!overview || overview.classList.contains('hidden')) return false;
      return true;
    }
    function handleTodayPlanCta(event) {
      const button = event.target.closest('[data-plan-action]');
      if (!button || !todayPlanCtaAllowed()) return;
      // Same own-property guard as the markup label lookup above — an
      // inherited Object.prototype member must never resolve to a handler.
      const actionId = button.dataset.planAction;
      const handler = Object.hasOwn(PLAN_ACTION_HANDLERS, actionId) ? PLAN_ACTION_HANDLERS[actionId] : undefined;
      if (!handler) return;
      handler(button);
    }
    function handleNowFallbackCta(event) {
      const button = event.target.closest('[data-now-fallback="readiness"]');
      if (!button || !nowFallbackCtaAllowed()) return;
      openReadinessSheet(button);
    }
    $('#today-now').addEventListener('click', handleTodayPlanCta);
    $('#today-now').addEventListener('click', handleNowFallbackCta);
    $('#today-plan').addEventListener('click', handleTodayPlanCta);
    // <<< PLAN_ACTION_CTAS

    $('#close-food-finder').addEventListener('click', closeFoodFinder);
    $('#food-finder-modal').addEventListener('click', event => { if (event.target.id === 'food-finder-modal') closeFoodFinder(); });
    $('#food-finder-modal').addEventListener('keydown', event => trapFoodCaptureFocus(event, $('#food-finder-modal')));
    $('#finder-mode-search').addEventListener('click', () => setFinderMode('search'));
    $('#finder-mode-scan').addEventListener('click', () => setFinderMode('scan'));
    $('#finder-mode-label').addEventListener('click', () => setFinderMode('label'));
    $('#finder-mode-manual').addEventListener('click', () => setFinderMode('manual'));
    $('#label-photo-input').addEventListener('click', beginLabelPhotoSelection);
    $('#label-photo-input').addEventListener('change', handleLabelPhotoSelected);
    $('#label-discard').addEventListener('click', discardLabelPhoto);
    $('#label-analyse').addEventListener('click', () => requestVisionConfirmation('label'));
    $('#label-confirm-cancel').addEventListener('click', () => cancelVisionConfirmation('label'));
    $('#label-confirm-send').addEventListener('click', () => {
      const confirmed = visionConfirmation.confirm(visionConfirmationToken);
      sendConfirmedVisionPhoto('label', confirmed);
    });
    $('#plate-photo-input').addEventListener('click', beginPlatePhotoSelection);
    $('#plate-photo-input').addEventListener('change', handlePlatePhotoSelected);
    $('#plate-discard').addEventListener('click', discardPlatePhoto);
    $('#plate-analyse').addEventListener('click', () => requestVisionConfirmation('plate'));
    $('#plate-confirm-cancel').addEventListener('click', () => cancelVisionConfirmation('plate'));
    $('#plate-confirm-send').addEventListener('click', () => {
      const confirmed = visionConfirmation.confirm(visionConfirmationToken);
      sendConfirmedVisionPhoto('plate', confirmed);
    });
    $('#plate-reference').addEventListener('toggle', () => {
      // Collapsing the panel ends the session: a preview must never be held
      // while it is invisible.
      if ($('#plate-reference').open) loadMealPhotoCapabilities();
      else clearLocalMealPhoto('DISCARD');
    });
    $('#label-review-manually').addEventListener('click', () => {
      if (localLabelMedia.state.phase !== 'local_preview') return;
      openReview({ name: '', source: 'user' }, { custom: true, fromLabel: true, meal: $('#finder-meal').value });
    });
    $('#finder-manual-start').addEventListener('click', () => openReview({ name: '', source: 'user' }, { custom: true }));
    $('#food-search-input').addEventListener('input', event => debounceFoodSearch(event.target.value));
    $('#finder-meal').addEventListener('change', () => dispatchFinderTextSearch($('#food-search-input').value));
    $('#food-search-results').addEventListener('click', event => {
      const foods = $('#food-search-results').__foods || [];
      const favoriteButton = event.target.closest('button[data-favorite-index]');
      if (favoriteButton) {
        const index = Number(favoriteButton.dataset.favoriteIndex);
        if (foods[index]) toggleFavorite(foods[index], index).catch(err => setMessage('#food-search-results', err.message, 'error'));
        return;
      }
      const button = event.target.closest('button[data-food-index]');
      if (!button) return;
      const food = foods[Number(button.dataset.foodIndex)];
      if (food) openReview(food, { custom: false, meal: $('#finder-meal').value });
    });
    $('#cnf-search-results').addEventListener('click', event => {
      if (event.target.closest('#cnf-search-retry')) {
        dispatchFinderTextSearch($('#food-search-input').value);
        return;
      }
      const button = event.target.closest('button[data-cnf-index]');
      if (!button) return;
      const candidate = ($('#cnf-search-results').__cnf || [])[Number(button.dataset.cnfIndex)];
      if (candidate) selectCnfFood(candidate, button);
    });
    $('#usda-fallback').addEventListener('click', event => {
      if (event.target.closest('#usda-search-btn')) {
        runUsdaSearch($('#food-search-input').value).catch(err => setMessage('#food-search-results', err.message, 'error'));
        return;
      }
      const button = event.target.closest('button[data-usda-index]');
      if (!button) return;
      const food = usdaResults[Number(button.dataset.usdaIndex)];
      if (food) selectUsdaFood(food).catch(err => setMessage('#food-search-results', err.message, 'error'));
    });
    $('#start-scan').addEventListener('click', () => startScanner());
    $('#stop-scan').addEventListener('click', () => { stopScanner(); setMessage('#scan-message', ''); });
    $('#barcode-manual-form').addEventListener('submit', event => { event.preventDefault(); lookupBarcode($('#barcode-input').value); });
    $('#scan-add-custom').addEventListener('click', () => openReview({ name: '', source: 'user', barcode: $('#barcode-input').value.replace(/\D/g, '') }, { custom: true }));
    $('#close-food-review').addEventListener('click', closeFoodReview);
    $('#food-review-modal').addEventListener('click', event => { if (event.target.id === 'food-review-modal') closeFoodReview(); });
    $('#food-review-modal').addEventListener('keydown', event => trapFoodCaptureFocus(event, $('#food-review-modal')));
    $('#confirm-food-review').addEventListener('click', submitReview);
    $('#review-queue-button').addEventListener('click', addReviewToMealDraft);
    $('#review-meal-draft').addEventListener('click', showMealDraftReview);
    $('#meal-draft-submit').addEventListener('click', submitMealDraft);
    $('#meal-draft-back').addEventListener('click', returnMealDraftFinder);
    $('#meal-draft-refresh').addEventListener('click', showMealDraftReview);
    $('#meal-draft-discard').addEventListener('click', () => {
      if (mealDraft.busy || mealDraft.submitted) return;
      clearMealDraft(); returnMealDraftFinder();
    });
    $('#meal-draft-items').addEventListener('click', event => {
      const edit = event.target.closest('button[data-meal-edit]');
      const remove = event.target.closest('button[data-meal-remove]');
      if (edit) editMealDraftItem(Number(edit.dataset.mealEdit));
      if (remove) removeMealDraftItem(Number(remove.dataset.mealRemove));
    });
    ['#meal-draft-date','#meal-draft-meal'].forEach(selector => $(selector).addEventListener('change', () => {
      if (mealDraft.busy || mealDraft.submitted) return;
      mealDraft.date = $('#meal-draft-date').value;
      mealDraft.meal = $('#meal-draft-meal').value;
      invalidateMealDraftReview(); syncMealDraft();
      setMessage('#meal-draft-message', 'Destination changed. Review totals before logging.');
    }));
    window.addEventListener('online', syncMealDraft);
    window.addEventListener('offline', syncMealDraft);
    window.addEventListener('online', syncCatalogAdd);
    window.addEventListener('offline', syncCatalogAdd);
    $('#review-refresh-catalog').addEventListener('click', () => reviewCatalogAdd(true));
    ['#review-date','#review-meal','#review-notes-input'].forEach(selector => {
      ['input','change'].forEach(event => $(selector).addEventListener(event, () => { syncReviewCommitContext(); reviewCatalogAdd(); }));
    });
    $('#review-add-button').addEventListener('click', submitReview);
    $('#legacy-diary-new-intent').addEventListener('click', acknowledgeLegacyDiaryIntent);
    $('#review-edit-food').addEventListener('click', startFoodEdit);
    $('#review-cancel-edit').addEventListener('click', cancelFoodEdit);
    $('#review-save-edit').addEventListener('click', saveFoodEdit);
    ['#review-quantity', '#review-unit'].forEach(selector => $(selector).addEventListener('input', updateReviewTotals));
    $('#review-cnf-portion').addEventListener('change', applySelectedCnfPortion);
    ['#review-name-input', '#review-brand-input'].forEach(selector => $(selector).addEventListener('input', () => {
      $('#review-food-name').textContent = $('#review-name-input').value.trim() || 'New custom food';
      $('#review-food-brand').textContent = $('#review-brand-input').value.trim();
      syncReviewCommitContext();
    }));
    REVIEW_CUSTOM_MAP.forEach(([selector]) => $(selector).addEventListener('input', () => {
      if (reviewFromLabel) updateLabelTranscriptionUi();
      else updateReviewTotals();
    }));
    ['#review-salt-input', '#label-value-basis', '#label-energy-unit'].forEach(selector => {
      $(selector).addEventListener('input', updateLabelTranscriptionUi);
      $(selector).addEventListener('change', updateLabelTranscriptionUi);
    });
    $('#close-repeat-review').addEventListener('click', () => closeRepeatReview());
    $('#repeat-review-modal').addEventListener('click', event => { if (event.target.id === 'repeat-review-modal') closeRepeatReview(); });
    $('#confirm-repeat-review').addEventListener('click', confirmRepeatReview);
    $('#repeat-review-add').addEventListener('click', confirmRepeatReview);
    ['#repeat-review-meal', '#repeat-review-date'].forEach(selector => $(selector).addEventListener('change', updateRepeatTarget));
    document.addEventListener('keydown', event => {
      if (!$('#workout-delete-review').classList.contains('hidden')) {
        if (event.key === 'Escape' && !workoutCorrectionOperation) {
          event.preventDefault();
          closeWorkoutDeleteReview();
        } else {
          trapFoodCaptureFocus(event, $('#workout-delete-review'));
        }
        return;
      }
      if (!$('#nutrition-summary-delete-review').classList.contains('hidden')) {
        if (event.key === 'Escape' && !nutritionSummaryCorrectionOperation) {
          event.preventDefault();
          closeNutritionSummaryDeleteReview();
        } else {
          trapFoodCaptureFocus(event, $('#nutrition-summary-delete-review'));
        }
        return;
      }
      if (!$('#body-delete-review').classList.contains('hidden')) {
        handleBodyDeleteDialogKeydown(event);
        return;
      }
      if (!$('#repeat-review-modal').classList.contains('hidden')) {
        if (trapRepeatFocus(event)) return;
        if (event.key === 'Escape') { event.preventDefault(); closeRepeatReview(); }
        return;
      }
      if (event.key !== 'Escape') return;
      if (!$('#food-review-modal').classList.contains('hidden')) closeFoodReview();
      else if (!$('#food-finder-modal').classList.contains('hidden')) closeFoodFinder();
    });

    setDefaultDates();
    renderRecipeIngredients();
    $('#today-date').textContent = formatDateOnlyLocal(today, { weekday: 'long', day: 'numeric', month: 'short' });
    updateTodayActionLabels();
    $('#workout-date-label').textContent = formatDateOnlyLocal(today, { day: 'numeric', month: 'short', year: 'numeric' });
    setWorkoutActive(false, false);
    setInterval(updateElapsed, 1000);
    // >>> PWA_UPDATE_BLOCKERS
    // Everything a reload would destroy right now. Each entry names visible or
    // in-progress user work; an empty list means the app is safe to replace.
    function collectUpdateBlockers() {
      const blockers = [];
      // The authenticated shell always contains private transient state, including
      // programmatic builders and writes that cannot all be inferred from DOM input
      // events. Never auto-reload it; the user chooses the safe moment explicitly.
      if (document.body.classList.contains('signed-in')) blockers.push('session:signed-in');
      const dialogOpen = selector => {
        const element = $(selector);
        return !!element && !element.classList.contains('hidden');
      };
      if (dialogOpen('#food-finder-modal')) blockers.push('dialog:food-finder');
      if (dialogOpen('#food-review-modal')) blockers.push('dialog:food-review');
      if (dialogOpen('#readiness-sheet')) blockers.push('dialog:readiness');
      if (dialogOpen('#exercise-picker-modal')) blockers.push('dialog:exercise-picker');
      if (dialogOpen('#repeat-review-modal')) blockers.push('dialog:repeat-review');
      if (dialogOpen('#body-delete-review')) blockers.push('dialog:body-delete-review');
      if (dialogOpen('#workout-delete-review')) blockers.push('dialog:workout-delete-review');
      if (dialogOpen('#nutrition-summary-delete-review')) blockers.push('dialog:nutrition-summary-delete-review');
      // A local photo the user is still working on is unfinished input. It must
      // defer the update, not be silently destroyed by the update signal.
      if (localLabelMedia.state.phase !== 'idle') blockers.push('media:label-photo');
      if (localMealPhoto.state.phase !== 'idle') blockers.push('media:plate-photo');
      if (visionReviewSession.phase !== 'idle') blockers.push('media:vision-review');
      if (workoutActive) blockers.push('workout:active');
      if (currentWorkoutDraftIsResumable()) blockers.push('workout:draft');
      if (readinessDirty) blockers.push('form:readiness');
      if (coachingProfileDirty) blockers.push('form:coaching-profile');
      if (bodyMetricOperation) blockers.push(`operation:body-${bodyMetricOperation.state}`);
      if (bodyCorrectionOperation && ['submitted', 'uncertain'].includes(bodyCorrectionOperation.state)) blockers.push(`operation:body-correction-${bodyCorrectionOperation.state}`);
      if (bodyUndoState) blockers.push('operation:body-undo-active');
      if (workoutCorrectionOperation && ['submitted', 'uncertain'].includes(workoutCorrectionOperation.state)) blockers.push(`operation:workout-correction-${workoutCorrectionOperation.state}`);
      if (workoutUndoState) blockers.push('operation:workout-undo-active');
      if (nutritionSummaryCorrectionOperation && ['submitted', 'uncertain'].includes(nutritionSummaryCorrectionOperation.state)) blockers.push(`operation:nutrition-summary-correction-${nutritionSummaryCorrectionOperation.state}`);
      if (nutritionSummaryUndoState) blockers.push('operation:nutrition-summary-undo-active');
      if (savedMealOperation && ['submitted', 'uncertain'].includes(savedMealOperation.state)) blockers.push(`operation:saved-meal-${savedMealOperation.state}`);
      if (recipeLogOperation && ['submitted', 'uncertain'].includes(recipeLogOperation.state)) blockers.push(`operation:recipe-log-${recipeLogOperation.state}`);
      if (catalogAdd?.submitted) blockers.push(`operation:catalog-add-${catalogAdd.uncertain ? 'uncertain' : 'submitted'}`);
      dirtyForms.list().forEach(formId => blockers.push(`form:${formId}`));
      return blockers;
    }
    // <<< PWA_UPDATE_BLOCKERS
    // >>> PWA_UPDATE_UI
    // The "Update ready" affordance. It is announced politely and never takes
    // focus: an update landing mid-dialog or mid-set must not move the cursor.
    let updateReadyReturnFocus = null;
    function renderUpdateReady() {
      const banner = $('#update-ready');
      if (!banner) return;
      const detail = $('#update-ready-detail');
      if (detail) detail.textContent = UPDATE_READY_MESSAGE;
      banner.classList.toggle('hidden', !pwaUpdate.updateVisible);
    }
    // Local photo derivatives and vision session state are cleared when this
    // shell is actually being replaced — not when the update signal merely
    // arrives. Clearing on the signal would destroy a photo the user is still
    // working on while the page keeps running, which is the exact destruction
    // this slice exists to prevent. The privacy envelope is unchanged: `/api/*`
    // bypasses the service worker, so a controller change can never strand an
    // in-flight vision request, the media lives in this page rather than in the
    // worker, and pagehide (which fires before the reload navigates away) plus
    // logout still clear everything.
    function clearUpdateMedia() {
      clearVisionSession('SERVICE_WORKER_UPDATE');
      clearLocalLabelMedia('SERVICE_WORKER_UPDATE');
      clearLocalMealPhoto('SERVICE_WORKER_UPDATE');
    }
    function reloadForUpdate() {
      clearUpdateMedia();
      window.location.reload();
    }
    function readinessUpdateFocusTarget() {
      const discard = $('#discard-readiness-draft');
      return discard && !discard.disabled ? discard : $('#close-readiness');
    }
    function applyPendingUpdate() {
      // A stale day/auth draft is not allowed to block or survive an update.
      if (readinessDraft && !readinessDraftMatches()) eraseReadinessDraftState();
      // Reviewed body corrections retain their exact request body, optimistic
      // revision, fingerprint, and idempotency key only in this page. An
      // explicit update must preserve that ownership just like an automatic
      // controller change does.
      if (bodyCorrectionOperation && ['submitted', 'uncertain'].includes(bodyCorrectionOperation.state)) {
        renderUpdateReady();
        const uncertain = bodyCorrectionOperation.state === 'uncertain';
        const noun = bodyCorrectionOperation.action === 'restore' ? 'Undo' : 'delete';
        const copy = uncertain
          ? `Retry the unchanged body measurement ${noun}, or wait for it to resolve, before updating.`
          : `Wait for the body measurement ${noun} to resolve before updating.`;
        $('#update-ready-detail').textContent = copy;
        setMessage('#body-correction-status', copy, 'error');
        if (uncertain) {
          const retry = bodyCorrectionOperation.action === 'restore' ? $('#body-undo-retry') : $('#body-delete-retry');
          if (retry && !retry.disabled) requestAnimationFrame(() => retry.focus());
        }
        return 'blocked-body-correction';
      }
      if (bodyUndoState) {
        renderUpdateReady();
        const copy = 'Use Undo or wait for the 10-minute Undo window to expire before updating.';
        $('#update-ready-detail').textContent = copy;
        setMessage('#body-correction-status', copy, 'error');
        if (!$('#body-undo').hidden) requestAnimationFrame(() => $('#body-undo').focus());
        return 'blocked-body-undo';
      }
      // Reviewed workout corrections follow the same page-owned retry contract.
      if (workoutCorrectionOperation && ['submitted', 'uncertain'].includes(workoutCorrectionOperation.state)) {
        renderUpdateReady();
        const uncertain = workoutCorrectionOperation.state === 'uncertain';
        const restore = workoutCorrectionOperation.request.action === 'restore';
        const noun = restore ? 'Undo' : 'delete';
        const copy = uncertain
          ? `Retry the unchanged workout ${noun}, or wait for it to resolve, before updating.`
          : `Wait for the workout ${noun} to resolve before updating.`;
        $('#update-ready-detail').textContent = copy;
        setMessage(restore ? '#workout-correction-status' : '#workout-delete-review-message', copy, 'error');
        if (uncertain) {
          const retry = $(restore ? '#workout-undo-retry' : '#workout-delete-retry');
          if (retry && !retry.disabled) focusVisibleWorkoutTarget(retry);
        }
        return 'blocked-workout-correction';
      }
      if (workoutUndoState) {
        renderUpdateReady();
        const copy = 'Use workout Undo or wait for the 10-minute Undo window to expire before updating.';
        $('#update-ready-detail').textContent = copy;
        setMessage('#workout-correction-status', copy, 'error');
        if (!$('#workout-undo').hidden) focusVisibleWorkoutTarget($('#workout-undo'));
        return 'blocked-workout-undo';
      }
      // Reviewed summary corrections follow the same page-owned retry contract.
      if (nutritionSummaryCorrectionOperation && ['submitted', 'uncertain'].includes(nutritionSummaryCorrectionOperation.state)) {
        renderUpdateReady();
        const uncertain = nutritionSummaryCorrectionOperation.state === 'uncertain';
        const restore = nutritionSummaryCorrectionOperation.request.action === 'restore';
        const noun = restore ? 'Undo' : 'delete';
        const copy = uncertain
          ? `Retry the unchanged summary ${noun}, or wait for it to resolve, before updating.`
          : `Wait for the summary ${noun} to resolve before updating.`;
        $('#update-ready-detail').textContent = copy;
        setMessage(restore ? '#nutrition-summary-correction-status' : '#nutrition-summary-delete-review-message', copy, 'error');
        if (uncertain) {
          const retry = $(restore ? '#nutrition-summary-undo-retry' : '#nutrition-summary-delete-retry');
          if (retry && !retry.disabled) focusVisibleNutritionSummaryTarget(retry);
        }
        return 'blocked-nutrition-summary-correction';
      }
      if (nutritionSummaryUndoState) {
        renderUpdateReady();
        const copy = 'Use summary Undo or wait for the 10-minute Undo window to expire before updating.';
        $('#update-ready-detail').textContent = copy;
        setMessage('#nutrition-summary-correction-status', copy, 'error');
        if (!$('#nutrition-summary-undo').hidden) focusVisibleNutritionSummaryTarget($('#nutrition-summary-undo'));
        return 'blocked-nutrition-summary-undo';
      }
      // A Catalog Add retry is safe only while this page retains the frozen
      // URL, body, and idempotency key. Even an explicit update must not erase
      // that operation before its outcome is reconciled.
      if (catalogAdd?.submitted) {
        renderUpdateReady();
        const copy = catalogAdd.uncertain
          ? 'Retry the unchanged Catalog Add, or wait for it to resolve, before updating.'
          : 'Wait for the Catalog Add to resolve before updating.';
        $('#update-ready-detail').textContent = copy;
        setMessage('#review-message', copy, 'error');
        if (catalogAdd.uncertain && !CATALOG_ADD_PRIMARY.disabled) {
          requestAnimationFrame(() => CATALOG_ADD_PRIMARY.focus());
        }
        return 'blocked-catalog-add';
      }
      // A dirty readiness draft exists only in this page. Unlike other blockers,
      // an explicit reload cannot safely be honored because it would destroy the
      // exact answers and retry identity the user has not saved yet.
      if (readinessDirty || (readinessDraft && readinessDraft.dirty)) {
        renderUpdateReady();
        const copy = 'Save your unsaved readiness check-in before updating. To discard it instead, open the check-in and discard the unsaved changes. It is kept only while this app remains open.';
        if ($('#readiness-sheet').classList.contains('hidden') && readinessDraftMatches()) {
          // Restore modal focus to the element that owned focus before the update
          // banner appeared, never to the banner control that will be hidden by Later.
          readinessOpener = updateReadyReturnFocus || document.activeElement;
          restoreReadinessForm(readinessDraft);
          $('#readiness-sheet').classList.remove('hidden');
        }
        $('#update-ready-detail').textContent = copy;
        setMessage('#readiness-message', copy, 'error');
        requestAnimationFrame(() => readinessUpdateFocusTarget()?.focus());
        return 'blocked-readiness';
      }
      if (pwaUpdate.applyNow() !== 'reload') return 'ignore';
      renderUpdateReady();
      reloadForUpdate();
      return 'reload';
    }
    function dismissPendingUpdate() {
      if (pwaUpdate.dismiss() !== 'dismissed') return;
      renderUpdateReady();
      // Never strand the keyboard on a control that has just been hidden or
      // return it behind an open modal. A blocked readiness update opens the
      // retained draft, so Later keeps focus on its explicit discard decision.
      let target = updateReadyReturnFocus;
      updateReadyReturnFocus = null;
      const readinessSheet = $('#readiness-sheet');
      if (readinessSheet && !readinessSheet.classList.contains('hidden')
          && (readinessDirty || readinessDraft?.dirty)) {
        target = readinessUpdateFocusTarget();
      }
      if (target && target.isConnected && typeof target.focus === 'function') target.focus();
    }
    function bridgeUpdateReadyFocus(event) {
      if (event.key !== 'Tab' || !pwaUpdate.updateVisible) return;
      const dialog = ['#food-finder-modal', '#food-review-modal', '#readiness-sheet', '#exercise-picker-modal', '#repeat-review-modal', '#body-delete-review', '#workout-delete-review', '#nutrition-summary-delete-review']
        .map(selector => $(selector))
        .find(element => element && !element.classList.contains('hidden'));
      if (!dialog) return;
      const selector = 'button:not([disabled]), select:not([disabled]), input:not([disabled]):not([type="hidden"]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
      const modalFocusable = [...dialog.querySelectorAll(selector)]
        .filter(element => !element.closest('.hidden') && !element.closest('[inert]'));
      const apply = $('#update-ready-apply');
      const later = $('#update-ready-later');
      if (!modalFocusable.length || !apply || !later) return;
      const first = modalFocusable[0];
      const last = modalFocusable[modalFocusable.length - 1];
      let target = null;
      if (event.shiftKey && document.activeElement === first) target = later;
      else if (!event.shiftKey && document.activeElement === last) target = apply;
      else if (event.shiftKey && document.activeElement === apply) target = last;
      else if (!event.shiftKey && document.activeElement === later) target = first;
      if (!target) return;
      event.preventDefault();
      event.stopPropagation();
      target.focus();
    }
    function handleServiceWorkerUpdate() {
      // Decide first, destroy nothing until the shell is genuinely replaced.
      // `reloadForUpdate()` owns the media teardown for both the immediate and
      // the explicitly-chosen reload; a deferred update leaves this page — and
      // whatever the user is part-way through — completely intact.
      const decision = pwaUpdate.noteUpdateReady(collectUpdateBlockers());
      if (decision === 'reload') reloadForUpdate();
      else if (decision === 'defer') {
        updateReadyReturnFocus = document.activeElement;
        renderUpdateReady();
      }
      return decision;
    }
    // <<< PWA_UPDATE_UI
    document.addEventListener('keydown', bridgeUpdateReadyFocus, true);
    $('#update-ready-apply').addEventListener('click', applyPendingUpdate);
    $('#update-ready-later').addEventListener('click', dismissPendingUpdate);
    // Any typing inside the private app marks its form unsaved until its save is
    // acknowledged or it is reset. Capture phase, so a handler that stops propagation
    // cannot hide unsaved input from the update decision. Readiness and coaching
    // profile already have stricter revision-aware dirty flags. Ids only, no values.
    const formsWithDedicatedDirtyState = new Set(['readiness-form', 'coaching-profile-form']);
    appCard.addEventListener('input', event => {
      const form = event.target && event.target.closest ? event.target.closest('form') : null;
      if (form && !formsWithDedicatedDirtyState.has(form.id)) dirtyForms.note(form.id);
    }, true);
    appCard.addEventListener('change', event => {
      const form = event.target && event.target.closest ? event.target.closest('form') : null;
      if (form && !formsWithDedicatedDirtyState.has(form.id)) dirtyForms.note(form.id);
    }, true);
    // Deliberately NOT cleared on `submit`. Submitting only means the request
    // left; it does not mean the save succeeded. A 409, a validation error, or
    // a dropped connection all leave the user's input sitting in the form, so
    // treating submit as "clean" would let a deployment reload over work that
    // was never persisted. A successful mutation handler may clear its own form;
    // explicit reset and signing out are the other clean transitions.
    appCard.addEventListener('reset', event => {
      const formId = event.target && event.target.id;
      dirtyForms.clear(formId);
      if (formId === 'body-form') {
        bodyMetricFeedbackGeneration += 1;
        editingBodyMetricId = null;
      }
      if (formId === 'workout-form') editingWorkoutId = null;
    }, true);
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.addEventListener('controllerchange', handleServiceWorkerUpdate);
      window.addEventListener('load', () => {
        navigator.serviceWorker.register('/service-worker.js', { scope: '/' })
          .then(async () => {
            const registrations = await navigator.serviceWorker.getRegistrations();
            await Promise.all(registrations
              .filter(registration => new URL(registration.scope).pathname === '/static/')
              .map(registration => registration.unregister()));
          })
          .catch(() => null);
      });
    }
    initConnectivityBanner();
    // >>> WORKOUT_APP_LIFECYCLE
    function handleAppVisibilityChange() {
      // iOS can restore a PWA against the native keyboard geometry from the app
      // used while Health OS was backgrounded. Never carry a focused field or
      // fixed custom-keypad layer across that boundary; values/drafts stay intact.
      dismissWorkoutKeypad();
      if (document.visibilityState === 'visible') {
        if (!logoutPending && !$('#app-card').classList.contains('hidden')) updateTodayActionLabels();
        loadReadiness(authViewGeneration);
        refreshCoachNoteForVisibleToday();
        refreshTodayPlanForVisibleToday();
        const trendsPanel = $('#trends-panel');
        if (trendsPanel && !trendsPanel.classList.contains('hidden')) {
          loadCurrentSplitAudit(authViewGeneration);
          loadFourWeekTrainingProposal(authViewGeneration);
        }
      }
    }
    document.addEventListener('visibilitychange', handleAppVisibilityChange);
    window.addEventListener('pagehide', dismissWorkoutKeypad);
    window.addEventListener('pagehide', handleLabelPageHide);
    window.addEventListener('pagehide', () => clearLocalMealPhoto('PAGEHIDE'));
    window.addEventListener('pagehide', () => {
      if (typeof clearVisionSession === 'function') clearVisionSession('PAGEHIDE');
    });
    // Readiness is deliberately page-memory-only. Explicitly erase the private
    // snapshot and its DOM values as this page is torn down rather than relying
    // on later GC (including when a browser considers the page for BFCache).
    window.addEventListener('pagehide', clearReadiness);
    window.addEventListener('pagehide', () => clearBodyCorrection({ authTeardown: true }));
    window.addEventListener('pagehide', () => clearWorkoutCorrection({ authTeardown: true }));
    window.addEventListener('pagehide', () => clearNutritionSummaryCorrection({ authTeardown: true }));
    window.addEventListener('pageshow', dismissWorkoutKeypad);
    // <<< WORKOUT_APP_LIFECYCLE
    loadStatus().catch(err => showLogin('Could not load session. Please sign in.'));
