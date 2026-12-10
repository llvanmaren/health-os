// Executable async ownership, retry-key, and submit-lock contract for v75.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
function extract(name) {
  const start = html.indexOf(`async function ${name}(`); assert.notEqual(start, -1);
  const open = html.indexOf('{', start); let depth = 0, quote = null, escaped = false;
  for (let i = open; i < html.length; i++) { const c = html[i]; if (escaped) { escaped = false; continue; }
    if (c === '\\') { escaped = true; continue; } if (quote) { if (c === quote) quote = null; continue; }
    if (c === "'" || c === '"' || c === '`') { quote = c; continue; } if (c === '{') depth++;
    if (c === '}' && --depth === 0) return html.slice(start, i + 1); }
  throw new Error(`unterminated ${name}`);
}
function deferred() { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; }
function scenario() {
  const calls = [], events = [], error = { textContent: '', focus() { events.push('error-focus'); } };
  const message = { focus() { events.push('refreshed-focus'); }, scrollIntoView() { events.push('refreshed-scroll'); } };
  const owner = { itemId: 7, requestId: 'purchase-stable-uuid', review: { shopping_review_fingerprint: 'a'.repeat(64) } };
  const pending = [];
  const context = {
    JSON, Promise, logoutPending: false, purchaseReviewOwner: owner, purchaseSubmitPending: false,
    purchaseSelection: () => ({ action: 'mark_only' }),
    $: selector => {
      if (selector === '#purchase-review-error') return error;
      if (selector === '#shopping-item-message') return message;
      assert.fail(`unexpected selector ${selector}`);
    },
    setPurchaseReviewLocked(value) { context.purchaseSubmitPending = value; events.push(`lock:${value}`); },
    async api(url, options) { calls.push({ url, body: JSON.parse(options.body) }); const wait = deferred(); pending.push(wait); return wait.promise; },
    renderCanonicalPurchaseResult() { events.push('canonical'); return { focus() { events.push('result-focus'); } }; },
    setMessage(_selector, message) { events.push(`message:${message}`); },
    closePurchaseReview() { events.push('close'); context.purchaseReviewOwner = null; },
    async loadPantry() { events.push('refresh'); },
  };
  vm.createContext(context); vm.runInContext(`${extract('confirmPurchaseReview')}; this.run = confirmPurchaseReview;`, context);
  return { context, calls, events, pending, error, owner };
}

const retry = scenario();
const first = retry.context.run(); const suppressed = retry.context.run();
assert.equal(retry.calls.length, 1, 'duplicate tap must be suppressed while pending');
assert.equal(retry.context.purchaseSubmitPending, true);
retry.pending[0].reject(new Error('network lost')); await Promise.all([first, suppressed]);
assert.equal(retry.context.purchaseReviewOwner, retry.owner, 'failure retains active review owner');
assert.equal(retry.context.purchaseSubmitPending, false);
const second = retry.context.run(); assert.equal(retry.calls.length, 2);
assert.equal(retry.calls[0].body.request_id, retry.calls[1].body.request_id, 'retry reuses the same request id');
retry.pending[1].resolve({ receipt: { action: 'mark_only', result_snapshot: { pantry_item: null } } }); await second;
assert.ok(retry.events.indexOf('canonical') < retry.events.indexOf('refresh'), 'canonical result renders before refresh');
assert.ok(retry.events.indexOf('message:Marked purchased.') < retry.events.indexOf('refresh'), 'success is announced before refresh');
assert.ok(retry.events.includes('refreshed-focus'), 'successful refresh restores focus to the canonical result/status');

const stale = scenario(); const run = stale.context.run();
stale.context.purchaseReviewOwner = { itemId: 8 };
stale.pending[0].resolve({ receipt: { action: 'mark_only', result_snapshot: { pantry_item: null } } }); await run;
assert.equal(stale.events.includes('canonical'), false, 'stale completion must not mutate a newer review');
assert.equal(stale.events.includes('close'), false, 'stale completion must not close a newer review');
console.log('v75 purchase async ownership/retry contract passed');
