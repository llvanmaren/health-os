import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8');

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

const elements = new Map();
const $ = selector => {
  if (!elements.has(selector)) elements.set(selector, {
    value: '', textContent: '', hidden: false,
    classList: { contains: () => true },
  });
  return elements.get(selector);
};
$('#body-date').value = '2026-09-09';
$('#weight-kg').value = '81';
const calls = [];
let settle;
const context = {
  console, $, calls, editingBodyMetricId: null, bodyMetricRevision: 0,
  bodyMetricFeedbackGeneration: 0, bodyMetricOperation: null, bodyMetricOperationSequence: 0,
  csrfToken: 'synthetic-csrf', authViewGeneration: 3,
  dirtyForms: { revision: () => 7, isDirty: () => true, clearIfUnchanged: () => false },
  numberOrNull: value => value === '' ? null : Number(value),
  textOrEmpty: value => value.trim(),
  setMessage: (selector, value) => { $(selector).textContent = value; },
  resetBodyMetricForm: () => {}, syncBodyOperationUi: () => {},
  loadStatus: async () => {}, loadHistory: async () => {},
  api: (...args) => { calls.push(args); return new Promise(resolve => { settle = resolve; }); },
  crypto: { randomUUID: () => '12345678-1234-1234-1234-123456789abc' },
  AbortController, setTimeout, clearTimeout,
};
vm.createContext(context);
for (const name of ['newBodyOperationKey', 'bodyOperationRequest', 'syncBodyOperationUi', 'attemptBodyOperation', 'submitBodyMetric']) {
  const pattern = new RegExp(`(?:async )?function ${name}\\(`);
  if (pattern.test(source)) vm.runInContext(extract(name), context);
}

const first = context.submitBodyMetric();
const second = context.submitBodyMetric();
assert.equal(calls.length, 1, 'two synchronous activations must have one network owner');
assert.equal(calls[0][1].method, 'POST');
const sent = JSON.parse(calls[0][1].body);
assert.equal(sent.date, '2026-09-09');
assert.equal(sent.idempotency_key, 'body-12345678-1234-1234-1234-123456789abc');
assert.equal('expected_revision' in sent, false);
settle({ id: 1, revision: 0, duplicate: false, current_record: { state: 'present', body_metric: { id: 1, revision: 0 } } });
await Promise.all([first, second]);

assert.match(html, /id="body-retry-save"[^>]*hidden/);
assert.match(source, /15000/);
assert.match(source, /Save result not confirmed/);
assert.match(source, /expected_revision/);
assert.match(source, /bodyMetricOperation/);
console.log('body operation UI harness: 1 synchronous request; frozen key/date; retry contract present');
