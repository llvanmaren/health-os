// Executable DOM harness for the shipped Trends history/chart JS (issue #41
// v52 correction). Runs the real TRENDS_HISTORY block extracted from
// app/static/index.html against fake elements and a mock api(). It proves the
// first Trends tap performs exactly two authenticated read-only GETs (bounded
// recent logs + truthful 12-week calendar), stale/superseded responses cannot
// repaint private content, and logout clears every visible and accessible
// chart surface immediately.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = html.split('// >>> TRENDS_HISTORY', 2)[1].split('// <<< TRENDS_HISTORY', 1)[0];

function control() {
  return { value: '', textContent: '', innerHTML: '' };
}

const SELECTORS = [
  '#weight-trend-chart', '#weight-trend-caption', '#weight-trend-detail',
  '#workout-activity-chart', '#workout-activity-caption', '#workout-activity-detail',
];
let els = {};
const stateEvents = [];
function resetElements() {
  els = {};
  for (const selector of SELECTORS) els[selector] = control();
  stateEvents.length = 0;
}
resetElements();

const requests = [];
const context = {
  console, Date, Math, Object, Array, String, JSON, Number,
  logoutPending: false,
  authViewGeneration: 0,
  historyRequestId: 0,
  historyLists: control(),
  latestHistory: null,
  $: selector => els[selector] || null,
  renderTabState: (selector, kind, message) => stateEvents.push({ selector, kind, message }),
  clearTabState: selector => stateEvents.push({ selector, kind: 'clear', message: '' }),
  escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
  renderWorkoutHistory: () => {},
  api: (path, options) => {
    const request = { path, options };
    requests.push(request);
    return new Promise((resolve, reject) => { request.resolve = resolve; request.reject = reject; });
  },
};
// Unrelated extracted legacy seam: real explorer integration has its own harness.
context.weightExplorer = { clear() {}, load() {} };
// Explicit synthetic extraction dependency, not a native API response.
const trendsLifecycle = { loads: 0, clears: 0 };
context.trendsExploration = { load() { trendsLifecycle.loads++; }, clear() { trendsLifecycle.clears++; } };
vm.createContext(context);
vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
vm.runInContext(block, context);
// The visible explorer no longer renders weights from bounded recent history.
// Preserve the old renderer's data/geometry assertions as characterization only;
// this adapter is called inside the shipped history auth/request ownership guard.
// The separate real-module integration harness proves the replacement path.
const shippedRenderHistory = context.renderHistory;
context.renderHistory = data => {
  shippedRenderHistory(data);
  context.renderWeightTrend(data);
};

function takePair() {
  assert.equal(requests.length, 2, `expected exactly two in-flight reads, saw ${requests.length}`);
  const pair = requests.splice(0, 2);
  const history = pair.find(request => request.path === '/api/history?limit=8');
  const calendar = pair.find(request => request.path === '/api/activity-calendar');
  assert.ok(history, 'bounded recent-history request missing');
  assert.ok(calendar, 'truthful activity-calendar request missing');
  return { history, calendar };
}

function historyPayload(over = {}) {
  return {
    nutrition_days: [],
    body_metrics: [
      { id: 1, date: '2026-08-01', weight_kg: 82.4 },
      { id: 2, date: '2026-08-20', weight_kg: 80.1 },
    ],
    workouts: [
      { id: 1, date: '2026-08-18', title: 'Legs', set_count: 5 },
      { id: 2, date: '2026-08-20', title: 'Push', set_count: 4 },
    ],
    ...over,
  };
}

function calendarPayload(sessionsByDate = { '2026-08-18': 1, '2026-08-20': 1 }, over = {}) {
  const days = [];
  const start = Date.UTC(2026, 5, 8);
  for (let i = 0; i < 84; i += 1) {
    const date = new Date(start + i * 86400000).toISOString().slice(0, 10);
    const future = date > '2026-08-27';
    days.push({ date, sessions: future ? 0 : (sessionsByDate[date] || 0), future });
  }
  const totalSessions = Object.values(sessionsByDate).reduce((sum, count) => sum + count, 0);
  const loggedDayCount = Object.values(sessionsByDate).filter(count => count > 0).length;
  return {
    start_date: '2026-06-08', end_date: '2026-08-30', as_of: '2026-08-27', weeks: 12,
    days, total_sessions: totalSessions, logged_day_count: loggedDayCount, ...over,
  };
}

let checks = 0;
function check(name, fn) {
  return Promise.resolve(fn()).then(() => { checks += 1; console.log(`ok - ${name}`); });
}

await check('the first Trends tap issues exactly two read-only GETs and no mutation', async () => {
  resetElements();
  requests.length = 0;
  const load = context.loadHistory();
  const pair = takePair();
  assert.equal(pair.history.options, undefined);
  assert.equal(pair.calendar.options, undefined);
  pair.history.resolve(historyPayload());
  pair.calendar.resolve(calendarPayload());
  await load;
  assert.equal(requests.length, 0);
});

await check('a successful refresh replaces both charts and accessible equivalents coherently', async () => {
  resetElements();
  requests.length = 0;
  const load = context.loadHistory();
  const pair = takePair();
  pair.history.resolve(historyPayload());
  pair.calendar.resolve(calendarPayload());
  await load;
  assert.notEqual(els['#weight-trend-chart'].innerHTML, '');
  assert.match(els['#weight-trend-caption'].textContent, /2026-08-01/);
  assert.match(els['#weight-trend-caption'].textContent, /2026-08-20/);
  assert.match(els['#weight-trend-detail'].textContent, /2026-08-20: 80.1 kg/);
  assert.notEqual(els['#workout-activity-chart'].innerHTML, '');
  assert.match(els['#workout-activity-caption'].textContent, /2 sessions/);
  assert.match(els['#workout-activity-detail'].textContent, /days without a color are not logged/i);
});

await check('fewer than two valid weight points renders an explicit insufficient-data caption', async () => {
  resetElements();
  requests.length = 0;
  const load = context.loadHistory();
  const pair = takePair();
  pair.history.resolve(historyPayload({ body_metrics: [{ id: 1, date: '2026-08-01', weight_kg: 80 }] }));
  pair.calendar.resolve(calendarPayload());
  await load;
  assert.match(els['#weight-trend-caption'].textContent, /not enough weight history/i);
});

await check('an empty calendar renders a truthful neutral period instead of apparent daily training', async () => {
  resetElements();
  requests.length = 0;
  const load = context.loadHistory();
  const pair = takePair();
  pair.history.resolve(historyPayload({ workouts: [] }));
  pair.calendar.resolve(calendarPayload({}));
  await load;
  assert.match(els['#workout-activity-caption'].textContent, /0 sessions/);
  assert.match(els['#workout-activity-detail'].textContent, /no sessions logged/i);
  assert.equal(Array.from(els['#workout-activity-chart'].innerHTML.matchAll(/calendar-level-[123]/g)).length, 3, 'only the three legend swatches may use colored levels');
});

await check('weight points use chronological distance rather than equal index spacing', () => {
  const trend = context.buildWeightTrend([
    { id: 1, date: '2026-08-01', weight_kg: 82 },
    { id: 2, date: '2026-08-02', weight_kg: 81 },
    { id: 3, date: '2026-08-31', weight_kg: 80 },
  ]);
  const chart = context.renderWeightTrendChart(trend);
  const xs = Array.from(chart.matchAll(/<circle cx="([0-9.]+)"/g), match => Number(match[1]));
  assert.equal(xs.length, 3);
  assert.equal(xs[0], 34);
  assert.equal(xs[2], 310);
  assert.ok(xs[1] < 50, `Aug 2 should sit near Aug 1 on a 31-day axis, got x=${xs[1]}`);
});

await check('a history-only failure clears weight/history but preserves a successful calendar', async () => {
  resetElements();
  requests.length = 0;
  const load = context.loadHistory();
  const pair = takePair();
  pair.calendar.resolve(calendarPayload({ '2026-08-24': 4 }));
  pair.history.reject(new Error('History unavailable'));
  await assert.rejects(load, error => {
    assert.equal(error.healthOsHistoryUnavailable, true);
    assert.equal(error.healthOsCalendarUnavailable, false);
    return /History unavailable/.test(error.message);
  });
  assert.equal(els['#weight-trend-chart'].innerHTML, '');
  assert.equal(els['#weight-trend-caption'].textContent, '');
  assert.equal(els['#weight-trend-detail'].textContent, '');
  assert.equal(context.historyLists.innerHTML, '');
  assert.notEqual(els['#workout-activity-chart'].innerHTML, '');
  assert.match(els['#workout-activity-caption'].textContent, /4 sessions/);
  assert.match(stateEvents.at(-1).message, /Training calendar is still available/);
});

await check('a calendar-only failure preserves successful weight/history and clears only the calendar', async () => {
  resetElements();
  requests.length = 0;
  const load = context.loadHistory();
  const pair = takePair();
  pair.history.resolve(historyPayload());
  pair.calendar.reject(new Error('Calendar unavailable'));
  await assert.rejects(load, error => {
    assert.equal(error.healthOsHistoryUnavailable, false);
    assert.equal(error.healthOsCalendarUnavailable, true);
    return /Calendar unavailable/.test(error.message);
  });
  assert.notEqual(els['#weight-trend-chart'].innerHTML, '');
  assert.match(els['#weight-trend-caption'].textContent, /Weight down/);
  assert.notEqual(context.historyLists.innerHTML, '');
  assert.equal(els['#workout-activity-chart'].innerHTML, '');
  assert.equal(els['#workout-activity-caption'].textContent, '');
  assert.equal(els['#workout-activity-detail'].textContent, '');
  assert.match(stateEvents.at(-1).message, /Recent logs are still available/);
});

await check('a stale failed request cannot clear a newer successful refresh', async () => {
  resetElements();
  requests.length = 0;
  const firstLoad = context.loadHistory();
  const first = takePair();
  const secondLoad = context.loadHistory();
  const second = takePair();
  second.history.resolve(historyPayload());
  second.calendar.resolve(calendarPayload({ '2026-08-24': 4 }));
  await secondLoad;
  first.calendar.resolve(calendarPayload());
  first.history.reject(new Error('Old request failed'));
  await firstLoad;
  assert.match(els['#workout-activity-caption'].textContent, /4 sessions/);
  assert.notEqual(els['#weight-trend-caption'].textContent, '');
});

await check('a response that lands after an auth change is discarded', async () => {
  resetElements();
  requests.length = 0;
  const load = context.loadHistory();
  const pair = takePair();
  context.authViewGeneration += 1;
  context.clearHistory();
  pair.history.resolve(historyPayload());
  pair.calendar.resolve(calendarPayload());
  await load;
  assert.equal(els['#weight-trend-caption'].textContent, '');
  assert.equal(els['#workout-activity-caption'].textContent, '');
});

await check('a superseded in-flight response never overwrites the newer one', async () => {
  resetElements();
  requests.length = 0;
  const firstLoad = context.loadHistory();
  const first = takePair();
  const secondLoad = context.loadHistory();
  const second = takePair();
  second.history.resolve(historyPayload());
  second.calendar.resolve(calendarPayload({ '2026-08-24': 4 }));
  await secondLoad;
  first.history.resolve(historyPayload({ body_metrics: [
    { id: 1, date: '1999-01-01', weight_kg: 99 },
    { id: 2, date: '1999-01-02', weight_kg: 98 },
  ] }));
  first.calendar.resolve(calendarPayload({ '2026-08-01': 1 }));
  await firstLoad;
  assert.match(els['#workout-activity-caption'].textContent, /4 sessions/);
  assert.doesNotMatch(els['#weight-trend-caption'].textContent, /1999/);
});

await check('logout wipes private chart content and invalidates both reads in flight', async () => {
  resetElements();
  requests.length = 0;
  const load = context.loadHistory();
  const pair = takePair();
  context.clearHistory();
  pair.history.resolve(historyPayload());
  pair.calendar.resolve(calendarPayload());
  await load;
  for (const selector of SELECTORS) {
    assert.equal(els[selector].textContent, '');
    assert.equal(els[selector].innerHTML, '');
  }
  assert.equal(context.historyLists.innerHTML, '');
});

await check('a logout in progress refuses to start a new private read', async () => {
  resetElements();
  requests.length = 0;
  context.logoutPending = true;
  await context.loadHistory();
  assert.equal(requests.length, 0);
  context.logoutPending = false;
});

await check('a crafted raw calendar date can never inject markup into the decorative grid', () => {
  const view = context.buildActivityCalendarView(calendarPayload());
  view.weeks[0][0].date = '2026-06-08<img src=x onerror=alert(1)>';
  const chart = context.renderActivityCalendarChart(view);
  assert.doesNotMatch(chart, /<img/);
  assert.doesNotMatch(chart, /onerror/);
});

console.log(`${checks} checks passed`);

assert.ok(trendsLifecycle.clears > 0, "shipped lifecycle clears the explicit Trends dependency");
assert.ok(trendsLifecycle.loads > 0, "history entry loads Trends dependency");
