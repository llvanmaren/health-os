// The weekly review's cardio line, against the shipped WEEKLY_REVIEW block.
//
// Two things have to be true at once for an additive payload field: the line
// appears, exactly once, with the server's own numbers when the week carries
// cardio — and a payload written before cardio existed still renders the whole
// card, with no cardio line and no "undefined" anywhere in it.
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

// A week exactly as a pre-cardio server wrote it: no `cardio` key anywhere.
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

const withCardio = minutes => {
  const data = structuredClone(legacy);
  data.weeks.current_week.cardio = {
    status: 'known', total_minutes: minutes, session_count: 2,
    days_with_a_session: 2, source_type: 'cardio_sessions',
    derivation: 'sum_logged_cardio_minutes_v1',
  };
  return data;
};

await check('a pre-cardio payload renders the whole card with no cardio line', async () => {
  const markup = await render(legacy);
  if (!markup.includes('cut-review-summary')) throw new Error('the card did not render at all');
  if (!markup.includes('<strong>3</strong>')) throw new Error('the workout count went missing');
  if (markup.includes('cut-review-cardio')) throw new Error('a cardio line was invented from nothing');
  if (markup.includes('min cardio')) throw new Error('cardio copy appeared without a cardio payload');
  if (markup.includes('undefined') || markup.includes('NaN')) throw new Error('an absent field leaked into the card');
});

await check("the week's own minutes are shown, once, beside the workout count", async () => {
  const markup = await render(withCardio(53));
  const lines = markup.match(/<p class="cut-review-value cut-review-cardio">[^<]*<\/p>/g) || [];
  if (lines.length !== 1) throw new Error(`expected exactly one cardio line, found ${lines.length}`);
  if (!lines[0].includes('53 min cardio · 2 sessions')) throw new Error(`unexpected cardio line: ${lines[0]}`);
  // It belongs to Training, after the workout counts, not to another section.
  if (markup.indexOf('cut-review-cardio') < markup.indexOf('the week before')) {
    throw new Error('the cardio line was placed above the workout counts');
  }
  if (markup.indexOf('<h3>Training</h3>') > markup.indexOf('cut-review-cardio')) {
    throw new Error('the cardio line escaped the Training section');
  }
});

await check('one session reads "session", and a known zero is still shown', async () => {
  const single = withCardio(30);
  single.weeks.current_week.cardio.session_count = 1;
  if (!(await render(single)).includes('30 min cardio · 1 session<')) throw new Error('singular copy missing');
  const none = withCardio(0);
  none.weeks.current_week.cardio.session_count = 0;
  if (!(await render(none)).includes('0 min cardio · 0 sessions')) throw new Error('a known zero must say zero');
});

await check('a cardio block that does not say known is not quoted', async () => {
  for (const broken of [
    { status: 'unknown', total_minutes: 40, session_count: 1 },
    { status: 'known', total_minutes: null, session_count: 1 },
    { status: 'known', total_minutes: 40.5, session_count: 1 },
    { status: 'known', total_minutes: -5, session_count: 1 },
    { status: 'known', total_minutes: 40, session_count: null },
    { status: 'known', total_minutes: 40, session_count: -1 },
    { status: 'known', total_minutes: '40', session_count: 1 },
  ]) {
    const data = structuredClone(legacy);
    data.weeks.current_week.cardio = broken;
    const markup = await render(data);
    if (markup.includes('cut-review-cardio')) {
      throw new Error(`an unusable cardio block was quoted: ${JSON.stringify(broken)}`);
    }
    if (!markup.includes('cut-review-summary')) throw new Error('the rest of the card must still render');
  }
});

console.log(`${count} checks passed`);
