import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

// Extracts the exact shipped Today Plan CTA blocks (issue #65): the label
// map + markup renderer, the three route handlers, the explicit allowlisted
// action-id -> handler map, the logout/stale-generation guard, and the
// delegated click listener wired on #today-now and #today-plan. Proves the real
// code, not a reimplementation.
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const markupBlock = html.split('// >>> PLAN_ACTION_CTA_MARKUP', 2)[1].split('// <<< PLAN_ACTION_CTA_MARKUP', 1)[0];
const resetStart = html.indexOf('function resetBodyMetricForm(');
const resetBlock = html.slice(resetStart, html.indexOf('\n    }', resetStart) + 6);
const block = resetBlock + '\n' + html.split('// >>> PLAN_ACTION_CTAS', 2)[1].split('// <<< PLAN_ACTION_CTAS', 1)[0];

class FakeClassList {
  constructor(hidden = true) { this.values = new Set(hidden ? ['hidden'] : []); }
  add(v) { this.values.add(v); }
  remove(v) { this.values.delete(v); }
  contains(v) { return this.values.has(v); }
}
function fakeElement({ hidden = true, value } = {}) {
  const listeners = {};
  return {
    classList: new FakeClassList(hidden),
    attrs: new Set(hidden ? ['hidden'] : []),
    focused: false,
    value,
    setAttribute(name) { this.attrs.add(name); },
    removeAttribute(name) { this.attrs.delete(name); },
    hasAttribute(name) { return this.attrs.has(name); },
    addEventListener(type, handler) { (listeners[type] ||= []).push(handler); },
    _fire(type, event) { (listeners[type] || []).forEach(h => h(event)); },
    focus() { this.focused = true; },
  };
}
function fakeTextElement() {
  return { textContent: '', innerHTML: '' };
}
function fakeCtaButton(actionId) {
  return {
    dataset: { planAction: actionId },
    closest(selector) { return selector === '[data-plan-action]' ? this : null; },
  };
}
function fakeFallbackButton() {
  return {
    dataset: { nowFallback: 'readiness' },
    closest(selector) {
      if (selector === '[data-plan-action]') return null;
      return selector === '[data-now-fallback]' ? this : null;
    },
  };
}
function fakeMissTarget() {
  return { closest() { return null; } };
}

// --- Adversarial action ids: Object.prototype members must never resolve --
const ADVERSARIAL_IDS = ['constructor', 'toString', '__proto__', 'hasOwnProperty', 'valueOf'];

function freshContext(overrides = {}) {
  const calls = {
    updateTodayActionLabels: 0,
    setValue: [],
    setNumberValue: [],
    setMessage: [],
    openFoodFinder: [],
    switchTab: [],
    openBodyMetricEntry: 0,
    focusWorkoutEntryPoint: 0,
    api: [],
    openReadinessSheet: [],
  };
  const planEl = fakeElement({ hidden: false });
  const nowEl = fakeElement({ hidden: false });
  const nowCtaEl = fakeTextElement();
  const appCard = fakeElement({ hidden: false });
  const overviewPanel = fakeElement({ hidden: false });
  const weightKgEl = fakeElement({ hidden: false, value: '' });
  const bodyFatEl = fakeElement({ hidden: false, value: '' });
  const waistEl = fakeElement({ hidden: false, value: '' });
  const bodyNotesEl = fakeElement({ hidden: false, value: '' });
  const bodyDateEl = fakeElement({ hidden: false, value: '' });
  const bodyMessageEl = fakeElement({ hidden: false });
  bodyMessageEl.textContent = '';
  bodyMessageEl.className = 'message ok';
  const workoutsPanelEl = fakeElement({ hidden: false });
  const workoutsTabButtonEl = { getAttribute: () => 'page' };
  const elements = {
    '#today-plan': planEl,
    '#today-now': nowEl,
    '#today-now-freshness': fakeTextElement(),
    '#today-now-action': fakeTextElement(),
    '#today-now-why': fakeTextElement(),
    '#today-now-cta': nowCtaEl,
    '#app-card': appCard,
    '#overview-panel': overviewPanel,
    '#weight-kg': weightKgEl,
    '#body-fat-pct': bodyFatEl,
    '#waist-cm': waistEl,
    '#body-notes': bodyNotesEl,
    '#body-date': bodyDateEl,
    '#body-message': bodyMessageEl,
    '#body-form-mode': fakeTextElement(),
    '#body-save': fakeTextElement(),
    '#body-cancel-edit': fakeElement(),
    '#body-entry-shortcut': fakeTextElement(),
    '#workouts-panel': workoutsPanelEl,
    '[data-target="workouts-panel"]': workoutsTabButtonEl,
  };
  const context = {
    console,
    calls,
    planEl,
    nowEl,
    weightKgEl,
    bodyFatEl,
    waistEl,
    bodyNotesEl,
    bodyDateEl,
    bodyMessageEl,
    workoutsPanelEl,
    logoutPending: false,
    authViewGeneration: 0,
    renderedPlanGeneration: 0,
    renderedNowFallbackGeneration: null,
    bodyMetricFeedbackGeneration: 0, editingBodyMetricId: 999,
    dirtyForms: { clear() {} },
    appCard,
    updateTodayActionLabels() { calls.updateTodayActionLabels += 1; },
    // Real mutating semantics (matching setValue/setNumberValue/setMessage in
    // index.html) so a populated edit form can be observably reset, plus a
    // call log so exact-args assertions from before still work.
    setValue(selector, value) {
      calls.setValue.push([selector, value]);
      const el = elements[selector];
      if (el) el.value = value == null ? '' : value;
    },
    setNumberValue(selector, value) {
      calls.setNumberValue.push([selector, value]);
      const el = elements[selector];
      if (el) el.value = value == null ? '' : Number(value);
    },
    setMessage(selector, text, kind = 'ok') {
      calls.setMessage.push([selector, text, kind]);
      const el = elements[selector];
      if (el) { el.textContent = text; el.className = `message ${kind}`; }
    },
    localDateYmd: () => '2026-08-07',
    openFoodFinder(mode, trigger) { calls.openFoodFinder.push({ mode, trigger }); },
    switchTab(target) { calls.switchTab.push(target); return Promise.resolve(); },
    openBodyMetricEntry() {
      calls.openBodyMetricEntry += 1;
      calls.switchTab.push('trends-panel');
      weightKgEl.focus();
      return true;
    },
    focusWorkoutEntryPoint() { calls.focusWorkoutEntryPoint += 1; },
    openReadinessSheet(opener) { calls.openReadinessSheet.push(opener); return Promise.resolve(); },
    // Any call here would mean a CTA tap tried to write/mutate — fail loudly.
    api(...args) { calls.api.push(args); return Promise.reject(new Error('api() must never be called by a Plan CTA tap')); },
    $: selector => elements[selector] || null,
    ...overrides,
  };
  vm.createContext(context);
vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
vm.runInContext(html.slice(html.indexOf('    function updateTodayStatusSentence('), html.indexOf('    function renderTodayStatus(')), context);
  vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
  vm.runInContext(`${markupBlock}\n${block}\nthis.PLAN_ACTION_HANDLERS = PLAN_ACTION_HANDLERS;`, context);
  return context;
}

// escapeHtml is trivial and used only to observe markup shape below; it is
// not itself part of the fix under test, so it is stubbed identically to the
// real implementation rather than extracted.
function markupContext(overrides = {}) {
  const context = {
    console,
    escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char])),
    ...overrides,
  };
  vm.createContext(context);
vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
vm.runInContext(html.slice(html.indexOf('    function updateTodayStatusSentence('), html.indexOf('    function renderTodayStatus(')), context);
  vm.runInContext(`${markupBlock}\nthis.planActionMarkup = planActionMarkup;\nthis.PLAN_ACTION_CTA_LABELS = PLAN_ACTION_CTA_LABELS;`, context);
  return context;
}

function planItem(id) {
  return { id, action: 'Do the thing', why: 'because', freshness: {}, confidence: {}, tradeoff: 't', next_feedback: 'n' };
}

// --- Exact CTA allowlist -----------------------------------------------
{
  const context = freshContext();
  assert.deepEqual(
    Object.keys(context.PLAN_ACTION_HANDLERS).sort(),
    ['nutrition_conflict_caution', 'nutrition_gap', 'training_gap', 'weight_data_caution'].sort(),
  );
  assert.equal(Object.isFrozen(context.PLAN_ACTION_HANDLERS), true);
  assert.equal(context.PLAN_ACTION_HANDLERS.nutrition_gap, context.planActionLogFood);
  assert.equal(context.PLAN_ACTION_HANDLERS.nutrition_conflict_caution, context.planActionLogFood);
  assert.equal(context.PLAN_ACTION_HANDLERS.training_gap, context.planActionChooseWorkout);
  assert.equal(context.PLAN_ACTION_HANDLERS.weight_data_caution, context.planActionLogReweigh);
}

// --- Unknown/unsupported action id is a deliberate no-op ----------------
{
  const context = freshContext();
  context.planEl._fire('click', { target: fakeCtaButton('some_future_action_id') });
  assert.equal(context.calls.openFoodFinder.length, 0);
  assert.equal(context.calls.switchTab.length, 0);
  assert.equal(context.calls.setValue.length, 0);
  assert.equal(context.calls.api.length, 0);
}

// --- Adversarial ids (Object.prototype members) render no CTA button -----
for (const id of ADVERSARIAL_IDS) {
  const context = markupContext();
  assert.equal(Object.hasOwn(context.PLAN_ACTION_CTA_LABELS, id), false, `${id} must not be an own property`);
  const html = context.planActionMarkup(planItem(id));
  assert.equal(html.includes('data-plan-action'), false, `${id} must render no CTA button`);
  assert.equal(html.includes('today-plan-cta'), false, `${id} must render no CTA button`);
}

// --- Adversarial ids tap as a deliberate no-op, never throwing -----------
for (const id of ADVERSARIAL_IDS) {
  const context = freshContext();
  assert.doesNotThrow(() => {
    context.planEl._fire('click', { target: fakeCtaButton(id) });
  }, `tapping action id "${id}" must not throw`);
  assert.equal(context.calls.openFoodFinder.length, 0);
  assert.equal(context.calls.switchTab.length, 0);
  assert.equal(context.calls.setValue.length, 0);
  assert.equal(context.calls.setNumberValue.length, 0);
  assert.equal(context.calls.setMessage.length, 0);
  assert.equal(context.calls.api.length, 0);
}

// --- A click that doesn't land on a CTA button is ignored ----------------
{
  const context = freshContext();
  context.planEl._fire('click', { target: fakeMissTarget() });
  assert.equal(context.calls.openFoodFinder.length, 0);
  assert.equal(context.calls.switchTab.length, 0);
}

// --- nutrition_gap -> Log food, visible Today date, no write -------------
{
  const context = freshContext();
  const button = fakeCtaButton('nutrition_gap');
  context.planEl._fire('click', { target: button });
  assert.equal(context.calls.updateTodayActionLabels, 1);
  assert.deepEqual(context.calls.setValue, [['#nutrition-date', '2026-08-07']]);
  assert.deepEqual(context.calls.openFoodFinder, [{ mode: 'search', trigger: button }]);
  assert.equal(context.calls.api.length, 0);
}

// --- nutrition_conflict_caution routes through the same Log food handler -
{
  const context = freshContext();
  const button = fakeCtaButton('nutrition_conflict_caution');
  context.planEl._fire('click', { target: button });
  assert.equal(context.calls.openFoodFinder.length, 1);
  assert.equal(context.calls.openFoodFinder[0].mode, 'search');
  assert.equal(context.calls.openFoodFinder[0].trigger, button);
  assert.equal(context.calls.setValue[0][0], '#nutrition-date');
}

// --- training_gap -> Choose workout, reusing the Resume/Start navigation -
{
  const context = freshContext();
  context.planEl._fire('click', { target: fakeCtaButton('training_gap') });
  // async handler: allow its microtasks (the awaited switchTab().catch()) to settle.
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(context.calls.switchTab, ['workouts-panel']);
  // Focused once synchronously before the await, once again after the
  // post-await visibility/aria-current guard passes.
  assert.equal(context.calls.focusWorkoutEntryPoint, 2);
  assert.equal(context.calls.api.length, 0);
  assert.equal(context.calls.openFoodFinder.length, 0);
}

// --- training_gap never re-focuses if the user navigated away meanwhile --
{
  const context = freshContext();
  context.planEl._fire('click', { target: fakeCtaButton('training_gap') });
  // Simulate the user leaving Workouts again before the awaited switchTab()
  // settles: the post-await guard must then skip the second focus call.
  context.workoutsPanelEl.classList.add('hidden');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.calls.focusWorkoutEntryPoint, 1);
}

// --- weight_data_caution -> Log a re-weigh, visible Today date, focuses --
{
  const context = freshContext();
  context.planEl._fire('click', { target: fakeCtaButton('weight_data_caution') });
  assert.equal(context.editingBodyMetricId, null);
  assert.deepEqual(context.calls.setValue.filter(c => c[0] === '#body-date'), [['#body-date', '2026-08-07']]);
  assert.deepEqual(context.calls.switchTab, ['trends-panel']);
  assert.equal(context.weightKgEl.focused, true);
  assert.equal(context.calls.api.length, 0);
}

// --- weight_data_caution from a populated edit form clears every stale ---
// --- body-entry field and the edit-status message; no save on tap --------
{
  const context = freshContext();
  // Simulate a previously opened body-metric edit (applyBodyToForm state).
  context.editingBodyMetricId = 42;
  context.bodyDateEl.value = '2026-07-01';
  context.weightKgEl.value = '81.4';
  context.bodyFatEl.value = '22.1';
  context.waistEl.value = '90.2';
  context.bodyNotesEl.value = 'stale note from a prior entry';
  context.bodyMessageEl.textContent = 'Editing body metric from 2026-07-01. Save to update.';
  context.bodyMessageEl.className = 'message ok';

  context.planEl._fire('click', { target: fakeCtaButton('weight_data_caution') });

  assert.equal(context.editingBodyMetricId, null, 'fresh-entry state must be active');
  assert.equal(context.bodyDateEl.value, '2026-08-07', 'date must be today');
  assert.equal(context.weightKgEl.value, '', 'stale weight must be cleared');
  assert.equal(context.bodyFatEl.value, '', 'stale body-fat % must be cleared');
  assert.equal(context.waistEl.value, '', 'stale waist must be cleared');
  assert.equal(context.bodyNotesEl.value, '', 'stale notes must be cleared');
  assert.equal(context.bodyMessageEl.textContent, '', 'stale edit-status message must be cleared');
  assert.equal(context.weightKgEl.focused, true, 'focus must land on weight');
  assert.deepEqual(context.calls.switchTab, ['trends-panel']);
  assert.equal(context.calls.api.length, 0, 'no API call on tap');
}

// --- Hidden secondary plan does not disable the primary Now CTA ------------
{
  const context = freshContext();
  context.planEl.classList.add('hidden');
  context.planEl.setAttribute('hidden', '');
  const button = fakeCtaButton('nutrition_gap');
  context.nowEl._fire('click', { target: button });
  assert.deepEqual(context.calls.openFoodFinder, [{ mode: 'search', trigger: button }]);
}

// --- Empty-plan fallback has exactly one safe readiness CTA ----------------
{
  const context = freshContext();
  context.renderNowCardFallback(null);
  assert.equal(context.$('#today-now-freshness').textContent, 'Optional');
  assert.equal(context.$('#today-now-action').textContent, 'How are you feeling today?');
  assert.doesNotMatch(context.$('#today-now-why').textContent, /missing is complete|no obligations|day clear|clear/i);
  assert.equal((context.$('#today-now-cta').innerHTML.match(/data-now-fallback="readiness"/g) || []).length, 1);
  assert.equal((context.$('#today-now-cta').innerHTML.match(/data-plan-action/g) || []).length, 0);
  assert.equal((context.$('#today-now-cta').innerHTML.match(/data-now-primary="true"/g) || []).length, 1);
  assert.match(context.$('#today-now-cta').innerHTML, />Check in<\/button>/);

  const button = fakeFallbackButton();
  context.nowEl._fire('click', { target: button });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(context.calls.openReadinessSheet, [button]);
  assert.equal(context.calls.api.length, 0, 'fallback first tap must not mutate');
}

// --- Empty-plan fallback CTA obeys logout/auth/hidden guards ---------------
{
  const context = freshContext({ logoutPending: true });
  context.renderedNowFallbackGeneration = context.authViewGeneration;
  context.nowEl._fire('click', { target: fakeFallbackButton() });
  assert.equal(context.calls.openReadinessSheet.length, 0);
}
{
  const context = freshContext();
  context.renderedNowFallbackGeneration = 0;
  context.authViewGeneration = 1;
  context.nowEl._fire('click', { target: fakeFallbackButton() });
  assert.equal(context.calls.openReadinessSheet.length, 0);
}
{
  const context = freshContext();
  context.appCard.classList.add('hidden');
  context.renderedNowFallbackGeneration = context.authViewGeneration;
  context.nowEl._fire('click', { target: fakeFallbackButton() });
  assert.equal(context.calls.openReadinessSheet.length, 0);
}

// --- Logout must not launch a flow ----------------------------------------
{
  const context = freshContext();
  context.logoutPending = true;
  context.planEl._fire('click', { target: fakeCtaButton('training_gap') });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.calls.switchTab.length, 0);
}

// --- A stale/superseded auth generation must not launch a flow -----------
{
  const context = freshContext();
  context.renderedPlanGeneration = 0;
  context.authViewGeneration = 1; // logout/login race moved the generation on
  context.planEl._fire('click', { target: fakeCtaButton('weight_data_caution') });
  assert.equal(context.calls.switchTab.length, 0);
  assert.equal(context.calls.setValue.length, 0);
}

// --- S41: "Start workout" on a named session -------------------------------
// Same path as the Workouts tab: open it, select the template, then the Start
// button's own click. Never an api() call, never over a draft or live session.
function fakeSessionButton(key) {
  return {
    dataset: { nowSession: key },
    closest(selector) { return selector === '[data-now-session]' ? this : null; },
  };
}
function sessionContext(overrides = {}) {
  const startClicks = [];
  const selected = [];
  const startEl = { disabled: false, click() { startClicks.push(context.activeTemplateKey); } };
  const context = freshContext({
    workoutTemplates: [
      { key: 'upper-a', title: 'Upper A', exercises: [] },
      { key: 'lower-b', title: 'Lower B', exercises: [] },
    ],
    workoutActive: false,
    activeTemplateKey: 'upper-a',
    currentWorkoutDraftIsResumable: () => false,
    selectWorkoutTemplate(key) { selected.push(key); context.activeTemplateKey = key; },
    ...overrides,
  });
  const lookup = context.$;
  context.$ = selector => selector === '#start-workout' ? startEl : lookup(selector);
  vm.runInContext("renderedNowSession = { key: 'lower-b', title: 'Lower B', generation: authViewGeneration };", context);
  return { context, startClicks, selected, startEl };
}
const settle = () => new Promise(resolve => setImmediate(resolve));
{
  const { context, startClicks, selected } = sessionContext();
  context.nowEl._fire('click', { target: fakeSessionButton('lower-b') });
  await settle();
  assert.deepEqual(context.calls.switchTab, ['workouts-panel']);
  assert.deepEqual(selected, ['lower-b']);
  assert.deepEqual(startClicks, ['lower-b'], 'Start is clicked once, with the named template selected');
  assert.equal(context.calls.api.length, 0, 'starting a session sends nothing');
}
// A draft on this device, or a live session, is never replaced: navigate only.
for (const overrides of [{ currentWorkoutDraftIsResumable: () => true }, { workoutActive: true }]) {
  const { context, startClicks, selected } = sessionContext(overrides);
  context.nowEl._fire('click', { target: fakeSessionButton('lower-b') });
  await settle();
  assert.deepEqual(context.calls.switchTab, ['workouts-panel']);
  assert.deepEqual(selected, []);
  assert.deepEqual(startClicks, []);
  assert.equal(context.calls.focusWorkoutEntryPoint, 2);
}
// A template renamed or removed since the hero was drawn is not guessed at.
for (const templates of [[{ key: 'upper-a', title: 'Upper A' }], [{ key: 'lower-b', title: 'Lower B (old)' }], []]) {
  const { context, startClicks, selected } = sessionContext({ workoutTemplates: templates });
  context.nowEl._fire('click', { target: fakeSessionButton('lower-b') });
  await settle();
  assert.deepEqual(selected, []);
  assert.deepEqual(startClicks, []);
}
// Start still disabled (templates loading or failed): no start.
{
  const { context, startClicks, startEl } = sessionContext();
  startEl.disabled = true;
  context.nowEl._fire('click', { target: fakeSessionButton('lower-b') });
  await settle();
  assert.deepEqual(startClicks, []);
}
// Selecting refused (a historical save pending): no start.
{
  const { context, startClicks } = sessionContext({ selectWorkoutTemplate: () => false });
  context.nowEl._fire('click', { target: fakeSessionButton('lower-b') });
  await settle();
  assert.deepEqual(startClicks, []);
}
// The person left Workouts before it was ready: nothing starts behind them.
{
  const { context, startClicks } = sessionContext();
  context.nowEl._fire('click', { target: fakeSessionButton('lower-b') });
  context.workoutsPanelEl.classList.add('hidden');
  await settle();
  assert.deepEqual(startClicks, []);
}
// Guards: a key that is not the one on screen, a superseded generation,
// logout, and a hidden Today all veto the tap before anything moves.
for (const veto of [
  ({ context }) => { context.target = fakeSessionButton('upper-a'); },
  ({ context }) => { context.authViewGeneration = 1; },
  ({ context }) => { context.logoutPending = true; },
  ({ context }) => { context.appCard.classList.add('hidden'); },
  ({ context }) => { vm.runInContext('renderedNowSession = null;', context); },
]) {
  const made = sessionContext();
  veto(made);
  made.context.nowEl._fire('click', { target: made.context.target || fakeSessionButton('lower-b') });
  await settle();
  assert.deepEqual(made.context.calls.switchTab, []);
  assert.deepEqual(made.startClicks, []);
}
// A session tap is not a plan action: the four-id allowlist is unchanged.
{
  const { context } = sessionContext();
  assert.equal(Object.hasOwn(context.PLAN_ACTION_HANDLERS, 'session'), false);
}

console.log('Today Plan CTA allowlist/routing/guard checks passed');
