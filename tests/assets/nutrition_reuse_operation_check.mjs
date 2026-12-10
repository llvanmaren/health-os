import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const source = fs.readFileSync('app/static/app.js', 'utf8');
const match = source.match(/\/\/ >>> NUTRITION_REUSE_OPERATION_OWNER\n([\s\S]*?)\/\/ <<< NUTRITION_REUSE_OPERATION_OWNER/);
assert.ok(match, 'NUTRITION_REUSE_OPERATION_OWNER block missing');
const operationsMatch = source.match(/\/\/ >>> NUTRITION_REUSE_OPERATIONS\n([\s\S]*?)\/\/ <<< NUTRITION_REUSE_OPERATIONS/);
assert.ok(operationsMatch, 'NUTRITION_REUSE_OPERATIONS block missing');
const context = vm.createContext({ console });
vm.runInContext(`${match[1]}\n${operationsMatch[1]}\nthis.ReuseOperationOwner = ReuseOperationOwner; this.ReuseRefreshOwner = ReuseRefreshOwner; this.refreshReuseSupportingViews = refreshReuseSupportingViews;`, context);
const Owner = context.ReuseOperationOwner;
const RefreshOwner = context.ReuseRefreshOwner;
const refreshSupportingViews = context.refreshReuseSupportingViews;
const sig = (sourceId = 1, date = '2026-09-12', meal = 'Lunch', amount = 1, notes = '', authGeneration = 4) =>
  JSON.stringify({ sourceId, date, meal, amount: String(amount), notes, authGeneration });

function reviewed(owner, signature = sig(), fingerprint = 'a'.repeat(64)) {
  const token = owner.beginPreview(signature);
  assert.ok(Number.isInteger(token));
  assert.equal(owner.acknowledgePreview(token, signature, fingerprint), true);
  assert.equal(owner.confirmReady(signature), true);
  return signature;
}

test('monotonic preview ownership rejects stale/source/auth/close responses', () => {
  const owner = new Owner('saved-meal');
  const a = sig(1), tokenA = owner.beginPreview(a);
  const b = sig(2), tokenB = owner.beginPreview(b);
  assert.equal(owner.acknowledgePreview(tokenA, a, 'a'.repeat(64)), false);
  assert.equal(owner.acknowledgePreview(tokenB, b, 'b'.repeat(64)), true);
  owner.invalidateReview();
  assert.equal(owner.confirmReady(b), false);
  const tokenC = owner.beginPreview(sig(2, '2026-09-13'));
  owner.teardown();
  assert.equal(owner.acknowledgePreview(tokenC, sig(2, '2026-09-13'), 'c'.repeat(64)), false);
});

test('all source/date/meal/amount/notes/auth signature changes invalidate confirm', () => {
  const owner = new Owner('recipe-log');
  const base = reviewed(owner);
  for (const changed of [
    sig(2), sig(1, '2026-09-13'), sig(1, '2026-09-12', 'Dinner'),
    sig(1, '2026-09-12', 'Lunch', 2), sig(1, '2026-09-12', 'Lunch', 1, 'note'),
    sig(1, '2026-09-12', 'Lunch', 1, '', 5),
  ]) assert.equal(owner.confirmReady(changed), false);
  assert.equal(owner.confirmReady(base), true);
});

test('double confirm has one synchronous frozen attempt and retry is byte-identical', () => {
  const owner = new Owner('recipe-log');
  const signature = reviewed(owner);
  const body = { meal: 'Lunch', target_date: '2026-09-12', portions: 1, notes: '', review_fingerprint: 'a'.repeat(64), idempotency_key: 'recipe-op-0001' };
  assert.equal(owner.freeze(signature, '/api/recipes/1/log', body), true);
  const first = owner.beginAttempt();
  assert.ok(first);
  assert.equal(owner.beginAttempt(), null, 'double confirm must not start a second request');
  owner.markAmbiguous();
  const retry = owner.beginAttempt();
  assert.equal(retry.frozenBody, first.frozenBody);
  assert.equal(retry.url, first.url);
  assert.equal(retry.key, first.key);
});

test('no reconnect send; definite error requires a fresh review', () => {
  const owner = new Owner('saved-meal');
  const signature = reviewed(owner);
  owner.freeze(signature, '/api/meal-templates/1/apply', {
    target_meal: 'Lunch', target_date: '2026-09-12', review_fingerprint: 'a'.repeat(64), idempotency_key: 'saved-op-0001',
  });
  owner.beginAttempt(); owner.markAmbiguous();
  assert.equal(owner.state, 'uncertain');
  assert.equal(owner.beginAttempt().frozenBody.includes('saved-op-0001'), true);
  owner.markDefiniteFailure();
  assert.equal(owner.state, 'idle');
  assert.equal(owner.confirmReady(signature), false);
});

test('success and teardown reject duplicate/late completion ownership', () => {
  const owner = new Owner('recipe-log');
  const signature = reviewed(owner);
  owner.freeze(signature, '/api/recipes/1/log', { review_fingerprint: 'a'.repeat(64), idempotency_key: 'recipe-op-0002' });
  const attempt = owner.beginAttempt();
  assert.equal(owner.acceptSuccess(attempt.attemptId), true);
  assert.equal(owner.acceptSuccess(attempt.attemptId), false);
  reviewed(owner); owner.freeze(signature, '/x', { review_fingerprint: 'a'.repeat(64), idempotency_key: 'recipe-op-0003' });
  const late = owner.beginAttempt(); owner.teardown();
  assert.equal(owner.acceptSuccess(late.attemptId), false);
});

test('post-commit refresh ownership retains auth, selected-date epoch, date, and latest feedback', () => {
  const owner = new RefreshOwner();
  const token = owner.begin(7, 11, '2026-09-12');
  assert.equal(owner.owns(token, 7, 11, '2026-09-12'), true);
  assert.equal(owner.owns(token, 8, 11, '2026-09-12'), false, 'new auth generation rejects late feedback');
  assert.equal(owner.owns(token, 7, 12, '2026-09-12'), false, 'A→B→A selected-date epoch rejects late feedback');
  assert.equal(owner.owns(token, 7, 11, '2026-09-13'), false, 'new selected date rejects late feedback');
  owner.invalidate();
  assert.equal(owner.owns(token, 7, 11, '2026-09-12'), false, 'new feedback owner rejects late feedback');
});

test('explicit false status refresh is a saved-but-refresh-failed result', async () => {
  let failures = 0;
  const refreshed = await refreshSupportingViews({
    listRefresh: async () => undefined,
    statusRefresh: async () => false,
    owns: () => true,
    onFailure: () => { failures += 1; },
  });
  assert.equal(refreshed, false);
  assert.equal(failures, 1);
});

console.log('nutrition reuse operation owner: all assertions passed');
