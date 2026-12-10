import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

// Exercises the real shipped setFinderMode() (S7 nutrition consolidation
// slice) against a fake DOM standing in for the four finder tabs/panels,
// proving Manual and local-only Label remain genuine modes of the same
// capture entry: exactly one tab/panel active at a time, the scanner is
// stopped whenever it is not the active mode, and focus lands inside
// whichever mode panel just became visible.
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const fnSrc = html.split('function setFinderMode(mode, { preservePlateReview = false } = {}) {', 2)[1].split('\n    }\n', 1)[0];

class FakeClassList {
  constructor(initial = []) { this.values = new Set(initial); }
  add(v) { this.values.add(v); }
  remove(v) { this.values.delete(v); }
  toggle(v, on) { on ? this.values.add(v) : this.values.delete(v); }
  contains(v) { return this.values.has(v); }
}
function fakeTab(active) {
  const attrs = new Map([['aria-selected', String(active)]]);
  return {
    classList: new FakeClassList(active ? ['mode-tab', 'active'] : ['mode-tab']),
    setAttribute(name, value) { attrs.set(name, value); },
    getAttribute(name) { return attrs.has(name) ? attrs.get(name) : null; },
  };
}
function fakePanel(hidden) {
  return { classList: new FakeClassList(hidden ? ['finder-mode', 'hidden'] : ['finder-mode']), focused: 0, focus() { this.focused += 1; } };
}
function fakeInput(value = '') {
  return { value, focused: 0, focus() { this.focused += 1; } };
}
function fakeUsdaFallback() {
  return { classList: new FakeClassList(), innerHTML: '<button>stale</button>' };
}

const calls = { stopScanner: 0, prepareScanMode: 0, runFoodSearch: [], barcodeInvalidations: 0, labelClears: 0 };

const elements = {
  '#finder-mode-search': fakeTab(true),
  '#finder-mode-scan': fakeTab(false),
  '#finder-mode-label': fakeTab(false),
  '#finder-mode-manual': fakeTab(false),
  '#finder-search-mode': fakePanel(false),
  '#finder-scan-mode': fakePanel(true),
  '#finder-label-mode': fakePanel(true),
  '#finder-manual-mode': fakePanel(true),
  '#food-search-input': fakeInput('chicken'),
  '#finder-meal': fakeInput('Breakfast'),
  '#label-photo-input': fakeInput(''),
  '#plate-photo-input': fakeInput(''),
  '#plate-reference': {open:false},
  '#plate-meal-name': fakeInput(''),
  '#plate-discard': {disabled:false},
  '#plate-analyse': {disabled:false},
  '#food-finder-modal': fakePanel(false),
  '#usda-fallback': fakeUsdaFallback(),
};

const context = {
  console,
  openReview: (food, options) => { calls.manualReview = {food, options}; },
  plateMealReview: null,
  window: { MealPhoto: { shouldClearMealPhotoForMode: () => false } },
  localMealPhoto: { state: { phase: 'empty' }, clear: event => { assert.equal(event, 'MODE_LEFT'); calls.rawPhotoCleared = true; } },
  mealPhotoSelectionGuard: { invalidate: () => { calls.photoInvalidated = true; } },
  mealPhotoSelectionOwner: {},
  plateVisionAvailable: true,
  $: selector => elements[selector] ?? (() => { throw new Error(`unexpected selector ${selector}`); })(),
  stopScanner: () => { calls.stopScanner += 1; },
  prepareScanMode: () => { calls.prepareScanMode += 1; },
  runFoodSearch: query => { calls.runFoodSearch.push(query); return Promise.resolve(); },
  api: () => Promise.resolve({ state: 'disabled' }),
  barcodeLookupGuard: { invalidate: () => { calls.barcodeInvalidations += 1; } },
  finderSearchGuard: { invalidate: () => {} },
  clearCnfResults: () => {},
  dispatchFinderTextSearch: query => { calls.runFoodSearch.push(query); },
  clearLocalLabelMedia: eventType => { assert.equal(eventType, 'DISCARD'); calls.labelClears += 1; },
  clearLocalMealPhoto: () => { throw new Error('empty meal-photo state must not require clearing'); },
  setTimeout: (fn) => { fn(); return 0; },
};
vm.createContext(context);
const readySrc = html.split('function setPlatePhotoReady(ready) {', 2)[1].split('\n    }\n', 1)[0];
vm.runInContext(`function setPlatePhotoReady(ready) {${readySrc}\n    }`, context);
vm.runInContext(`function setFinderMode(mode, { preservePlateReview = false } = {}) {${fnSrc}\n    }`, context);

function activeTabs() {
  return Object.entries(elements)
    .filter(([id]) => id.startsWith('#finder-mode-'))
    .filter(([, el]) => el.classList.contains('active'))
    .map(([id]) => id);
}
function visiblePanels() {
  return ['#finder-search-mode', '#finder-scan-mode', '#finder-label-mode', '#finder-manual-mode']
    .filter(id => !elements[id].classList.contains('hidden'));
}

// --- Manual mode: the new third mode ---------------------------------------
context.setFinderMode('manual');
assert.deepEqual(activeTabs(), ['#finder-mode-manual'], 'exactly the manual tab must be active');
assert.equal(elements['#finder-mode-manual'].getAttribute('aria-selected'), 'true');
assert.equal(elements['#finder-mode-search'].getAttribute('aria-selected'), 'false');
assert.equal(elements['#finder-mode-scan'].getAttribute('aria-selected'), 'false');
assert.deepEqual(visiblePanels(), ['#finder-manual-mode'], 'only the manual panel may be visible');
assert.equal(calls.stopScanner, 1, 'switching to manual must stop any running scanner');
assert.equal(elements['#usda-fallback'].classList.contains('hidden'), true);
assert.equal(elements['#usda-fallback'].innerHTML, '', 'stale USDA fallback markup must not survive a mode switch');
assert.equal(calls.manualReview.options.custom, true);
assert.equal(calls.manualReview.options.meal, 'Breakfast');

// --- Search mode still works and reclaims sole visibility -------------------
context.setFinderMode('search');
assert.deepEqual(activeTabs(), ['#finder-mode-search']);
assert.deepEqual(visiblePanels(), ['#finder-search-mode']);
assert.deepEqual(calls.runFoodSearch, ['chicken']);
assert.equal(elements['#food-search-input'].focused, 1);

// --- Scan mode still works and hides both other modes ------------------------
context.setFinderMode('scan');
assert.deepEqual(activeTabs(), ['#finder-mode-scan']);
assert.deepEqual(visiblePanels(), ['#finder-scan-mode']);
assert.equal(calls.prepareScanMode, 1);

// --- Label mode is local-only and remains a distinct fourth mode ------------
context.setFinderMode('label');
assert.deepEqual(activeTabs(), ['#finder-mode-label']);
assert.deepEqual(visiblePanels(), ['#finder-label-mode']);
assert.equal(elements['#label-photo-input'].focused, 1);
context.setFinderMode('search');
assert.equal(calls.labelClears, 1, 'leaving Label mode must synchronously discard retained media and ownership');
assert.equal(calls.barcodeInvalidations, 5, 'every mode transition must invalidate a deferred barcode result');

elements['#plate-reference'].open = true;
context.setFinderMode('label');
assert.deepEqual(activeTabs(), ['#finder-mode-label']);
assert.deepEqual(visiblePanels(), ['#finder-label-mode']);
assert.equal(elements['#plate-photo-input'].focused, 1, 'Photo > Meal focuses its visible capture control');
const retained = {items:[{name:'Salmon',calories:320}],busy:false,sent:false};
context.plateMealReview = retained;
context.setFinderMode('search', {preservePlateReview:true});
assert.deepEqual(visiblePanels(), ['#finder-search-mode']);
assert.equal(context.plateMealReview, retained);
assert.equal(calls.rawPhotoCleared, true);
assert.equal(calls.photoInvalidated, true);
assert.equal(context.mealPhotoSelectionOwner, null);
assert.equal(elements['#plate-discard'].disabled, true);
assert.equal(elements['#plate-analyse'].disabled, true);
context.setFinderMode('label');
assert.equal(elements['#plate-meal-name'].focused, 1);
assert.equal(elements['#food-finder-modal'].classList.contains('photo-meal-review'), true);
console.log('nutrition finder Search/Scan/Label/Manual mode DOM harness passed');
