// Executes the shipped COACHING_NOTE block (S13 step 2) against fake elements.
// What it must prove is narrow: the note is asked for at most once per reviewed
// week, only when the server says the week could still earn one, it sends
// nothing but the week and the id the card rendered, and every refusal, failure
// and late answer leaves the card exactly as it was with no message anywhere.
import fs from 'node:fs';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8')
  + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const start = '// >>> COACHING_NOTE';
const end = '// <<< COACHING_NOTE';
if (!html.includes(start) || !html.includes(end)) throw new Error('note block not found');
const source = html.split(start, 2)[1].split(end, 1)[0];

// The block must not reach for storage, a provider, or a second endpoint, and
// must not carry a prompt, a model or a number of its own.
for (const forbidden of ['localStorage', 'sessionStorage', 'http://', 'https://',
                         'fetch(', 'anthropic', 'prompt', 'max_tokens']) {
  assert(!source.toLowerCase().includes(forbidden.toLowerCase()),
    `the note block must not use ${forbidden}`);
}
assert.equal((source.match(/api\(/g) || []).length, 1, 'exactly one request');

const SUGGESTION = {
  suggestion_id: 'cd7a8cb24e1f6d8c', kind: 'calorie_change',
  headline: 'Try −150 kcal next week', detail: '3000 → 2850 kcal a day.',
  week_start: '2026-08-17', week_end: '2026-08-23', note: null,
  note_provider: 'anthropic', open: true, decided: null,
};

function payload(over = {}, suggestionOver = {}) {
  return {
    cut_review: { suggestion: { ...SUGGESTION, ...suggestionOver } },
    coaching_note: { state: 'enabled', can_generate: true, ...over },
  };
}

const calls = [];
const statusWrites = [];
let pending = [];
let copy = null;
let existingNote = null;

class FakeCopy {
  constructor() { this.appended = []; }
  insertAdjacentHTML(position, markup) { this.appended.push({ position, markup }); }
}

function reset() {
  calls.length = 0; statusWrites.length = 0; pending = [];
  copy = new FakeCopy();
  existingNote = null;
}

const deps = {
  api(path, options) {
    calls.push({ path, options });
    return new Promise((resolve, reject) => pending.push({ resolve, reject }));
  },
  get(selector) {
    if (selector === '.cut-review-suggestion-copy') return copy;
    if (selector === '.cut-review-suggestion-note') return existingNote;
    return null;
  },
  status(text) { statusWrites.push(text); },
};

const factory = new Function('deps', `
  const $ = selector => deps.get(selector);
  const api = (...args) => deps.api(...args);
  const localDateYmd = () => '2026-08-29';
  const escapeHtml = value => String(value).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[ch]));
  const weeklyReviewIsoDate = value => /^\\d{4}-\\d{2}-\\d{2}$/.test(String(value));
  // Lives in the WEEKLY_REVIEW block; the note only ever reads it.
  const cutReviewSuggestionValid = suggestion => !!suggestion
    && typeof suggestion.suggestion_id === 'string' && !!suggestion.suggestion_id
    && typeof suggestion.headline === 'string' && !!suggestion.headline
    && typeof suggestion.detail === 'string' && !!suggestion.detail
    && weeklyReviewIsoDate(suggestion.week_start);
  const cutReviewNoteMarkup = note => (typeof note === 'string' && note)
    ? '<p class="cut-review-suggestion-note">' + escapeHtml(note) + '</p>' : '';
  const setWeeklyReviewStatus = text => deps.status(text);
  var weeklyReviewSignature = 'rendered';
  let authViewGeneration = 1;
  let logoutPending = false;
  ${source}
  return {
    requestCoachingNote,
    clearCoachingNote,
    setLogout(value) { logoutPending = value; },
    setGeneration(value) { authViewGeneration = value; },
    get signature() { return weeklyReviewSignature; },
    resetSignature() { weeklyReviewSignature = 'rendered'; },
    get asked() { return coachingNoteAsked; },
  };
`);
const app = factory(deps);

let count = 0;
async function check(name, fn) {
  reset();
  app.setLogout(false);
  app.setGeneration(1);
  app.clearCoachingNote();
  app.resetSignature();
  await fn();
  count += 1;
  console.log(`ok - ${name}`);
}

await check('one request carries only the week and the id the card rendered', async () => {
  const done = app.requestCoachingNote(payload(), 1);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, '/api/coaching/weekly-note');
  assert.equal(calls[0].options.method, 'POST');
  const body = JSON.parse(calls[0].options.body);
  assert.deepEqual(Object.keys(body).sort(), ['date', 'suggestion_id', 'week_start']);
  assert.equal(body.suggestion_id, 'cd7a8cb24e1f6d8c');
  assert.equal(body.week_start, '2026-08-17');
  assert.equal(body.date, '2026-08-29');
  // No text, no number, no prompt, no model.
  assert(!/calorie|kcal|target|delta|prompt|model|note":/i.test(calls[0].options.body));
  pending.shift().resolve({ ok: true, note: 'Solid week. Keep the plan.', reason: 'ok' });
  await done;
  assert.equal(copy.appended.length, 1);
  assert(copy.appended[0].markup.includes('Solid week. Keep the plan.'));
  assert.equal(copy.appended[0].position, 'beforeend');
  // The signature is dropped so the next ordinary reload re-reads the server's
  // own copy of the note rather than trusting this insertion.
  assert.equal(app.signature, '');
  // A note is decoration: it never writes a status line anywhere.
  assert.deepEqual(statusWrites, []);
});

await check('the same week is never asked for twice in one session', async () => {
  const first = app.requestCoachingNote(payload(), 1);
  pending.shift().resolve({ ok: true, note: 'Solid week.', reason: 'ok' });
  await first;
  await app.requestCoachingNote(payload(), 1);
  assert.equal(calls.length, 1);
});

await check('a server that says the week cannot earn one asks for nothing', async () => {
  for (const capability of [{ can_generate: false }, { can_generate: 'true' },
                            { state: 'disabled', can_generate: false }]) {
    await app.requestCoachingNote(payload(capability), 1);
  }
  await app.requestCoachingNote({ cut_review: {}, coaching_note: null }, 1);
  await app.requestCoachingNote({}, 1);
  await app.requestCoachingNote(null, 1);
  assert.equal(calls.length, 0);
});

await check('a week that already has a note asks for nothing', async () => {
  await app.requestCoachingNote(payload({}, { note: 'Already written.' }), 1);
  assert.equal(calls.length, 0);
});

await check('a card the review would not render is refused before any request', async () => {
  for (const over of [{ suggestion_id: '' }, { week_start: 'not-a-date' },
                      { headline: '' }, { detail: '' }]) {
    await app.requestCoachingNote(payload({}, over), 1);
  }
  assert.equal(calls.length, 0);
});

await check('a refusal shows nothing at all, with no message and no placeholder', async () => {
  for (const answer of [{ ok: true, note: null, reason: 'invented_number' },
                        { ok: true, note: '', reason: 'provider_timeout' },
                        { ok: true, note: 7, reason: 'ok' },
                        {}, null]) {
    reset();
    app.clearCoachingNote();
    const done = app.requestCoachingNote(payload(), 1);
    pending.shift().resolve(answer);
    await done;
    assert.equal(copy.appended.length, 0, JSON.stringify(answer));
    assert.deepEqual(statusWrites, []);
  }
});

await check('a failed request is silent and leaves the card untouched', async () => {
  const done = app.requestCoachingNote(payload(), 1);
  pending.shift().reject(Object.assign(new Error('Service unavailable.'), { status: 503 }));
  await done;
  assert.equal(copy.appended.length, 0);
  assert.deepEqual(statusWrites, []);
  assert.equal(app.signature, 'rendered', 'a failure must not invalidate the render');
});

await check('a logout mid-flight discards the answer instead of painting it late', async () => {
  const done = app.requestCoachingNote(payload(), 1);
  app.setLogout(true);
  pending.shift().resolve({ ok: true, note: 'Too late.', reason: 'ok' });
  await done;
  assert.equal(copy.appended.length, 0);
});

await check('an auth change mid-flight discards the answer too', async () => {
  const done = app.requestCoachingNote(payload(), 1);
  app.setGeneration(2);
  pending.shift().resolve({ ok: true, note: 'Too late.', reason: 'ok' });
  await done;
  assert.equal(copy.appended.length, 0);
});

await check('a logged-out render never asks for a note at all', async () => {
  app.setLogout(true);
  await app.requestCoachingNote(payload(), 1);
  assert.equal(calls.length, 0);
});

await check('a second render while one answer is in flight asks only once', async () => {
  const first = app.requestCoachingNote(payload(), 1);
  await app.requestCoachingNote(payload({}, { suggestion_id: 'ffffffffffffffff' }), 1);
  assert.equal(calls.length, 1);
  pending.shift().resolve({ ok: true, note: 'Solid week.', reason: 'ok' });
  await first;
});

await check('a note is never painted twice over one that is already on screen', async () => {
  existingNote = { tag: 'p' };
  const done = app.requestCoachingNote(payload(), 1);
  pending.shift().resolve({ ok: true, note: 'Solid week.', reason: 'ok' });
  await done;
  assert.equal(copy.appended.length, 0);
});

await check('clearing the review lets the next session ask again', async () => {
  const first = app.requestCoachingNote(payload(), 1);
  pending.shift().resolve({ ok: true, note: 'Solid week.', reason: 'ok' });
  await first;
  app.clearCoachingNote();
  assert.equal(app.asked, '');
  const again = app.requestCoachingNote(payload(), 1);
  assert.equal(calls.length, 2);
  pending.shift().resolve({ ok: true, note: 'Solid week.', reason: 'ok' });
  await again;
});

console.log(`${count} checks passed`);
