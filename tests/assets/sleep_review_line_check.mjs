// The weekly review's sleep line and the sleep entry's own arithmetic, against
// the shipped SLEEP_NIGHTS and WEEKLY_REVIEW blocks.
//
// Three things have to be true at once for an additive payload field: the line
// appears, exactly once, with the server's own numbers when the week carries
// sleep; a payload written before sleep existed still renders the whole card,
// with no sleep line and no "undefined" anywhere in it; and a week that logged
// no nights shows no line at all rather than an average of zero.
//
// The second half exercises the shipped entry helpers directly, because the
// one-tap claim is a claim about what the form is prefilled with.
import fs from 'node:fs';

const appJs = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + appJs;

const slice = (text, name) => {
  const start = `// >>> ${name}`;
  const end = `// <<< ${name}`;
  if (!text.includes(start) || !text.includes(end)) throw new Error(`${name} block not found`);
  return text.split(start, 2)[1].split(end, 1)[0];
};

const review = slice(html, 'WEEKLY_REVIEW');
const sleepBlock = slice(appJs, 'SLEEP_NIGHTS');

class FakeElement {
  constructor() { this._html = ''; this.hidden = false; this.textContent = ''; this.value = ''; this.disabled = false; this.handlers = {}; this.classList = new FakeClassList(); }
  set innerHTML(value) { this._html = String(value); }
  get innerHTML() { return this._html; }
  addEventListener(type, fn) { this.handlers[type] = fn; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  scrollIntoView() {}
  focus() {}
}
class FakeClassList {
  constructor() { this.set = new Set(); }
  add(name) { this.set.add(name); }
  remove(name) { this.set.delete(name); }
  contains(name) { return this.set.has(name); }
  toggle(name, on) { if (on) this.add(name); else this.remove(name); }
}

const elements = new Map();
const el = selector => {
  const key = selector.replace(/^#/, '');
  if (!elements.has(key)) elements.set(key, new FakeElement());
  return elements.get(key);
};
for (const key of ['today-weekly-review', 'weekly-review', 'weekly-review-status',
  'weekly-recommendation', 'cut-review-heading', 'profile-weight-direction',
  'goal-calories']) el(key);

let queue = [];
const deps = {
  get(selector) { return el(selector.replace(/^#/, '')); },
  api() { return queue.shift(); },
  navigate() {}, decide() {}, note() {},
};

// The review block and the sleep block share one scope in the shipped app, and
// the review line calls the sleep block's own formatter, so the harness runs
// both rather than reimplementing either.
const factory = new Function('deps', `
  const $ = selector => deps.get(selector);
  const api = (...args) => deps.api(...args);
  var workoutWeightFromKg = (value, unit) => String(unit === 'lb' ? Math.round(value * 2.2046226218 * 10) / 10 : value);
  const localDateYmd = () => '2026-11-02';
  const friendlyDate = value => 'on ' + String(value);
  const setValue = (selector, value) => { deps.get(selector).value = value == null ? '' : String(value); };
  const setMessage = () => {};
  const requestAnimationFrame = fn => fn();
  const document = { activeElement: null };
  const window = { confirm: () => true };
  const escapeHtml = value => String(value).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[ch]));
  let authViewGeneration = 1;
  let logoutPending = false;
  let weeklyReviewRequestId = 0;
  const switchTab = target => deps.navigate('tab:' + target);
  const openSettingsView = name => deps.navigate('settings:' + name);
  const decideCoachingSuggestion = button => deps.decide(button);
  const requestCoachingNote = (payload, generation) => deps.note({ payload, generation });
  const clearCoachingNote = () => deps.note(null);
  ${sleepBlock}
  ${review}
  return {
    loadWeeklyReview,
    sleepDurationMinutes, sleepLengthLabel, sleepLengthEcho: renderSleepLengthEcho,
    fillSleepForm, renderSleepRow,
    setNights(nights) { sleepNights = nights; },
    editingId() { return sleepEditingId; },
  };
`);
const app = factory(deps);

let count = 0;
async function check(name, fn) {
  await fn();
  count += 1;
  console.log(`ok - ${name}`);
}

// A week exactly as a pre-sleep server wrote it: no `sleep` key anywhere.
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
  return el('weekly-review').innerHTML;
}

const withSleep = (averageMinutes, nights = 6) => {
  const data = structuredClone(legacy);
  data.weeks.current_week.sleep = {
    status: 'known', average_duration_min: averageMinutes, nights_logged: nights,
    source_type: 'sleep_nights', derivation: 'average_logged_sleep_minutes_v1',
  };
  return data;
};

await check('a pre-sleep payload renders the whole card with no sleep line', async () => {
  const markup = await render(legacy);
  if (!markup.includes('cut-review-summary')) throw new Error('the card did not render at all');
  if (!markup.includes('<strong>3</strong>')) throw new Error('the workout count went missing');
  if (markup.includes('cut-review-sleep')) throw new Error('a sleep line was invented from nothing');
  if (markup.includes('average sleep')) throw new Error('sleep copy appeared without a sleep payload');
  if (markup.includes('undefined') || markup.includes('NaN')) throw new Error('an absent field leaked into the card');
});

await check("the week's own average is shown, once, in the Training section", async () => {
  const markup = await render(withSleep(444));
  const lines = markup.match(/<p class="cut-review-value cut-review-sleep">[^<]*<\/p>/g) || [];
  if (lines.length !== 1) throw new Error(`expected exactly one sleep line, found ${lines.length}`);
  if (!lines[0].includes('7h 24m average sleep · 6 nights logged')) {
    throw new Error(`unexpected sleep line: ${lines[0]}`);
  }
  if (markup.indexOf('<h3>Training</h3>') > markup.indexOf('cut-review-sleep')) {
    throw new Error('the sleep line escaped the Training section');
  }
  // It reads under the workout counts, not above them.
  if (markup.indexOf('cut-review-sleep') < markup.indexOf('the week before')) {
    throw new Error('the sleep line was placed above the workout counts');
  }
});

await check('one night reads "night", and a whole number of hours drops the minutes', async () => {
  const single = withSleep(480, 1);
  if (!(await render(single)).includes('8h average sleep · 1 night logged<')) {
    throw new Error('singular copy or whole-hour formatting missing');
  }
});

await check('a week with no nights logged shows no line rather than zero hours', async () => {
  const none = withSleep(null, 0);
  const markup = await render(none);
  if (markup.includes('cut-review-sleep')) throw new Error('an unlogged week was quoted anyway');
  if (markup.includes('0h') || markup.includes('0m average')) throw new Error('a zero average was invented');
  if (!markup.includes('cut-review-summary')) throw new Error('the rest of the card must still render');
});

await check('a sleep block that does not say known is not quoted', async () => {
  for (const broken of [
    { status: 'unknown', average_duration_min: 450, nights_logged: 5 },
    { status: 'known', average_duration_min: null, nights_logged: 5 },
    { status: 'known', average_duration_min: 450.5, nights_logged: 5 },
    { status: 'known', average_duration_min: -5, nights_logged: 5 },
    { status: 'known', average_duration_min: 0, nights_logged: 5 },
    { status: 'known', average_duration_min: 450, nights_logged: null },
    { status: 'known', average_duration_min: 450, nights_logged: -1 },
    { status: 'known', average_duration_min: 450, nights_logged: '5' },
    { status: 'known', average_duration_min: '450', nights_logged: 5 },
  ]) {
    const data = structuredClone(legacy);
    data.weeks.current_week.sleep = broken;
    const markup = await render(data);
    if (markup.includes('cut-review-sleep')) {
      throw new Error(`an unusable sleep block was quoted: ${JSON.stringify(broken)}`);
    }
    if (!markup.includes('cut-review-summary')) throw new Error('the rest of the card must still render');
  }
});

// --- the entry's own arithmetic and prefill ---------------------------------

await check('the duration wraps across midnight and refuses equal times', () => {
  const cases = [
    ['22:00', '07:00', 540], ['23:59', '00:01', 2], ['00:10', '07:40', 450],
    ['01:00', '09:00', 480], ['13:00', '14:30', 90], ['07:00', '06:59', 1439],
  ];
  for (const [bed, wake, expected] of cases) {
    const got = app.sleepDurationMinutes(bed, wake);
    if (got !== expected) throw new Error(`${bed}->${wake}: expected ${expected}, got ${got}`);
  }
  for (const [bed, wake] of [['22:00', '22:00'], ['24:00', '07:00'], ['22:60', '07:00'],
    ['2:00', '07:00'], ['', '07:00'], ['22:00', null], ['ten pm', '07:00']]) {
    if (app.sleepDurationMinutes(bed, wake) !== null) {
      throw new Error(`${bed}->${wake} should not produce a duration`);
    }
  }
});

await check('a length reads in hours and minutes, and never as a bare zero', () => {
  const expectations = [[540, '9h'], [495, '8h 15m'], [45, '45m'], [1439, '23h 59m']];
  for (const [minutes, label] of expectations) {
    if (app.sleepLengthLabel(minutes) !== label) {
      throw new Error(`${minutes} should read ${label}, read ${app.sleepLengthLabel(minutes)}`);
    }
  }
  for (const bad of [0, -1, null, undefined, 60.5, '60']) {
    if (app.sleepLengthLabel(bad) !== null) throw new Error(`${bad} should have no label`);
  }
});

await check('an empty history prefills the target night, so saving is one tap', () => {
  app.setNights([]);
  app.fillSleepForm(null, '2026-11-03');
  if (el('#sleep-wake-date').value !== '2026-11-03') throw new Error('the morning was not prefilled');
  if (el('#sleep-bed-time').value !== '22:00') throw new Error('the target bedtime was not prefilled');
  if (el('#sleep-wake-time').value !== '07:00') throw new Error('the target wake time was not prefilled');
  if (el('#sleep-quality').value !== '') throw new Error('a quality was assumed');
  if (el('#sleep-note').value !== '') throw new Error('a note was assumed');
  if (app.editingId() !== null) throw new Error('an empty form must not claim to be editing');
  if (!el('#delete-sleep').classList.contains('hidden')) throw new Error('Delete must be hidden with nothing to delete');
});

await check("the previous night's times carry over, but its quality and note do not", () => {
  app.setNights([
    { id: 7, wake_date: '2026-11-02', bed_time: '23:15', wake_time: '06:30', duration_min: 435, quality: 2, note: 'restless' },
  ]);
  app.fillSleepForm(null, '2026-11-03');
  if (el('#sleep-bed-time').value !== '23:15') throw new Error('the previous bedtime did not carry over');
  if (el('#sleep-wake-time').value !== '06:30') throw new Error('the previous wake time did not carry over');
  if (el('#sleep-quality').value !== '') throw new Error("last night's quality was carried into tonight");
  if (el('#sleep-note').value !== '') throw new Error("last night's note was carried into tonight");
  if (app.editingId() !== null) throw new Error('carrying times over is not editing that night');
  if (el('#sleep-duration').textContent !== '7h 15m between those times.') {
    throw new Error(`unexpected echo: ${el('#sleep-duration').textContent}`);
  }
});

await check('reopening a logged night fills the form from that night and offers Delete', () => {
  const night = { id: 9, wake_date: '2026-11-03', bed_time: '21:45', wake_time: '05:15', duration_min: 450, quality: 4, note: 'solid' };
  app.setNights([night]);
  app.fillSleepForm(night, '2026-11-03');
  if (el('#sleep-bed-time').value !== '21:45') throw new Error('the logged bedtime was not shown');
  if (el('#sleep-quality').value !== '4') throw new Error('the logged quality was not shown');
  if (el('#sleep-note').value !== 'solid') throw new Error('the logged note was not shown');
  if (app.editingId() !== 9) throw new Error('the form must know which night it is editing');
  if (el('#delete-sleep').classList.contains('hidden')) throw new Error('Delete must be offered for a logged night');
});

await check("the rail row quotes the server's duration, or says nothing is logged", () => {
  app.setNights([]);
  app.renderSleepRow();
  if (el('#today-sleep-status').textContent !== 'No sleep logged for last night.') {
    throw new Error(`unexpected empty row: ${el('#today-sleep-status').textContent}`);
  }
  if (el('#today-sleep-action').textContent !== 'Log sleep') throw new Error('the empty row must offer to log');
  // 540 is the server's own number; the row must print it rather than recompute.
  app.setNights([{ id: 3, wake_date: '2026-11-02', bed_time: '22:00', wake_time: '07:00', duration_min: 540, quality: 5, note: '' }]);
  app.renderSleepRow();
  if (el('#today-sleep-status').textContent !== '9h') {
    throw new Error(`unexpected logged row: ${el('#today-sleep-status').textContent}`);
  }
  // S37 (spec §2.2): the length is the row's value; times and quality are its second line.
  if (el('#today-sleep-detail').textContent !== '22:00 – 07:00 · quality 5 of 5') throw new Error('the logged times and quality went missing');
  if (el('#today-sleep-action').textContent !== 'Edit sleep') throw new Error('a logged row must offer to edit');
  // A row whose duration the server did not send says only what it knows.
  app.setNights([{ id: 4, wake_date: '2026-11-02', bed_time: '22:00', wake_time: '07:00', duration_min: null, quality: null, note: '' }]);
  app.renderSleepRow();
  if (el('#today-sleep-status').textContent !== '22:00 – 07:00') {
    throw new Error(`a missing duration must not be guessed: ${el('#today-sleep-status').textContent}`);
  }
  if (el('#today-sleep-detail').textContent !== '') throw new Error('an unanswered quality must stay absent');
});

console.log(`${count} checks passed`);
