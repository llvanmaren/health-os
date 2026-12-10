// Executable race/privacy checks for S8's shipped async loaders.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

function between(start, end) {
  const from = html.indexOf(start);
  assert.notEqual(from, -1, `missing ${start}`);
  const to = html.indexOf(end, from);
  assert.notEqual(to, -1, `missing ${end}`);
  return html.slice(from, to);
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const requests = [];
const diaryRenders = [];
const goalRenders = [];
const templateRenders = [];
const stateEvents = [];
const nutritionDate = { value: '2026-08-27' };
const templateStrip = { innerHTML: '' };
const startWorkout = { disabled: false };
const workoutMessages = [];
// Enough of a DOM node for the week card: writing innerHTML replaces the text,
// the way a real element does, so "cleared" cannot be faked by a stale field.
const weekStats = {
  _html: '', textContent: '',
  set innerHTML(value) { this._html = value; this.textContent = value ? value.replace(/<[^>]*>/g, '') : ''; },
  get innerHTML() { return this._html; },
};
const elements = new Map([
  ['#nutrition-panel', { classList: { contains: () => false } }],
  ['#nutrition-date', nutritionDate],
  ...['#nutrition-selected-heading','#nutrition-diary-heading','#nutrition-dashboard','#nutrition-diary'].map(key=>[key,{innerHTML:'old',textContent:''}]),
  ['#template-strip', templateStrip],
  ['#start-workout', startWorkout],
  // S28/B14: the week card offline (visual review p88).
  ['#workout-week-stats', weekStats],
]);
const context = vm.createContext({
  console,
  Promise,
  logoutPending: false,
  authViewGeneration: 1,
  nutritionDiaryRequestId: 0,
  goalsRequestId: 0,
  workoutTemplatesRequestId: 0,
  workoutTabRequestId: 0,
  workoutTemplateLoadStartWasDisabled: null,
  offlineTabRetries: new Map(),
  today: '2026-08-28',
  workoutTemplates: [],
  workoutActive: false,
  activeTemplateKey: null,
  $: selector => elements.get(selector) || null,
  api: url => {
    const pending = deferred();
    requests.push({ url, ...pending });
    return pending.promise;
  },
  renderTabState: (selector, kind, message) => stateEvents.push({ selector, kind, message }),
  clearTabState: selector => stateEvents.push({ selector, kind: 'clear' }),
  renderNutritionDiary: diary => diaryRenders.push(diary),
  loadPreviousMealActions: () => {}, renderNutritionDashboard: () => {},
  renderGoals: goals => goalRenders.push(goals),
  renderTemplateChips: () => templateRenders.push([...context.workoutTemplates]),
  setMessage: (selector, message, kind) => workoutMessages.push({ selector, message, kind }),
  // Ledger slice 6: the week card draws a Mon-Sun strip, so the shipped
  // renderer now needs the same three date helpers the app gives it.
  localDateYmd: value => (value instanceof Date
    ? `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, '0')}-${String(value.getDate()).padStart(2, '0')}`
    : context.today),
  localNoonFromYmd: ymd => {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(ymd || ''));
    return match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]), 12) : new Date();
  },
  friendlyDate: value => String(value),
  maybePromptWorkoutResume: () => false,
  selectWorkoutTemplate: () => { throw new Error('unexpected template auto-select'); },
});

vm.runInContext(between('    async function loadNutritionDiary() {', '\n\n    function renderWorkoutHistory'), context);
vm.runInContext(between('    async function loadGoals() {', '\n\n    // >>> COACHING_PROFILE'), context);
vm.runInContext(between('    function resetWorkoutTemplateLoadingGate() {', '\n\n    async function loadWorkoutTabData'), context);
// S28/B14: the real week-card restore, not a stub -- the point of the check
// below is that the shipped loader calls it when the week read never runs.
vm.runInContext(between('    let lastKnownWorkoutWeekMarkup', '\n\n    async function loadWorkoutOverview'), context);
vm.runInContext(between('    async function loadWorkoutTabData() {', '\n\n    function renderTemplateChips'), context);

let checks = 0;

// 1-2: each selected-date load conceals old diary content, and latest wins.
const diaryA = context.loadNutritionDiary();
nutritionDate.value = '2026-08-28';
const diaryB = context.loadNutritionDiary();
assert.equal(elements.get('#nutrition-diary').innerHTML, '');
assert.equal(elements.get('#nutrition-dashboard').innerHTML, '');
checks += 1;
requests[2].resolve({ date:'2026-08-28', marker: 'new-date', meals: {}, totals: {} });
requests[3].resolve({today:'2026-08-28'});
await diaryB;
requests[0].resolve({date:'2026-08-27', marker: 'old-date', meals: {}, totals: {} });
requests[1].resolve({today:'2026-08-27'});
await diaryA;
assert.deepEqual(diaryRenders.filter(item => item.marker).map(item => item.marker), ['new-date']);
checks += 1;

// 3: an auth generation change prevents a pending diary response rendering.
const diaryC = context.loadNutritionDiary();
context.authViewGeneration += 1;
requests[4].resolve({date:'2026-08-28', marker: 'logged-out-diary', meals: {}, totals: {} });
requests[5].resolve({today:'2026-08-28'});
await diaryC;
assert(!diaryRenders.some(item => item.marker === 'logged-out-diary'));
checks += 1;

// 4-5: goals are concealed and stale auth responses cannot repopulate notes.
const goalsA = context.loadGoals();
assert.deepEqual(JSON.parse(JSON.stringify(goalRenders.at(-1))), {});
checks += 1;
context.authViewGeneration += 1;
requests[6].resolve({ goals: { notes: 'private stale note' } });
await goalsA;
assert(!goalRenders.some(item => item.notes === 'private stale note'));
checks += 1;

// 6: idle refresh conceals chips, preserves the snapshot, and gates Start so
// the user cannot transition into an active blank workout. A current success
// restores the prior Start state; stale auth responses cannot repopulate chips.
context.workoutTemplates = [{ key: 'old' }];
context.activeTemplateKey = 'old';
const templatesA = context.loadWorkoutTemplates();
assert.equal(templateStrip.innerHTML, '');
assert.equal(context.workoutTemplates[0].key, 'old');
assert.equal(startWorkout.disabled, true);
context.authViewGeneration += 1;
requests[7].resolve({ templates: [{ key: 'private-stale-template' }] });
await templatesA;
assert(!templateRenders.flat().some(item => item.key === 'private-stale-template'));
const templatesRetry = context.loadWorkoutTemplates();
requests[8].resolve({ templates: [{ key: 'current-template' }] });
await templatesRetry;
assert.equal(context.workoutTemplates[0].key, 'current-template');
assert.equal(startWorkout.disabled, false);
checks += 1;

// 7: a refresh conceals chips without destroying an active workout's template
// snapshot, even when the templates request fails.
const activeSnapshot = { key: 'active-template', exercises: [{ name: 'Squat', sets: 3 }] };
context.workoutActive = true;
context.workoutTemplates = [activeSnapshot];
templateStrip.innerHTML = '<button>stale private chip</button>';
const activeRefresh = context.loadWorkoutTemplates();
assert.equal(templateStrip.innerHTML, '');
assert.equal(context.workoutTemplates.length, 1);
assert.equal(context.workoutTemplates[0].key, 'active-template');
requests[9].reject(new Error('Templates offline'));
await assert.rejects(activeRefresh, /Templates offline/);
assert.equal(context.workoutTemplates[0].key, 'active-template');
checks += 1;
context.workoutActive = false;

// 8-9: Workouts ignores a Trends-only calendar failure but reports a genuine
// recent-history failure with precise copy.
context.loadWorkoutTemplates = () => Promise.resolve();
context.loadExerciseLibrary = () => Promise.resolve();
// S17: cardio is its own read inside the Workouts tab load.
context.loadCardioSessions = () => Promise.resolve();
context.loadHistory = () => Promise.reject(Object.assign(new Error('Calendar unavailable'), {
  healthOsHistoryUnavailable: false,
  healthOsCalendarUnavailable: true,
}));
stateEvents.length = 0;
workoutMessages.length = 0;
await context.loadWorkoutTabData();
assert.equal(stateEvents.at(-1).kind, 'clear');
assert.equal(workoutMessages.length, 0);
checks += 1;

context.loadHistory = () => Promise.reject(Object.assign(new Error('History unavailable'), {
  healthOsHistoryUnavailable: true,
  healthOsCalendarUnavailable: false,
}));
stateEvents.length = 0;
weekStats.innerHTML = '';
weekStats.textContent = '';
await context.loadWorkoutTabData();
assert.equal(stateEvents.at(-1).kind, 'error');
assert.match(stateEvents.at(-1).message, /recent workout history/i);
checks += 1;

// 11 (S28/B14): history carries the week, so when it fails the week read never
// happens. The card must not be left holding "Loading this week..." for the
// whole outage (visual review p88); with no week ever known it holds nothing.
assert.equal(weekStats.textContent, '');
assert.equal(weekStats.innerHTML, '');
checks += 1;

// 12 (S28/B14): a week the server did describe survives the next failure.
context.latestStatus = { goals: { workouts_per_week: 4 } };
context.workoutWeekWindow = () => ({ start: '2026-08-24', end: '2026-08-30' });
context.renderWorkoutWeek([]);
const knownWeek = weekStats.innerHTML;
assert.match(knownWeek, /sessions/);
weekStats.innerHTML = '';
weekStats.textContent = 'Loading this week...';
await context.loadWorkoutTabData();
assert.equal(weekStats.innerHTML, knownWeek);
checks += 1;

// 10: a retry that rejects again is absorbed after its loader rendered state.
const stateSource = between('    function renderTabState(', '\n    function clearTabState');
let retryHandler = null;
const stateContainer = {
  className: '',
  setAttribute() {},
  set innerHTML(value) {
    this._innerHTML = value;
    if (value.includes('id="retry-test"')) {
      elements.set('#retry-test', { addEventListener: (_type, fn) => { retryHandler = fn; } });
    }
  },
  get innerHTML() { return this._innerHTML || ''; },
};
elements.set('#state-test', stateContainer);
context.escapeHtml = value => String(value);
// S21/B12: the real renderTabState formats its copy through friendlyMessage,
// so the block it depends on has to be in scope here too.
vm.runInContext(between('    // >>> TODAY_DATE_HELPERS', '    // <<< TODAY_DATE_HELPERS'), context);
const primitivesWindow = {};
vm.runInContext(
  fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8'),
  vm.createContext({ console, window: primitivesWindow }),
);
context.describeErrorDetail = primitivesWindow.HealthOSSharedPrimitives.describeErrorDetail;
vm.runInContext(between('    // >>> FRIENDLY_COPY', '    // <<< FRIENDLY_COPY'), context);
vm.runInContext(stateSource, context);
const unhandled = [];
const onUnhandled = reason => unhandled.push(reason);
process.on('unhandledRejection', onUnhandled);
context.renderTabState('#state-test', 'error', 'Still offline', {
  retryId: 'retry-test',
  onRetry: () => Promise.reject(new Error('still offline')),
});
assert(retryHandler, 'retry listener not installed');
retryHandler();
await new Promise(resolve => setImmediate(resolve));
await new Promise(resolve => setImmediate(resolve));
process.off('unhandledRejection', onUnhandled);
assert.deepEqual(unhandled, []);
checks += 1;

assert.equal(checks, 12);
console.log('S8 loader race/privacy harness: 12 checks passed');
