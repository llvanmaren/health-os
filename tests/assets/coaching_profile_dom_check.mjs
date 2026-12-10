// Executable DOM harness for the shipped coaching-profile Settings JS
// (issue #74). It runs the real block extracted from app/static/index.html —
// not a copy — against fake controls, proving the behaviors that static
// string assertions cannot: stale-response discard, logout/auth-generation
// privacy, preserved edits on load/save failure, the submission lock, the
// stale-409 no-overwrite path, and NULL-vs-empty list semantics.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = html.split('// >>> COACHING_PROFILE', 2)[1].split('// <<< COACHING_PROFILE', 1)[0];

class FakeClassList {
  constructor(initial = []) { this.values = new Set(initial); }
  add(v) { this.values.add(v); }
  remove(v) { this.values.delete(v); }
  toggle(v, force) { if (force === undefined) { this.values.has(v) ? this.values.delete(v) : this.values.add(v); } else if (force) { this.values.add(v); } else { this.values.delete(v); } }
  contains(v) { return this.values.has(v); }
}
function control(initial = '') {
  return { value: initial, checked: false, disabled: false, open: false, textContent: '', classList: new FakeClassList() };
}

const SELECTORS = [
  '#profile-effective-date', '#profile-primary-goal', '#profile-timeline-kind', '#profile-target-date',
  '#profile-target-date-field', '#profile-training-age', '#profile-available-days', '#profile-session-minutes',
  '#profile-equipment', '#profile-equipment-answered', '#profile-exercise-preferences',
  '#profile-exercise-preferences-answered', '#profile-constraints', '#profile-constraints-answered',
  '#profile-weight-direction', '#profile-target-rate', '#profile-goal-weight',
  '#profile-pain-status', '#profile-pain-note', '#profile-pain-note-field',
  '#profile-pain-abstain', '#profile-nutrition-status', '#profile-nutrition-note',
  '#profile-nutrition-note-field', '#profile-nutrition-abstain', '#save-coaching-profile',
  '#coaching-profile-status', '#coaching-profile-message', '#coaching-profile-card',
];
let els = {};
function resetElements() {
  els = {};
  for (const selector of SELECTORS) els[selector] = control();
  els['#profile-timeline-kind'].value = 'unknown';
  els['#profile-weight-direction'].value = 'unknown';
  els['#profile-pain-status'].value = 'unknown';
  els['#profile-nutrition-status'].value = 'unknown';
}
resetElements();

const pending = [];
const weeklyEligibilityRefreshes = [];
const context = {
  console, Date, Math, crypto,
  logoutPending: false, authViewGeneration: 0,
  coachingProfileRequestId: 0, coachingProfileRequestKey: null,
  coachingProfileExpectedRevisionId: null, coachingProfileDirty: false,
  coachingProfileSubmitting: false,
  $: selector => els[selector] || null,
  escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
  setValue: (selector, value) => { if (els[selector]) els[selector].value = value == null ? '' : value; },
  setNumberValue: (selector, value) => { if (els[selector]) els[selector].value = value == null ? '' : Number(value); },
  setMessage: (selector, text, kind = 'ok') => { if (els[selector]) { els[selector].textContent = text; els[selector].kind = kind; } },
  numberOrNull: value => (value === '' ? null : Number(value)),
  textOrEmpty: value => (value ? value.trim() : ''),
  localDateYmd: () => '2026-08-11',
  api: (path, options) => new Promise((resolve, reject) => pending.push({ path, options, resolve, reject })),
  // Lives in the separate WEEKLY_ELIGIBILITY block; stubbed here so this
  // harness can assert that a confirmed save re-reads the read-only weekly
  // verdict instead of leaving the pre-save gates on screen.
  loadWeeklyEligibility: generation => { weeklyEligibilityRefreshes.push(generation); },
};
vm.createContext(context);
context.document = { querySelector: () => null };
vm.runInContext(html.split('// >>> SETTINGS_VIEWS')[1].split('// <<< SETTINGS_VIEWS')[0], context);
vm.runInContext(html.split('// >>> TODAY_DATE_HELPERS')[1].split('// <<< TODAY_DATE_HELPERS')[0], context);
vm.runInContext(block, context);

function take(fragment) {
  const index = pending.findIndex(item => item.path.includes(fragment));
  assert(index >= 0, `missing pending request ${fragment}`);
  return pending.splice(index, 1)[0];
}
function savedProfile(over = {}) {
  return {
    revision_id: 12, request_id: 'profile-abc12345', effective_date: '2026-08-01',
    primary_goal: 'strength', timeline_kind: 'ongoing', target_date: null,
    training_age_months: 36, available_days_per_week: 4, session_duration_minutes: 60,
    equipment: ['Barbell'], exercise_preferences: [], constraints: null,
    weight_direction: 'maintain', target_rate_kg_per_week: 0.2, goal_weight_kg: 75,
    pain_injury_status: 'none', pain_injury_note: '',
    nutrition_safety_status: 'no_concern', nutrition_safety_note: '',
    source: 'user', created_at: '2026-08-01T10:00:00', ...over,
  };
}
function getPayload(profile, over = {}) {
  return {
    date: '2026-08-11', profile,
    known: profile ? ['primary_goal', 'timeline', 'equipment'] : [],
    unknown: profile ? ['constraints'] : ['primary_goal'],
    eligibility: { training: { eligible: false, reasons: ['constraints_unknown'] }, nutrition: { eligible: true, reasons: [] } },
    safety: { suppress_training_gap: false, suppress_nutrition_targets: false },
    provenance: {
      as_of: '2026-08-11', revision_id: profile ? profile.revision_id : null,
      effective_date: profile ? profile.effective_date : null,
      created_at: profile ? profile.created_at : null, source: profile ? 'user' : null,
      summary: 'User-entered coaching profile versions only',
    },
    ...over,
  };
}

// ---------------------------------------------------------------------------
// 1) Logout prevents the private request from starting at all.
// ---------------------------------------------------------------------------
context.logoutPending = true;
await context.loadCoachingProfile();
assert.equal(pending.length, 0, 'a logged-out load must not request private data');
context.logoutPending = false;

// ---------------------------------------------------------------------------
// 2) A normal load renders every field, and NULL vs [] survives the round trip.
// ---------------------------------------------------------------------------
let load = context.loadCoachingProfile();
take('/api/coaching/profile').resolve(getPayload(savedProfile()));
await load;
assert.equal(els['#profile-primary-goal'].value, 'strength');
assert.equal(els['#profile-training-age'].value, 36);
assert.equal(els['#profile-equipment'].value, 'Barbell');
assert.equal(els['#profile-equipment-answered'].checked, true);
// [] = reviewed/none -> answered ticked with empty text.
assert.equal(els['#profile-exercise-preferences'].value, '');
assert.equal(els['#profile-exercise-preferences-answered'].checked, true);
// null = not answered -> unticked and empty.
assert.equal(els['#profile-constraints'].value, '');
assert.equal(els['#profile-constraints-answered'].checked, false);
assert.equal(context.coachingProfileExpectedRevisionId, 12);
assert.equal(context.coachingProfileDirty, false);
assert.match(context.coachingProfileRequestKey, /^[A-Za-z0-9._-]{8,200}$/);
assert(els['#coaching-profile-status'].textContent.includes('Version 12'));

// The rebuilt payload preserves that exact distinction.
let body = context.coachingProfileFormPayload();
assert.equal(JSON.stringify(body.equipment), '["Barbell"]');
assert.equal(JSON.stringify(body.exercise_preferences), '[]');
assert.equal(body.constraints, null);
assert.equal(body.expected_revision_id, 12);
// The owner's own weekly target round-trips as a number, and a blank field
// stays an unanswered null rather than becoming a target of zero.
assert.equal(els['#profile-target-rate'].value, 0.2);
assert.equal(els['#profile-goal-weight'].value, 75);
assert.equal(body.target_rate_kg_per_week, 0.2);
assert.equal(body.goal_weight_kg, 75);
els['#profile-target-rate'].value = '';
els['#profile-goal-weight'].value = '';
const blankTarget = context.coachingProfileFormPayload();
assert.equal(blankTarget.target_rate_kg_per_week, null);
assert.equal(blankTarget.goal_weight_kg, null);
els['#profile-target-rate'].value = 0.2;
els['#profile-goal-weight'].value = 75;

// ---------------------------------------------------------------------------
// 3) A failed load never clears visible edits.
// ---------------------------------------------------------------------------
els['#profile-training-age'].value = '99';
context.coachingProfileDirty = true;
load = context.loadCoachingProfile();
take('/api/coaching/profile').reject(Object.assign(new Error('Request failed: 500'), { status: 500 }));
await load;
assert.equal(els['#profile-training-age'].value, '99', 'a failed load must not wipe edits');
assert.equal(els['#coaching-profile-message'].kind, 'error');

// ---------------------------------------------------------------------------
// 4) A successful background load never overwrites unsaved edits either.
// ---------------------------------------------------------------------------
load = context.loadCoachingProfile();
take('/api/coaching/profile').resolve(getPayload(savedProfile({ training_age_months: 1 })));
await load;
assert.equal(els['#profile-training-age'].value, '99', 'dirty edits outrank a background refresh');
context.coachingProfileDirty = false;

// ---------------------------------------------------------------------------
// 5) Latest load wins: a slow older response cannot repaint over a newer one.
// ---------------------------------------------------------------------------
const older = context.loadCoachingProfile();
const olderPending = take('/api/coaching/profile');
const newer = context.loadCoachingProfile();
const newerPending = take('/api/coaching/profile');
newerPending.resolve(getPayload(savedProfile({ revision_id: 20, primary_goal: 'hypertrophy' })));
await newer;
olderPending.resolve(getPayload(savedProfile({ revision_id: 5, primary_goal: 'other' })));
await older;
assert.equal(els['#profile-primary-goal'].value, 'hypertrophy');
assert.equal(context.coachingProfileExpectedRevisionId, 20);

// ---------------------------------------------------------------------------
// 6) An auth-generation change invalidates an in-flight private response.
// ---------------------------------------------------------------------------
load = context.loadCoachingProfile(context.authViewGeneration);
const inFlight = take('/api/coaching/profile');
context.authViewGeneration += 1;
inFlight.resolve(getPayload(savedProfile({ revision_id: 77, primary_goal: 'body_recomposition' })));
await load;
assert.equal(els['#profile-primary-goal'].value, 'hypertrophy', 'a superseded session must not render');
assert.equal(context.coachingProfileExpectedRevisionId, 20);

// ---------------------------------------------------------------------------
// 7) Logout conceals every profile answer immediately.
// ---------------------------------------------------------------------------
els['#profile-pain-note'].value = 'private note';
els['#coaching-profile-card'].open = true;
context.clearCoachingProfile();
assert.equal(els['#profile-pain-note'].value, '');
assert.equal(els['#profile-primary-goal'].value, '');
assert.equal(els['#profile-equipment'].value, '');
assert.equal(els['#profile-equipment-answered'].checked, false);
assert.equal(els['#profile-pain-status'].value, 'unknown');
assert.equal(els['#coaching-profile-status'].textContent, '');
assert.equal(els['#coaching-profile-card'].open, false);
assert.equal(context.coachingProfileExpectedRevisionId, null);
assert.equal(context.coachingProfileRequestKey, null);

// ---------------------------------------------------------------------------
// 8) Conditional fields only exist for the answer that justifies them.
// ---------------------------------------------------------------------------
els['#profile-pain-status'].value = 'present';
els['#profile-nutrition-status'].value = 'concern';
els['#profile-timeline-kind'].value = 'target_date';
context.syncCoachingProfileConditionalFields();
assert.equal(els['#profile-pain-note-field'].classList.contains('hidden'), false);
assert.equal(els['#profile-pain-abstain'].classList.contains('hidden'), false);
assert.equal(els['#profile-nutrition-note-field'].classList.contains('hidden'), false);
assert.equal(els['#profile-target-date-field'].classList.contains('hidden'), false);
els['#profile-pain-status'].value = 'none';
els['#profile-nutrition-status'].value = 'no_concern';
els['#profile-timeline-kind'].value = 'ongoing';
context.syncCoachingProfileConditionalFields();
assert.equal(els['#profile-pain-note-field'].classList.contains('hidden'), true);
assert.equal(els['#profile-nutrition-abstain'].classList.contains('hidden'), true);
assert.equal(els['#profile-target-date-field'].classList.contains('hidden'), true);
// A hidden note is never submitted, so a superseded note cannot be re-saved.
els['#profile-pain-note'].value = 'stale note';
els['#profile-target-date'].value = '2027-01-01';
body = context.coachingProfileFormPayload();
assert.equal(body.pain_injury_note, '');
assert.equal(body.target_date, null);

// ---------------------------------------------------------------------------
// 9) Submitting locks every control until the response lands.
// ---------------------------------------------------------------------------
resetElements();
context.authViewGeneration = 0;
context.coachingProfileRequestKey = 'profile-locktest01';
context.coachingProfileExpectedRevisionId = 20;
els['#profile-effective-date'].value = '2026-08-11';
let save = context.submitCoachingProfile();
assert.equal(els['#save-coaching-profile'].disabled, true, 'save button must lock while submitting');
assert.equal(els['#profile-primary-goal'].disabled, true, 'inputs must lock while submitting');
assert.equal(context.coachingProfileSubmitting, true);
// A second submit while locked must not fire another request.
const before = pending.length;
await context.submitCoachingProfile();
assert.equal(pending.length, before, 'the submission lock must block a double submit');
const savePending = take('/api/coaching/profile');
assert.equal(savePending.options.method, 'PUT');
take_check: {
  const sent = JSON.parse(savePending.options.body);
  assert.equal(sent.request_id, 'profile-locktest01');
  assert.equal(sent.expected_revision_id, 20);
}
savePending.resolve({ ok: true, duplicate: false, revision_id: 21, ...getPayload(savedProfile({ revision_id: 21 })) });
await save;
assert.equal(els['#save-coaching-profile'].disabled, false, 'controls unlock after a save');
assert.equal(context.coachingProfileSubmitting, false);
assert.equal(context.coachingProfileExpectedRevisionId, 21);
assert.equal(context.coachingProfileDirty, false);
assert(els['#coaching-profile-message'].textContent.includes('Saved coaching profile version 21'));
assert(els['#coaching-profile-message'].textContent.includes('Goals and templates were not changed'));
// A fresh idempotency key is issued so the next save is a new operation.
assert.notEqual(context.coachingProfileRequestKey, 'profile-locktest01');
// A confirmed save re-reads the weekly verdict for the same auth generation,
// so answering a profile field visibly closes its gate.
assert.deepEqual(weeklyEligibilityRefreshes, [context.authViewGeneration]);

// ---------------------------------------------------------------------------
// 10) A stale 409 keeps the edits, unlocks, and requires a reload.
// ---------------------------------------------------------------------------
els['#profile-training-age'].value = '42';
els['#profile-primary-goal'].value = 'strength';
context.coachingProfileDirty = true;
save = context.submitCoachingProfile();
take('/api/coaching/profile').reject(Object.assign(
  new Error('The coaching profile changed since this form was loaded.'), { status: 409 },
));
await save;
assert.equal(els['#profile-training-age'].value, '42', 'a 409 must keep the typed edits');
assert.equal(els['#profile-primary-goal'].value, 'strength');
assert.equal(context.coachingProfileDirty, true, 'a rejected save is still unsaved work');
assert.equal(els['#save-coaching-profile'].disabled, false);
assert.equal(els['#coaching-profile-message'].kind, 'error');
assert.match(els['#coaching-profile-message'].textContent, /reload/i);
assert.match(els['#coaching-profile-message'].textContent, /kept/i);
// No automatic retry happened.
assert.equal(pending.length, 0);

// ---------------------------------------------------------------------------
// 11) A generic save failure also preserves edits and unlocks.
// ---------------------------------------------------------------------------
save = context.submitCoachingProfile();
take('/api/coaching/profile').reject(Object.assign(new Error('Request failed: 500'), { status: 500 }));
await save;
assert.equal(els['#profile-training-age'].value, '42');
assert.equal(els['#save-coaching-profile'].disabled, false);
assert.equal(els['#coaching-profile-message'].kind, 'error');

// ---------------------------------------------------------------------------
// 12) Server text is escaped, and a hostile string can never become markup.
// ---------------------------------------------------------------------------
context.renderCoachingProfileStatus(getPayload(savedProfile(), {
  provenance: { revision_id: '<img src=x onerror=alert(1)>', effective_date: '<script>alert(1)</script>' },
  known: ['primary_goal'],
}));
const status = els['#coaching-profile-status'].textContent;
assert(!status.includes('<img src=x'), 'raw markup must not reach the status line');
assert(!status.includes('<script>'));
assert(status.includes('&lt;img src=x'));

// A missing profile reads as an explicit unknown, not a blank or a guess.
context.renderCoachingProfileStatus(getPayload(null));
assert(els['#coaching-profile-status'].textContent.includes('No coaching profile saved yet'));
assert(els['#coaching-profile-status'].textContent.includes('unknown'));

// ---------------------------------------------------------------------------
// 13) List text parsing trims, drops blanks, and keeps the empty answer empty.
// ---------------------------------------------------------------------------
assert.equal(JSON.stringify(context.parseProfileListText('  Barbell \n\n  Rack  \n   \n')), '["Barbell","Rack"]');
assert.equal(JSON.stringify(context.parseProfileListText('')), '[]');
assert.equal(JSON.stringify(context.parseProfileListText(null)), '[]');
assert.equal(context.formatProfileListText(null), '');
assert.equal(context.formatProfileListText(['a', 'b']), 'a\nb');

console.log('coaching profile DOM privacy/race/lock/escaping/NULL-vs-empty checks passed');
