// The weekly review's checklist line, against the shipped WEEKLY_REVIEW block.
//
// Two things have to be true at once for an additive payload field: the line
// appears, exactly once, with the server's own numbers when the week carries a
// checklist — and a payload written before the checklist existed still renders
// the whole card, with no checklist line and no "undefined" anywhere in it.
//
// A week with nothing on the list is the third case, and it is the one worth
// being careful about: 0 of 0 items is not 0 %, so that week must show no line
// at all rather than a percentage the owner could read as a failed week.
import fs from 'node:fs';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const start = '// >>> WEEKLY_REVIEW';
const end = '// <<< WEEKLY_REVIEW';
if (!html.includes(start) || !html.includes(end)) throw new Error('weekly review block not found');
const source = html.split(start, 2)[1].split(end, 1)[0];

class FakeElement {
  constructor() { this._html = ''; this.hidden = false; this.textContent = ''; this.handlers = {}; }
  set innerHTML(value) { this._html = String(value); }
  get innerHTML() { return this._html; }
  addEventListener(type, fn) { this.handlers[type] = fn; }
  querySelector() { return null; }
  scrollIntoView() {}
  focus() {}
}

const elements = new Map([
  ['today-weekly-review', new FakeElement()],
  ['weekly-review', new FakeElement()],
  ['weekly-review-status', new FakeElement()],
  ['weekly-recommendation', new FakeElement()],
  ['cut-review-heading', new FakeElement()],
  ['profile-weight-direction', new FakeElement()],
  ['goal-calories', new FakeElement()],
]);
let queue = [];
const deps = {
  get(selector) { return elements.get(selector.replace(/^#/, '')) || null; },
  api() { return queue.shift(); },
  navigate() {},
  decide() {},
  note() {},
};
const factory = new Function('deps', `
  const $ = selector => deps.get(selector);
  const api = (...args) => deps.api(...args);
  var workoutWeightFromKg = (value, unit) => String(unit === 'lb' ? Math.round(value * 2.2046226218 * 10) / 10 : value);
  const localDateYmd = () => '2026-11-02';
  const escapeHtml = value => String(value).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[ch]));
  let authViewGeneration = 1;
  let logoutPending = false;
  let weeklyReviewRequestId = 0;
  const switchTab = target => deps.navigate('tab:' + target);
  const openSettingsView = name => deps.navigate('settings:' + name);
  const decideCoachingSuggestion = button => deps.decide(button);
  const requestCoachingNote = (payload, generation) => deps.note({ payload, generation });
  const clearCoachingNote = () => deps.note(null);
  ${source}
  return { loadWeeklyReview };
`);
const app = factory(deps);

let count = 0;
async function check(name, fn) {
  await fn();
  count += 1;
  console.log(`ok - ${name}`);
}

// A week exactly as a pre-checklist server wrote it: no `checklist` key.
const legacy = {
  state: 'ready',
  date: '2026-11-02',
  weeks: {
    current_week: {
      start: '2026-10-26', end: '2026-11-01',
      workouts: { status: 'known', completed_sessions: 3 },
      nutrition: { status: 'partial', known_days: 5, calendar_days: 7, verified_average_calories: 2200, verified_average_protein_g: 150, verified_calorie_days: 5, verified_protein_days: 5, incomplete_calorie_days: 0, incomplete_protein_days: 0 },
      body_weight: { status: 'known', observations: 2, earliest: { weight_kg: 80.2 }, latest: { weight_kg: 79.9 } },
      readiness: { status: 'partial', checkin_days: 3, energy: { days: 3, average: 3.3 }, soreness: { days: 3, average: 2.0 }, hunger: { days: 2, average: 3.5 } },
    },
    comparison_week: {
      start: '2026-10-19', end: '2026-10-25',
      workouts: { status: 'known', completed_sessions: 2 },
      nutrition: { status: 'partial', known_days: 3, calendar_days: 7, verified_average_calories: 2100, verified_average_protein_g: 140, verified_calorie_days: 3, verified_protein_days: 3, incomplete_calorie_days: 0, incomplete_protein_days: 0 },
      body_weight: { status: 'known', observations: 2, earliest: { weight_kg: 80.8 }, latest: { weight_kg: 80.5 } },
      readiness: { status: 'partial', checkin_days: 2, energy: { days: 2, average: 3.0 }, soreness: { days: 2, average: 2.5 }, hunger: { days: 0, average: null } },
    },
  },
  safety: { state: 'clear' },
  prior_cycle: { evaluation: 'observation_only', decision: { decision: 'accept' }, confirmation: { reported_status: 'followed' }, current_evidence: { observed_sessions: 3 } },
  current_proposal: { state: 'stored', comparison: { state: 'classified', category: 'keep' }, cta: { supported: false } },
};

async function render(data) {
  queue = [Promise.resolve(data)];
  await app.loadWeeklyReview(1);
  return elements.get('weekly-review').innerHTML;
}

const withChecklist = (percent, daysComplete, overrides = {}) => {
  const data = structuredClone(legacy);
  data.weeks.current_week.checklist = {
    status: 'known', percent_done: percent, items_expected: 14, items_done: 3,
    days_complete: daysComplete, days_with_items: 7, days_in_week: 7,
    source_type: 'checklist_completions',
    derivation: 'checklist_ticks_over_active_item_days_v1',
    ...overrides,
  };
  return data;
};

const METRIC = /<div class="weekly-review-metric"><span class="weekly-review-metric-label">Checklist<\/span><strong>([^<]*)<\/strong><span class="weekly-review-metric-detail">([^<]*)<\/span><\/div>/g;

await check('a pre-checklist payload renders the whole card with no checklist line', async () => {
  const markup = await render(legacy);
  if (!markup.includes('cut-review-summary')) throw new Error('the card did not render at all');
  if (!markup.includes('<strong>3</strong>')) throw new Error('the workout count went missing');
  if (markup.includes('Checklist')) throw new Error('a checklist line was invented from nothing');
  if (markup.includes('undefined') || markup.includes('NaN')) throw new Error('an absent field leaked into the card');
});

await check("the week's own percentage and complete days are shown, once", async () => {
  const markup = await render(withChecklist(21, 1));
  const lines = [...markup.matchAll(METRIC)];
  if (lines.length !== 1) throw new Error(`expected exactly one checklist line, found ${lines.length}`);
  if (lines[0][1] !== '21% of items done') throw new Error(`unexpected value: ${lines[0][1]}`);
  if (lines[0][2] !== '1/7 days complete') throw new Error(`unexpected detail: ${lines[0][2]}`);
  // It is one of the reviewed week's own metrics, after the weight it follows.
  if (markup.indexOf('>Checklist<') < markup.indexOf('>Weight<')) {
    throw new Error('the checklist line was placed above the metrics it follows');
  }
});

await check('a complete week and an untouched week both read honestly', async () => {
  const full = [...(await render(withChecklist(100, 7))).matchAll(METRIC)][0];
  if (full[1] !== '100% of items done' || full[2] !== '7/7 days complete') {
    throw new Error(`a complete week must say so: ${full[1]} / ${full[2]}`);
  }
  const none = [...(await render(withChecklist(0, 0))).matchAll(METRIC)][0];
  if (none[1] !== '0% of items done' || none[2] !== '0/7 days complete') {
    throw new Error(`a week with items and no ticks must say zero: ${none[1]} / ${none[2]}`);
  }
});

await check('a week with nothing on the list shows no line at all', async () => {
  const data = structuredClone(legacy);
  data.weeks.current_week.checklist = {
    status: 'no_items', percent_done: null, items_expected: 0, items_done: 0,
    days_complete: 0, days_with_items: 0, days_in_week: 7,
    source_type: 'checklist_completions',
    derivation: 'checklist_ticks_over_active_item_days_v1',
  };
  const markup = await render(data);
  if (markup.includes('Checklist')) throw new Error('0 of 0 items was reported as a percentage');
  if (!markup.includes('cut-review-summary')) throw new Error('the rest of the card must still render');
});

await check('a checklist block that does not say known is not quoted', async () => {
  for (const broken of [
    { status: 'unknown', percent_done: 50, days_complete: 3, days_in_week: 7 },
    { status: 'known', percent_done: null, days_complete: 3, days_in_week: 7 },
    { status: 'known', percent_done: 50.5, days_complete: 3, days_in_week: 7 },
    { status: 'known', percent_done: -5, days_complete: 3, days_in_week: 7 },
    { status: 'known', percent_done: '50', days_complete: 3, days_in_week: 7 },
    { status: 'known', percent_done: 50, days_complete: null, days_in_week: 7 },
    { status: 'known', percent_done: 50, days_complete: -1, days_in_week: 7 },
    { status: 'known', percent_done: 50, days_complete: 3, days_in_week: 0 },
    { status: 'known', percent_done: 50, days_complete: 3, days_in_week: null },
  ]) {
    const data = structuredClone(legacy);
    data.weeks.current_week.checklist = broken;
    const markup = await render(data);
    if (markup.includes('Checklist')) {
      throw new Error(`an unusable checklist block was quoted: ${JSON.stringify(broken)}`);
    }
    if (!markup.includes('cut-review-summary')) throw new Error('the rest of the card must still render');
  }
});

console.log(`${count} checks passed`);
