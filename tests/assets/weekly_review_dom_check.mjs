// Executes the shipped WEEKLY_REVIEW block against a tiny synthetic DOM.
import fs from 'node:fs';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const start = '// >>> WEEKLY_REVIEW';
const end = '// <<< WEEKLY_REVIEW';
if (!html.includes(start) || !html.includes(end)) throw new Error('weekly review block not found');
const source = html.split(start, 2)[1].split(end, 1)[0];

class FakeButton {
  constructor() { this.handlers = {}; this.disabled = false; }
  addEventListener(type, fn) { this.handlers[type] = fn; }
  click() { return this.handlers.click?.(); }
  focus() { this.focused = true; }
}
class FakeElement {
  constructor() { this._html = ''; this.hidden = false; this.textContent = ''; this.button = new FakeButton(); this.handlers = {}; }
  set innerHTML(value) { this._html = String(value); }
  get innerHTML() { return this._html; }
  addEventListener(type, fn) { this.wired = (this.wired || 0) + 1; this.handlers[type] = fn; }
  querySelector(selector) {
    if (selector === '.weekly-review-proposal-cta' && this._html.includes('weekly-review-proposal-cta')) return this.button;
    return null;
  }
  // One delegated handler, so a click must say which control it landed on.
  clickOn(...classes) {
    const target = { closest: selector => classes.includes(selector.replace(/^\./, '')) ? target : null };
    return this.handlers.click?.({ target });
  }
  scrollIntoView() { this.scrolled = true; }
  focus() { this.focused = true; }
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
const navigations = [];
const decisions = [];
const noteRequests = [];
const calls = [];
let queue = [];
const deps = {
  get(selector) { return elements.get(selector.replace(/^#/, '')) || null; },
  api(url, options) { calls.push({ url, options }); return queue.shift(); },
  navigate(step) { navigations.push(step); },
  decide(button) { decisions.push(button); },
  note(payload) { noteRequests.push(payload); },
};
const factory = new Function('deps', `
  const $ = selector => deps.get(selector);
  const api = (...args) => deps.api(...args);
  var workoutWeightFromKg = (value, unit) => String(unit === 'lb' ? Math.round(value * 2.2046226218 * 10) / 10 : value);
  const localDateYmd = () => '2026-08-29';
  const escapeHtml = value => String(value).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[ch]));
  let authViewGeneration = 1;
  let logoutPending = false;
  let weeklyReviewRequestId = 0;
  const switchTab = target => deps.navigate('tab:' + target);
  const openSettingsView = name => deps.navigate('settings:' + name);
  // Lives in the separate COACHING_SUGGESTION block. Stubbed here so this
  // harness can prove the review block hands the decision over and performs
  // no write of its own.
  const decideCoachingSuggestion = button => deps.decide(button);
  // Also a separate block (COACHING_NOTE). Stubbed so this harness can prove
  // the review asks for the optional note only after the card is painted, and
  // never waits on it.
  const requestCoachingNote = (payload, generation) => deps.note({ payload, generation });
  const clearCoachingNote = () => deps.note(null);
  ${source}
  return {
    loadWeeklyReview,
    clearWeeklyReview,
    setLogout(value) { logoutPending = value; },
    setGeneration(value) { authViewGeneration = value; },
  };
`);
const app = factory(deps);

let count = 0;
async function check(name, fn) {
  await fn();
  count += 1;
  console.log(`ok - ${name}`);
}
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
}
const payload = {
  state: 'ready',
  date: '2026-08-29',
  weeks: {
    current_week: {
      start: '2026-08-17', end: '2026-08-23',
      workouts: { status: 'known', completed_sessions: 3 },
      nutrition: { status: 'partial', known_days: 5, calendar_days: 7, average_calories: 2200, average_protein_g: 150, verified_average_calories: 2200, verified_average_protein_g: 150, verified_calorie_days: 5, verified_protein_days: 5, incomplete_calorie_days: 0, incomplete_protein_days: 0 },
      body_weight: { status: 'known', observations: 2, earliest: { weight_kg: 80.2 }, latest: { weight_kg: 79.9 } },
      readiness: { status: 'partial', checkin_days: 3, energy: { days: 3, average: 3.3 }, soreness: { days: 3, average: 2.0 }, hunger: { days: 2, average: 3.5 } },
    },
    comparison_week: {
      start: '2026-08-10', end: '2026-08-16',
      workouts: { status: 'known', completed_sessions: 2 },
      nutrition: { status: 'partial', known_days: 3, calendar_days: 7, average_calories: 2100, average_protein_g: 140, verified_average_calories: 2100, verified_average_protein_g: 140, verified_calorie_days: 3, verified_protein_days: 3, incomplete_calorie_days: 0, incomplete_protein_days: 0 },
      body_weight: { status: 'known', observations: 2, earliest: { weight_kg: 80.8 }, latest: { weight_kg: 80.5 } },
      readiness: { status: 'partial', checkin_days: 2, energy: { days: 2, average: 3.0 }, soreness: { days: 2, average: 2.5 }, hunger: { days: 0, average: null } },
    },
  },
  safety: { state: 'clear' },
  prior_cycle: {
    evaluation: 'observation_only', reason_code: null,
    decision: { decision: 'accept' },
    confirmation: { reported_status: 'followed', note: '<img src=x onerror=1>' },
    current_evidence: { observed_sessions: 3 },
    evidence_changed_since_confirmation: false,
  },
  current_proposal: {
    state: 'stored', target_sessions_per_week: 4,
    comparison: { state: 'classified', category: 'increase_one' },
    cta: { supported: true, target_region: 'weekly-recommendation' },
  },
};

await check('a read uses one GET and renders escaped observational content', async () => {
  queue = [Promise.resolve(payload)];
  await app.loadWeeklyReview(1);
  const root = elements.get('weekly-review');
  if (!root.innerHTML.includes('17 Aug')) throw new Error('review dates missing');
  if (!root.innerHTML.includes('10 Aug') || !root.innerHTML.includes('Previous complete week')) {
    throw new Error('comparison week is not visible');
  }
  for (const expected of ['2100 kcal', '140 g protein', 'Soreness: 2.5 average', 'Hunger', '3.5 average · 2 check-ins', '80.8 kg → 80.5 kg']) {
    if (!root.innerHTML.includes(expected)) throw new Error(`comparison metric missing: ${expected}`);
  }
  if (!root.innerHTML.includes('&lt;img')) throw new Error('user note was not escaped');
  if (root.innerHTML.includes('<img')) throw new Error('raw user markup reached DOM');
  if ((root.innerHTML.match(/<span class="weekly-review-metric-label">Hunger<\/span>/g) || []).length !== 2) {
    throw new Error('hunger was not rendered in both complete-week cards');
  }
  if (!root.innerHTML.includes('<strong>Unknown</strong>')) throw new Error('unknown hunger fallback missing');
  if (calls.at(-1).options !== undefined) throw new Error('weekly review read supplied mutation options');
});

await check('both training cards disclose paired canonical dates and IDs', async () => {
  const sourced = structuredClone(payload);
  sourced.weeks.current_week.workouts = {status: 'known', completed_sessions: 2, session_ids: [12, 20], session_dates: ['2026-08-18', '2026-08-20']};
  sourced.weeks.comparison_week.workouts = {status: 'known', completed_sessions: 1, session_ids: [4], session_dates: ['2026-08-11']};
  queue = [Promise.resolve(sourced)];
  await app.loadWeeklyReview(1);
  const cards = elements.get('weekly-review').innerHTML.match(/<details class="weekly-review-sources">[\s\S]*?<\/details>/g) || [];
  if (cards.length !== 2) throw new Error('each training card needs its own disclosure');
  if (!cards[0].includes('<summary>Training sources, 17 Aug to 23 Aug</summary>')
      || !cards[1].includes('<summary>Training sources, 10 Aug to 16 Aug</summary>')) {
    throw new Error('training source controls need distinct accessible week names');
  }
  if (!cards[0].includes('18 Aug') || !cards[0].includes('12') || !cards[0].includes('20 Aug')) throw new Error('current sources missing');
  if (!cards[1].includes('11 Aug') || !cards[1].includes('4') || cards[1].includes('18 Aug')) throw new Error('comparison sources crossed');
});

await check('nutrition and readiness disclosures bind seven dates to each week without leaking notes', async () => {
  const sourced = structuredClone(payload);
  for (const week of Object.values(sourced.weeks)) {
    const first = new Date(week.start + 'T00:00:00Z');
    const dates = Array.from({length: 7}, (_, i) => new Date(first.getTime() + i * 86400000).toISOString().slice(0, 10));
    week.nutrition.sources = dates.map((date, i) => ({date, provenance: i ? 'none' : 'diary_entries', calories: i ? 'unknown' : 'complete', protein: i ? 'unknown' : 'incomplete'}));
    week.readiness.sources = dates.map((date, i) => ({date, revision_id: i ? null : 12, answered_fields: i ? [] : ['energy']}));
  }
  sourced.weeks.current_week.nutrition.sources[0].note = '<script>SECRET</script>';
  queue = [Promise.resolve(sourced)];
  await app.loadWeeklyReview(1);
  const html = elements.get('weekly-review').innerHTML;
  for (const label of ['Nutrition', 'Check-in']) {
    if ((html.match(new RegExp(`<summary>${label} sources,`, 'g')) || []).length !== 2) throw new Error(`${label} week controls missing`);
  }
  if (html.includes('SECRET') || html.includes('<script>')) throw new Error('private notes leaked');
  if (!html.includes('17 Aug · Diary entries · Calories complete · Protein incomplete') || !html.includes('17 Aug · Version 12 · Answered: energy')) throw new Error('current provenance missing');
  if (!html.includes('10 Aug · Diary entries') || !html.includes('10 Aug · Version 12')) throw new Error('comparison provenance missing');
  sourced.weeks.current_week.nutrition.sources[0].date = '2026-08-24';
  sourced.weeks.current_week.readiness.sources[0].answered_fields = ['<img onerror=1>'];
  queue = [Promise.resolve(sourced)];
  await app.loadWeeklyReview(1);
  const malformed = elements.get('weekly-review').innerHTML;
  if ((malformed.match(/Sources unavailable for this week/g) || []).length < 2 || malformed.includes('<img')) throw new Error('malformed sources not rejected');
});

await check('malformed source arrays abstain and known zero is distinct', async () => {
  const malformed = structuredClone(payload);
  malformed.weeks.current_week.workouts = {status: 'known', completed_sessions: 2, session_ids: [1, 1], session_dates: ['2026-08-18', '2026-08-19']};
  malformed.weeks.comparison_week.workouts = {status: 'known', completed_sessions: 0, session_ids: [], session_dates: []};
  queue = [Promise.resolve(malformed)];
  await app.loadWeeklyReview(1);
  const cards = elements.get('weekly-review').innerHTML.match(/<details class="weekly-review-sources">[\s\S]*?<\/details>/g) || [];
  if (cards.length !== 2 || !cards[0].includes('Sources unavailable') || cards[0].includes('18 Aug')) throw new Error('malformed sources leaked');
  if (!cards[1].includes('No completed sessions recorded') || cards[1].includes('Sources unavailable')) throw new Error('known zero is not distinct');
  const unknown = structuredClone(malformed);
  unknown.weeks.current_week.workouts = {status: 'unknown', completed_sessions: 0, session_ids: [], session_dates: []};
  unknown.weeks.comparison_week.workouts.status = 'unknown';
  queue = [Promise.resolve(unknown)];
  await app.loadWeeklyReview(1);
  const unknownCards = elements.get('weekly-review').innerHTML.match(/<details class="weekly-review-sources">[\s\S]*?<\/details>/g) || [];
  if (!unknownCards[1]?.includes('Sources unavailable') || unknownCards[1].includes('No completed sessions recorded')) {
    throw new Error('unknown session evidence was presented as known zero');
  }
  const trainingValues = [...elements.get('weekly-review').innerHTML.matchAll(/<span class="weekly-review-metric-label">Training<\/span><strong>([^<]+)<\/strong>/g)].map(match => match[1]);
  if (trainingValues.length !== 2 || trainingValues.some(value => value !== 'Unknown')) {
    throw new Error('unknown workout status was rendered as a known training count');
  }
  for (const change of [
    {session_ids: [1], session_dates: ['2026-08-18', '2026-08-19']},
    {session_ids: [1, 2], session_dates: ['2026-08-18', '2026-08-24']},
    {session_ids: [1, 2], session_dates: ['2026-02-30', '2026-08-19']},
    {session_ids: [1, 0], session_dates: ['2026-08-18', '2026-08-19']},
    {session_ids: [1, 2], session_dates: ['2026-08-18', '2026-08-19'], completed_sessions: 3},
  ]) {
    const invalid = structuredClone(payload);
    invalid.weeks.current_week.workouts = {status: 'known', completed_sessions: 2, session_ids: [1, 2], session_dates: ['2026-08-18', '2026-08-19'], ...change};
    queue = [Promise.resolve(invalid)];
    await app.loadWeeklyReview(1);
    const current = elements.get('weekly-review').innerHTML.match(/<details class="weekly-review-sources">[\s\S]*?<\/details>/)?.[0];
    if (!current?.includes('Sources unavailable') || current.includes('<li>')) throw new Error(`invalid source accepted: ${JSON.stringify(change)}`);
  }
});

await check('an evaluated cycle names the backend recommendation code', async () => {
  const evaluated = structuredClone(payload);
  evaluated.prior_cycle.recommendation_code = 'hold_frequency';
  evaluated.prior_cycle.outcome_evaluation = {
    expected_sessions: 3,
    observed_sessions: 3,
    user_reported_status: 'followed',
    classification: 'met',
    refinement_permission: 'hold',
    summary: 'Execution matched the reviewed threshold.',
    limitations: ['Execution does not establish efficacy.'],
  };
  queue = [Promise.resolve(evaluated)];
  await app.loadWeeklyReview(1);
  const rendered = elements.get('weekly-review').innerHTML;
  if (!rendered.includes('<strong>What was proposed:</strong> hold_frequency')) {
    throw new Error('evaluated cycle did not render recommendation_code');
  }
  if (rendered.includes('<strong>What was proposed:</strong> unknown')) {
    throw new Error('real-shaped evaluated cycle rendered an unknown proposal');
  }
});

await check('the proposal control only reveals the existing decision workflow', async () => {
  const root = elements.get('weekly-review');
  await root.clickOn('weekly-review-proposal-cta');
  const target = elements.get('weekly-recommendation');
  if (!target.scrolled || !target.focused) throw new Error('existing recommendation workflow was not focused');
  if (calls.some(call => call.options?.method)) throw new Error('CTA caused a write');
});

await check('logout invalidates an in-flight private response', async () => {
  const pending = deferred();
  queue = [pending.promise];
  const load = app.loadWeeklyReview(1);
  app.setLogout(true);
  app.clearWeeklyReview();
  pending.resolve(payload);
  await load;
  if (elements.get('weekly-review').innerHTML !== '') throw new Error('private review returned after logout');
  if (elements.get('weekly-review-status').textContent !== '') throw new Error('private status returned after logout');
  app.setLogout(false);
});

await check('a newer read wins over an older response', async () => {
  const old = deferred();
  const fresh = deferred();
  queue = [old.promise, fresh.promise];
  const first = app.loadWeeklyReview(1);
  const second = app.loadWeeklyReview(1);
  fresh.resolve({ ...payload, date: '2026-08-30' });
  await second;
  const rendered = elements.get('weekly-review').innerHTML;
  old.resolve({ ...payload, date: '1999-01-01' });
  await first;
  if (elements.get('weekly-review').innerHTML !== rendered) throw new Error('older response replaced newest review');
});

await check('known protein and reason-specific prior/safety truth remain visible', async () => {
  const truthful = structuredClone(payload);
  truthful.weeks.current_week.nutrition.average_calories = null;
  truthful.weeks.current_week.nutrition.average_protein_g = 155;
  truthful.weeks.current_week.nutrition.verified_average_calories = null;
  truthful.weeks.current_week.nutrition.verified_average_protein_g = 155;
  truthful.prior_cycle = {
    evaluation: 'abstained',
    reason_code: 'decision_rejected',
    summary: 'You rejected this proposal; no follow-through classification applies. <prior>',
  };
  truthful.safety = {
    state: 'abstained',
    reason_codes: ['readiness_pain_reported'],
    summary: 'Recorded pain pauses adjustment review. <safety>',
  };
  truthful.current_proposal.cta.supported = false;
  queue = [Promise.resolve(truthful)];
  await app.loadWeeklyReview(1);
  const rendered = elements.get('weekly-review').innerHTML;
  if (!rendered.includes('155 g protein')) throw new Error('known protein was hidden by unknown calories');
  if (!rendered.includes('You rejected this proposal')) throw new Error('prior-cycle summary was suppressed');
  if (!rendered.includes('Recorded pain pauses adjustment review')) throw new Error('safety summary was suppressed');
  if (rendered.includes('<prior>') || rendered.includes('<safety>')) throw new Error('reason-specific copy was not escaped');
});

await check('Cut Review headline, gaps, goals, safety, Details and Today availability', async () => {
  const data = structuredClone(payload);
  data.safety = {state: 'clear'};
  data.cut_review = {food_days: 6, missing: [], verdict: 'On pace', change_kg_per_week: -0.6,
    change_pct_per_week: -0.8, has_reviewed_week: true};
  data.weeks.current_week.nutrition.cut_goals = {protein_target_g:150, protein_goal_days:5, calorie_target:2200};
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  let rendered = elements.get('weekly-review').innerHTML;
  // The headline is one short line now. Every number it used to carry has to
  // still be on the card, each as its own mark.
  if (!rendered.includes('class="cut-review-headline">Cut on pace</p>')) throw Error('headline');
  for (const piece of ['cut-review-big is-goal-met">', '>−0.8</strong>', '>%/wk<', '−0.6 kg/week',
    '5/7 days at protein goal', '>6</strong>', '>/7 days logged<', '>3</strong>', '>workouts<']) {
    if (!rendered.includes(piece)) throw Error('headline number lost: ' + piece);
  }
  const details = rendered.split('<details class="cut-review-details"><summary>Details</summary>')[1];
  for (const text of ['Training sources', 'Previous recommendation', 'Current proposal', 'weekly-review-proposal-cta']) {
    if (!details?.includes(text)) throw Error('Details missing ' + text);
  }
  if (elements.get('today-weekly-review').hidden) throw Error('review row hidden');
  for (const gap of ['Log weight 2+ times next week', 'Log food on 4+ days']) {
    data.cut_review.missing = [gap];
    queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
    rendered = elements.get('weekly-review').innerHTML;
    if (!rendered.includes('Not enough data this week') || !rendered.includes(gap) || rendered.includes('Cut on pace')) throw Error('gap');
    // The gap itself is the one action a review without a verdict can name.
    if (!rendered.includes('<p class="cut-review-action"><span class="cut-review-action-text">' + gap)) throw Error('gap action slot');
    if (rendered.includes('cut-review-action-cta')) throw Error('a gap week offered a goals control');
  }
  data.cut_review.missing = [];
  data.safety = {state:'abstained', summary:'Recorded pain pauses adjustment review.'};
  data.weeks.current_week.nutrition.cut_goals = {};
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  rendered = elements.get('weekly-review').innerHTML;
  if (rendered.includes('Cut on pace') || !rendered.includes('No protein goal set') || !rendered.includes('No calorie goal set')) throw Error('safety/goals');
  data.cut_review.has_reviewed_week = false;
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  if (!elements.get('today-weekly-review').hidden) throw Error('empty week row');
  app.clearWeeklyReview();
  if (!elements.get('today-weekly-review').hidden) throw Error('logout row');
});

await check('Key lifts escape values, compare reps and label statuses', async () => {
  const data = structuredClone(payload);
  data.cut_review = {missing: [], strength_verdict: 'down', key_lifts: [
    {exercise: '<Bench>', metric: 'e1rm', best: {weight_kg: 80, reps: 5, e1rm_kg: 93.3}, status: 'down'},
    {exercise: 'Pull-up', metric: 'reps', best: {reps: 12}, status: 'holding'},
    {exercise: 'New lift', metric: 'reps', best: {reps: 8}, status: 'new'}]};
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  const rendered = elements.get('weekly-review').innerHTML;
  for (const text of ['&lt;Bench&gt;', '80 kg × 5 · e1RM 93.3 kg', '12 reps · bodyweight',
    'lifts down — check recovery', 'class="is-over"',
    '>↓</span> Down<', '>→</span> Holding<', '>·</span> New<']) {
    if (!rendered.includes(text)) throw Error('Missing ' + text);
  }
  if (rendered.includes('<Bench>')) throw Error('unescaped exercise');
});

await check('the review names the goal it was judged against', async () => {
  const cases = [
    {goal: 'lose', verdict: 'On pace', verdict_status: 'met', bands: {on_pace_min: -1, on_pace_max: -0.25},
     title: 'Cut Review', headline: '>Cut on pace</p>', band: 'your goal is lose, so on pace is losing 0.25–1 %', css: 'is-goal-met'},
    {goal: 'gain', verdict: 'Gaining on pace', verdict_status: 'met', bands: {on_pace_min: 0.25, on_pace_max: 0.5},
     title: 'Lean-bulk review', headline: '>Gaining on pace</p>', band: 'your goal is gain, so on pace is gaining 0.25–0.5 %', css: 'is-goal-met'},
    {goal: 'gain', verdict: 'Gaining fast, watch fat gain', verdict_status: 'watch', bands: {on_pace_min: 0.25, on_pace_max: 0.5},
     title: 'Lean-bulk review', headline: '>Gaining fast, watch fat gain</p>', band: 'so on pace is gaining', css: 'is-over'},
    {goal: 'maintain', verdict: 'Drifting up', verdict_status: 'watch', bands: {on_pace_min: -0.25, on_pace_max: 0.25},
     title: 'Maintenance review', headline: '>Drifting up</p>', band: 'steady is staying within 0.25 % of body weight a week either way', css: 'is-over'},
  ];
  for (const example of cases) {
    const data = structuredClone(payload);
    data.safety = {state: 'clear'};
    data.cut_review = {food_days: 6, missing: [], has_reviewed_week: true, goal: example.goal,
      goal_title: example.title, bands: example.bands, verdict: example.verdict,
      verdict_status: example.verdict_status, change_kg_per_week: 0.3, change_pct_per_week: 0.4};
    data.weeks.current_week.nutrition.cut_goals = {protein_target_g: 150, protein_goal_days: 5, calorie_target: 2200};
    queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
    const rendered = elements.get('weekly-review').innerHTML;
    if (elements.get('cut-review-heading').textContent !== example.title) throw Error('title ' + example.goal);
    if (!rendered.includes(example.headline)) throw Error('headline ' + example.verdict);
    if (!rendered.includes(example.band)) throw Error('band sentence ' + example.goal);
    if (!rendered.includes('<p class="' + example.css + '"><strong class="goal-status">' + example.verdict)) {
      throw Error('muted labelled status ' + example.goal);
    }
    if (rendered.includes('cut-review-goal-cta')) throw Error('answered goal offered a Settings pointer');
    // Food, protein, workouts and key lifts survive every goal.
    for (const kept of ['5/7 days at protein goal', '>6</strong>', '>/7 days logged<',
      '>3</strong>', '>workouts<', 'Key lifts unavailable']) {
      if (!rendered.includes(kept)) throw Error('dropped ' + kept + ' for ' + example.goal);
    }
    // One action slot per judged week, restating the server's own verdict side.
    const inside = example.verdict_status === 'met';
    if (!rendered.includes('cut-review-action ' + example.css)) throw Error('action slot ' + example.goal);
    if (!rendered.includes(inside ? 'Inside your goal band this week.' : 'Outside your goal band this week.')) {
      throw Error('action copy ' + example.goal);
    }
    // The band rail quotes both edges from cut.bands and marks the pace.
    if (!rendered.includes('cut-review-rail ' + example.css)) throw Error('rail ' + example.goal);
    if (!rendered.includes('cut-review-rail-band')) throw Error('rail band ' + example.goal);
    if (!rendered.includes('cut-review-rail-mark')) throw Error('rail marker ' + example.goal);
    const edges = {lose: 'Goal band −1 to −0.25 %/wk. This week +0.4 %/wk.',
      gain: 'Goal band +0.25 to +0.5 %/wk. This week +0.4 %/wk.',
      maintain: 'Goal band −0.25 to +0.25 %/wk. This week +0.4 %/wk.'}[example.goal];
    if (!rendered.includes(edges)) throw Error('rail numbers ' + example.goal);
  }
});

await check('an unanswered goal shows pace, no verdict, and one quiet Settings pointer', async () => {
  const data = structuredClone(payload);
  data.safety = {state: 'clear'};
  data.cut_review = {food_days: 6, missing: [], has_reviewed_week: true, goal: 'unknown',
    goal_title: 'Weekly review', bands: null, verdict: null, verdict_status: null,
    change_kg_per_week: -0.6, change_pct_per_week: -0.8};
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  const rendered = elements.get('weekly-review').innerHTML;
  if (elements.get('cut-review-heading').textContent !== 'Weekly review') throw Error('unknown title');
  if (!rendered.includes('class="cut-review-headline">Week observed</p>')) throw Error('headline missing');
  for (const piece of ['>−0.8</strong>', '>%/wk<', '−0.6 kg/week']) {
    if (!rendered.includes(piece)) throw Error('pace missing: ' + piece);
  }
  if (rendered.includes('cut-review-action')) throw Error('an unanswered goal filled the action slot');
  if (rendered.includes('cut-review-rail')) throw Error('an unanswered goal drew a band rail');
  if (rendered.includes('<strong class="goal-status">')) throw Error('unanswered goal rendered a verdict label');
  if (!rendered.includes('No body weight goal is set')) throw Error('Settings pointer missing');
  if ((rendered.match(/cut-review-goal-cta/g) || []).length !== 1) throw Error('pointer is not a single quiet line');
  if (!rendered.includes('no band applies and no verdict is shown')) throw Error('band disclosure missing');
  navigations.length = 0;
  await elements.get('weekly-review').clickOn('cut-review-goal-cta');
  if (navigations.join(',') !== 'tab:settings-panel,settings:coaching') throw Error('pointer did not open the goal setting');
  if (!elements.get('profile-weight-direction').focused) throw Error('goal control was not focused');
  if (calls.some(call => call.options?.method)) throw Error('the pointer caused a write');
  // A gap still outranks the goal line: no verdict and no pointer.
  data.cut_review.missing = ['Log weight 2+ times next week'];
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  const gapped = elements.get('weekly-review').innerHTML;
  if (!gapped.includes('Not enough data this week') || gapped.includes('cut-review-goal-cta')) throw Error('gap week');
});

await check('a payload with no goal field still reads as the Cut Review it shipped as', async () => {
  const data = structuredClone(payload);
  data.safety = {state: 'clear'};
  data.cut_review = {food_days: 6, missing: [], verdict: 'On pace', change_kg_per_week: -0.6,
    change_pct_per_week: -0.8, has_reviewed_week: true};
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  const rendered = elements.get('weekly-review').innerHTML;
  if (!rendered.includes('class="cut-review-headline">Cut on pace</p>')) throw Error('legacy headline');
  if (!rendered.includes('−0.6 kg/week') || !rendered.includes('>−0.8</strong>')) throw Error('legacy pace');
  // No weight_chart, no day rows and no lift series: every visual degrades to
  // nothing rather than to an invented shape.
  for (const absent of ['cut-review-chart', 'cut-review-days', 'cut-review-spark', 'cut-review-rail']) {
    if (rendered.includes(absent)) throw Error('legacy payload invented a ' + absent);
  }
  if (elements.get('cut-review-heading').textContent !== 'Cut Review') throw Error('legacy title');
  if (!rendered.includes('is-goal-met')) throw Error('legacy on-pace colour');
  if (rendered.includes('cut-review-goal-cta')) throw Error('legacy payload invented a goal pointer');
});

await check('the visuals are drawn from payload numbers and degrade to nothing', async () => {
  const data = structuredClone(payload);
  data.safety = {state: 'clear'};
  const points = [];
  for (let i = 0; i < 10; i += 1) {
    const day = String(10 + i * 2).padStart(2, '0');
    points.push({date: '2026-08-' + day, weight_kg: 80 - i * 0.1, trend_kg: 80 - i * 0.09});
  }
  data.cut_review = {food_days: 6, missing: [], has_reviewed_week: true, goal: 'lose',
    goal_title: 'Cut Review', bands: {on_pace_min: -1, on_pace_max: -0.25}, verdict: 'On pace',
    verdict_status: 'met', change_kg_per_week: -0.6, change_pct_per_week: -0.8,
    weight_chart: {unit: 'kg', weeks: 8, trend_days: 7, points},
    key_lifts: [{exercise: 'Back Squat', metric: 'e1rm', status: 'up',
      best: {weight_kg: 110, reps: 5, e1rm_kg: 128.3},
      series: [{date: '2026-08-20', value: 120, in_week: false},
               {date: '2026-08-27', value: 124, in_week: true},
               {date: '2026-08-29', value: 128.3, in_week: true}]},
      {exercise: 'Pull-up', metric: 'reps', status: 'new', best: {reps: 12},
       series: [{date: '2026-08-29', value: 12, in_week: true}]}]};
  data.weeks.current_week.nutrition.cut_goals = {protein_target_g: 150, protein_goal_days: 4,
    calorie_target: 2200, days: [
      {date: '2026-08-24', logged: true, verified_protein_g: 160, status: 'protein_met'},
      {date: '2026-08-25', logged: true, verified_protein_g: 120, status: 'protein_under'},
      {date: '2026-08-26', logged: true, verified_protein_g: null, status: 'logged'},
      {date: '2026-08-27', logged: false, verified_protein_g: null, status: 'none'},
      {date: '2026-08-28', logged: true, verified_protein_g: 155, status: 'protein_met'},
      {date: '2026-08-29', logged: true, verified_protein_g: 151, status: 'protein_met'},
      {date: '2026-08-30', logged: true, verified_protein_g: 158, status: 'protein_met'}]};
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  const rendered = elements.get('weekly-review').innerHTML;
  // Chart: the reviewed-week column, the trend line and one dot per weigh-in.
  // The goal band is the pace rail's job, so nothing shades the weigh-ins.
  if (rendered.includes('cut-review-chart-band')) throw Error('the chart shaded a goal band');
  if (!rendered.includes('class="cut-review-rail-band"')) throw Error('pace rail band missing');
  if (!rendered.includes('class="cut-review-chart-week"')) throw Error('reviewed week not marked');
  if (!rendered.includes('class="cut-review-chart-trend"')) throw Error('trend line missing');
  if ((rendered.match(/cut-review-chart-dot/g) || []).length !== points.length) throw Error('one dot per weigh-in');
  if (/NaN|Infinity|undefined/.test(rendered.split('cut-review-chart')[1].split('</svg>')[0])) throw Error('chart geometry is not finite');
  if (!rendered.includes('8 weeks to')) throw Error('chart is not described in words');
  // One short caption; the long version is behind the native disclosure.
  const key = rendered.split('class="cut-review-chart-key">')[1].split('</p>')[0];
  // S40: the weigh-ins are the ink line and the average the grey one (design spec 1.8).
  if (key !== 'Line: weigh-ins. Grey line: 7-day average.') throw Error('chart caption is not the one short line: ' + key);
  if (!rendered.includes('<details class="cut-explainer"><summary>How this is worked out</summary>')) throw Error('explanation is not behind a disclosure');
  if (!rendered.includes('not drawn on the chart')) throw Error('the disclosure does not say where the band is');
  // Seven day marks, each carrying its own text for a screen reader.
  if ((rendered.match(/cut-review-day-mark/g) || []).length !== 7) throw Error('seven day marks');
  for (const text of ['at protein goal</span>', 'under protein goal', 'logged, protein not verified', 'no food logged']) {
    if (!rendered.includes(text)) throw Error('day mark text missing: ' + text);
  }
  // A lift with two or more trained days gets a shape; one day does not.
  if ((rendered.match(/cut-review-spark-line/g) || []).length !== 1) throw Error('sparkline from a single point');
  if (!rendered.includes('>↑</span> Up')) throw Error('status glyph and label');
  // The one action control navigates to the saved goals and writes nothing.
  navigations.length = 0;
  await elements.get('weekly-review').clickOn('cut-review-action-cta');
  if (navigations.join(',') !== 'tab:settings-panel,settings:goals') throw Error('action did not open goals');
  if (!elements.get('goal-calories').focused) throw Error('goals control was not focused');
  if (calls.some(call => call.options?.method)) throw Error('the action slot wrote something');
  // An unanswered goal draws the line with no band indicator at all.
  data.cut_review.goal = 'unknown';
  data.cut_review.verdict = null;
  data.cut_review.verdict_status = null;
  data.cut_review.bands = null;
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  const unknown = elements.get('weekly-review').innerHTML;
  if (unknown.includes('cut-review-rail')) throw Error('unanswered goal drew a pace rail');
  if (!unknown.includes('cut-review-chart-trend')) throw Error('unanswered goal lost its line');
  if (!unknown.includes('Your body weight goal is not set')) throw Error('unanswered goal did not say so');
  // Too few weigh-ins is a gap, not a flat line.
  data.cut_review.weight_chart.points = [points[0]];
  queue = [Promise.resolve(data)]; await app.loadWeeklyReview(1);
  if (elements.get('weekly-review').innerHTML.includes('cut-review-chart')) throw Error('one weigh-in drew a chart');
});

await check('the weekly suggestion fills the action slot and owns no number', async () => {
  const data = structuredClone(payload);
  data.cut_review = {
    goal: 'gain', goal_title: 'Lean-bulk review',
    bands: {direction: 'gain', unit: 'percent_body_weight_per_week',
            on_pace_min: 0.1408, on_pace_max: 0.4225, source: 'target_rate',
            target_rate_kg_per_week: 0.2, tolerance_kg_per_week: 0.1,
            on_pace_min_kg: 0.1, on_pace_max_kg: 0.3, reference_weight_kg: 71},
    band_position: 'above', target_rate_kg_per_week: 0.2,
    goal_weight: {goal_weight_kg: 75, current_weight_kg: 71.9, remaining_kg: 3.1,
                  state: 'estimated', reason: null, weeks: 3},
    change_kg_per_week: 1.05, change_pct_per_week: 1.4789,
    verdict: 'Above your target pace', verdict_status: 'watch',
    food_days: 6, missing: [], key_lifts: [], strength_verdict: null,
    weight_chart: {unit: 'kg', weeks: 8, trend_days: 7, points: []},
    has_reviewed_week: true,
    suggestion: {
      suggestion_id: 'cd7a8cb24e1f6d8c', kind: 'calorie_change',
      rule: 'pace_outside_band', reason: null,
      headline: 'Try \u2212150 kcal next week', detail: '3000 \u2192 2850 kcal a day.',
      week_start: '2026-08-17', week_end: '2026-08-23',
      calorie_delta_kcal: -150, from_calorie_target: 3000, to_calorie_target: 2850,
      changes_calorie_target: true, max_step_kcal: 150,
      policy_id: 'weekly_coaching_suggestion', policy_version: '1',
      content_schema_version: 1, note: null, note_provider: 'off',
      evidence: {}, open: true, decided: null,
    },
    last_decision: null,
  };
  queue = [Promise.resolve(data)];
  noteRequests.length = 0;
  await app.loadWeeklyReview(1);
  let html = elements.get('weekly-review').innerHTML;
  if (!html.includes('cut-review-suggestion')) throw Error('the suggestion did not fill the slot');
  if (!html.includes('Try \u2212150 kcal next week') && !html.includes('Try −150 kcal next week')) {
    throw Error('the suggestion headline is missing');
  }
  if (!html.includes('3000 → 2850 kcal a day.')) throw Error('the detail is missing');
  if (!html.includes('>Approve</button>') || !html.includes('>Not now</button>')) {
    throw Error('both decision controls must be offered');
  }
  if (!html.includes('data-suggestion="cd7a8cb24e1f6d8c"')) throw Error('the id it showed is not carried');
  if (!html.includes('data-week="2026-08-17"')) throw Error('the week it showed is not carried');
  // The owner's destination and the band he actually set are both quoted.
  if (!html.includes('goal 75 kg · ~3 weeks at this pace')) throw Error('goal weight line missing');
  if (!html.includes('Band used: your own target of +0.20 kg a week, give or take 0.1 kg.')) {
    throw Error('the own-target band is not quoted');
  }
  // The pre-S13 placeholder copy is gone while a suggestion is on screen.
  if (html.includes('Inside your goal band this week.')) throw Error('placeholder copy survived');
  // The optional note is asked for only after the markup is on screen, by the
  // separate block, with the payload the card was rendered from.
  const asked = noteRequests.filter(entry => entry !== null);
  if (asked.length !== 1) throw Error('the note was not asked for after the render');
  if (asked[0].payload !== data) throw Error('the note request saw a different payload');
  if (elements.get('weekly-review').innerHTML === '') throw Error('the note was asked for before the paint');
  // Pressing a control hands over to the separate write block; the review
  // block itself still issues nothing but its one GET.
  decisions.length = 0;
  const before = calls.length;
  await elements.get('weekly-review').clickOn('cut-review-suggestion-decide');
  if (decisions.length !== 1) throw Error('the decision was not handed over');
  if (calls.length !== before) throw Error('the review block wrote something itself');
  if (calls.some(call => call.options?.method)) throw Error('the review block issued a mutation');

  // A decided week shows what was decided and offers no controls again.
  data.cut_review.suggestion.open = false;
  data.cut_review.suggestion.decided = {
    week_start: '2026-08-17', week_end: '2026-08-23',
    suggestion_id: 'cd7a8cb24e1f6d8c', kind: 'calorie_change', decision: 'approved',
    from_calorie_target: 3000, to_calorie_target: 2850, applied: true,
    decided_at: '2026-08-24 09:00:00',
  };
  data.cut_review.last_decision = {
    week_start: '2026-08-10', week_end: '2026-08-16', decision: 'approved',
    kind: 'calorie_change', applied: true, from_calorie_target: 2900,
    to_calorie_target: 3000, action: '+100 kcal', pace_kg_per_week: 0.22,
    summary: 'Last week: +100 kcal → pace +0.22 kg/wk',
  };
  queue = [Promise.resolve(data)];
  await app.loadWeeklyReview(1);
  html = elements.get('weekly-review').innerHTML;
  if (html.includes('data-decision=')) throw Error('a decided week was offered again');
  if (!html.includes('Approved · calorie goal 3000 → 2850 kcal.')) throw Error('the decision was not restated');
  if (!html.includes('Last week: +100 kcal → pace +0.22 kg/wk')) throw Error('last week was not restated');
  // The outcome line belongs to the card, not to the page under it.
  const card = html.split('cut-review-suggestion ', 2)[1].split('</div>', 1)[0];
  if (!card.includes('Last week: +100 kcal → pace +0.22 kg/wk')) {
    throw Error('the outcome line is not inside the suggestion card');
  }

  // An acknowledge-only kind proposes nothing, so it is acknowledged, never
  // approved — before the decision and after it.
  data.cut_review.suggestion = {
    ...data.cut_review.suggestion, kind: 'no_change', rule: 'on_track',
    headline: 'No change — keep going', detail: 'The week sat inside your band.',
    calorie_delta_kcal: null, from_calorie_target: null, to_calorie_target: null,
    changes_calorie_target: false, open: true, decided: null,
  };
  queue = [Promise.resolve(data)];
  await app.loadWeeklyReview(1);
  html = elements.get('weekly-review').innerHTML;
  if (!html.includes('>Got it</button>')) throw Error('an acknowledge-only kind must read "Got it"');
  if (html.includes('>Approve</button>')) throw Error('nothing to approve must not say Approve');
  if (!html.includes('>Not now</button>')) throw Error('both decision controls must be offered');
  data.cut_review.suggestion.open = false;
  data.cut_review.suggestion.decided = {
    week_start: '2026-08-17', week_end: '2026-08-23',
    suggestion_id: 'cd7a8cb24e1f6d8c', kind: 'no_change', decision: 'approved',
    from_calorie_target: null, to_calorie_target: null, applied: false,
    decided_at: '2026-08-24 09:00:00',
  };
  queue = [Promise.resolve(data)];
  await app.loadWeeklyReview(1);
  html = elements.get('weekly-review').innerHTML;
  if (!html.includes('Noted.')) throw Error('an acknowledged week must read as noted');
  if (html.includes('Approved · nothing to change.')) throw Error('the contradiction survived');
  data.cut_review.suggestion = {
    ...data.cut_review.suggestion, kind: 'calorie_change', open: true, decided: null,
    calorie_delta_kcal: -150, from_calorie_target: 3000, to_calorie_target: 2850,
    changes_calorie_target: true, headline: 'Try \u2212150 kcal next week',
    detail: '3000 \u2192 2850 kcal a day.',
  };

  // No suggestion at all falls back to the shipped placeholder copy.
  data.cut_review.suggestion = null;
  data.cut_review.last_decision = null;
  queue = [Promise.resolve(data)];
  await app.loadWeeklyReview(1);
  html = elements.get('weekly-review').innerHTML;
  if (!html.includes('Outside your goal band this week.')) throw Error('the fallback slot is gone');
  if (html.includes('cut-review-suggestion')) throw Error('an absent suggestion still rendered');

  // A malformed suggestion is ignored rather than half-rendered.
  data.cut_review.suggestion = {kind: 'calorie_change', headline: 'x'};
  queue = [Promise.resolve(data)];
  await app.loadWeeklyReview(1);
  if (elements.get('weekly-review').innerHTML.includes('cut-review-suggestion')) {
    throw Error('a suggestion without an id was rendered');
  }
});

await check('the delegated review listener is wired exactly once', async () => {
  if (elements.get('weekly-review').wired !== 1) throw Error('review listeners stacked across renders');
});

console.log(`${count} checks passed`);
