import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = 'function concealCoachNote() {' + html.split('function concealCoachNote() {', 2)[1].split('    function currentWorkoutDraftIsResumable', 1)[0];

class FakeClassList {
  constructor() { this.values = new Set(['hidden']); }
  add(v) { this.values.add(v); }
  remove(v) { this.values.delete(v); }
  contains(v) { return this.values.has(v); }
}
function fakeElement() {
  return {
    classList: new FakeClassList(), attrs: new Set(['hidden']), writes: 0, _html: '',
    _disclosure: { open: false, removeAttribute(name) { if (name === 'open') this.open = false; } },
    setAttribute(name) { this.attrs.add(name); },
    removeAttribute(name) { this.attrs.delete(name); },
    hasAttribute(name) { return this.attrs.has(name); },
    querySelector(selector) {
      if (selector === '.today-plan-secondary-disclosure' && this._html.includes('today-plan-secondary-disclosure')) return this._disclosure;
      return null;
    },
    set innerHTML(value) { this._html = value; this._disclosure.open = false; this.writes += 1; },
    get innerHTML() { return this._html; },
  };
}
function fakeTextElement() {
  return { textContent: '', innerHTML: '' };
}
const planEl = fakeElement();
// S28/B14: Today's own error banner. While it is hidden the plan card owns its
// failure copy; once it is showing, the banner is the screen's only voice.
const statusErrorEl = fakeElement();
statusErrorEl.classList.add('hidden');
const coachEl = fakeElement();
const nowEls = {
  '#today-now-freshness': fakeTextElement(),
  '#today-now-action': fakeTextElement(),
  '#today-now-why': fakeTextElement(),
  '#today-now-cta': fakeTextElement(),
};
const appClasses = new FakeClassList(); appClasses.remove('hidden');
const overviewClasses = new FakeClassList(); overviewClasses.remove('hidden');
const appCard = { classList: appClasses };
const overview = { classList: overviewClasses };
const pending = [];
const context = {
  console, Date,
  document: { visibilityState: 'visible' }, appCard,
  planRequestId: 0, coachingRequestId: 0, authViewGeneration: 0,
  logoutPending: false, renderedPlanSignature: '', renderedCoachSignature: '',
  pendingCoachContext: null, todayPlanAdviceState: 'fallback',
  $: selector => selector === '#today-plan' ? planEl : (selector === '#today-coach' ? coachEl : (selector === '#overview-panel' ? overview : (selector === '#today-status-error' ? statusErrorEl : (nowEls[selector] || null)))),
  readinessCurrent: null, readinessLoadedDate: null,
  escapeHtml: value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
  localDateYmd: () => '2026-08-07',
  api: path => new Promise((resolve, reject) => pending.push({ path, resolve, reject })),
};
vm.createContext(context);
vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
vm.runInContext(html.slice(html.indexOf('    function updateTodayStatusSentence('), html.indexOf('    function renderTodayStatus(')), context);
vm.runInContext(html.split('// >>> LAST_KNOWN_ON_FAILURE', 2)[1].split('// <<< LAST_KNOWN_ON_FAILURE', 1)[0], context);
vm.runInContext(block, context);

function sampleAction(overrides = {}) {
  return {
    id: 'training_gap', action: 'Close the rolling 7-day gap.',
    why: '1 of 4 workouts in the last 7 days; last workout 2 days ago.',
    freshness: { as_of: '2026-08-07', signal_date: '2026-08-05', status: 'stale' },
    confidence: { level: 'high', reason: 'Directly from logged workouts.' },
    tradeoff: 'Another session competes with recovery time.',
    next_feedback: 'Is the rolling target realistic?', ...overrides,
  };
}
const coachContext = { phase: 'midday', note: 'Choose a protein-focused meal.', provenance: 'Stored targets and food.' };
function take(fragment) {
  const index = pending.findIndex(item => item.path.includes(fragment));
  assert(index >= 0, `missing pending ${fragment}`);
  return pending.splice(index, 1)[0];
}

// Logout prevents either private request from starting.
context.logoutPending = true;
await context.loadCoachNote('2026-08-07');
await context.loadTodayPlan('2026-08-07');
assert.equal(pending.length, 0);
context.logoutPending = false;

// Coach-first: hold the coach while plan is pending, then suppress it for a non-empty plan.
let coachRequest = context.loadCoachNote('2026-08-07');
let planRequest = context.loadTodayPlan('2026-08-07');
take('/api/coaching/').resolve({ context: coachContext });
await coachRequest;
assert(coachEl.hasAttribute('hidden'));
take('/api/today/').resolve({ actions: [sampleAction()] });
await planRequest;
assert(planEl.hasAttribute('hidden'));
assert.equal(nowEls['#today-now-action'].textContent, 'Close the rolling 7-day gap.');
assert(coachEl.hasAttribute('hidden'));

// Plan-first: a later coach response cannot render adjacent duplicate advice.
coachRequest = context.loadCoachNote('2026-08-07');
planRequest = context.loadTodayPlan('2026-08-07');
take('/api/today/').resolve({ actions: [sampleAction({ action: 'Plan wins' })] });
await planRequest;
take('/api/coaching/').resolve({ context: coachContext });
await coachRequest;
assert.equal(nowEls['#today-now-action'].textContent, 'Plan wins');
assert(coachEl.hasAttribute('hidden'));

// Empty plan renders a non-clinical readiness fallback in Now while the held
// Coach note remains secondary.
coachRequest = context.loadCoachNote('2026-08-07');
planRequest = context.loadTodayPlan('2026-08-07');
take('/api/coaching/').resolve({ context: coachContext });
await coachRequest;
take('/api/today/').resolve({ actions: [] });
await planRequest;
assert(planEl.hasAttribute('hidden'));
assert(!coachEl.hasAttribute('hidden'));
assert(coachEl.innerHTML.includes('Choose a protein-focused meal'));
assert.equal(nowEls['#today-now-freshness'].textContent, 'Optional');
assert.equal(nowEls['#today-now-action'].textContent, 'How are you feeling today?');
assert.match(nowEls['#today-now-cta'].innerHTML, /Check in/);

// Failed plan can update back to the readiness fallback when the later Coach
// response reconciles the no-plan state.
planRequest = context.loadTodayPlan('2026-08-07');
coachRequest = context.loadCoachNote('2026-08-07');
take('/api/today/').reject(new Error('500'));
await planRequest;
take('/api/coaching/').resolve({ context: coachContext });
await coachRequest;
assert(!coachEl.hasAttribute('hidden'));
assert.equal(nowEls['#today-now-action'].textContent, 'How are you feeling today?');

// A new date/phase cycle clears the previous Coach fallback. If the new Plan
// fails before the new Coach resolves, stale prior-cycle advice stays hidden.
planRequest = context.loadTodayPlan('2026-08-08');
assert(coachEl.hasAttribute('hidden'));
take('/api/today/').reject(new Error('500'));
await planRequest;
assert(coachEl.hasAttribute('hidden'));
context.renderCoachNote({ ...coachContext, note: 'Fresh cycle coach.' });
assert(!coachEl.hasAttribute('hidden'));
assert(coachEl.innerHTML.includes('Fresh cycle coach'));

// Dynamic plan fields remain escaped and unchanged renders avoid live-region rewrites.
context.renderTodayPlan([sampleAction({ action: '<img src=x onerror=alert(1)>', why: '<script>alert(1)</script>' })]);
assert.equal(nowEls['#today-now-action'].textContent, '<img src=x onerror=alert(1)>');
assert.equal(nowEls['#today-now-why'].textContent, '<script>alert(1)</script>');
const writes = planEl.writes;
context.renderTodayPlan([sampleAction({ action: '<img src=x onerror=alert(1)>', why: '<script>alert(1)</script>' })]);
assert.equal(planEl.writes, writes);

// Latest plan request wins and malformed responses remain capped at four.
const older = context.loadTodayPlan('2026-08-07');
const oldPending = take('/api/today/');
const newer = context.loadTodayPlan('2026-08-08');
const newPending = take('/api/today/');
newPending.resolve({ actions: [sampleAction({ action: 'New plan action' })] });
await newer;
oldPending.resolve({ actions: [sampleAction({ action: 'Old plan action' })] });
await older;
assert.equal(nowEls['#today-now-action'].textContent, 'New plan action');
const multiActionList = [1, 2, 3, 4, 5, 6].map(n => sampleAction({ id: `x${n}`, action: `Action ${n}` }));
context.renderTodayPlan(multiActionList);
assert.equal(nowEls['#today-now-action'].textContent, 'Action 1');
assert.equal((planEl.innerHTML.match(/today-plan-item/g) || []).length, 3);
assert.match(planEl.innerHTML, /<details class="today-plan-secondary-disclosure">/);
assert.match(planEl.innerHTML, /<summary>Also today \(3\)<\/summary>/);
assert.doesNotMatch(planEl.innerHTML, /<summary>[^<]*<button|<summary>[^<]*<details/);
assert.match(planEl.innerHTML, /Why &amp; tradeoffs/);

// A same-signature refresh collapses an already-open secondary disclosure
// synchronously, then restores the same content without rewriting it.
planEl._disclosure.open = true;
const multiWrites = planEl.writes;
planRequest = context.loadTodayPlan('2026-08-08');
assert.equal(planEl._disclosure.open, false);
take('/api/today/').resolve({ actions: multiActionList });
await planRequest;
assert.equal(planEl.writes, multiWrites);
assert.equal(planEl._disclosure.open, false);

// Freshness label distinguishes actual signal date from "today": a signal
// from yesterday is still "current" (within the freshness window) but the
// label must not falsely claim it is from today.
assert.equal(
  context.planFreshnessLabel({ status: 'current', as_of: '2026-08-07', signal_date: '2026-08-07' }),
  'Current — from today',
);
assert.equal(
  context.planFreshnessLabel({ status: 'current', as_of: '2026-08-07', signal_date: '2026-08-06' }),
  'Current — from Thu 6 Aug',
);

// The remaining cases drive the real loadTodayPlan() path end to end (not a
// direct renderTodayPlan() call) so the synchronous conceal-before-request
// step, the preserved-markup unchanged-refresh fast path, the
// changed-response overwrite, and the failure full-clear are all exercised
// exactly as the browser would trigger them.
const yesterdayAction = sampleAction({ action: 'Yesterday plan action' });
let planLoad = context.loadTodayPlan('2026-08-07');
take('/api/today/').resolve({ actions: [yesterdayAction] });
await planLoad;
assert(planEl.hasAttribute('hidden'));
assert.equal(nowEls['#today-now-action'].textContent, 'Yesterday plan action');
assert.equal(context.todayPlanAdviceState, 'shown');

// While the plan is in flight the action slot holds a reserved placeholder of
// exactly the button's height — no label, no role, nothing private — so Today
// can be revealed on its status snapshot without a later layout shift.
const CTA_RESERVE = '<span class="today-now-cta-reserve" aria-hidden="true"></span>';

// conceal-for-refresh + unchanged-response-restores-without-rewrite: a
// refresh for the same date/content must conceal synchronously (hidden
// while pending, but markup/signature preserved — not cleared), then on an
// unchanged successful response reveal the existing markup without
// rewriting the aria-live region, landing back on 'shown'.
const writesBeforeUnchangedRefresh = planEl.writes;
planLoad = context.loadTodayPlan('2026-08-07');
assert(planEl.hasAttribute('hidden'));
assert.equal(nowEls['#today-now-freshness'].textContent, 'Loading');
assert.equal(nowEls['#today-now-action'].textContent, 'Checking today...');
assert.equal(nowEls['#today-now-why'].textContent, 'Health OS is loading the current plan.');
assert.equal(nowEls['#today-now-cta'].innerHTML, CTA_RESERVE);
assert.equal(context.todayPlanAdviceState, 'pending');
take('/api/today/').resolve({ actions: [yesterdayAction] });
await planLoad;
assert.equal(planEl.writes, writesBeforeUnchangedRefresh);
assert.equal(context.todayPlanAdviceState, 'shown');
assert.equal(nowEls['#today-now-action'].textContent, 'Yesterday plan action');

// changed-response/date: stale content stays concealed-but-present in the
// DOM while the request is in flight, but must never remain visible once
// the resolved response differs — this is the stale-plan-during-refresh
// guard proven through the real refresh path.
planLoad = context.loadTodayPlan('2026-08-08');
assert(planEl.hasAttribute('hidden'));
take('/api/today/').resolve({ actions: [sampleAction({ action: 'New day plan action' })] });
await planLoad;
assert(planEl.hasAttribute('hidden'));
assert.equal(nowEls['#today-now-action'].textContent, 'New day plan action');
assert.equal(context.todayPlanAdviceState, 'shown');

// Failure fully clears the private markup/signature (no concealed-but-stale
// leftovers survive a failed refresh).
planLoad = context.loadTodayPlan('2026-08-09');
assert(planEl.hasAttribute('hidden'));
take('/api/today/').reject(new Error('500'));
await planLoad;
assert(planEl.hasAttribute('hidden'));
assert.equal(planEl.innerHTML, '');
assert.equal(context.todayPlanAdviceState, 'fallback');

// Auth changes invalidate a pending request after Now has already been cleared;
// the stale response must not restore old private action text or CTA.
planLoad = context.loadTodayPlan('2026-08-10', context.authViewGeneration);
assert.equal(nowEls['#today-now-action'].textContent, 'Checking today...');
assert.equal(nowEls['#today-now-cta'].innerHTML, CTA_RESERVE);
const stalePending = take('/api/today/');
context.authViewGeneration += 1;
stalePending.resolve({ actions: [sampleAction({ action: 'Stale auth action', why: 'Stale why.' })] });
await planLoad;
assert.equal(nowEls['#today-now-action'].textContent, 'Checking today...');
assert.equal(nowEls['#today-now-why'].textContent, 'Health OS is loading the current plan.');
assert.equal(nowEls['#today-now-cta'].innerHTML, CTA_RESERVE);

// A later valid response under the current generation repopulates Now.
planLoad = context.loadTodayPlan('2026-08-11', context.authViewGeneration);
take('/api/today/').resolve({ actions: [sampleAction({ action: 'Latest valid action', why: 'Latest valid why.' })] });
await planLoad;
assert.equal(nowEls['#today-now-action'].textContent, 'Latest valid action');
assert.equal(nowEls['#today-now-why'].textContent, 'Latest valid why.');

// Error state remains non-private and exposes no CTA.
planLoad = context.loadTodayPlan('2026-08-12', context.authViewGeneration);
assert.equal(nowEls['#today-now-action'].textContent, 'Checking today...');
take('/api/today/').reject(new Error('500'));
await planLoad;
assert.equal(nowEls['#today-now-action'].textContent, "Couldn't load today's plan.");
assert.equal(nowEls['#today-now-cta'].innerHTML, '');

// S28/B14: the same failure while Today's banner is already showing says it
// once. The Up next card drops back to its ordinary no-plan copy instead of
// adding "Plan unavailable", "Couldn't load today's plan." and a third line
// about the one outage the banner has already named (visual review s04, p87).
statusErrorEl.classList.remove('hidden');
planLoad = context.loadTodayPlan('2026-08-13', context.authViewGeneration);
take('/api/today/').reject(new Error('500'));
await planLoad;
assert.notEqual(nowEls['#today-now-action'].textContent, "Couldn't load today's plan.");
assert.notEqual(nowEls['#today-now-freshness'].textContent, 'Plan unavailable');
assert.match(nowEls['#today-now-action'].textContent, /\S/);
assert.match(nowEls['#today-now-cta'].innerHTML, /data-now-fallback="readiness"/);
statusErrorEl.classList.add('hidden');

// S41: a training lead action with a named session makes the hero that
// session: its title, one line of facts and "Start workout". Any other lead
// action, a missing session, or a draft on this device keeps the old hero.
const peek = name => vm.runInContext(name, context);
const s41Session = {
  template_key: 'lower-b', title: 'Lower B', last_done: '2026-08-04',
  exercise_count: 4, lead_exercises: ['Back squat', 'Romanian deadlift'],
};
planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
take('/api/today/').resolve({ actions: [sampleAction()], session: s41Session });
await planLoad;
assert.equal(nowEls['#today-now-action'].textContent, 'Lower B');
assert.equal(nowEls['#today-now-why'].textContent, 'Last done Tue 4 Aug. Back squat and Romanian deadlift lead.');
assert.match(nowEls['#today-now-cta'].innerHTML, /data-now-session="lower-b"[^>]*>Start workout<\/button>/);
assert.doesNotMatch(nowEls['#today-now-cta'].innerHTML, /data-plan-action/);
assert.equal(nowEls['#today-now-freshness'].hidden, true);
assert.deepEqual(JSON.parse(JSON.stringify(peek('renderedNowSession'))), { key: 'lower-b', title: 'Lower B', generation: context.authViewGeneration });

for (const [session, line] of [
  [{ ...s41Session, last_done: null }, 'Not done yet. Back squat and Romanian deadlift lead.'],
  [{ ...s41Session, lead_exercises: ['Back squat'] }, 'Last done Tue 4 Aug. Back squat leads.'],
  [{ ...s41Session, lead_exercises: [] }, 'Last done Tue 4 Aug.'],
  [{ ...s41Session, last_done: '2025-11-11' }, 'Last done Tue 11 Nov 2025. Back squat and Romanian deadlift lead.'],
]) {
  planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
  take('/api/today/').resolve({ actions: [sampleAction()], session });
  await planLoad;
  assert.equal(nowEls['#today-now-why'].textContent, line);
}

// The title is text, never markup; the key is escaped in the attribute.
planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
take('/api/today/').resolve({ actions: [sampleAction()], session: { ...s41Session, template_key: 'a<b', title: '<b>Legs</b>' } });
await planLoad;
assert.equal(nowEls['#today-now-action'].textContent, '<b>Legs</b>');
assert.match(nowEls['#today-now-cta'].innerHTML, /data-now-session="a&lt;b"/);
assert.doesNotMatch(nowEls['#today-now-cta'].innerHTML, /<b>/);

// A safety or other lead action keeps today's hero even with a session.
for (const id of ['pain_injury_abstain', 'readiness_rest_intent', 'readiness_time_conflict', 'weight_data_caution', 'nutrition_gap']) {
  planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
  take('/api/today/').resolve({ actions: [sampleAction({ id, action: `Lead ${id}`, why: 'Why.' })], session: s41Session });
  await planLoad;
  assert.equal(nowEls['#today-now-action'].textContent, `Lead ${id}`, id);
  assert.doesNotMatch(nowEls['#today-now-cta'].innerHTML, /data-now-session/, id);
  assert.equal(peek('renderedNowSession'), null, id);
}

// No session (no templates, or trained today): the old training hero.
planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
take('/api/today/').resolve({ actions: [sampleAction()], session: null });
await planLoad;
assert.equal(nowEls['#today-now-action'].textContent, 'Close the rolling 7-day gap.');
assert.match(nowEls['#today-now-cta'].innerHTML, /data-plan-action="training_gap"/);

// A draft on this device keeps the existing resume path.
context.currentWorkoutDraftIsResumable = () => true;
planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
take('/api/today/').resolve({ actions: [sampleAction()], session: s41Session });
await planLoad;
assert.equal(nowEls['#today-now-action'].textContent, 'Close the rolling 7-day gap.');
assert.match(nowEls['#today-now-cta'].innerHTML, /data-plan-action="training_gap"/);
delete context.currentWorkoutDraftIsResumable;

// No actions: the fallback's workout task becomes the session; its other
// tasks (check in, log food) stay as they were.
context.readinessCurrent = { saved: true }; context.readinessLoadedDate = '2026-08-07';
context.foodLoggedToday = () => true;
planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
take('/api/today/').resolve({ actions: [], session: s41Session });
await planLoad;
assert.equal(nowEls['#today-now-action'].textContent, 'Lower B');
assert.match(nowEls['#today-now-cta'].innerHTML, /data-now-session="lower-b"/);
context.foodLoggedToday = () => false;
context.renderNowCardFallback(null);
assert.equal(nowEls['#today-now-action'].textContent, 'Add a meal to your day');
assert.equal(peek('renderedNowSession'), null);
context.readinessCurrent = null; context.readinessLoadedDate = null; delete context.foodLoggedToday;

// A failed read and the privacy teardown forget the session.
planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
take('/api/today/').resolve({ actions: [sampleAction()], session: s41Session });
await planLoad;
context.clearNowCard();
assert.equal(peek('todayPlanSession'), null);
assert.equal(peek('renderedNowSession'), null);
planLoad = context.loadTodayPlan('2026-08-07', context.authViewGeneration);
take('/api/today/').reject(new Error('500'));
await planLoad;
assert.equal(peek('todayPlanSession'), null);
assert.doesNotMatch(nowEls['#today-now-cta'].innerHTML, /data-now-session/);

console.log('today advice arbitration/race/privacy/escaping checks passed');
