// Executable DOM harness for the shipped weekly-recommendation-status JS
// (issues #29 / #50 Release 1). It runs the real block extracted from
// app/static/index.html — not a copy — against fake elements, proving the
// behaviors that static string assertions cannot: read-only requests, zero
// counts rendering, unknown reason codes surviving, stale-response and
// auth-generation discard, failure never leaving a stale verdict on screen,
// and the logout wipe.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = html.split('// >>> WEEKLY_ELIGIBILITY', 2)[1].split('// <<< WEEKLY_ELIGIBILITY', 1)[0];

function control() {
  return { value: '', textContent: '', innerHTML: '' };
}

const SELECTORS = ['#weekly-eligibility', '#weekly-eligibility-status'];
let els = {};
function resetElements() {
  els = {};
  for (const selector of SELECTORS) els[selector] = control();
}
resetElements();

const pending = [];
const context = {
  console, Date, Math, Object, Array, String, JSON,
  logoutPending: false,
  authViewGeneration: 0,
  weeklyEligibilityRequestId: 0,
  $: selector => els[selector] || null,
  escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
  localDateYmd: () => '2026-08-20',
  api: (path, options) => new Promise((resolve, reject) => pending.push({ path, options, resolve, reject })),
};
vm.createContext(context);
vm.runInContext(block, context);

function take(fragment) {
  const index = pending.findIndex(item => item.path.includes(fragment));
  assert(index >= 0, `missing pending request ${fragment}`);
  return pending.splice(index, 1)[0];
}
const flush = () => new Promise(resolve => setImmediate(resolve));

function payload(over = {}) {
  return {
    date: '2026-08-20',
    windows: {
      baseline: { start: '2026-07-30', end: '2026-08-19', calendar_days: 21, complete_days_only: true },
      outcome: { start: '2026-08-20', end: '2026-08-26', calendar_days: 7, evaluable_on: '2026-08-27' },
    },
    thresholds: {
      training_workouts: 6, training_span_days: 14, readiness_days: 7,
      nutrition_logged_days: 14, weight_measurement_days: 4, weight_span_days: 14,
    },
    profile: { revision_id: 12, effective_date: '2026-08-01', source: 'user', known: [], unknown: [], completeness: {} },
    history: {
      training: { workout_count: 0, first_date: null, last_date: null, span_days: null, sufficient: false, reasons: [] },
      readiness: { checkin_day_count: 0, first_date: null, last_date: null, span_days: null, sufficient: false, reasons: [] },
      nutrition: { logged_day_count: 3, first_date: '2026-08-10', last_date: '2026-08-19', span_days: 10, sufficient: false, reasons: [] },
      weight: { measurement_day_count: 2, first_date: '2026-08-10', last_date: '2026-08-19', span_days: 10, sufficient: false, reasons: [] },
    },
    safety: { training: { status: 'unknown', reasons: [], sources: [] }, nutrition: { status: 'unknown', reasons: [], sources: [] } },
    eligibility: {
      training: { eligible: false, reasons: ['training_history_insufficient_workouts'] },
      nutrition: { eligible: false, reasons: ['nutrition_history_insufficient_days'] },
    },
    ...over,
  };
}

let checks = 0;
function check(name, fn) {
  return Promise.resolve(fn()).then(() => { checks += 1; console.log(`ok - ${name}`); });
}

const body = () => els['#weekly-eligibility'].innerHTML;
const status = () => els['#weekly-eligibility-status'].textContent;

await check('the only request is a read of the eligibility endpoint for the local date', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  assert.equal(status(), 'Checking recorded data…');
  const request = take('/api/coaching/weekly-eligibility');
  assert.equal(request.path, '/api/coaching/weekly-eligibility?date=2026-08-20');
  // Read-only: no method/body is ever supplied, so it can only be a GET.
  assert.equal(request.options, undefined);
  request.resolve(payload());
  await flush();
  assert.equal(pending.length, 0);
  assert.equal(status(), 'Checked for 2026-08-20.');
});

await check('a zero measured count still renders instead of being swallowed as falsy', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload());
  await flush();
  assert.match(body(), /0 of 6 workouts recorded in the 21-day baseline\./);
  assert.match(body(), /3 of 14 days with food logged in the 21-day baseline\./);
});

await check('every measured number comes from the payload, never a client guess', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload({
    thresholds: { training_workouts: 99, training_span_days: 30, readiness_days: 7, nutrition_logged_days: 14, weight_measurement_days: 4, weight_span_days: 14 },
    eligibility: {
      training: { eligible: false, reasons: ['training_history_insufficient_workouts', 'training_history_insufficient_span'] },
      nutrition: { eligible: false, reasons: ['weight_history_insufficient_span'] },
    },
  }));
  await flush();
  assert.match(body(), /0 of 99 workouts recorded/);
  assert.match(body(), /Workouts need to span 30 days; none are recorded in the 21-day baseline\./);
  assert.match(body(), /Body weights span 10 days; 14 days needed\./);
});

await check('a missing threshold degrades to an honest sentence with no invented number', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload({
    thresholds: {},
    eligibility: {
      training: { eligible: false, reasons: ['training_history_insufficient_workouts', 'training_history_insufficient_span'] },
      nutrition: { eligible: false, reasons: [] },
    },
  }));
  await flush();
  assert.match(body(), /Not enough workouts recorded in the 21-day baseline\./);
  assert.match(body(), /Workouts need to span a longer stretch; none are recorded/);
  assert.doesNotMatch(body(), /of undefined/);
  assert.doesNotMatch(body(), /undefined days/);
  assert.doesNotMatch(body(), /NaN/);
});

await check('an unrecognized server reason code is shown verbatim, never dropped', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload({
    eligibility: {
      training: { eligible: false, reasons: ['some_future_gate'] },
      nutrition: { eligible: false, reasons: ['constructor', 'toString'] },
    },
  }));
  await flush();
  assert.match(body(), /Not met: some_future_gate/);
  // Prototype-inherited names must fall through to the verbatim branch rather
  // than rendering an inherited function.
  assert.match(body(), /Not met: constructor/);
  assert.match(body(), /Not met: toString/);
  assert.doesNotMatch(body(), /function/);
});

await check('a reason code carrying markup is escaped', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload({
    eligibility: {
      training: { eligible: false, reasons: ['<img src=x onerror=alert(1)>'] },
      nutrition: { eligible: false, reasons: [] },
    },
    profile: { revision_id: '<script>', effective_date: '"><b>' },
  }));
  await flush();
  // The payload's angle brackets and quotes are inert entities, so no tag or
  // attribute boundary can be created from server text.
  assert.doesNotMatch(body(), /<img/);
  assert.doesNotMatch(body(), /<script>/);
  assert(body().includes('<li>Not met: &lt;img src=x onerror=alert(1)&gt;</li>'));
  assert(body().includes('Version &lt;script&gt;, in effect from &quot;&gt;&lt;b&gt;'));
});

await check('a lane blocked without a named gate says so instead of showing an empty list', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload({
    eligibility: {
      training: { eligible: false, reasons: [] },
      nutrition: { eligible: false, reasons: [] },
    },
  }));
  await flush();
  assert.doesNotMatch(body(), /<ul class="weekly-eligibility-reasons"><\/ul>/);
  assert.equal((body().match(/Health OS did not name a gate for this lane\./g) || []).length, 2);
  assert.doesNotMatch(body(), /is-possible/);
});

await check('an eligible lane says so; a lane claiming eligibility with open reasons stays blocked', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload({
    eligibility: {
      training: { eligible: true, reasons: [] },
      nutrition: { eligible: true, reasons: ['nutrition_safety_concern'] },
    },
  }));
  await flush();
  assert.match(body(), /Everything this lane needs is recorded\./);
  assert.equal((body().match(/Everything this lane needs is recorded/g) || []).length, 1);
  assert.match(body(), /is-possible/);
  assert.match(body(), /is-blocked/);
  assert.match(body(), /nutrition or eating concern/);
});

await check('the evaluation window and profile provenance are quoted from the payload', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload());
  await flush();
  assert.match(body(), /Baseline measured<\/dt><dd>2026-07-30 to 2026-08-19 \(21 days\)/);
  assert.match(body(), /Could be judged on<\/dt><dd>2026-08-27/);
  assert.match(body(), /Version 12, in effect from 2026-08-01/);
  assert.match(body(), /Health OS does not generate weekly recommendations yet\./);
});

await check('a missing profile is reported as missing rather than assumed', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload({
    profile: { revision_id: null, effective_date: null },
    eligibility: {
      training: { eligible: false, reasons: ['profile_missing'] },
      nutrition: { eligible: false, reasons: ['profile_missing'] },
    },
  }));
  await flush();
  assert.match(body(), /Coaching profile<\/dt><dd>None saved yet/);
  assert.match(body(), /No coaching profile is saved yet/);
});

await check('a superseded in-flight response never overwrites the newer one', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  const first = take('/api/coaching/weekly-eligibility');
  context.loadWeeklyEligibility(context.authViewGeneration);
  const second = take('/api/coaching/weekly-eligibility');
  second.resolve(payload({ date: '2026-08-20' }));
  await flush();
  first.resolve(payload({ date: '1999-01-01' }));
  await flush();
  assert.equal(status(), 'Checked for 2026-08-20.');
});

await check('a response that lands after an auth change is discarded', async () => {
  resetElements();
  const generation = context.authViewGeneration;
  context.loadWeeklyEligibility(generation);
  const request = take('/api/coaching/weekly-eligibility');
  context.authViewGeneration += 1;
  context.clearWeeklyEligibility();
  request.resolve(payload());
  await flush();
  assert.equal(body(), '');
  assert.equal(status(), '');
});

await check('a failed read clears the previous verdict and explains itself', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve(payload());
  await flush();
  assert.notEqual(body(), '');
  context.loadWeeklyEligibility(context.authViewGeneration);
  const failing = take('/api/coaching/weekly-eligibility');
  failing.reject(Object.assign(new Error('Network unreachable'), { status: 0 }));
  await flush();
  assert.equal(body(), '');
  assert.match(status(), /Could not check weekly recommendations: Network unreachable/);
});

await check('a response without an eligibility block renders no invented verdict', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  take('/api/coaching/weekly-eligibility').resolve({ date: '2026-08-20' });
  await flush();
  assert.equal(body(), '');
  assert.match(status(), /unavailable for this date/);
});

await check('logout wipes the private verdict and invalidates anything in flight', async () => {
  resetElements();
  context.loadWeeklyEligibility(context.authViewGeneration);
  const request = take('/api/coaching/weekly-eligibility');
  context.clearWeeklyEligibility();
  request.resolve(payload());
  await flush();
  assert.equal(body(), '');
  assert.equal(status(), '');
});

await check('a logout in progress refuses to start a new private read', async () => {
  resetElements();
  context.logoutPending = true;
  context.loadWeeklyEligibility(context.authViewGeneration);
  assert.equal(pending.length, 0);
  assert.equal(status(), '');
  context.logoutPending = false;
});

console.log(`${checks} checks passed`);
