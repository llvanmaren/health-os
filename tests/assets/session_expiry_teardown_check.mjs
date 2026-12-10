// Drives the SHIPPED api()/expireSession()/showApp() source out of
// app/static/index.html against a synthetic DOM and proves the teardown a 401
// must perform (Task 5):
//
//   * the in-memory CSRF token is gone before anything else happens;
//   * local photo derivatives and the vision session are cleared;
//   * authenticated content is concealed synchronously, in the same task as the
//     401 — no private panel may flash while an async teardown settles;
//   * the login surface carries useful, non-sensitive copy;
//   * a late private payload from a request issued before the expiry is thrown
//     away instead of returned to a renderer;
//   * repeated parallel 401s tear down exactly once;
//   * a 401 from sign-in / change-password never tears down a live session.
//
// Run: node tests/assets/session_expiry_teardown_check.mjs
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

function between(start, end) {
  const from = html.indexOf(start);
  assert.notEqual(from, -1, `missing source anchor: ${start}`);
  const to = html.indexOf(end, from);
  assert.notEqual(to, -1, `missing source anchor: ${end}`);
  return html.slice(from, to);
}

function marked(name) {
  const match = html.match(new RegExp(`// >>> ${name}\\n([\\s\\S]*?)// <<< ${name}`));
  assert.ok(match, `${name} marker block not found in index.html`);
  return match[1];
}

// --- synthetic shell -------------------------------------------------------
const events = [];
const bodyClasses = new Set(['signed-in']);
const loginErrorEl = { textContent: 'x' };
const appCardEl = { classes: new Set(['app-stack']), classList: null };
const loginCardEl = { classes: new Set(['hidden']), classList: null };
function classListFor(el) {
  return {
    add: (...names) => names.forEach(name => el.classes.add(name)),
    remove: (...names) => names.forEach(name => el.classes.delete(name)),
    contains: name => el.classes.has(name),
    toggle: (name, on) => (on ? el.classes.add(name) : el.classes.delete(name)),
  };
}
appCardEl.classList = classListFor(appCardEl);
loginCardEl.classList = classListFor(loginCardEl);
appCardEl.querySelectorAll = () => [];
appCardEl.setAttribute = () => {};
appCardEl.removeAttribute = () => {};

const stubElement = () => {
  const el = { classes: new Set(['hidden']), value: '', textContent: '', disabled: false };
  el.classList = classListFor(el);
  el.replaceChildren = () => {};
  el.querySelectorAll = () => [];
  el.focus = () => {};
  el.setAttribute = () => {};
  el.removeAttribute = () => {};
  el.hasAttribute = () => false;
  return el;
};
const elements = new Map();
// Routing has real observable panels/buttons; expiry begins signed in and visible.
const panels = ['overview-panel', 'nutrition-panel'].map(id => ({ ...stubElement(), id }));
const buttons = panels.map(panel => {
  const button = stubElement();
  button.dataset = { target: panel.id };
  button.attributes = new Map();
  button.setAttribute = (name, value) => button.attributes.set(name, value);
  button.removeAttribute = name => button.attributes.delete(name);
  return button;
});
panels[1].classList.remove('hidden');
buttons[1].classList.add('active');
buttons[1].setAttribute('aria-current', 'page');
const $ = selector => {
  if (!elements.has(selector)) elements.set(selector, stubElement());
  return elements.get(selector);
};

const noop = name => (...args) => { events.push(`${name}:${args[0] ?? ''}`); };
const context = vm.createContext({
  updatePageHeader: () => {},
  console, Promise, Error, JSON, String, Object, Array, encodeURIComponent,
  document: {
    body: { classList: classListFor({ classes: bodyClasses }) },
    querySelector: () => null,
    querySelectorAll: selector => selector === '.tab-panel' ? panels : selector === '.tab-button' ? buttons : [],
  },
  $,
  setSelectedDiaryDate: value => { $('#nutrition-date').value = value == null ? '' : String(value); },
  appCard: appCardEl,
  loginCard: loginCardEl,
  loginError: loginErrorEl,
  passwordInput: { value: 'synthetic-secret' },
  signedInAs: { textContent: '' },
  localDateYmd: () => '2026-09-09',
  logoutPending: false,
  csrfToken: 'live-csrf-token',
  authViewGeneration: 3,
  bodyMetricOperation: { state: 'uncertain' },
  bodyMetricOperationSequence: 0,
  appHydrationRecoveryTimer: null,
  nutritionHydrationRecoveryTimer: null,
  appHydrationRetryFocusPending: false,
  nutritionHydrationRetryFocusPending: false,
  coachingRequestId: 0, planRequestId: 0, statusRequestId: 0, coachingProfileRequestId: 0,
  weeklyEligibilityRequestId: 0, todayWeeklyStripRequestId: 0, readinessRequestId: 0,
  nutritionDiaryRequestId: 0, savedMealsRequestId: 0, recipesRequestId: 0,
  nutritionInitialHydrationComplete: false, nutritionInitialHydrationRequestId: 0,
  pantryRequestId: 0, goalsRequestId: 0, workoutTemplatesRequestId: 0, workoutTabRequestId: 0,
  workoutTemplates: ['stale-private-template'],
  barcodeLookupGuard: { invalidate: noop('guard-barcode') },
  labelPhotoSelectionGuard: { invalidate: noop('guard-label') },
  mealPhotoSelectionGuard: { invalidate: noop('guard-plate') },
  // Real shell: a `const` initialised near the top of the script, long before
  // any showLogin() call. Stubbed here so the teardown order can be observed.
  dirtyForms: { clearAll: () => events.push('dirtyForms:clearAll') },
  invalidateLoginAttempt: noop('invalidateLoginAttempt'),
  // S16: a food-add receipt now lives in the shell, outside every panel, so
  // a session teardown has to clear it rather than leave one session's
  // "Added ..." line standing over the login card.
  setShellStatus: () => events.push('setShellStatus:cleared'),
  clearVisionSession: reason => events.push(`clearVisionSession:${reason}`),
  clearLocalLabelMedia: reason => events.push(`clearLocalLabelMedia:${reason}`),
  clearLocalMealPhoto: reason => events.push(`clearLocalMealPhoto:${reason}`),
  hideCoachNote: noop('hideCoachNote'), hideTodayPlan: noop('hideTodayPlan'),
  clearNowCard: noop('clearNowCard'), clearCoachingProfile: noop('clearCoachingProfile'),
  clearCurrentSplitAudit: noop('clearCurrentSplitAudit'),
  clearFourWeekTrainingProposal: noop('clearFourWeekTrainingProposal'),
  clearWeeklyReview: noop('clearWeeklyReview'), clearWeeklyEligibility: noop('clearWeeklyEligibility'),
  clearWeeklyRecommendation: noop('clearWeeklyRecommendation'),
  clearRecommendationFollowthrough: noop('clearRecommendationFollowthrough'),
  clearTodayWeeklyStrip: noop('clearTodayWeeklyStrip'), clearReadiness: noop('clearReadiness'),
  // S18: the logged night and its sheet leave with the rest of the session.
  clearSleep: noop('clearSleep'),
  // S18B: so does the weigh-in sheet, including the last weight it prefills.
  clearWeightSheet: noop('clearWeightSheet'),
  clearSuggestedTargets: noop('clearSuggestedTargets'), clearHistory: noop('clearHistory'),
  clearTabState: noop('clearTabState'),
  renderNutritionDiary: diary => events.push(`renderNutritionDiary:${JSON.stringify(diary)}`),
  renderGoals: noop('renderGoals'), renderTemplateChips: noop('renderTemplateChips'),
  resetWorkoutTemplateLoadingGate: noop('resetWorkoutTemplateLoadingGate'),
  stopScanner: noop('stopScanner'),
  clearFoodCaptureBackgroundInert: noop('clearFoodCaptureBackgroundInert'),
  foodCaptureFocus: { closeFinder: noop('closeFinder'), closeReview: noop('closeReview') },
  // Unrelated Today callbacks only: real switchTab owns the routing assertions.
  updateTodayActionLabels: noop('updateTodayActionLabels'),
  refreshCoachNoteForVisibleToday: noop('refreshCoachNoteForVisibleToday'),
  refreshTodayPlanForVisibleToday: noop('refreshTodayPlanForVisibleToday'),
  // S19: the daily checklist is its own read inside the Today tab load. It is
  // awaited by the caller, so the stub answers with a settled promise.
  loadChecklist: (...args) => { noop('loadChecklist')(...args); return Promise.resolve(); },
});
context.window = context;

// Load only the session-critical shipped source.
vm.runInContext(between('    function clearTodayShowcase(', '    async function loadTodayRecentMeals('), context);
$('.today-nutrition-visual').textContent = 'Synthetic private nutrition';
$('.today-recent-meals').textContent = 'Synthetic private meals';
vm.runInContext(marked('SESSION_EXPIRY'), context);
vm.runInContext('const sessionExpiry = new SessionExpiryPolicy();', context);
// The request implementation now ships in shared-primitives.js; app.js keeps
// the `api` declaration and injects its own auth state and 401 teardown. Both
// halves are loaded from source so this harness still drives the real path.
vm.runInContext(marked('SHARED_API_CLIENT'), context);
context.weightExplorer = { clear() {}, load() {} }; // Unrelated chart seam; real integration separately exercised.
context.rememberedActiveTab = () => null; // Nothing remembered: this context is a fresh session.
context.rememberActiveTab = () => {}; // Tab persistence lives outside the extracted region.
// Explicit synthetic extraction dependency, not a native API response.
const trendsLifecycle = { loads: 0, clears: 0 };
context.trendsExploration = { load() { trendsLifecycle.loads++; }, clear() { trendsLifecycle.clears++; } };
vm.runInContext(between('    // Central 401 reaction.', '    // >>> WEIGHT_EXPLORER_INTEGRATION'), context);
vm.runInContext(marked('API_CLIENT'), context);
// Shipped factory AND initializer execute before bootstrap/session entry.
vm.runInContext(between('    function createNutritionDisclosureState()', '    let nutritionNextRenderContext'), context);
vm.runInContext(marked('SETTINGS_VIEWS'), context);
vm.runInContext(between('    function switchTab(', '    // >>> SOFTWARE_KEYBOARD_NAV'), context);
vm.runInContext([
  'this.sessionExpiry = sessionExpiry;',
  'this.SESSION_EXPIRED_MESSAGE = SESSION_EXPIRED_MESSAGE;',
  'this.state = () => ({ csrfToken, authViewGeneration, pantryRequestId, bodyMetricOperation });',
  'this.disclosure = nutritionDisclosureState;',
].join('\n'), context);

const disclosureOwner = ['2026-09-09', 1, 3];
context.disclosure.transition(...disclosureOwner);
context.disclosure.remember({ open: ['meal:Lunch'], focus: 'private-focus' });
assert.equal(JSON.stringify(context.disclosure.restore(...disclosureOwner)),
  JSON.stringify({ open: ['meal:Lunch'], focus: 'private-focus' }), 'seed real nonempty private disclosure');
// Observe the real unauthorized hook AFTER its synchronous teardown, not an
// alternate expiry implementation; all privacy/protocol code stays shipped.
context.assertSynchronousExpiry = () => {
  assert.equal(appCardEl.classList.contains('hidden'), true, 'conceal before unauthorized hook returns');
  assert.equal(loginCardEl.classList.contains('hidden'), false, 'show login before hook returns');
  assert.equal(bodyClasses.has('signed-in'), false, 'drop signed-in state before hook returns');
  assert.equal(context.state().csrfToken, null, 'drop CSRF before hook returns');
  assert.equal($('.today-nutrition-visual').textContent, '', 'clear Today nutrition synchronously');
  assert.equal($('.today-recent-meals').textContent, '', 'clear Today meals synchronously');
  assert.equal(JSON.stringify(context.disclosure.restore(...disclosureOwner)),
    JSON.stringify({ open: [], focus: null }), 'clear disclosure open/focus before hook returns');
  assert.equal(context.disclosure.transition(...disclosureOwner), null, 'reset owner, not just remembered values');
  context.disclosure.reset();
};
vm.runInContext('const shippedExpireSession = expireSession; expireSession = path => { const result = shippedExpireSession(path); if (result) assertSynchronousExpiry(); return result; };', context);

// --- request plumbing ------------------------------------------------------
let nextResponse = null;
const pending = [];
context.fetch = async (path) => {
  const settle = nextResponse;
  nextResponse = null;
  if (settle && settle.defer) {
    return new Promise(resolve => pending.push({ path, resolve }));
  }
  return settle;
};
const jsonResponse = (status, body) => ({ status, ok: status >= 200 && status < 300, json: async () => body });

let checks = 0;

// 1) A private 401 tears the session down synchronously and completely.
events.length = 0;
{
  nextResponse = jsonResponse(401, { detail: 'Authentication required' });
  let rejection = null;
  const call = context.api('/api/status?date=2026-09-02').catch(error => { rejection = error; });
  await call;

  const state = context.state();
  assert.equal(state.csrfToken, null, 'the CSRF token must be dropped on a 401');
  assert.equal(state.bodyMetricOperation, null, 'private retry state must be dropped on a 401');
  assert.equal(appCardEl.classList.contains('hidden'), true, 'authenticated content must be concealed');
  assert.equal(loginCardEl.classList.contains('hidden'), false, 'the login surface must be shown');
  assert.equal(bodyClasses.has('signed-in'), false, 'the signed-in body state must be dropped');
  assert.ok(state.authViewGeneration > 3, 'the auth view generation must advance so stale renders are rejected');
  assert.ok(state.pantryRequestId > 0, 'the pantry request generation must advance so stale inventory cannot render');
  assert.ok(events.includes('clearVisionSession:SESSION_END'), 'the vision session must be cleared');
  assert.ok(events.includes('dirtyForms:clearAll'),
    'the next session must not inherit the previous one’s unsaved-input record');
  assert.ok(events.includes('clearLocalLabelMedia:LOGOUT'), 'local label media must be cleared');
  // S18: the night on the rail is the owner's health data and leaves with the
  // session, like the check-in beside it.
  assert.ok(events.includes('clearSleep:'), 'the logged night must be cleared');
  // S18B: the prefilled last weigh-in is the owner's measurement and must not
  // be sitting in the next session's sheet.
  assert.ok(events.includes('clearWeightSheet:'), 'the weigh-in sheet must be cleared');
  assert.ok(events.includes('setShellStatus:cleared'),
    'the shell receipt region must not survive the session that wrote it');
  assert.ok(events.includes('clearLocalMealPhoto:LOGOUT'), 'the local plate photo must be cleared');
  assert.ok(events.includes('clearHistory:'), 'rendered private history must be cleared');
  assert.ok(events.includes('renderNutritionDiary:{"meals":{},"totals":{}}'), 'the diary must be emptied, not left on screen');
  assert.equal(context.workoutTemplates.length, 0, 'private template names must not survive expiry');
  assert.ok(rejection instanceof Error, 'the caller must still see a failure');
  assert.equal(rejection.staleSession, true, 'the failure must be flagged as a session change, not a data error');
  const lowered = String(rejection.message).toLowerCase();
  for (const leak of ['token', 'csrf', 'cookie', '401']) {
    assert.ok(!lowered.includes(leak), `the thrown message must not mention ${leak}`);
  }
  assert.equal(loginErrorEl.textContent, context.SESSION_EXPIRED_MESSAGE,
    'the login surface must carry the session-expiry explanation');
  assert.ok(/sign in/i.test(loginErrorEl.textContent), 'the login surface must say what to do next');
  checks += 1;
}

// 2) Repeated parallel 401s must not tear down again (no generation churn,
//    no repeated announcement).
events.length = 0;
{
  const generationAfterFirst = context.state().authViewGeneration;
  nextResponse = jsonResponse(401, { detail: 'Authentication required' });
  await context.api('/api/goals').catch(() => null);
  nextResponse = jsonResponse(401, { detail: 'Authentication required' });
  await context.api('/api/nutrition/2026-09-02').catch(() => null);
  assert.equal(context.state().authViewGeneration, generationAfterFirst,
    'parallel 401s must collapse into the single teardown that already happened');
  checks += 1;
}

// 3) A private read issued BEFORE the expiry must not resolve into the app.
events.length = 0;
{
  context.sessionExpiry.restore();
  context.csrfToken = 'fresh-csrf-token';
  bodyClasses.add('signed-in');
  appCardEl.classList.remove('hidden');

  nextResponse = { defer: true };
  let leaked = null;
  let rejected = null;
  const inFlight = context.api('/api/nutrition/2026-09-02')
    .then(value => { leaked = value; })
    .catch(error => { rejected = error; });

  // The session expires while that read is still open.
  nextResponse = jsonResponse(401, { detail: 'Authentication required' });
  await context.api('/api/status').catch(() => null);

  // Now the old read comes back with private content.
  pending.shift().resolve(jsonResponse(200, { meals: { Lunch: [{ name: 'private food' }] } }));
  await inFlight;

  assert.equal(leaked, null, 'a private payload from the expired session must never be returned');
  assert.ok(rejected && rejected.staleSession === true, 'the stale read must be rejected as a session change');
  assert.equal(appCardEl.classList.contains('hidden'), true, 'late private response cannot reopen app');
  assert.equal(loginCardEl.classList.contains('hidden'), false, 'late private response cannot conceal login');
  assert.equal(bodyClasses.has('signed-in'), false, 'late private response cannot restore signed-in state');
  checks += 1;
}

// 4) A 401 from sign-in or change-password must leave a live session intact.
events.length = 0;
{
  context.sessionExpiry.restore();
  context.csrfToken = 'still-valid';
  bodyClasses.add('signed-in');
  appCardEl.classList.remove('hidden');
  loginCardEl.classList.add('hidden');

  for (const path of ['/api/auth/login', '/api/auth/change-password']) {
    nextResponse = jsonResponse(401, { detail: 'Invalid username or password' });
    let error = null;
    await context.api(path, { method: 'POST', body: '{}' }).catch(err => { error = err; });
    assert.equal(context.csrfToken, 'still-valid', `${path} must not drop the live CSRF token`);
    assert.equal(appCardEl.classList.contains('hidden'), false, `${path} must not conceal the app`);
    assert.equal(context.sessionExpiry.isExpired(), false, `${path} must not expire the session`);
    assert.ok(error && error.staleSession !== true, `${path} must surface the ordinary credential error`);
    assert.equal(error.status, 401);
  }
  checks += 1;
}

// 5) Non-401 failures leave the authenticated view completely alone.
events.length = 0;
{
  for (const status of [403, 404, 409, 500]) {
    nextResponse = jsonResponse(status, { detail: 'nope' });
    let error = null;
    await context.api('/api/status').catch(err => { error = err; });
    assert.equal(error.status, status);
    assert.equal(context.csrfToken, 'still-valid', `${status} must not clear the CSRF token`);
    assert.equal(appCardEl.classList.contains('hidden'), false, `${status} must not conceal the app`);
  }
  checks += 1;
}

// Initialization alone does not cover expiry/relogin: exercise the real reset.
appCardEl.querySelectorAll = selector => selector === 'input, textarea, select' ? [$('#nutrition-date')] : [];
$('#nutrition-date').value = '2026-09-08';
$('#nutrition-diary-heading').textContent = 'Food diary · 2026-09-08';
context.showLogin();
assert.equal($('#nutrition-diary-heading').textContent, 'Food diary', 'expiry clears the private diary date heading');
assert.equal($('#nutrition-date').value, '', 'private date is cleared on expiry');
context.showApp('synthetic');
assert.equal(panels[0].classList.contains('hidden'), false, 'fresh relogin selects Today');
assert.equal(panels[1].classList.contains('hidden'), true, 'fresh relogin conceals prior Nutrition panel');
assert.equal(buttons[0].classList.contains('active'), true);
assert.equal(buttons[0].attributes.get('aria-current'), 'page');
assert.equal(buttons[1].classList.contains('active'), false);
assert.equal(buttons[1].attributes.has('aria-current'), false);
const todayCallbacks = ['updateTodayActionLabels:', 'refreshCoachNoteForVisibleToday:',
  'refreshTodayPlanForVisibleToday:', 'loadChecklist:'];
assert.deepEqual(events.filter(event => todayCallbacks.includes(event)), todayCallbacks,
  'real Today routing calls exactly the four unrelated callbacks');
assert.equal($('#nutrition-date').value, '2026-09-09', 'relogin restores a visible current date');
// Deliberately select another tab without invoking unrelated Nutrition loaders.
panels[0].classList.add('hidden'); panels[1].classList.remove('hidden');
buttons[0].classList.remove('active'); buttons[0].removeAttribute('aria-current');
buttons[1].classList.add('active'); buttons[1].setAttribute('aria-current', 'page');
$('#nutrition-date').value = '2026-01-01';
context.localDateYmd = () => '2026-09-10';
context.showApp('synthetic');
assert.equal($('#nutrition-date').value, '2026-01-01', 'midnight refresh preserves explicit historical selection');
assert.equal(panels[1].classList.contains('hidden'), false, 'visible refresh preserves selected tab');
assert.equal(panels[0].classList.contains('hidden'), true);
assert.equal(buttons[1].attributes.get('aria-current'), 'page');
assert.equal(buttons[0].attributes.has('aria-current'), false);
assert.deepEqual(events.filter(event => todayCallbacks.includes(event)), todayCallbacks,
  'visible refresh must not route to Today or repeat Today callbacks');
checks += 1;
console.log(`session expiry teardown: ${checks} scenario groups passed`);

assert.ok(trendsLifecycle.clears > 0, "shipped lifecycle clears the explicit Trends dependency");
