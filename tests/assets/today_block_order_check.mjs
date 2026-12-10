// Executable S3 regression harness for the shipped Today command center.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

function between(start, end) {
  const after = html.split(start, 2)[1];
  assert.ok(after, `missing start marker: ${start}`);
  return after.split(end, 1)[0];
}

class FakeClassList {
  constructor(values = []) { this.values = new Set(values); }
  add(value) { this.values.add(value); }
  remove(value) { this.values.delete(value); }
  contains(value) { return this.values.has(value); }
  toggle(value, force) {
    const enabled = force === undefined ? !this.values.has(value) : Boolean(force);
    if (enabled) this.values.add(value); else this.values.delete(value);
    return enabled;
  }
}

function fakeElement(id, classes = [], attrs = {}) {
  return {
    id,
    classList: new FakeClassList(classes),
    attrs: new Map(Object.entries(attrs)),
    textContent: '',
    innerHTML: '',
    removed: false,
    setAttribute(name, value = '') { this.attrs.set(name, String(value)); },
    removeAttribute(name) { this.attrs.delete(name); },
    hasAttribute(name) { return this.attrs.has(name); },
    getAttribute(name) { return this.attrs.get(name) ?? null; },
    remove() { this.removed = true; },
    insertAdjacentHTML(_position, value) { this.innerHTML += value; },
  };
}

let clockDay = '2026-08-03';
const rail = fakeElement('day-loop-rail', ['day-loop-rail'], { tabindex: '-1' });
const rows = {
  checkin: fakeElement('open-readiness', ['day-loop-row']),
  food: fakeElement('today-log-food', ['day-loop-row']),
  train: fakeElement('today-start-workout', ['day-loop-row']),
  weigh: fakeElement('today-log-weigh', ['day-loop-row']),
};
const elements = {
  '#day-loop-rail': rail,
  '#today-status-error': fakeElement('today-status-error', ['snapshot-error', 'hidden']),
  '#today-status-error-message': fakeElement('today-status-error-message'),
  '#today-food-status': fakeElement('today-food-status'),
  '#today-food-detail': fakeElement('today-food-detail'),
  '#today-train-status': fakeElement('today-train-status'),
  '#today-train-detail': fakeElement('today-train-detail'),
  '#today-weigh-status': fakeElement('today-weigh-status'),
  '#today-weigh-detail': fakeElement('today-weigh-detail'),
  '#today-status-retry': fakeElement('today-status-retry'),
};

const helpers = between('// >>> TODAY_SNAPSHOT_HELPERS', '// <<< TODAY_SNAPSHOT_HELPERS');
const nutrients = between('// >>> NUTRIENT_KNOWLEDGE_UI', '// <<< NUTRIENT_KNOWLEDGE_UI');
const renderers = 'function renderRailGoalValue' + between('function renderRailGoalValue', '    function concealCoachNote');
const context = {
  console,
  requestAnimationFrame: callback => callback(),
  fmtNutrient: value => String(value),
  escapeHtml: value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
  // S18B: the Weight row's sheet prefills from the last weigh-in the server
  // reported here, so the rail render is where that number is remembered.
  rememberLatestWeighIn() {},
  // S28/B14: the day the restored snapshot is checked against.
  localDateYmd: () => clockDay,
  $: selector => {
    const rowMatch = /^\[data-loop-row="([^"]+)"\]$/.exec(selector);
    if (rowMatch) return rows[rowMatch[1]] || null;
    return elements[selector] || null;
  },
};
vm.createContext(context);
vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
vm.runInContext(html.slice(html.indexOf('    function updateTodayStatusSentence('), html.indexOf('    function renderTodayStatus(')), context);
vm.runInContext(`${helpers}\n${nutrients}\n${renderers}`, context);

assert(html.indexOf('id="today-now"') < html.indexOf('id="day-loop-rail"'));
assert(html.indexOf('id="day-loop-rail"') < html.indexOf('id="weekly-today-strip"'));
assert(html.indexOf('id="weekly-today-strip"') < html.indexOf('class="all-stats-card"'));

context.renderTodayStatus({
  today: '2026-08-03',
  nutrition: {
    calories: 500,
    protein_g: 30,
    nutrient_knowledge: {
      calories: {known_total: 500, known_count: 1, unknown_count: 0, unverified_count: 0, value: 500},
      protein_g: {known_total: 30, known_count: 1, unknown_count: 0, unverified_count: 0, value: 30},
    },
  },
  latest_weight: { date: '2026-08-03', weight_kg: 78.4 },
  latest_workout: { date: '2026-08-03', title: 'Legs' },
  goals: { calorie_target: 2000, protein_target_g: 150, workouts_per_week: 4 },
  trends: { workouts_7d: { count: 3 } },
});
assert.match(elements['#today-food-status'].innerHTML, /nutrient-label">Calories<\/span><span class="nutrient-value">500 kcal/);
assert.match(elements['#today-food-status'].innerHTML, /nutrient-label">Protein<\/span><span class="nutrient-value">30 g/);
assert.equal(elements['#today-food-detail'].textContent, '');
assert.equal(elements['#today-train-status'].textContent, 'Done today');
assert.equal(elements['#today-weigh-status'].textContent, '78.4 kg');
assert.equal(rows.train.classList.contains('is-complete'), true);
assert.equal(rows.weigh.classList.contains('is-complete'), true);

context.renderTodayStatusError();
assert.equal(elements['#today-status-error'].classList.contains('hidden'), false);
assert.equal(elements['#today-status-error-message'].textContent, "Couldn't load today's summary.");
assert.equal(rail.getAttribute('tabindex'), '-1');
// S28/B14 (visual review s04): the failure is one sentence in one place. The
// rows still hold the day the server last described rather than three copies
// of the apology the banner is already making.
assert.equal(elements['#today-train-status'].textContent, 'Done today');
assert.equal(elements['#today-weigh-status'].textContent, '78.4 kg');
assert.match(elements['#today-food-status'].innerHTML, /500 kcal/);
for (const key of ['#today-food-status', '#today-train-status', '#today-weigh-status',
                   '#today-food-detail', '#today-train-detail', '#today-weigh-detail']) {
  assert.doesNotMatch(`${elements[key].textContent}${elements[key].innerHTML}`, /Couldn't load/);
}

// ...and across midnight, yesterday's numbers are not restored as today's:
// with no snapshot for the day on the clock the rows are empty, not apologetic.
clockDay = '2026-08-04';
context.renderTodayStatusLoading();
context.renderTodayStatusError();
assert.equal(elements['#today-food-status'].textContent, '');
assert.equal(elements['#today-train-status'].textContent, '');
assert.equal(elements['#today-weigh-status'].textContent, '');
assert.equal(elements['#today-status-error-message'].textContent, "Couldn't load today's summary.");

console.log('today command center block order/status checks passed');
