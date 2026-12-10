import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const source = fs.readFileSync('app/static/app.js', 'utf8');
const fn = source.slice(source.indexOf('    async function submitReview() {'), source.indexOf('    // >>> ENTRY_CORRECTION'));
const helper = source.slice(source.indexOf('    const LEGACY_DIARY_PENDING'), source.indexOf('    let activeLabelReview'));
const storage = new Map();
function setup(kind = 'manual', { failStorage = false } = {}) {
  const nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, { value: '', textContent: '', disabled: false,
      classList: { contains: () => false, add() {}, remove() {}, toggle() {} }, focus() {} });
    return nodes.get(id);
  };
  $('#review-date').value = '2026-01-15'; $('#review-meal').value = 'Lunch';
  $('#review-unit').value = 'g'; $('#review-quantity').value = '100';
  const calls = [], pending = [];
  const sessionStorage = { getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => { if (failStorage) throw Error('storage denied'); storage.set(key, value); },
    removeItem: key => { if (failStorage) throw Error('storage denied'); storage.delete(key); } };
  const c = vm.createContext({ $, sessionStorage, console, mealDraftEditIndex: null,
    catalogAdd: null, personalFoodEditor: null, foodManagement: null, reviewCustom: kind === 'manual', reviewCnf: false, reviewFromLabel: false,
    reviewFood: kind === 'off' ? { source: 'off', barcode: '12345678', name: 'Synthetic OFF' }
      : kind === 'usda' ? { source: 'usda', source_id: 123, search_query: 'Synthetic USDA' } : null,
    authViewGeneration: 0, logoutPending: false,
    isFinite, Number, JSON, String,
    textOrEmpty: x => x, readReviewCustomFood: () => ({ name: 'Synthetic manual' }),
    validateReviewCustomFood: () => null, setReviewSubmitting: value => { $('#review-add-button').disabled = value; },
    setMessage: (selector, message) => { $(selector).textContent = message; },
    setValue: (selector, value) => { $(selector).value = value; },
    closeFoodReview: () => { $('#food-review-modal').classList.contains = () => true; },
    // S16: the confirmation is written to the shell's status region and focus
    // returns to the control that opened the sheet; both seams live outside
    // the region under test here.
    setShellStatus: (value = '') => { $('#shell-status').textContent = value; },
    foodCaptureFocus: { reviewOpener: null, finderOpener: null },
    focusAfterFoodAdd: opener => (opener || $('#open-food-search')).focus(),
    loadNutritionDiary: async () => {}, loadStatus: async () => {},
    api: (url, options) => { calls.push({ url, ...options }); return new Promise((resolve, reject) => pending.push({ resolve, reject })); },
  });
  vm.runInContext(`${helper}\n${fn}\nthis.submit = submitReview; this.acknowledgeLegacyDiaryIntent = acknowledgeLegacyDiaryIntent`, c);
  return { c, $, calls, pending, storage };
}

test('manual double tap freezes one POST and ambiguous loss blocks re-add and reload', async () => {
  storage.clear(); const x = setup();
  const first = x.c.submit(); x.$('#review-date').value = '2026-01-16';
  const second = x.c.submit(); await Promise.resolve();
  assert.equal(x.calls.length, 1);
  assert.match(x.calls[0].url, /2026-01-15\/log-food$/);
  assert.equal(x.storage.size, 1);
  x.pending[0].reject(Error('connection lost')); await first;
  await Promise.resolve(); assert.equal(x.calls.length, 1);
  const reload = setup(); const blocked = reload.c.submit(); await Promise.resolve(); assert.equal(reload.calls.length, 0);
  assert.match(reload.$('#review-message').textContent, /diary/i);
});

test('uncached OFF loses response without duplicate and new intent requires acknowledgment', async () => {
  storage.clear(); const x = setup('off');
  const first = x.c.submit(); const second = x.c.submit(); await Promise.resolve(); assert.equal(x.calls.length, 1);
  assert.match(x.calls[0].url, /log-off-food$/);
  x.pending[0].reject(Error('lost')); await first;
  const blocked = x.c.submit(); await Promise.resolve(); assert.equal(x.calls.length, 1);
  assert.equal(typeof x.c.acknowledgeLegacyDiaryIntent, 'function');
  x.c.acknowledgeLegacyDiaryIntent();
  x.$('#food-review-modal').classList.contains = () => false; // newly opened reviewed intent
  const next = x.c.submit(); assert.equal(x.calls.length, 2);
  x.pending[1].resolve({ ok: true, id: 2, food: { name: 'Synthetic OFF' } }); await next;
});

test('confirmed Add clears marker before refresh failure and never implies POST uncertainty', async () => {
  storage.clear(); const x = setup();
  x.c.loadNutritionDiary = async () => { throw Error('refresh failed'); };
  const first = x.c.submit(); x.pending[0].resolve({ ok: true, id: 1, food: { name: 'Synthetic manual' } }); await first;
  assert.equal(x.calls.length, 1); assert.equal(storage.size, 0);
  assert.match(x.$('#shell-status').textContent, /Added Synthetic manual/i,
    'the receipt belongs to the shell, which is visible whichever tab launched the add');
  assert.match(x.$('#nutrition-message').textContent, /Food was added/i);
  assert.doesNotMatch(x.$('#review-message').textContent, /refresh failed|uncertain/i);
});

test('unavailable storage prevents any manual or OFF POST', async () => {
  storage.clear();
  for (const kind of ['manual', 'off']) {
    const x = setup(kind, { failStorage: true }); await x.c.submit();
    assert.equal(x.calls.length, 0);
    assert.match(x.$('#review-message').textContent, /storage|unavailable/i);
  }
});

test('malformed success does not clear the pending marker', async () => {
  storage.clear(); const x = setup();
  const first = x.c.submit(); x.pending[0].resolve({ food: { name: 'Synthetic manual' } }); await first;
  assert.equal(x.calls.length, 1);
  assert.equal(storage.size, 1);
  assert.match(x.$('#review-message').textContent, /not confirmed/i);
  await x.c.submit(); assert.equal(x.calls.length, 1);
});

test('stale USDA cache completion cannot issue a diary POST in a new session', async () => {
  storage.clear(); const x = setup('usda');
  const pending = x.c.submit(); assert.match(x.calls[0].url, /usda\/cache$/);
  x.c.authViewGeneration++; x.c.reviewFood = { id: 999, name: 'New session food' };
  x.pending[0].resolve({ food: { id: 123, name: 'Old session food' } }); await pending;
  assert.equal(x.calls.length, 1);
  assert.equal(x.c.reviewFood.id, 999);
  assert.equal(storage.size, 0);
});

test('stale diary confirmation cannot clear new-session marker or review', async () => {
  storage.clear(); const x = setup();
  const pending = x.c.submit(); assert.equal(storage.size, 1);
  x.c.authViewGeneration++; x.c.reviewFood = { id: 999, name: 'New session food' };
  x.pending[0].resolve({ ok: true, id: 41, food: { name: 'Old food' } }); await pending;
  assert.equal(storage.size, 1);
  assert.equal(x.$('#food-review-modal').classList.contains(), false);
  assert.equal(x.c.reviewFood.id, 999);
  assert.equal(x.$('#nutrition-message').textContent, '');
});
