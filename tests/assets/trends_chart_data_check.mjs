// Deterministic harness for the pure Trends chart data-shaping helpers:
// buildWeightTrend and buildActivityCalendarView. Extracts the shipped
// TRENDS_HISTORY block from index.html so it tests exactly what runs in the
// browser. No DOM, no network — pure data in, structured data out.
//
// Run: node tests/assets/trends_chart_data_check.mjs
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';

const html = fs.readFileSync(path.join(process.cwd(), 'app/static/index.html'), 'utf8') + '\n' + fs.readFileSync(path.join(process.cwd(), 'app/static/app.js'), 'utf8');

function extractMarker(name) {
  const match = html.match(new RegExp(`// >>> ${name}([\\s\\S]*?)// <<< ${name}`));
  assert.ok(match, `${name} marker block not found in index.html`);
  return match[1];
}

const block = extractMarker('TRENDS_HISTORY');
const helpers = new Function(`
  ${html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader('))}
  const $ = () => ({ innerHTML: '', textContent: '' });
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  let historyLists = { innerHTML: '' };
  let latestHistory = null;
  let historyRequestId = 0;
  let authViewGeneration = 0;
  let logoutPending = false;
  function renderWorkoutHistory() {}
  async function api() { return {}; }
  ${block}
  return { buildWeightTrend, buildActivityCalendarView, renderWeightTrendChart, renderActivityCalendarChart };
`)();
const { buildWeightTrend, buildActivityCalendarView, renderWeightTrendChart, renderActivityCalendarChart } = helpers;

// --- buildWeightTrend -------------------------------------------------

// Fewer than two valid points is explicit insufficient-data, never a fake flat chart.
assert.equal(buildWeightTrend([]).insufficient, true);
assert.equal(buildWeightTrend([]).points.length, 0);
assert.match(buildWeightTrend([]).caption, /not enough weight history/i);
assert.equal(buildWeightTrend([{ date: '2026-08-01', weight_kg: 80 }]).insufficient, true);

// Malformed/non-finite/null weights are omitted, not rendered as zero/NaN.
const malformed = buildWeightTrend([
  { date: '2026-08-01', weight_kg: 80 },
  { date: '2026-08-02', weight_kg: null },
  { date: '2026-08-03', weight_kg: NaN },
  { date: '2026-08-04', weight_kg: 'not-a-number' },
  { date: '2026-08-05', weight_kg: 0 },
  { date: '2026-08-06', weight_kg: -5 },
  { date: '2026-08-07', weight_kg: 81 },
]);
assert.equal(malformed.insufficient, false);
assert.equal(malformed.points.length, 2, 'only the two genuinely finite positive weights count');
assert.deepEqual(malformed.points.map(p => p.weight_kg), [80, 81]);
assert.doesNotMatch(malformed.caption, /NaN/);

// Entries with a malformed or calendar-impossible date are omitted, never treated as day zero.
const badDate = buildWeightTrend([
  { date: '2026-08-01', weight_kg: 80 },
  { date: 'not-a-date', weight_kg: 999 },
  { date: '2026-99-99', weight_kg: 998 },
  { date: '2026-02-30', weight_kg: 997 },
  { date: '2026-08-02', weight_kg: 82 },
]);
assert.equal(badDate.points.length, 2);
assert.deepEqual(badDate.points.map(p => p.weight_kg), [80, 82]);

// Unsorted input becomes chronological (ascending by date).
const unsorted = buildWeightTrend([
  { date: '2026-08-20', weight_kg: 78 },
  { date: '2026-08-01', weight_kg: 82 },
  { date: '2026-08-10', weight_kg: 80 },
]);
assert.deepEqual(unsorted.points.map(p => p.date), ['2026-08-01', '2026-08-10', '2026-08-20']);
assert.equal(unsorted.first.date, '2026-08-01');
assert.equal(unsorted.last.date, '2026-08-20');
assert.match(unsorted.caption, /2026-08-01/);
assert.match(unsorted.caption, /2026-08-20/);
assert.match(unsorted.caption, /down/i, 'weight dropped from 82 to 78 so the trend reads as down');
assert.match(unsorted.caption, /latest 8 body records/i, 'caption must disclose the bounded history window');
for (const point of unsorted.points) {
  assert.match(unsorted.caption, new RegExp(`${point.date}: ${point.weight_kg} kg`), 'caption must expose every plotted weight point to assistive technology');
}

// A flat trend is described honestly as flat, not up or down.
const flat = buildWeightTrend([
  { date: '2026-08-01', weight_kg: 80 },
  { date: '2026-08-10', weight_kg: 80 },
]);
assert.match(flat.caption, /flat/i);

// --- buildActivityCalendarView -----------------------------------------

function calendarPayload(over = {}) {
  const days = [];
  const start = Date.UTC(2026, 5, 8);
  for (let i = 0; i < 84; i += 1) {
    const date = new Date(start + i * 86400000).toISOString().slice(0, 10);
    const sessions = date === '2026-08-18' ? 1 : date === '2026-08-20' ? 2 : 0;
    days.push({ date, sessions, future: date > '2026-08-27' });
  }
  return {
    start_date: '2026-06-08', end_date: '2026-08-30', as_of: '2026-08-27',
    weeks: 12, days, total_sessions: 3, logged_day_count: 2, ...over,
  };
}

// Every one of the 84 days remains represented, including truthful gaps.
const calendar = buildActivityCalendarView(calendarPayload());
assert.equal(calendar.empty, false);
assert.equal(calendar.weeks.length, 12);
assert.equal(calendar.weeks.flat().length, 84);
assert.equal(calendar.totalSessions, 3);
assert.equal(calendar.loggedDayCount, 2);
assert.match(calendar.summary, /last 12 weeks/i);
assert.match(calendar.summary, /3 sessions/);
assert.match(calendar.detail, /2026-08-20: 2 sessions/);
assert.match(calendar.detail, /days without a color are not logged/i);

// Empty history is a neutral 84-day grid, not twelve invented training days.
const neutralDays = calendarPayload().days.map(day => ({ ...day, sessions: 0 }));
const emptyCalendar = buildActivityCalendarView(calendarPayload({ days: neutralDays, total_sessions: 0, logged_day_count: 0 }));
assert.equal(emptyCalendar.empty, false);
assert.equal(emptyCalendar.totalSessions, 0);
assert.match(emptyCalendar.detail, /no sessions logged/i);

// Future days are forced neutral by the view even if malformed input claims sessions.
const futureClaim = calendarPayload();
futureClaim.days[83] = { date: '2026-08-30', sessions: 9, future: true };
const safeFuture = buildActivityCalendarView(futureClaim);
assert.equal(safeFuture.weeks[11][6].future, true);
assert.equal(safeFuture.weeks[11][6].sessions, 0);

// Malformed dates are omitted, and a crafted raw date never reaches rendered markup.
const malformedCalendar = calendarPayload();
malformedCalendar.days.push({ date: '2026-08-20<img src=x onerror=alert(1)>', sessions: 9, future: false });
const safeView = buildActivityCalendarView(malformedCalendar);
assert.equal(safeView.weeks.flat().length, 84);
assert.doesNotMatch(renderActivityCalendarChart(safeView), /<img/);

// Dense weight data plots every point but uses deterministic collision-safe visible labels.
const denseDates = ['2026-06-10', '2026-06-12', '2026-06-14', '2026-07-01', '2026-07-18', '2026-08-01', '2026-08-20', '2026-08-26'];
const denseTrend = buildWeightTrend(denseDates.map((date, i) => ({
  date,
  weight_kg: 80 + i / 10,
})));
const denseSvg = renderWeightTrendChart(denseTrend);
assert.equal(Array.from(denseSvg.matchAll(/<circle /g)).length, 8, 'every point remains plotted');
assert.ok(Array.from(denseSvg.matchAll(/class="trend-point-label"/g)).length < 8, 'overlapping visible labels are deterministically suppressed');
const denseXAxisXs = Array.from(denseSvg.matchAll(/<text x="([0-9.]+)"[^>]+class="trend-axis-label trend-axis-x"/g), match => Number(match[1]));
for (let i = 1; i < denseXAxisXs.length; i += 1) {
  assert.ok(denseXAxisXs[i] - denseXAxisXs[i - 1] >= 34, `x-axis labels must not crowd: ${denseXAxisXs[i - 1]} vs ${denseXAxisXs[i]}`);
}
assert.match(denseTrend.caption, /2026-08-26: 80.7 kg/, 'every value remains available in the accessible detail');

console.log('trends chart data helpers: all assertions passed');
