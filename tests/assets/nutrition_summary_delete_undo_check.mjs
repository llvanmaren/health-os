import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = source.match(/\/\/ >>> NUTRITION_SUMMARY_DELETE_UNDO\n([\s\S]*?)\/\/ <<< NUTRITION_SUMMARY_DELETE_UNDO/);
assert.ok(block, 'NUTRITION_SUMMARY_DELETE_UNDO marker block must exist');
assert.doesNotMatch(block[1], /AbortController|\.abort\(|signal:/, 'the uncertainty deadline never aborts transport');
assert.doesNotMatch(block[1], /Storage\.setItem|indexedDB|caches\./, 'operation identity is memory-only');

function extract(name) {
  const start = source.search(new RegExp(`(?:async )?function ${name}\\(`));
  assert.ok(start >= 0, `${name} must exist`);
  const brace = source.indexOf('{', source.indexOf(')', start));
  let depth = 0;
  for (let i = brace; i < source.length; i += 1) {
    if (source[i] === '{') depth += 1;
    if (source[i] === '}' && --depth === 0) return source.slice(start, i + 1);
  }
  throw new Error(`unterminated ${name}`);
}

const calls = [];
const pending = [];
const finishes = [];
const expiries = [];
const messages = [];
const timers = new Map();
let timerSequence = 0;
let now = 0;
let uuid = 0;
const context = {
  console, JSON, Object, Math, Number, Promise,
  nutritionSummaryCorrectionOperation: null,
  nutritionSummaryCorrectionOperationSequence: 0,
  authViewGeneration: 8,
  NUTRITION_SUMMARY_CORRECTION_UNCERTAIN_MS: 15000,
  NUTRITION_SUMMARY_UNDO_MAX_MS: 600000,
  navigator: { onLine: true },
  performance: { now: () => now },
  crypto: { randomUUID: () => `uuid-${++uuid}` },
  setTimeout: (fn, ms) => { const id = ++timerSequence; timers.set(id, { fn, ms }); return id; },
  clearTimeout: id => timers.delete(id),
  syncNutritionSummaryCorrectionUi: () => {},
  setMessage: (selector, text) => messages.push([selector, text]),
  finishNutritionSummaryCorrection: (...args) => finishes.push(args),
  expireNutritionSummaryUndo: () => expiries.push('expired'),
  api: (...args) => {
    calls.push(args);
    return new Promise((resolve, reject) => pending.push({ resolve, reject }));
  },
};
vm.createContext(context);
for (const name of ['nutritionSummaryCorrectionRequest', 'nutritionSummaryUndoRemainingMs', 'attemptNutritionSummaryCorrection']) {
  vm.runInContext(extract(name), context);
}
const flush = () => new Promise(resolve => setImmediate(resolve));
const fireDeadline = () => {
  const due = [...timers.entries()].filter(([, timer]) => timer.ms === 15000);
  assert.equal(due.length, 1, 'exactly one live presentation deadline');
  timers.delete(due[0][0]);
  due[0][1].fn();
};
const httpError = status => Object.assign(new Error(`status ${status}`), { status });
let checks = 0;
const check = async (label, fn) => {
  calls.length = 0; pending.length = 0; finishes.length = 0; expiries.length = 0; messages.length = 0;
  timers.clear(); now = 0; context.navigator.onLine = true; context.authViewGeneration = 8;
  context.nutritionSummaryCorrectionOperation = null;
  await fn();
  checks += 1;
  return label;
};

await check('one owner and frozen request', async () => {
  const operation = context.nutritionSummaryCorrectionRequest('delete', '2026-09-12', 2, 'a'.repeat(64));
  assert.ok(Object.isFrozen(operation.request), 'request identity cannot be mutated by later UI state');
  assert.equal(operation.request.path, '/api/nutrition/2026-09-12/correction');
  assert.equal(operation.request.body, JSON.stringify({
    action: 'delete', expected_revision: 2, review_fingerprint: 'a'.repeat(64),
    idempotency_key: 'nutrition-summary-correction-uuid-1',
  }));
  assert.equal(operation.request.authGeneration, 8);
  assert.equal(operation.request.entryDate, '2026-09-12');
  context.nutritionSummaryCorrectionOperation = operation;
  const first = context.attemptNutritionSummaryCorrection(operation);
  const duplicate = context.attemptNutritionSummaryCorrection(operation);
  assert.equal(calls.length, 1, 'double activation has one network owner');
  assert.deepEqual(Object.keys(calls[0][1]).sort(), ['body', 'method']);
  assert.equal(calls[0][0], operation.request.path);
  assert.equal(calls[0][1].body, operation.request.body);
  assert.equal(calls[0][1].method, 'POST');
  now = 250;
  pending.shift().resolve({ state: 'deleted' });
  await Promise.all([first, duplicate]);
  assert.equal(finishes.length, 1);
  assert.equal(finishes[0][0], operation);
  assert.equal(finishes[0][2], 250, 'transport age is reported for Undo compensation');
  assert.equal(timers.size, 0, 'settled attempts clear their deadline');
});

await check('presentation-only deadline keeps the original request and applies its guarded late result', async () => {
  const operation = context.nutritionSummaryCorrectionRequest('delete', '2026-09-12', 2, 'a'.repeat(64));
  context.nutritionSummaryCorrectionOperation = operation;
  const attempt = context.attemptNutritionSummaryCorrection(operation);
  now = 15000;
  fireDeadline();
  assert.equal(context.nutritionSummaryCorrectionOperation, operation);
  assert.equal(operation.state, 'uncertain');
  assert.equal(pending.length, 1, 'the original request remains pending after 15 seconds');
  assert.equal(calls.length, 1, 'uncertainty never writes by itself');
  assert.ok(messages.some(([, text]) => /not confirmed/i.test(text)));
  now = 21000;
  pending.shift().resolve({ state: 'deleted' });
  await attempt;
  assert.equal(finishes.length, 1, 'a late result from the still-owning attempt is applied once');
  assert.equal(finishes[0][2], 21000);
});

await check('retry replaces ownership and uses exact frozen bytes; the replaced late result is inert', async () => {
  const operation = context.nutritionSummaryCorrectionRequest('restore', '2026-09-12', 3, 'b'.repeat(64));
  context.nutritionSummaryCorrectionOperation = operation;
  const original = context.attemptNutritionSummaryCorrection(operation);
  fireDeadline();
  assert.equal(operation.state, 'uncertain');
  now = 16000;
  const retry = context.attemptNutritionSummaryCorrection(operation);
  assert.equal(calls.length, 2);
  assert.equal(calls[1][0], calls[0][0]);
  assert.equal(calls[1][1].body, calls[0][1].body, 'retry URL, body, fingerprint, and key are identical');
  context.attemptNutritionSummaryCorrection(operation);
  assert.equal(calls.length, 2, 'a submitted retry cannot be duplicated');
  const [originalTransport, retryTransport] = pending.splice(0);
  now = 17000;
  originalTransport.resolve({ state: 'present', source: 'original' });
  await original;
  assert.equal(finishes.length, 0, 'a replaced attempt cannot render or clear state');
  retryTransport.resolve({ state: 'present', source: 'retry' });
  await retry;
  assert.equal(finishes.length, 1);
  assert.equal(finishes[0][1].source, 'retry');
  assert.equal(finishes[0][2], 17000, 'immutable receipt compensation includes the entire operation age');
});

await check('uncertain transport, definitive conflicts, and expired Undo', async () => {
  const uncertain = context.nutritionSummaryCorrectionRequest('delete', '2026-09-12', 2, 'a'.repeat(64));
  context.nutritionSummaryCorrectionOperation = uncertain;
  const first = context.attemptNutritionSummaryCorrection(uncertain);
  pending.shift().reject(httpError(503));
  await first;
  assert.equal(uncertain.state, 'uncertain');
  assert.equal(context.nutritionSummaryCorrectionOperation, uncertain);
  const dropped = context.attemptNutritionSummaryCorrection(uncertain);
  pending.shift().reject(new TypeError('Failed to fetch'));
  await dropped;
  assert.equal(uncertain.state, 'uncertain', 'network loss keeps exact retry identity');

  const conflict = context.nutritionSummaryCorrectionRequest('delete', '2026-09-12', 2, 'a'.repeat(64));
  context.nutritionSummaryCorrectionOperation = conflict;
  const conflictAttempt = context.attemptNutritionSummaryCorrection(conflict);
  pending.shift().reject(httpError(409));
  await conflictAttempt;
  assert.equal(context.nutritionSummaryCorrectionOperation, null, 'a definitive conflict releases ownership without retry');
  assert.equal(timers.size, 0);

  const expired = context.nutritionSummaryCorrectionRequest('restore', '2026-09-12', 3, 'b'.repeat(64));
  context.nutritionSummaryCorrectionOperation = expired;
  const expiredAttempt = context.attemptNutritionSummaryCorrection(expired);
  pending.shift().reject(httpError(410));
  await expiredAttempt;
  assert.equal(context.nutritionSummaryCorrectionOperation, null);
  assert.deepEqual(expiries, ['expired']);
});

await check('auth transition, teardown, and offline create no hidden writes', async () => {
  const stale = context.nutritionSummaryCorrectionRequest('delete', '2026-09-12', 2, 'a'.repeat(64));
  context.nutritionSummaryCorrectionOperation = stale;
  const staleAttempt = context.attemptNutritionSummaryCorrection(stale);
  context.authViewGeneration = 9;
  pending.shift().resolve({ state: 'deleted' });
  await staleAttempt;
  assert.equal(finishes.length, 0, 'a previous auth generation cannot render');
  await context.attemptNutritionSummaryCorrection(stale);
  assert.equal(calls.length, 1, 'a previous auth generation cannot retry');

  context.authViewGeneration = 8;
  const torn = context.nutritionSummaryCorrectionRequest('restore', '2026-09-12', 3, 'b'.repeat(64));
  context.nutritionSummaryCorrectionOperation = torn;
  const tornAttempt = context.attemptNutritionSummaryCorrection(torn);
  context.nutritionSummaryCorrectionOperation = null;
  fireDeadline();
  assert.notEqual(torn.state, 'uncertain', 'a torn-down deadline cannot resurrect UI state');
  pending.shift().resolve({ state: 'present' });
  await tornAttempt;
  assert.equal(finishes.length, 0);

  context.navigator.onLine = false;
  const offline = context.nutritionSummaryCorrectionRequest('delete', '2026-09-12', 2, 'a'.repeat(64));
  context.nutritionSummaryCorrectionOperation = offline;
  await context.attemptNutritionSummaryCorrection(offline);
  assert.equal(calls.length, 2, 'offline first attempt is never sent');
  assert.equal(context.nutritionSummaryCorrectionOperation, null, 'an unsent operation has nothing to reconcile');

  context.navigator.onLine = true;
  const retryOffline = context.nutritionSummaryCorrectionRequest('delete', '2026-09-12', 2, 'a'.repeat(64));
  context.nutritionSummaryCorrectionOperation = retryOffline;
  const sent = context.attemptNutritionSummaryCorrection(retryOffline);
  pending.shift().reject(httpError(502));
  await sent;
  context.navigator.onLine = false;
  await context.attemptNutritionSummaryCorrection(retryOffline);
  assert.equal(calls.length, 3, 'offline retry is not sent');
  assert.equal(context.nutritionSummaryCorrectionOperation, retryOffline, 'offline retry keeps uncertain identity');
  assert.equal(retryOffline.state, 'uncertain');
  await flush();
});

await check('client Undo deadline compensates for transport and never exceeds the server', async () => {
  const remaining = context.nutritionSummaryUndoRemainingMs;
  assert.equal(remaining({ undo_expires_at: 1600, server_time: 1000 }, 175), 599825);
  assert.equal(remaining({ undo_expires_at: 1600, server_time: 1000 }, 0), 600000);
  assert.equal(remaining({ undo_expires_at: 1600, server_time: 1000 }, -50), 600000, 'negative age never extends Undo');
  assert.equal(remaining({ undo_expires_at: 1600, server_time: 1599.5 }, 900), 0);
  assert.equal(remaining({ undo_expires_at: 1600, server_time: 1700 }, 0), 0);
  assert.equal(remaining({ undo_expires_at: 99999, server_time: 1000 }, 0), 600000, 'never longer than the server window');
  assert.equal(remaining({ undo_expires_at: 'x', server_time: 1000 }, 0), 0, 'malformed timing fails closed');
});

await check('expiry cannot claim a pending restore failed or erase its recovery anchor', async () => {
  const elements = new Map();
  context.$ = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      hidden: false, contains: () => false, classList: { remove() {} },
    });
    return elements.get(selector);
  };
  context.document = { activeElement: null };
  context.focusVisibleNutritionSummaryTarget = () => {};
  context.nutritionSummaryUndoTimer = 123;
  const undo = { entryDate: 51, anchor: { id: 'history-lists' } };
  context.nutritionSummaryUndoState = undo;
  const operation = context.nutritionSummaryCorrectionRequest('restore', '2026-09-12', 3, 'b'.repeat(64));
  context.nutritionSummaryCorrectionOperation = operation;
  vm.runInContext(extract('expireNutritionSummaryUndo'), context);
  context.expireNutritionSummaryUndo();
  assert.equal(context.nutritionSummaryUndoState, undo, 'keep restore recovery until its server result is known');
  assert.equal(context.nutritionSummaryCorrectionOperation, operation);
  assert.ok(messages.every(([, text]) => !text.includes('remains deleted')));
});

await check('late review errors after auth or teardown are inert', async () => {
  context.window = { scrollY: 81 };
  context.nutritionSummaryUndoState = null;
  context.nutritionSummaryDeleteReviewSequence = 0;
  vm.runInContext(extract('openNutritionSummaryDeleteReview'), context);
  const opening = context.openNutritionSummaryDeleteReview('2026-09-12', {});
  context.authViewGeneration += 1;
  pending.shift().reject(httpError(503));
  await assert.doesNotReject(opening, 'a stale error cannot reach the history error renderer');
  assert.equal(messages.length, 0);
});

console.log(`nutritionSummary delete/Undo harness: ${checks} groups; one owner; frozen retry; presentation-only deadline; guarded late completion; auth/teardown/offline; compensated Undo`);
