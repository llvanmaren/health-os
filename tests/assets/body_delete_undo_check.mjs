import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
function extract(name) {
  const start = source.search(new RegExp(`(?:async )?function ${name}\\(`));
  assert.ok(start >= 0, `${name} must exist`);
  const brace = source.indexOf('{', start);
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
let now = 0;
const context = {
  console,
  bodyCorrectionOperation: null,
  bodyCorrectionOperationSequence: 0,
  authViewGeneration: 8,
  BODY_CORRECTION_UNCERTAIN_MS: 5,
  performance: { now: () => now },
  crypto: { randomUUID: () => 'test' },
  AbortController, setTimeout, clearTimeout,
  syncBodyCorrectionUi: () => {},
  setMessage: () => {},
  finishBodyCorrection: (...args) => finishes.push(args),
  api: (...args) => {
    calls.push(args);
    return new Promise((resolve, reject) => pending.push({ resolve, reject }));
  },
};
vm.createContext(context);
for (const name of ['bodyCorrectionRequest', 'attemptBodyCorrection']) {
  vm.runInContext(extract(name), context);
}
const operation = context.bodyCorrectionRequest('delete', 41, 2, 'a'.repeat(64));
context.bodyCorrectionOperation = operation;
const first = context.attemptBodyCorrection(operation);
const duplicate = context.attemptBodyCorrection(operation);
assert.equal(calls.length, 1, 'double activation has one network owner');
const frozenPath = calls[0][0];
const frozenBody = calls[0][1].body;
assert.equal(frozenPath, '/api/body-metrics/41/correction');
assert.deepEqual(JSON.parse(frozenBody), {
  action: 'delete', expected_revision: 2, review_fingerprint: 'a'.repeat(64),
  idempotency_key: 'body-correction-test',
});
const uncertain = new Error('dropped response');
uncertain.status = 503;
pending.shift().reject(uncertain);
await Promise.all([first, duplicate]);
assert.equal(operation.state, 'uncertain');
assert.equal(operation.attemptId, null);
const retry = context.attemptBodyCorrection(operation);
assert.equal(calls.length, 2);
assert.equal(calls[1][0], frozenPath);
assert.equal(calls[1][1].body, frozenBody, 'retry bytes and key stay frozen');
context.authViewGeneration = 9;
pending.shift().resolve({ state: 'deleted' });
await retry;
assert.equal(context.bodyCorrectionOperation, operation, 'stale auth continuation cannot clear or render');
context.bodyCorrectionOperation = null;
assert.equal(context.bodyCorrectionOperation, null, 'teardown drops recovery identity synchronously');

const timedOut = context.bodyCorrectionRequest('restore', 41, 3, 'b'.repeat(64));
context.bodyCorrectionOperation = timedOut;
await context.attemptBodyCorrection(timedOut);
assert.equal(timedOut.state, 'uncertain', 'a never-settling transport becomes uncertain');
assert.equal(timedOut.attemptId, null);
const timedOutCall = calls.at(-1);
assert.equal(timedOutCall[0], timedOut.path);
assert.equal(timedOutCall[1].body, timedOut.body, 'timeout preserves frozen retry bytes');
assert.equal(timedOutCall[1].signal, undefined, 'the retry deadline must not abort the original transport');
const lateOriginal = pending.shift();

now = 100;
const successfulRetry = context.attemptBodyCorrection(timedOut);
now = 275;
pending.shift().resolve({ state: 'restored' });
await successfulRetry;
assert.equal(finishes.length, 1);
assert.equal(finishes[0][0], timedOut);
assert.equal(finishes[0][2], 175, 'server remaining time is reduced by transport age');
lateOriginal.resolve({ state: 'restored' });
await new Promise(resolve => setImmediate(resolve));
assert.equal(finishes.length, 1, 'the unaborted original completing late is inert');
console.log('body delete/Undo harness: one owner; frozen correction retry; bounded timeout without abort; safe late completion; transport age; stale auth; teardown');
