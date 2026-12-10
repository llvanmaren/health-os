import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const start = source.indexOf('// >>> NUTRIENT_KNOWLEDGE_UI');
const end = source.indexOf('// <<< NUTRIENT_PREMIUM_UI');
// S39: the shared summary prints with Today's formatter (§1.3).
const fmtGroupedSource = source.match(/function fmtGrouped\(value, decimals = 0\) \{[\s\S]*?\n    \}/)[0];
assert.ok(start >= 0 && end > start, 'production premium Nutrition seam must exist');

let disclosureOpenObserver = null;
class TestElement {
  constructor(tag = 'div', attributes = {}, document = null) {
    this.tagName = tag.toUpperCase(); this.attributes = { ...attributes }; this.ownerDocument = document;
    this.children = []; this.parentElement = null; this._innerHTML = ''; this.textContent = ''; this.value = '';
    this.classList = {
      contains: value => (this.attributes.class || '').split(/\s+/).includes(value),
      add: value => { if (!this.classList.contains(value)) this.attributes.class = `${this.attributes.class || ''} ${value}`.trim(); },
      remove: value => { this.attributes.class = (this.attributes.class || '').split(/\s+/).filter(item => item && item !== value).join(' '); },
      toggle: (value, force) => { const enabled = force ?? !this.classList.contains(value); enabled ? this.classList.add(value) : this.classList.remove(value); },
    };
  }
  get dataset() { return Object.fromEntries(Object.entries(this.attributes).filter(([key]) => key.startsWith('data-')).map(([key, value]) => [key.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase()), value])); }
  get open() { return this.attributes.open !== undefined; }
  set open(value) { if (value) this.attributes.open = ''; else delete this.attributes.open; disclosureOpenObserver?.(); }
  get innerHTML() { return this._innerHTML; }
  set innerHTML(value) { this._innerHTML = String(value); this.children.forEach(child => { child.parentElement = null; }); this.children = parseHtml(this._innerHTML, this.ownerDocument, this); }
  replaceChildren() { this.innerHTML = ''; }
  hasAttribute(name) { return this.attributes[name] !== undefined; }
  getAttribute(name) { return this.attributes[name] ?? null; }
  setAttribute(name, value = '') { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  contains(node) { for (let current = node; current; current = current.parentElement) if (current === this) return true; return false; }
  matches(selector) {
    const tag = selector.match(/^[a-z]+/i)?.[0]; if (tag && this.tagName !== tag.toUpperCase()) return false;
    for (const match of selector.matchAll(/\[([^=\]]+)(?:="([^"]*)")?\]/g)) {
      if (!this.hasAttribute(match[1]) || (match[2] !== undefined && this.getAttribute(match[1]) !== match[2])) return false;
    }
    return true;
  }
  querySelectorAll(selector) { return this.descendants().filter(item => item.matches(selector)); }
  querySelector(selector) {
    if (selector === ':scope > summary') return this.children.find(item => item.tagName === 'SUMMARY') || null;
    return this.querySelectorAll(selector)[0] || null;
  }
  closest(selector) { for (let current = this; current; current = current.parentElement) if (current.matches(selector)) return current; return null; }
  descendants() { return this.children.flatMap(child => [child, ...child.descendants()]); }
  focus() { this.ownerDocument.activeElement = this; }
}
function parseHtml(html, document, parent) {
  const roots = []; const stack = [parent];
  for (const token of html.matchAll(/<\/?([a-z][\w-]*)([^>]*)>/gi)) {
    if (token[0][1] === '/') { if (stack.length > 1) stack.pop(); continue; }
    const attributes = {};
    for (const attr of token[2].matchAll(/([\w-]+)(?:="([^"]*)")?/g)) attributes[attr[1]] = attr[2] ?? '';
    const node = new TestElement(token[1], attributes, document); const owner = stack.at(-1);
    node.parentElement = owner; owner.children.push(node); if (owner === parent) roots.push(node);
    if (!/^(?:input|br|hr|img|meta|link)$/i.test(token[1])) stack.push(node);
  }
  return roots;
}
const connectedRoots = new Set();
const document = { activeElement: null, body: null, contains(node) { return [...connectedRoots].some(root => root.contains(node)); } };
document.body = new TestElement('body', {}, document); document.activeElement = document.body;
const elements = new Map();
const element = selector => {
  if (!elements.has(selector)) {
    elements.set(selector, new TestElement('div', selector === '#nutrition-panel' ? { class: '' } : {}, document));
    connectedRoots.add(elements.get(selector));
  }
  if (/^(?:button|details|\[)/.test(selector)) {
    for (const root of elements.values()) { const found = root.querySelector(selector); if (found) return found; }
  }
  return elements.get(selector);
};
const sandbox = {
  console, document,
  $: element,
  escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]),
  fmtNutrient: value => String(value),
};
vm.createContext(sandbox);
vm.runInContext(`let selectedDiaryDateEpoch=1, authViewGeneration=7, nutritionDiaryRequestId=12;\n${fmtGroupedSource}\n${source.slice(start, end)}\nthis.premium = {
  renderNutritionDashboard, renderNutritionDiary, createNutritionDisclosureState,
  rememberNutritionDisclosureDom, restoreNutritionDisclosureDom,
  revealReviewedNutritionMeals, nutritionDisclosureOwner, nutritionDisclosureState,
};`, sandbox);

const keys = ['calories','protein_g','carbs_g','fat_g','fiber_g','sugar_g','saturated_fat_g','sodium_mg'];
const fact = (known_total, known_count = 1, unknown_count = 0, unverified_count = 0, value = known_total) =>
  ({ known_total, known_count, unknown_count, unverified_count, value });
const knowledge = values => Object.fromEntries(keys.map(key => [key, values[key] ?? fact(0)]));
const entry = (id, name, values = {}) => ({
  id, food_name: name, serving: '1 serving', ...values,
  nutrient_knowledge: knowledge(values),
});
const breakfast = entry(1, 'Oats <safe>', { calories: 412, protein_g: 32, carbs_g: 54, fat_g: 8 });
const group = {
  entries: [breakfast], totals: { calories: 412, protein_g: 32, carbs_g: 54, fat_g: 8 },
  nutrient_knowledge: knowledge({ calories: fact(412), protein_g: fact(32), carbs_g: fact(54), fat_g: fact(8) }),
};
const diary = { date: '2026-10-09', meals: { Breakfast: group }, totals: group.totals, nutrient_knowledge: group.nutrient_knowledge };

sandbox.premium.renderNutritionDashboard({ goals: { calorie_target: 2400, protein_target_g: 150 } }, diary);
let html = element('#nutrition-dashboard').innerHTML;
// S39: the shared summary (one calorie bar, §2.7).
assert.match(html, /today-calorie-track/);
assert.doesNotMatch(html, /class="macro-card[^"].*Calories/s, 'calories must be unboxed');
for (const text of ['Protein', 'Carbs', 'Fat', '412', '32 g', '54 g', '8 g']) assert.ok(html.includes(text), `missing dashboard ${text}`);
assert.equal((html.match(/nutrition-protein-target/g) || []).length, 0);
assert.match(html, /today-macro-target">of 150</, 'protein target remains available without a duplicate progress metric');
assert.doesNotMatch(html, /nutrition-(?:carbs|fat)-target/);
assert.match(html, /<details class="nutrient-details nutrition-day-details" data-disclosure-key="day">/);
assert.doesNotMatch(html, /nutrition-day-details" open/);

sandbox.premium.renderNutritionDiary(diary);
html = element('#nutrition-diary').innerHTML;
assert.match(html, /<details class="meal-group" data-meal-key="Breakfast"/);
assert.doesNotMatch(html, /data-meal-key="Breakfast" open/);
// S35: each macro in the meal line is held together with no-break spaces
// ("C 54 g" never splits at 375px), so the words are matched with \s.
// S39: the meal's kcal is the row's value; the second line is the food count and macros.
assert.match(html, /Breakfast[\s\S]*1\sfood[\s\S]*P\s32\sg[\s\S]*C\s54\sg[\s\S]*F\s8\sg/);
assert.match(html, /<small aria-label="[^"]*">1\u00a0food\u00a0· P\u00a032\u00a0g\u00a0· C\u00a054\u00a0g\u00a0· F\u00a08\u00a0g<\/small>/);
assert.match(html, /<span class="meal-energy"><strong class="num">412<\/strong><span class="unit">kcal<\/span><\/span>/);
assert.match(html, /aria-label="Calories 412 kcal; Protein 32 g; Carbs 54 g; Fat 8 g"/,
  'meal summary abbreviations need full accessible nutrient names');
assert.match(html, /Oats &lt;safe&gt;/);
assert.match(html, /class="meal-group-body"/);
// Owner contract supersedes inherited hide-empty behavior; no nutrient zeros
// may be inferred from an empty group, even when the API supplies zero totals.
const mealOrder = ['Breakfast', 'Lunch', 'Dinner', 'Snacks'];
assert.deepEqual(element('#nutrition-diary').querySelectorAll('details[data-meal-key]').map(node => node.dataset.mealKey), mealOrder);
for (const meal of mealOrder.slice(1)) {
  const empty = element('#nutrition-diary').querySelector(`details[data-meal-key="${meal}"]`);
  assert.match(empty.innerHTML || html.slice(html.indexOf(`data-meal-key="${meal}"`)).split('</details>')[0], /No foods yet\./);
}
const emptyDiary = { ...diary, meals: Object.fromEntries(mealOrder.map(meal => [meal, { entries: [], totals: { calories: 0 }, nutrient_knowledge: knowledge({}) }])) };
sandbox.premium.renderNutritionDiary(emptyDiary);
const emptyHtml = element('#nutrition-diary').innerHTML;
assert.deepEqual(element('#nutrition-diary').querySelectorAll('details[data-meal-key]').map(node => node.dataset.mealKey), mealOrder);
assert.equal((emptyHtml.match(/No foods yet\./g) || []).length, 4);
assert.equal((emptyHtml.match(/data-add-meal=/g) || []).length, 4);
assert.doesNotMatch(emptyHtml, /0 kcal|P 0 g|nutrient-details/, 'empty meals are not known nutrient zeros');
sandbox.premium.renderNutritionDiary(diary);
const breakfastDetails = element('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]');
breakfastDetails.open = true;
const deleteBreakfast = element('#nutrition-diary').querySelector('[data-action="delete-nutrition-entry"]');
deleteBreakfast.focus();
assert.equal(document.activeElement, deleteBreakfast, 'test DOM must own semantic active focus');
assert.deepEqual(JSON.parse(JSON.stringify(sandbox.premium.rememberNutritionDisclosureDom())), {
  open: ['meal:Breakfast'], focus: { disclosure: 'meal:Breakfast', action: 'delete-nutrition-entry', entry: '1' },
}, 'actual DOM capture must read open and semantic focus');

const state = sandbox.premium.createNutritionDisclosureState();
const plain = value => JSON.parse(JSON.stringify(value));
state.transition('2026-10-09', 1, 7);
state.remember({ open: ['day', 'meal:Breakfast', 'meal:Breakfast:entry:1'], focus: { disclosure: 'meal:Breakfast', action: 'edit-nutrition-entry', entry: '1' } });
assert.deepEqual(plain(state.restore('2026-10-09', 1, 7)), { open: ['day', 'meal:Breakfast', 'meal:Breakfast:entry:1'], focus: { disclosure: 'meal:Breakfast', action: 'edit-nutrition-entry', entry: '1' } });
assert.equal(state.restore('2026-10-09', 1, 7, { background: true }).focus, null, 'background refresh must not steal focus');
state.transition('2026-10-10', 2, 7);
assert.deepEqual(plain(state.restore('2026-10-10', 2, 7)), { open: [], focus: null });
state.transition('2026-10-09', 3, 7);
assert.deepEqual(plain(state.restore('2026-10-09', 3, 7)), { open: [], focus: null }, 'A→B→A must remain closed');
state.remember({ open: ['meal:Lunch'], focus: 'meal:Lunch' });
state.transition('2026-10-09', 3, 8);
assert.deepEqual(plain(state.restore('2026-10-09', 3, 8)), { open: [], focus: null }, 'auth transition must reset');

state.transition('2026-10-09', 4, 8);
assert.equal(state.reveal('Dinner', { date: '2026-10-09', epoch: 4, auth: 8, request: 12 }, { date: '2026-10-09', epoch: 4, auth: 8, request: 12 }), true);
assert.deepEqual(plain(state.restore('2026-10-09', 4, 8, { background: true }).open), ['meal:Dinner']);
assert.equal(state.reveal('Lunch', { date: '2026-10-09', epoch: 4, auth: 8, request: 11 }, { date: '2026-10-09', epoch: 4, auth: 8, request: 12 }), false, 'stale owner must not reveal');
assert.equal(state.reveal('Breakfast', { date: '2026-10-08', epoch: 3, auth: 8, request: 12 }, { date: '2026-10-09', epoch: 4, auth: 8, request: 12 }), false, 'wrong date must not reveal');

state.remember({ open: [], focus: null });
assert.equal(sandbox.premium.revealReviewedNutritionMeals(
  ['Breakfast', 'Lunch', 'Breakfast'],
  { date: '2026-10-09', epoch: 1, auth: 7, request: 12 },
  { date: '2026-10-09', epoch: 1, auth: 7, request: 12 },
), true);
assert.deepEqual(plain(sandbox.premium.nutritionDisclosureState.restore('2026-10-09', 1, 7, { background: true }).open),
  ['meal:Breakfast', 'meal:Lunch'], 'all distinct affected meals must be processed');
assert.deepEqual(plain(state.restore('2026-10-09', 4, 8).open), [], 'detached state remains independent');

// Execute the production renderer and loader together: no capture/render stub may
// hide a DOM continuity regression.
const loaderStart = source.indexOf('    async function loadNutritionDiary(');
const loaderEnd = source.indexOf('\n\n    function renderWorkoutHistory', loaderStart);
assert.ok(loaderStart >= 0 && loaderEnd > loaderStart);
const loaderElements = new Map([
  ...['#nutrition-panel', '#nutrition-date', '#nutrition-selected-heading', '#nutrition-diary-heading',
    '#nutrition-dashboard', '#nutrition-diary', '#nutrition-entry-recovery', '#open-food-search',
    '#repeat-review-meal', '#repeat-review-date', '#repeat-review-modal', '#repeat-review-add',
    '#confirm-repeat-review', '#close-repeat-review', '#repeat-review-message', '#nutrition-message']
    .map(selector => [selector, new TestElement(selector === '#open-food-search' ? 'button' : 'div', {}, document)]),
]);
loaderElements.forEach(root => connectedRoots.add(root));
loaderElements.get('#nutrition-date').value = diary.date;
const pending = [];
const loaderSandbox = {
  console, document, navigator: { onLine: true },
  $: selector => loaderElements.get(selector) || [...loaderElements.values()].map(root => root.querySelector(selector)).find(Boolean),
  logoutPending: false, today: diary.date,
  escapeHtml: sandbox.escapeHtml, fmtNutrient: sandbox.fmtNutrient,
  api: path => new Promise(resolve => pending.push({ path, resolve })),
  renderTabState() {}, clearTabState() {}, setMessage() {}, setRepeatBackgroundInert() {},
};
loaderSandbox.loadPreviousMealActions = () => {};
vm.createContext(loaderSandbox);
vm.runInContext(`let selectedDiaryDateEpoch=1, authViewGeneration=7, nutritionDiaryRequestId=12;\n${fmtGroupedSource}\n${source.slice(start, end)}\n${source.slice(loaderStart, loaderEnd)}\nthis.loader = { loadNutritionDiary, renderNutritionDashboard, renderNutritionDiary, rememberNutritionDisclosureDom, nutritionDisclosureOwner, setEpoch(value) { selectedDiaryDateEpoch=value; }, setAuth(value) { authViewGeneration=value; }, setRequest(value) { nutritionDiaryRequestId=value; }, setDate(value) { $('#nutrition-date').value=value; selectedDiaryDateEpoch += 1; } };`, loaderSandbox);
loaderSandbox.renderNutritionDashboard({ goals: { calorie_target: 2400, protein_target_g: 150 } }, diary);
loaderSandbox.renderNutritionDiary(diary);
const loaderMeal = loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]');
loaderMeal.open = true;
loaderElements.get('#nutrition-diary').querySelector('[data-action="delete-nutrition-entry"]').focus();
const foreground = loaderSandbox.loadNutritionDiary({ background: false });
const movedForegroundFocus = loaderElements.get('#open-food-search'); movedForegroundFocus.focus();
pending[0].resolve(diary); pending[1].resolve({ today: diary.date, goals: {} });
await foreground;
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, true);
assert.equal(document.activeElement, movedForegroundFocus, 'foreground refresh must not steal focus moved after request start');
const backgroundOwnedFocus = loaderElements.get('#nutrition-diary').querySelector('[data-action="edit-nutrition-entry"]');
backgroundOwnedFocus.focus();
const background = loaderSandbox.loadNutritionDiary({ background: true });
pending[2].resolve(diary); pending[3].resolve({ today: diary.date, goals: {} });
await background;
assert.equal(document.activeElement, backgroundOwnedFocus,
  'background intent must suppress semantic focus restoration even when the refresh owned disclosure focus');
assert.notEqual(document.activeElement,
  loaderElements.get('#nutrition-diary').querySelector('[data-action="edit-nutrition-entry"]'),
  'background refresh must not focus the replacement disclosure control');

// Two overlapping reads must share the last valid pre-clear snapshot. The newer
// request wins after the older request has already removed the rendered DOM.
loaderSandbox.renderNutritionDiary(diary);
loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open = true;
const overlapFocus = loaderElements.get('#nutrition-diary').querySelector('[data-action="edit-nutrition-entry"]'); overlapFocus.focus();
const older = loaderSandbox.loadNutritionDiary();
const newer = loaderSandbox.loadNutritionDiary();
pending[6].resolve(diary); pending[7].resolve({ today: diary.date, goals: {} });
await newer;
pending[4].resolve(diary); pending[5].resolve({ today: diary.date, goals: {} });
await older;
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, true, 'winning overlap preserves open meal');
assert.equal(document.activeElement.dataset.action, 'edit-nutrition-entry', 'winning overlap preserves semantic focus');

loaderElements.get('#nutrition-date').value = '2026-10-10'; loaderSandbox.loader.setEpoch(2);
loaderSandbox.renderNutritionDiary({ ...diary, date: '2026-10-10' });
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, false);
loaderElements.get('#nutrition-date').value = diary.date; loaderSandbox.loader.setEpoch(3);
loaderSandbox.renderNutritionDiary(diary);
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, false, 'A→B→A closes disclosures');
loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open = true;
loaderSandbox.loader.rememberNutritionDisclosureDom();
loaderSandbox.loader.setAuth(8); loaderSandbox.renderNutritionDiary(diary);
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, false, 'auth change closes disclosures');

const shippedFunction = name => {
  const offset = source.indexOf(`    function ${name}(`);
  assert.ok(offset >= 0, `missing production ${name}`);
  const body = source.indexOf('{', offset); let depth = 0;
  for (let index = body; index < source.length; index += 1) {
    if (source[index] === '{') depth += 1;
    else if (source[index] === '}' && --depth === 0) return source.slice(offset, index + 1);
  }
  assert.fail(`unterminated production ${name}`);
};
vm.runInContext(`${shippedFunction('renderCorrectionContexts')}\nthis.loader.renderCorrectionContexts=renderCorrectionContexts;`, loaderSandbox);
const correctionOwner = loaderSandbox.loader.nutritionDisclosureOwner();
loaderSandbox.renderNutritionDiary(diary);
const oldMeal = loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]');
oldMeal.open = true;
oldMeal.querySelector('[data-action="edit-nutrition-entry"]').focus();
const lunchEntry = entry(2, 'Moved oats', { calories: 412, protein_g: 32, carbs_g: 54, fat_g: 8 });
const lunchGroup = { ...group, entries: [lunchEntry] };
const movedDiary = { ...diary, meals: { Lunch: lunchGroup }, deleted_entries: [{ id: 9, food_name: 'Removed toast' }] };
loaderSandbox.loader.renderCorrectionContexts({ contexts: { [diary.date]: { diary: movedDiary, summary: {}, goals: {} } } }, ['Breakfast', 'Lunch'], correctionOwner);
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Lunch"]').open, true, 'move reveals the surviving destination');
// Explicit new owner contract: moving the last entry leaves the source heading visible.
assert.ok(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]'), 'empty source meal remains visible');
assert.match(loaderElements.get('#nutrition-diary').innerHTML.split('data-meal-key="Breakfast"')[1].split('</details>')[0], /No foods yet\./);
assert.ok(loaderElements.get('#nutrition-entry-recovery').querySelector('[data-action="undo-nutrition-entry"]'), 'Undo remains reachable outside disclosures');
assert.equal(loaderElements.get('#nutrition-diary').querySelectorAll('[data-action="undo-nutrition-entry"]').length + loaderElements.get('#nutrition-entry-recovery').querySelectorAll('[data-action="undo-nutrition-entry"]').length, 1, 'exactly one Undo per deleted entry, owned by dedicated recovery');
assert.match(loaderElements.get('#nutrition-entry-recovery').innerHTML, /Undo is available for 10 minutes\./); // S53 copy pass
// The source group now survives and was legitimately revealed by the move.
// Close it before the stale continuation so the original no-stale-reveal assertion remains meaningful.
loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open = false;
const staleOwner = { ...loaderSandbox.loader.nutritionDisclosureOwner(), request: -1 };
loaderSandbox.loader.renderCorrectionContexts({ contexts: { [diary.date]: { diary, summary: {}, goals: {} } } }, ['Breakfast'], staleOwner);
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, false, 'stale continuation cannot reveal a meal');
assert.equal(loaderElements.get('#nutrition-entry-recovery').querySelectorAll('[data-action="undo-nutrition-entry"]').length, 0, 'recovery clears after canonical deleted list empties');
assert.ok(loaderElements.get('#nutrition-entry-recovery').classList.contains('hidden'), 'empty recovery is hidden');
// Deleting the last food must retain every heading and only the dedicated Undo.
loaderSandbox.renderNutritionDiary({ ...emptyDiary, deleted_entries: [{ id: 1, food_name: 'Last synthetic food' }] });
assert.deepEqual(loaderElements.get('#nutrition-diary').querySelectorAll('details[data-meal-key]').map(node => node.dataset.mealKey), mealOrder);
assert.equal(loaderElements.get('#nutrition-entry-recovery').querySelectorAll('[data-action="undo-nutrition-entry"]').length, 1);
assert.equal(loaderElements.get('#nutrition-diary').querySelectorAll('[data-action="undo-nutrition-entry"]').length, 0);
// Canonical restoration returns one row, without a stale recovery control.
loaderSandbox.renderNutritionDiary(diary);
assert.equal(loaderElements.get('#nutrition-diary').querySelectorAll('[data-action="edit-nutrition-entry"]').length, 1);
assert.equal(loaderElements.get('#nutrition-entry-recovery').querySelectorAll('[data-action="undo-nutrition-entry"]').length, 0);

// An accepted mutation owns a newer request than an outstanding same-date read.
// It must merge its destination reveal with the read's valid pre-clear snapshot,
// retire that snapshot, and let the next refresh capture the authoritative DOM.
loaderSandbox.renderNutritionDiary(diary);
const retainedMeal = loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]');
retainedMeal.open = true;
const staleRead = loaderSandbox.loadNutritionDiary();
const mutationOwner = loaderSandbox.loader.nutritionDisclosureOwner();
const mutationDiary = { ...diary, meals: { Breakfast: group, Lunch: lunchGroup } };
assert.equal(loaderSandbox.loader.renderCorrectionContexts(
  { contexts: { [diary.date]: { diary: mutationDiary, summary: {}, goals: {} } } },
  ['Lunch'], mutationOwner,
), true, 'owned mutation reveals its destination');
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, true,
  'mutation retains the unrelated pre-clear expansion');
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Lunch"]').open, true,
  'mutation opens its destination');
pending[8].resolve(diary); pending[9].resolve({ today: diary.date, goals: {} });
await staleRead;
assert.ok(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Lunch"]'),
  'stale read cannot overwrite the mutation render');
const postMutationRefresh = loaderSandbox.loadNutritionDiary();
pending[10].resolve(mutationDiary); pending[11].resolve({ today: diary.date, goals: {} });
await postMutationRefresh;
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, true,
  'subsequent refresh captures the authoritative unrelated expansion');
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Lunch"]').open, true,
  'subsequent refresh retains the authorized destination reveal');

// Execute the shipped status loader. Its supporting Nutrition read must consume
// the background intent used by batch success, without stealing connected focus.
const statusStart = source.indexOf('    async function loadStatus(');
const statusEnd = source.indexOf('\n\n    function templateExercises', statusStart);
assert.ok(statusStart >= 0 && statusEnd > statusStart);
Object.assign(loaderSandbox, {
  fetch: async () => ({ ok: true, status: 200, json: async () => ({ csrf_token: 'synthetic', user: { username: 'test' } }) }),
  appCard: { classList: { contains: () => false } },
  localDateYmd: () => diary.date,
  ownsTodayStatusRequest: () => true,
  showApp() {}, loadReadiness: async () => true, loadSleepNights: async () => true, updateTodayActionLabels() {}, renderTodayStatusLoading() {},
  // S19: the daily checklist is its own read inside the Today tab load.
  loadChecklist: async () => {},
  renderStatus() {}, renderTodayStatus() {}, loadCoachNote() {}, loadTodayPlan() {}, loadTodayWeeklyStrip() {}, loadWeeklyReview: async () => {}, loadTodayRecentMeals: async () => true,
  finishTodayRetryFocus() {}, renderTodayStatusError() {}, hideCoachNote() {}, hideTodayPlan() {}, clearTodayWeeklyStrip() {},
});
loaderSandbox.api = async path => path.includes('/entries') ? mutationDiary : { today: diary.date, goals: {} };
vm.runInContext(`let statusRequestId=0, csrfToken=null;\n${source.slice(statusStart, statusEnd)}\nthis.loader.loadStatus=loadStatus;\nthis.loader.setStatusBackground=() => { nutritionNextStatusIntent={ nutritionBackground:true }; };`, loaderSandbox);
const statusFocus = loaderElements.get('#open-food-search'); statusFocus.focus();
loaderSandbox.loader.setStatusBackground();
assert.equal(await loaderSandbox.loader.loadStatus(), true);
assert.equal(document.activeElement, statusFocus, 'shipped status supporting refresh preserves connected focus');

// Execute shipped batch success while a same-date read has cleared the DOM.
// Its authoritative render must merge the valid pre-clear snapshot with the
// owned destination reveal before both shipped supporting reads can complete.
for (const selector of ['#food-finder-modal', '#meal-draft-message']) {
  const root = new TestElement('div', {}, document); loaderElements.set(selector, root); connectedRoots.add(root);
}
Object.assign(loaderSandbox, {
  syncMealDraft() {}, mealDraftPayload: () => ({}), setMessage() {}, clearMealDraft() {},
  clearFoodCaptureBackgroundInert() {},
  foodCaptureFocus: { closeFinder: () => null, reviewOpener: null, finderOpener: null },
  // S16: the batch receipt goes to the shell status region and focus returns
  // to the opener; both helpers live outside the region under test.
  setShellStatus() {}, focusAfterFoodAdd() {},
  setValue: (_selector, value) => { loaderElements.get('#nutrition-date').value = value; },
});
loaderSandbox.renderNutritionDiary(diary);
const batchBreakfast = loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]');
batchBreakfast.open = true;
const batchStalePending = [];
loaderSandbox.api = path => new Promise(resolve => batchStalePending.push({ path, resolve }));
const batchStaleRead = loaderSandbox.loadNutritionDiary();
const batchSupporting = [];
let supportingNutritionReads = 0;
let authoritativeBatchDom = false;
disclosureOpenObserver = () => {
  const root = loaderElements.get('#nutrition-diary');
  authoritativeBatchDom ||= root.querySelector('details[data-disclosure-key="meal:Breakfast"]')?.open === true
    && root.querySelector('details[data-disclosure-key="meal:Lunch"]')?.open === true;
};
loaderSandbox.api = async (path, options = {}) => {
  if (path.endsWith('/batch') && options.method === 'POST') return { ids: [31], diary: mutationDiary, meal: 'Lunch' };
  if (path.includes('/entries')) {
    supportingNutritionReads += 1;
  }
  return new Promise(resolve => batchSupporting.push({ path, resolve }));
};
const submitStart = source.indexOf('    async function submitMealDraft(');
const submitEnd = source.indexOf('\n    // <<< MEAL_DRAFT', submitStart);
assert.ok(submitStart >= 0 && submitEnd > submitStart);
vm.runInContext(`let mealDraft={ busy:false, review:{}, revision:1, date:'${diary.date}', meal:'Lunch', key:'batch-key', submitted:null };\n${source.slice(submitStart, submitEnd)}\nthis.loader.submitMealDraft=submitMealDraft;`, loaderSandbox);
statusFocus.focus();
await loaderSandbox.loader.submitMealDraft();
await new Promise(resolve => setImmediate(resolve));
assert.equal(authoritativeBatchDom, true,
  'batch authoritative render retains the unrelated expansion and reveals the initially closed destination');
disclosureOpenObserver = null;
// S15: the add renders the authoritative diary the commit returned and then
// asks for one refresh, not two — loadStatus owns the paired Nutrition read for
// the visible panel, so one add costs one status and one entries request.
assert.equal(supportingNutritionReads, 1, 'one add propagates exactly one supporting Nutrition refresh');
assert.equal(document.activeElement, statusFocus, 'batch/status background refreshes do not steal connected focus');
for (let pass = 0; pass < 3; pass += 1) {
  await new Promise(resolve => setImmediate(resolve));
  batchSupporting.splice(0).forEach(item => item.resolve(
    item.path.includes('/entries') ? mutationDiary : { today: diary.date, goals: {} },
  ));
}
await new Promise(resolve => setImmediate(resolve));
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, true,
  'the shipped supporting read retains the unrelated expansion');
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Lunch"]').open, true,
  'the shipped supporting read retains the destination reveal');
batchStalePending.forEach(item => item.resolve(
  item.path.includes('/entries') ? diary : { today: diary.date, goals: {} },
));
await batchStaleRead;
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Lunch"]').open, true,
  'pre-batch stale read cannot overwrite the authoritative render');
loaderSandbox.api = async path => path.includes('/entries') ? mutationDiary : { today: diary.date, goals: {} };
await loaderSandbox.loadNutritionDiary({ background: true });
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Breakfast"]').open, true,
  'post-batch refresh captures the authoritative unrelated expansion');
assert.equal(loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Lunch"]').open, true,
  'post-batch refresh captures the authoritative destination reveal');

// Execute the shipped Duplicate success continuation against the actual
// correction renderer. A cross-date success owns a fresh destination reveal.
const repeatStart = source.indexOf('    function setRepeatSubmitting(');
const repeatEnd = source.indexOf('\n    // <<< REPEAT_REVIEW', repeatStart);
assert.ok(repeatStart >= 0 && repeatEnd > repeatStart);
loaderSandbox.setValue = (_selector, value) => loaderSandbox.loader.setDate(value);
vm.runInContext(`let repeatOpenSequence=0, repeatReview=null, repeatReviewOpener=null;\n${source.slice(repeatStart, repeatEnd)}\nthis.loader.confirmRepeat = review => { repeatReview=review; return confirmRepeatReview(); };`, loaderSandbox);
const destinationDate = '2026-10-10';
const dinnerEntry = entry(22, 'Cross-date oats', { calories: 412, protein_g: 32, carbs_g: 54, fat_g: 8 });
const dinnerGroup = { ...group, entries: [dinnerEntry] };
const destinationDiary = { ...diary, date: destinationDate, meals: { Dinner: dinnerGroup } };
loaderElements.get('#repeat-review-meal').value = 'Dinner';
loaderElements.get('#repeat-review-date').value = destinationDate;
loaderSandbox.api = async () => ({ id: 22, date: destinationDate, contexts: { [destinationDate]: { diary: destinationDiary, summary: {}, goals: {} } } });
await loaderSandbox.loader.confirmRepeat({ revision: 4, submitted: null, sourceId: '1', key: 'repeat-fixed', submitting: false });
const destinationMeal = loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Dinner"]');
assert.equal(destinationMeal.open, true, 'cross-date Duplicate reveals destination meal');
assert.equal(document.activeElement.dataset.id, '22', 'cross-date Duplicate focuses its visible result');

// If ownership changes while Duplicate is in flight, the destination may render
// but must stay closed; focus falls back instead of entering that hidden result.
let resolveStaleRepeat;
loaderSandbox.api = () => new Promise(resolve => { resolveStaleRepeat = resolve; });
const staleRepeat = loaderSandbox.loader.confirmRepeat({ revision: 5, submitted: null, sourceId: '1', key: 'repeat-stale', submitting: false });
loaderSandbox.loader.setRequest(99);
resolveStaleRepeat({ id: 23, date: destinationDate, contexts: { [destinationDate]: { diary: { ...destinationDiary, meals: { Dinner: { ...dinnerGroup, entries: [entry(23, 'Stale oats', { calories: 412, protein_g: 32, carbs_g: 54, fat_g: 8 })] } } }, summary: {}, goals: {} } } });
await staleRepeat;
const staleDestinationMeal = loaderElements.get('#nutrition-diary').querySelector('details[data-disclosure-key="meal:Dinner"]');
assert.equal(staleDestinationMeal.open, false, 'stale Duplicate owner cannot reveal destination meal');
assert.equal(document.activeElement, loaderElements.get('#open-food-search'), 'hidden Repeat result uses the visible fallback');

const truth = { nutrient_knowledge: { calories: fact(0), protein_g: fact(null, 0, 1, 0, null), carbs_g: fact(7, 1, 1, 0, null), fat_g: { known_total: null, known_count: 0, unknown_count: 0, unverified_count: 1, value: null } } };
sandbox.premium.renderNutritionDashboard({ goals: {} }, { date: '2026-10-09', meals: { Snacks: { entries: [entry(2, 'Truth')], nutrient_knowledge: truth.nutrient_knowledge } }, nutrient_knowledge: truth.nutrient_knowledge });
html = element('#nutrition-dashboard').innerHTML;
assert.match(html, /0 kcal/);
assert.match(html, /Unknown protein/);
// S39: the shared summary shows a part-known macro as its known total and "incomplete".
assert.match(html, /<span class="today-macro-label">Carbs<\/span> <span class="today-macro-value"><strong class="num" title="7 g known · incomplete" aria-label="7 g known · incomplete">7 g<\/strong><\/span> <small class="macro-note">incomplete<\/small>/);
assert.doesNotMatch(html, /<strong[^>]*>7 g known/);
assert.match(html, /Unknown fat · completeness unverified/);
// No target: no bar and no placeholder (§2.7).
assert.doesNotMatch(html, /target set|role="progressbar"/i);

sandbox.premium.renderNutritionDashboard({ goals: { calorie_target: 2100, protein_target_g: 140 }, nutrition: { source: 'empty' } }, { date: '2026-10-09', meals: {} });
assert.doesNotMatch(element('#nutrition-dashboard').innerHTML, /aria-label="No calorie target set/,
  'empty state must not contradict configured goals');

console.log('nutrition premium disclosures all checks passed');
