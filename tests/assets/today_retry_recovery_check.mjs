// Executable Astra Slice 2 Today error/retry ownership contract.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const rendererStart = app.indexOf('function renderRailGoalValue(');
const rendererEnd = app.indexOf('\n    function concealCoachNote', rendererStart);
const loadStart = app.indexOf('async function loadStatus(');
const loadEnd = app.indexOf('\n    function templateExercises', loadStart);
assert.ok(rendererStart >= 0 && rendererEnd > rendererStart && loadStart >= 0 && loadEnd > loadStart);
const source = `${app.slice(rendererStart, rendererEnd)}\n${app.slice(loadStart, loadEnd)}`;

class ClassList {
  constructor(...values) { this.values = new Set(values); }
  add(...values) { values.forEach(value => this.values.add(value)); }
  remove(...values) { values.forEach(value => this.values.delete(value)); }
  contains(value) { return this.values.has(value); }
  toggle(value, force) {
    const enabled = force === undefined ? !this.values.has(value) : Boolean(force);
    if (enabled) this.values.add(value); else this.values.delete(value);
  }
}
class Element {
  constructor(id, classes = []) {
    this.id = id;
    this.classList = new ClassList(...classes);
    this.textContent = '';
    this.innerHTML = '';
    this.attrs = new Map();
    this.disabled = false;
    this.removed = false;
  }
  focus() { document.activeElement = this; }
  setAttribute(name, value = '') { this.attrs.set(name, String(value)); }
  removeAttribute(name) { this.attrs.delete(name); }
  hasAttribute(name) { return this.attrs.has(name); }
  getAttribute(name) { return this.attrs.get(name) ?? null; }
  remove() { this.removed = true; if (this.id === 'today-status-retry') elements['#today-status-retry'] = null; }
  insertAdjacentHTML(_position, markup) {
    this.innerHTML += markup;
    if (markup.includes('snapshot-error')) {
      error.classList.remove('hidden');
      error.textContent = "Couldn't load today's summary.Retry";
      message.textContent = "Couldn't load today's summary.";
      retry.removed = false;
      elements['#today-status-retry'] = retry;
    }
  }
  querySelector() { return null; }
}
function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}
const rail = new Element('day-loop-rail', ['day-loop-rail']);
rail.setAttribute('tabindex', '-1');
const error = new Element('today-status-error', ['snapshot-error', 'hidden']);
const message = new Element('today-status-error-message');
const retry = new Element('today-status-retry');
const todayTab = new Element('overview-tab', ['tab-button', 'active']);
const typing = new Element('typing');
const rows = Object.fromEntries(['checkin', 'food', 'train', 'weigh'].map(name => [name, new Element(name)]));
const elements = {
  '#day-loop-rail': rail,
  '#today-status-error': error,
  '#today-status-error-message': message,
  '#today-status-retry': retry,
  '#today-status-recovery': new Element('today-status-recovery'),
  '#today-set-goals': null,
  '#today-food-status': new Element('today-food-status'), '#today-food-detail': new Element('today-food-detail'),
  '#today-train-status': new Element('today-train-status'), '#today-train-detail': new Element('today-train-detail'),
  '#today-weigh-status': new Element('today-weigh-status'), '#today-weigh-detail': new Element('today-weigh-detail'),
  '#nutrition-panel': new Element('nutrition-panel', ['hidden']),
};
const document = {
  activeElement: null,
  querySelector(selector) {
    const row = /^\[data-loop-row="([^"]+)"\]$/.exec(selector);
    if (row) return rows[row[1]] || null;
    if (selector === '.tab-button[data-target="overview-panel"]' || selector === '.tab-button.active') return todayTab;
    return elements[selector] || null;
  },
};
const statusRequests = [];
let date = '2026-09-12';
const appCard = new Element('app-card');
const context = {
  console, document, appCard,
  $: selector => document.querySelector(selector),
  requestAnimationFrame: callback => callback(),
  escapeHtml: value => String(value),
  fmtNum: value => String(value),
  goalMetricState(logged, target) { return { logged, target, hasTarget: Boolean(target), remaining: Number(target || 0) - Number(logged || 0), onTarget: logged === target, over: logged > target }; },
  statusRequestId: 0, authViewGeneration: 7, logoutPending: false, csrfToken: null, todayRetryFocusOwner: null,
  localDateYmd: () => date,
  fetch: async () => ({ status: 200, ok: true, json: async () => ({ csrf_token: 'synthetic', user: { username: 'test' } }) }),
  api(path) {
    if (!path.startsWith('/api/status?')) return Promise.resolve({});
    const request = deferred();
    request.path = path;
    statusRequests.push(request);
    return request.promise;
  },
  loadWeeklyReview: async () => {}, loadReadiness: async () => {}, loadNutritionDiary: async () => {}, updateTodayActionLabels() {},
  // S19: the daily checklist is its own read inside the Today tab load.
  loadChecklist: async () => {},
  // S18: sleep is its own read inside the Today status load.
  loadSleepNights: async () => {},
  // S18B: the Weight row's sheet prefills from the weigh-in this render read.
  rememberLatestWeighIn() {},
  showApp() {}, beginAppInitialHydration() {}, finishAppInitialHydration() {}, openBodyMetricEntryFromHash() {},
  loadCoachNote: async () => {}, loadTodayPlan: async () => {}, loadTodayWeeklyStrip: async () => {},
  renderStatus() {}, hideCoachNote() {}, hideTodayPlan() {}, clearTodayWeeklyStrip() {}, expireSession() { return false; }, showLogin() {},
};
vm.createContext(context);
vm.runInContext(app.slice(app.indexOf('    function localNoonFromYmd('), app.indexOf('    function updatePageHeader(')), context);
vm.runInContext(`${source}\nthis.__today = { renderTodayStatus, renderTodayStatusLoading, renderTodayStatusError, loadStatus };`, context);
const data = todayValue => ({ today: todayValue, nutrition: null, latest_weight: null, latest_workout: null, goals: {}, trends: { workouts_7d: { count: 0 } } });
const failures = [];
async function check(name, callback) {
  try { await callback(); } catch (error_) { failures.push(`${name}: ${error_.message}`); }
}
async function untilRequests(count) {
  for (let i = 0; i < 20 && statusRequests.length < count; i += 1) await Promise.resolve();
  assert.equal(statusRequests.length, count, `expected ${count} status requests`);
}

await check('successful retry clears the whole residual error owner', async () => {
  context.__today.renderTodayStatusError();
  assert.equal(error.classList.contains('hidden'), false);
  context.__today.renderTodayStatus(data(date));
  assert.equal(error.classList.contains('hidden'), true, 'fresh values must hide the whole .snapshot-error');
  assert.equal(message.textContent, '', 'success must clear stale alert text');
  assert.equal(error.classList.contains('hidden'), true, 'success must conceal Retry with the whole alert owner');
});

await check('older success cannot clear a newer failure', async () => {
  const old = context.__today.loadStatus();
  await untilRequests(1);
  date = '2026-09-13';
  const newer = context.__today.loadStatus();
  await untilRequests(2);
  statusRequests[1].reject(new Error('newer failure'));
  await newer;
  assert.equal(error.classList.contains('hidden'), false);
  statusRequests[0].resolve(data('2026-09-12'));
  await old;
  assert.equal(error.classList.contains('hidden'), false, 'superseded success must not clear latest error');
});

await check('older failure cannot overlay recovered values', async () => {
  const old = context.__today.loadStatus();
  await untilRequests(3);
  const newer = context.__today.loadStatus();
  await untilRequests(4);
  statusRequests[3].resolve(data(date));
  await newer;
  assert.equal(error.classList.contains('hidden'), true);
  statusRequests[2].reject(new Error('old failure'));
  await old;
  assert.equal(error.classList.contains('hidden'), true, 'superseded failure must not overlay fresh values');
});

await check('keyboard retry focus is stable and does not steal after navigation', async () => {
  context.__today.renderTodayStatusError();
  retry.focus();
  const pending = context.__today.loadStatus({ focusAfterRefresh: true });
  await untilRequests(5);
  assert.equal(document.activeElement, rail, 'Retry must move focus before its button is concealed');
  typing.focus();
  statusRequests[4].resolve(data(date));
  await pending;
  assert.equal(document.activeElement, typing, 'completion must not steal focus after the user moved on');
});

await check('auth/date generation invalidates a pending owner', async () => {
  const pending = context.__today.loadStatus();
  await untilRequests(6);
  context.authViewGeneration += 1;
  date = '2026-09-14';
  statusRequests[5].resolve(data('2026-09-13'));
  await pending;
  assert.notEqual(elements['#today-food-detail'].textContent, 'No food logged today', 'expired auth/date response must not render');
});

if (failures.length) {
  console.error(failures.join('\n'));
  process.exitCode = 1;
} else {
  console.log('Astra Slice 2 Today retry recovery contract passed');
}
