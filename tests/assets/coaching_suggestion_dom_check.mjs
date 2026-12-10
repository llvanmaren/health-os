// Executes the shipped COACHING_SUGGESTION block (S13) against fake controls.
// This is the only path in the client from the weekly review to a saved goal,
// so what it must prove is narrow: it sends back exactly what the card
// rendered, it writes once, a failure changes nothing on screen, and a logout
// or auth change discards the answer instead of applying it late.
import fs from 'node:fs';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8')
  + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const start = '// >>> COACHING_SUGGESTION';
const end = '// <<< COACHING_SUGGESTION';
if (!html.includes(start) || !html.includes(end)) throw new Error('suggestion block not found');
const source = html.split(start, 2)[1].split(end, 1)[0];

// The block must not reach for storage, a provider, or a second endpoint.
for (const forbidden of ['localStorage', 'sessionStorage', 'http://', 'https://', 'fetch(']) {
  assert(!source.includes(forbidden), `the suggestion block must not use ${forbidden}`);
}
assert.equal((source.match(/api\(/g) || []).length, 1, 'exactly one request');

const calls = [];
const reviewReloads = [];
const goalReloads = [];
let pending = [];
const status = { textContent: '' };
let buttons = [];

function makeButton(decision, suggestion, week) {
  return { dataset: { decision, suggestion, week }, disabled: false };
}
function reset() {
  calls.length = 0; reviewReloads.length = 0; goalReloads.length = 0; pending = [];
  status.textContent = '';
  buttons = [makeButton('approved', 'cd7a8cb24e1f6d8c', '2026-08-17'),
             makeButton('not_now', 'cd7a8cb24e1f6d8c', '2026-08-17')];
}
reset();

const deps = {
  api(path, options) {
    calls.push({ path, options });
    return new Promise((resolve, reject) => pending.push({ resolve, reject }));
  },
  reloadReview(generation) { reviewReloads.push(generation); },
  reloadGoals() { goalReloads.push(true); return Promise.resolve(); },
};
const factory = new Function('deps', 'statusEl', 'getButtons', `
  const $ = selector => (selector === '.cut-review-suggestion-status' ? statusEl : null);
  const api = (...args) => deps.api(...args);
  const localDateYmd = () => '2026-08-29';
  const weeklyReviewIsoDate = value => /^\\d{4}-\\d{2}-\\d{2}$/.test(String(value));
  const loadWeeklyReview = generation => deps.reloadReview(generation);
  const loadGoals = () => deps.reloadGoals();
  const document = { querySelectorAll: () => getButtons() };
  let authViewGeneration = 1;
  let logoutPending = false;
  ${source}
  return {
    decideCoachingSuggestion,
    setLogout(value) { logoutPending = value; },
    setGeneration(value) { authViewGeneration = value; },
    get pendingFlag() { return coachingSuggestionPending; },
  };
`);
const app = factory(deps, status, () => buttons);

let count = 0;
async function check(name, fn) {
  reset();
  app.setLogout(false);
  app.setGeneration(1);
  await fn();
  count += 1;
  console.log(`ok - ${name}`);
}

await check('approving posts exactly what the card rendered and nothing else', async () => {
  const done = app.decideCoachingSuggestion(buttons[0]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, '/api/coaching/weekly-suggestion/decision');
  assert.equal(calls[0].options.method, 'POST');
  const body = JSON.parse(calls[0].options.body);
  assert.deepEqual(Object.keys(body).sort(),
    ['date', 'decision', 'request_id', 'suggestion_id', 'week_start']);
  assert.equal(body.decision, 'approved');
  assert.equal(body.suggestion_id, 'cd7a8cb24e1f6d8c');
  assert.equal(body.week_start, '2026-08-17');
  assert.equal(body.date, '2026-08-29');
  assert.match(body.request_id, /^[A-Za-z0-9._-]{8,200}$/);
  // No calorie number, target or step is ever sent.
  assert(!/calorie|kcal|target|delta/i.test(calls[0].options.body));
  // Both controls lock while the answer is in flight.
  assert(buttons.every(button => button.disabled));
  assert(status.textContent.length > 0);
  pending.shift().resolve({ ok: true });
  await done;
  // The card is re-read, never predicted.
  assert.deepEqual(reviewReloads, [1]);
  assert.equal(goalReloads.length, 1);
});

await check('declining records the answer through the same one request', async () => {
  const done = app.decideCoachingSuggestion(buttons[1]);
  assert.equal(JSON.parse(calls[0].options.body).decision, 'not_now');
  pending.shift().resolve({ ok: true });
  await done;
  assert.deepEqual(reviewReloads, [1]);
});

await check('a second press while one answer is in flight is ignored', async () => {
  const first = app.decideCoachingSuggestion(buttons[0]);
  await app.decideCoachingSuggestion(buttons[1]);
  assert.equal(calls.length, 1, 'one press, one write');
  pending.shift().resolve({ ok: true });
  await first;
});

await check('a failed answer changes nothing and says why', async () => {
  const done = app.decideCoachingSuggestion(buttons[0]);
  pending.shift().reject(Object.assign(new Error('Reload the Weekly Review.'), { status: 409 }));
  await done;
  assert.equal(status.textContent, 'Reload the Weekly Review.');
  assert.equal(reviewReloads.length, 0, 'a failure must not re-render the card');
  assert.equal(goalReloads.length, 0);
  assert(buttons.every(button => !button.disabled), 'the controls come back');
  // And the next press is allowed.
  const retry = app.decideCoachingSuggestion(buttons[0]);
  assert.equal(calls.length, 2);
  pending.shift().resolve({ ok: true });
  await retry;
});

await check('a logout mid-flight discards the answer instead of applying it late', async () => {
  const done = app.decideCoachingSuggestion(buttons[0]);
  app.setLogout(true);
  pending.shift().resolve({ ok: true });
  await done;
  assert.equal(reviewReloads.length, 0);
  assert.equal(goalReloads.length, 0);
});

await check('an auth change mid-flight discards the answer too', async () => {
  const done = app.decideCoachingSuggestion(buttons[0]);
  app.setGeneration(2);
  pending.shift().resolve({ ok: true });
  await done;
  assert.equal(reviewReloads.length, 0);
  assert.equal(goalReloads.length, 0);
});

await check('a logged-out press never starts a request at all', async () => {
  app.setLogout(true);
  await app.decideCoachingSuggestion(buttons[0]);
  assert.equal(calls.length, 0);
});

await check('a control the card did not render is refused before any request', async () => {
  for (const button of [
    null,
    makeButton('applied', 'cd7a8cb24e1f6d8c', '2026-08-17'),
    makeButton('approved', '', '2026-08-17'),
    makeButton('approved', 'cd7a8cb24e1f6d8c', 'not-a-date'),
    makeButton('approved', 'cd7a8cb24e1f6d8c', undefined),
  ]) {
    await app.decideCoachingSuggestion(button);
  }
  assert.equal(calls.length, 0);
});

console.log(`${count} checks passed`);
