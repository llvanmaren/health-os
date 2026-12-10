import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const source = fs.readFileSync('app/static/app.js', 'utf8');
function setup(applicationSource = source) {
  const elements = new Map();
  let active;
  // Minimal identity-preserving DOM moves, not no-op layout methods.
  const move = (parent, nodes, anchor = null) => {
    for (const node of nodes) {
      if (node.parentNode) {
        const siblings = node.parentNode.children;
        siblings.splice(siblings.indexOf(node), 1);
      }
      node.parentNode = parent;
    }
    const index = anchor === null ? parent.children.length : parent.children.indexOf(anchor);
    assert.ok(index >= 0, 'insertion anchor belongs to parent');
    parent.children.splice(index, 0, ...nodes);
  };
  const $ = selector => {
    if (!elements.has(selector)) {
      const classes = new Set();
      elements.set(selector, { value: '', textContent: '', innerHTML: '', disabled: false,
        classList: { add: v => classes.add(v), remove: v => classes.delete(v),
          toggle: (v, on) => on ? classes.add(v) : classes.delete(v) },
        children: [], parentNode: null, open: false,
        setAttribute() {}, checkValidity() { return true; },
        before(...nodes) { if (this.parentNode) move(this.parentNode, nodes, this); },
        after(...nodes) {
          if (this.parentNode) {
            const siblings = this.parentNode.children;
            const anchor = siblings.slice(siblings.indexOf(this) + 1).find(node => !nodes.includes(node)) ?? null;
            move(this.parentNode, nodes, anchor);
          }
        },
        append(...nodes) { move(this, nodes); },
        prepend(...nodes) { move(this, nodes, this.children[0] ?? null); },
        focus() { active = selector; } });
    }
    return elements.get(selector);
  };
  // Relevant projection of index.html; source ownership/order is checked by pytest.
  $('#synthetic-review-sheet').append($('#synthetic-review-root'), $('#review-commit-action'));
  $('#synthetic-review-root').append(...[
    '#review-portion-controls', '#review-destination-controls', '#review-totals',
    '#review-notes-details', '#review-catalog-details', '#review-message',
    '#legacy-diary-new-intent',
  ].map($));
  $('#review-catalog-details').append($('#review-facts-body'), $('#review-per100'), $('#review-edit-food'));
  $('#review-commit-action').append($('#review-add-button'));
  const calls = [], pending = [], timers = new Map();
  let key = 0, now = 0, timerKey = 0;
  const setTimeout = (callback, delay) => {
    const id = ++timerKey;
    timers.set(id, { at: now + delay, callback });
    return id;
  };
  const clearTimeout = id => timers.delete(id);
  const advance = async milliseconds => {
    const target = now + milliseconds;
    while (true) {
      const due = [...timers].filter(([, timer]) => timer.at <= target)
        .sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      const [id, timer] = due;
      timers.delete(id); now = timer.at; timer.callback(); await Promise.resolve();
    }
    now = target;
  };
  const c = vm.createContext({ $, console, navigator: { onLine: true }, authViewGeneration: 1,
    logoutPending: false, reviewFood: { id: 1, review_fingerprint: 'a'.repeat(64) },
    setTimeout, clearTimeout,
    api: (url, options) => { calls.push({ url, ...options }); return new Promise((resolve, reject) => pending.push({ resolve, reject })); },
    newIdempotencyKey: () => `synthetic-key-${++key}`, sourceLabel: x => x,
    escapeHtml: x => String(x).replaceAll('<', '&lt;'), mealDraftNutrients: x => `${x.calories} kcal`,
    setMessage: (selector, value) => { $(selector).textContent = value; },
    setValue: (selector, value) => { $(selector).value = value; },
    syncReviewCommitContext: () => {},
    loadNutritionDiary: async () => {}, loadStatus: async () => {},
    closeFoodReview: () => c.clearCatalogAdd(),
    // S16: the receipt is written to the shell's own status region, outside
    // every tab panel, and focus goes back to the control that opened the
    // sheet (falling back to the Nutrition add button when that control is on
    // another, hidden tab). Both live outside the CATALOG_ADD region.
    setShellStatus: (value = '') => { $('#shell-status').textContent = value; },
    foodCaptureFocus: { reviewOpener: null, finderOpener: null },
    focusAfterFoodAdd: opener => (opener || $('#open-food-search')).focus(),
  });
  vm.runInContext(applicationSource.match(/\/\/ >>> CATALOG_ADD\n([\s\S]*?)\/\/ <<< CATALOG_ADD/)[1] + `
    this.begin = () => catalogAdd = {generation: authViewGeneration, revision:0, signature:null, review:null, submitted:null, pending:false, busy:false};
    this.state = () => catalogAdd;`, c);
  $('#review-date').value = '2026-01-15'; $('#review-meal').value = 'Lunch';
  $('#review-quantity').value = '1'; $('#review-unit').value = 'serving';
  c.begin();
  const review = () => ({ date: $('#review-date').value, meal: $('#review-meal').value,
    review_fingerprint: 'b'.repeat(64), entries: [{ food_id: 1, food_name: 'Synthetic <food>',
      notes: $('#review-notes-input').value, source: 'user', serving: '1 scoop', calories: 123,
      portion: { quantity: Number($('#review-quantity').value), unit: $('#review-unit').value } }] });
  return { $, c, calls, pending, review, advance, timers, active: () => active };
}
async function ready(x) {
  const request = x.c.reviewCatalogAdd(); x.pending.at(-1).resolve(x.review()); await request;
}

function assertRestored(x) {
  const root = x.$('#synthetic-review-root');
  const totals = x.$('#review-totals'), message = x.$('#review-message');
  const details = x.$('#review-catalog-details');
  assert.equal(totals.parentNode, root, 'authoritative totals return to review body');
  assert.equal(message.parentNode, root, 'message returns to review body');
  assert.equal(root.children[root.children.indexOf(totals) + 1], message,
    'noncatalog totals immediately precede message');
  assert.equal(root.children[root.children.indexOf(details) + 1], totals);
  assert.equal(root.children[root.children.indexOf(x.$('#review-portion-controls')) - 2], x.$('#review-per100'));
  assert.equal(root.children[root.children.indexOf(x.$('#review-portion-controls')) - 1], x.$('#review-edit-food'));
  // S26/B10: the one disclosure keeps its own facts body; per-100 g and Edit
  // are the nodes the noncatalog layout borrows back.
  assert.deepEqual(details.children, [x.$('#review-facts-body')]);
  for (const node of [totals, message, x.$('#review-per100'), x.$('#review-edit-food')]) {
    assert.equal(root.children.filter(child => child === node).length, 1);
    assert.ok(!x.$('#review-commit-action').children.includes(node));
  }
}

test('cold noncatalog restoration preserves totals/message identity and adjacency', () => {
  const x = setup();
  x.c.restoreReviewLayout(); assertRestored(x);
  x.c.restoreReviewLayout(); assertRestored(x);
});

test('catalog to noncatalog to catalog restores the same nodes on every teardown', () => {
  const x = setup(), root = x.$('#synthetic-review-root');
  const details = x.$('#review-catalog-details'), message = x.$('#review-message');
  const portion = x.$('#review-portion-controls'), totals = x.$('#review-totals');
  for (let cycle = 0; cycle < 3; cycle++) {
    x.c.configureCatalogReviewLayout();
    assert.deepEqual(details.children,
      [x.$('#review-facts-body'), x.$('#review-source-badge'), x.$('#review-per100')]);
    assert.equal(root.children[root.children.indexOf(portion) - 1], x.$('#review-edit-food'));
    assert.equal(message.parentNode, x.$('#review-commit-action'));
    // B10: portion, destination, then the totals the Add button quotes.
    assert.equal(root.children[root.children.indexOf(portion) + 1], x.$('#review-destination-controls'));
    assert.equal(root.children[root.children.indexOf(x.$('#review-destination-controls')) + 1], totals);
    assert.equal(root.children[root.children.indexOf(totals) + 1], x.$('#review-notes-details'));
    assert.equal(details.open, false);
    x.c.clearCatalogAdd(); assertRestored(x);
    x.c.restoreReviewLayout(); assertRestored(x);
  }
});

test('restoration oracle rejects the original statement ordering', () => {
  const messageMove = "      $('#review-catalog-details').after($('#review-message'));\n";
  const totalsMove = "      $('#review-message').before($('#review-totals'));\n";
  const original = source.replace(messageMove + totalsMove, totalsMove + messageMove);
  for (const catalogFirst of [false, true]) {
    const x = setup(original);
    if (catalogFirst) x.c.configureCatalogReviewLayout();
    x.c.restoreReviewLayout();
    assert.throws(() => assertRestored(x), assert.AssertionError);
  }
});

test('owned previews invalidate immediately for all reviewed inputs', async () => {
  for (const [field, value] of [['quantity', '2'], ['unit', 'g'], ['date', '2026-01-16'], ['meal', 'Dinner'], ['notes-input', 'synthetic note']]) {
    const x = setup(); await ready(x);
    x.$(`#review-${field}`).value = value;
    const request = x.c.reviewCatalogAdd();
    assert.equal(x.c.state().review, null, 'the earlier review is gone at once');
    // S46: Add stays live while the new review is out; a tap waits for that
    // review and then sends exactly what it saw, never the stale fingerprint.
    assert.equal(x.$('#confirm-food-review').disabled, false);
    assert.equal(x.$('#review-add-button').disabled, false);
    const submit = x.c.submitCatalogAdd();
    assert.equal(x.$('#review-add-button').disabled, true, 'one tap queues; a second cannot');
    assert.equal(x.$('#review-add-button').textContent, 'Adding…');
    await x.c.submitCatalogAdd();
    assert.equal(x.calls.filter(c => c.url.endsWith('/batch')).length, 0);
    const fresh = x.review(); fresh.review_fingerprint = 'c'.repeat(64);
    x.pending.at(-1).resolve(fresh); await request;
    for (let i = 0; i < 5; i++) await Promise.resolve();
    const commits = x.calls.filter(c => c.url.endsWith('/batch'));
    assert.equal(commits.length, 1);
    const body = JSON.parse(commits[0].body);
    assert.equal(body.review_fingerprint, 'c'.repeat(64));
    assert.equal(commits[0].url, `/api/nutrition/${x.$('#review-date').value}/batch`);
    x.pending.at(-1).resolve({ ids: [7], diary: { date: x.$('#review-date').value } }); await submit;
    assert.equal(x.c.state(), null);
  }
});

test('a failed preview keeps Add off until the input or Review again changes it', async () => {
  const x = setup(), request = x.c.reviewCatalogAdd();
  x.pending.at(-1).reject(Object.assign(new Error('The food changed.'), { status: 409 })); await request;
  assert.equal(x.$('#review-add-button').disabled, true);
  await x.c.submitCatalogAdd();
  assert.equal(x.calls.length, 1);
  const retry = x.c.reviewCatalogAdd(true);
  assert.equal(x.$('#review-add-button').disabled, false);
  x.pending.at(-1).resolve(x.review()); await retry;
  assert.equal(x.$('#review-add-button').disabled, false);
});

test('late preview after new owner, auth change, or close cannot become ready', async () => {
  for (const invalidate of [x => x.c.begin(), x => x.c.authViewGeneration++, x => x.c.clearCatalogAdd()]) {
    const x = setup(), request = x.c.reviewCatalogAdd();
    const response = x.review(); invalidate(x);
    x.pending.at(-1).resolve(response); await request;
    assert.equal(x.c.state()?.review ?? null, null);
  }
});

test('a malformed or wrong-destination preview fails closed', async () => {
  for (const change of [r => r.date = '2026-01-16', r => r.entries[0].food_id = 2, r => r.entries[0].notes = 'other', r => r.entries[0].portion.quantity = 2]) {
    const x = setup(), request = x.c.reviewCatalogAdd(), response = x.review();
    change(response); x.pending.at(-1).resolve(response); await request;
    assert.equal(x.$('#review-add-button').disabled, true);
    await x.c.submitCatalogAdd();
    assert.equal(x.calls.length, 1);
  }
});

test('double submit freezes request bytes; wrong response remains retryable; no reconnect POST', async () => {
  const x = setup(); await ready(x);
  const first = x.c.submitCatalogAdd(), duplicate = x.c.submitCatalogAdd();
  assert.equal(x.calls.length, 2);
  x.pending.at(-1).resolve({ ids: [7], diary: { date: '2026-01-16' } });
  await Promise.all([first, duplicate]);
  const frozen = x.calls.at(-1);
  x.$('#review-quantity').value = '99';
  x.c.navigator.onLine = false; x.c.syncCatalogAdd(); await x.c.submitCatalogAdd();
  x.c.navigator.onLine = true; x.c.syncCatalogAdd();
  assert.equal(x.calls.length, 2);
  const retry = x.c.submitCatalogAdd();
  assert.deepEqual(x.calls.at(-1), frozen);
  x.pending.at(-1).resolve({ ids: [7], diary: { date: '2026-01-15' } }); await retry;
  assert.equal(x.c.state(), null);
  assert.equal(x.active(), '#open-food-search');
  assert.match(x.$('#shell-status').textContent, /Added Synthetic/,
    'the receipt belongs to the shell, not to the panel the add may have left');
  assert.equal(x.$('#nutrition-message').textContent, '');
});

test('a pending Add becomes uncertain at exactly 15 seconds and retries the exact operation', async () => {
  const x = setup(); await ready(x);
  const first = x.c.submitCatalogAdd();
  const frozen = x.calls.at(-1);
  await x.advance(14_999);
  assert.equal(x.c.state().busy, true);
  assert.equal(x.$('#review-add-button').disabled, true);
  await x.advance(1);
  assert.equal(x.c.state().busy, false);
  assert.equal(x.c.state().uncertain, true);
  assert.match(x.$('#review-message').textContent, /not confirmed/i);
  assert.equal(x.$('#review-add-button').disabled, false);

  const retry = x.c.submitCatalogAdd();
  assert.deepEqual(x.calls.at(-1), frozen);
  x.pending.at(-1).resolve({ ids: [7], diary: { date: '2026-01-15' } });
  await retry;
  assert.equal(x.c.state(), null);

  x.pending.at(-2).resolve({ ids: [7], diary: { date: '2026-01-15' } });
  await first;
  assert.equal(x.c.state(), null, 'the older attempt cannot restore dismissed state');
});

test('teardown cancels the uncertainty timer and prevents late UI mutation', async () => {
  const x = setup(); await ready(x);
  const request = x.c.submitCatalogAdd();
  assert.equal(x.timers.size, 1);
  x.c.clearCatalogAdd(true);
  assert.equal(x.timers.size, 0);
  await x.advance(15_000);
  assert.equal(x.c.state(), null);
  x.pending.at(-1).resolve({ ids: [7], diary: { date: '2026-01-15' } });
  await request;
  assert.equal(x.c.state(), null);
});

test('late successful commit after teardown cannot refresh or announce', async () => {
  const x = setup(); await ready(x);
  let refreshes = 0; x.c.loadNutritionDiary = async () => refreshes++;
  const request = x.c.submitCatalogAdd();
  x.c.clearCatalogAdd(); x.c.authViewGeneration++;
  x.pending.at(-1).resolve({ ids: [7], diary: { date: '2026-01-15' } }); await request;
  assert.equal(refreshes, 0); assert.equal(x.$('#nutrition-message').textContent, '');
});

test('immediate auth teardown clears catalog input values before logout responds', async () => {
  const x = setup(); await ready(x);
  x.$('#review-notes-input').value = 'synthetic private note';
  x.c.clearCatalogAdd(true);
  for (const field of ['quantity', 'unit', 'date', 'meal', 'notes-input']) {
    assert.equal(x.$(`#review-${field}`).value, '', field);
  }
  assert.equal(x.c.reviewFood, null);
});
