// Regression harness: the client-generated Repeat idempotency key must always
// satisfy the server's bounded contract (`[A-Za-z0-9._-]{8,200}`), so a confirm
// can never be rejected — or worse, stored unbounded — because of a malformed
// key. It extracts the pure `newIdempotencyKey` function straight out of the
// shipped app/static/index.html and exercises every generation path:
//   1) modern secure context (crypto.randomUUID present),
//   2) crypto.getRandomValues only (no randomUUID),
//   3) neither (Math.random fallback for very old engines).
//
// Run: node tests/assets/repeat_idempotency_key_check.mjs
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import nodeCrypto from 'node:crypto';

const html = fs.readFileSync(path.join(process.cwd(), 'app/static/index.html'), 'utf8') + '\n' + fs.readFileSync(path.join(process.cwd(), 'app/static/app.js'), 'utf8');

// Extract the `newIdempotencyKey` function by scanning balanced braces from its
// declaration — no markers required, no unrelated DOM code evaluated.
const start = html.indexOf('function newIdempotencyKey()');
assert.ok(start !== -1, 'newIdempotencyKey() not found in index.html');
let depth = 0;
let end = -1;
for (let i = html.indexOf('{', start); i < html.length; i += 1) {
  if (html[i] === '{') depth += 1;
  else if (html[i] === '}') {
    depth -= 1;
    if (depth === 0) { end = i + 1; break; }
  }
}
assert.ok(end !== -1, 'could not find the end of newIdempotencyKey()');
const source = html.slice(start, end);

const makeGenerator = () => new Function(`${source}\nreturn newIdempotencyKey;`)();
const SERVER_CONTRACT = /^[A-Za-z0-9._-]{8,200}$/;

function assertValidKeys(label, { randomUUID, getRandomValues }) {
  const shim = {};
  if (randomUUID) shim.randomUUID = () => nodeCrypto.randomUUID();
  if (getRandomValues) shim.getRandomValues = (arr) => nodeCrypto.webcrypto.getRandomValues(arr);
  const cryptoValue = Object.keys(shim).length ? shim : undefined;
  globalThis.window = cryptoValue ? { crypto: cryptoValue } : {};
  // globalThis.crypto is a getter-only accessor in modern Node — redefine it.
  Object.defineProperty(globalThis, 'crypto', { value: cryptoValue, configurable: true, writable: true });

  const generate = makeGenerator();
  const seen = new Set();
  for (let i = 0; i < 2000; i += 1) {
    const key = generate();
    assert.match(key, SERVER_CONTRACT, `${label}: key "${key}" violates the server contract`);
    assert.ok(key.startsWith('repeat-'), `${label}: key "${key}" must be namespaced`);
    seen.add(key);
  }
  // Distinct keys per call: a fresh key per intended Add, so distinct Adds never
  // collide into one idempotent operation.
  assert.ok(seen.size > 1990, `${label}: keys must be effectively unique (got ${seen.size}/2000)`);
}

assertValidKeys('randomUUID path', { randomUUID: true, getRandomValues: true });
assertValidKeys('getRandomValues fallback', { randomUUID: false, getRandomValues: true });
assertValidKeys('Math.random fallback', { randomUUID: false, getRandomValues: false });

console.log('repeat_idempotency_key_check: OK');
