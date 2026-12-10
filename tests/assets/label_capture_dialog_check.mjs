import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const numberOrNullBody = html.split('function numberOrNull(value) {', 2)[1].split(' }\n', 1)[0];
const submit = html.split('async function submitReview() {', 2)[1].split('\n    }\n\n    // >>> REPEAT_REVIEW', 1)[0];
const customValidation = html.split('function validateReviewCustomFood(food, { requireCalories = false } = {}) {', 2)[1].split('\n    }\n    function readLabelDraft', 1)[0];
assert.ok(submit.includes("/label-add"), 'label review must use dedicated label-add only');
assert.ok(submit.includes('labelOperationKey'), 'submission must retain its review operation key');
assert.ok(submit.includes('activeLabelReview'), 'async completion must verify review ownership');
assert.ok(submit.includes('setReviewSubmitting(true)'), 'both Add controls and review fields must lock');
assert.ok(submit.includes("clearLocalLabelMedia('ADD_SUCCEEDED')"), 'successful Add must clear local media');
assert.ok(submit.includes('closeFoodReview({ restoreFocus: true, force: true })'), 'successful Add must restore focus outside the hidden dialog');
assert.ok(!submit.includes("/log-food`)"), 'label branch must not fall through to log-food');
assert.ok(submit.includes('validateReviewCustomFood(food, { requireCalories: true })'), 'ordinary Manual Add must validate every custom numeric field before log-food');

const numericParseContext = {};
vm.createContext(numericParseContext);
vm.runInContext(`function numberOrNull(value) {${numberOrNullBody} }`, numericParseContext);
assert.equal(numericParseContext.numberOrNull('   '), null, 'whitespace-only shared text controls must remain unknown, never zero');
assert.equal(numericParseContext.numberOrNull('\t\n'), null, 'all whitespace-only numeric input must remain absent');
assert.equal(numericParseContext.numberOrNull(' 12.5 '), 12.5, 'ordinary decimal numbers with surrounding whitespace must remain valid');

const clearLifecycle = html.split("function clearLocalLabelMedia(eventType = 'DISCARD') {", 2)[1].split('\n    }', 1)[0];
assert.ok(clearLifecycle.includes('setReviewSubmitting(false)'), 'lifecycle invalidation must restore disabled review controls');
const openReview = html.split('function openReview(food, options = {}) {', 2)[1].split('\n    }\n    function setReviewSubmitting', 1)[0];
assert.ok(openReview.includes('setReviewSubmitting(false)'), 'opening any later review must restore controls');
assert.ok(openReview.includes('window.LabelCapture.labelEnergyHeading(') && openReview.includes('reviewFromLabel'), 'every review must reset its energy heading from current provenance');
assert.ok(openReview.includes('shouldClearLabelMediaForReview(') && openReview.includes("clearLocalLabelMedia('DISCARD')"), 'a non-label replacement must clear retained label media first');

const wiring = html.slice(html.indexOf("$('#close-food-finder').addEventListener"), html.indexOf('setDefaultDates();'));
for (const marker of [
  "$('#finder-mode-label').addEventListener",
  "$('#label-photo-input').addEventListener",
  "$('#label-discard').addEventListener",
  "$('#label-review-manually').addEventListener",
]) assert.ok(wiring.includes(marker), `missing label wiring: ${marker}`);
assert.ok(html.includes("window.addEventListener('pagehide', handleLabelPageHide)"));
assert.ok(html.includes("window.LabelCapture.labelPageLifecycleAction(") && html.includes("reviewFromLabel, $('#food-review-modal')"));
assert.ok(html.includes("clearLocalLabelMedia('LOGOUT')"));
const barcodeLookup = html.split('async function lookupBarcode(code) {', 2)[1].split('\n    }\n\n    // Live scanning', 1)[0];
assert.ok(barcodeLookup.includes('barcodeLookupGuard.begin()'));
assert.ok(barcodeLookup.includes('barcodeLookupGuard.isCurrent(owner)'));
assert.ok((barcodeLookup.match(/barcodeLookupGuard\.isCurrent\(owner\)/g) || []).length >= 4, 'every deferred fetch/body path must recheck ownership');
assert.ok(html.includes('barcodeLookupGuard.invalidate()'));
const closeFinder = html.split('function closeFoodFinder() {', 2)[1].split('\n    }\n    function setFinderMode', 1)[0];
assert.ok(closeFinder.includes('barcodeLookupGuard.invalidate()'), 'closing Finder must invalidate deferred barcode ownership');
assert.ok(openReview.includes('barcodeLookupGuard.invalidate()'), 'opening any review must invalidate deferred barcode ownership');
const showLogin = html.split("function showLogin(message = '') {", 2)[1].split('\n    }\n\n    function showApp', 1)[0];
assert.ok(showLogin.includes('barcodeLookupGuard.invalidate()'), 'auth invalidation must invalidate deferred barcode ownership');
const logoutHandler = html.split("$('#logout').addEventListener('click', async () => {", 2)[1].split('\n    });', 1)[0];
assert.ok(logoutHandler.includes('barcodeLookupGuard.invalidate()'), 'logout start must synchronously invalidate deferred barcode ownership');
const photoHandler = html.split('async function handleLabelPhotoSelected() {', 2)[1].split('\n    }\n    function discardLabelPhoto', 1)[0];
const beginPhotoSelection = html.split('function beginLabelPhotoSelection() {', 2)[1].split('\n    }\n    function clearStaleLabelPhotoInput', 1)[0];
assert.ok(beginPhotoSelection.includes("clearLocalLabelMedia('RETAKE')"), 'opening a replacement picker must invalidate pending media decode ownership');
assert.ok(beginPhotoSelection.indexOf("clearLocalLabelMedia('RETAKE')") < beginPhotoSelection.indexOf('labelPhotoSelectionGuard.begin('), 'media generation must invalidate before replacement picker ownership begins');
assert.ok((photoHandler.match(/labelPhotoSelectionGuard\.isCurrent/g) || []).length >= 2, 'picker ownership must be checked before and after decode');
assert.ok(photoHandler.indexOf('labelPhotoSelectionGuard.isCurrent') < photoHandler.indexOf('sanitizeSelected()'), 'late invalid picker result must be rejected before decode');
assert.equal(photoHandler.includes("clearLocalLabelMedia('DISCARD')"), false, 'stale outer handlers must not clear a newer shared preview');
assert.ok(photoHandler.includes('clearStaleLabelPhotoInput()'), 'stale native picker results must clear only the file input');
assert.ok(html.includes("$('#label-photo-input').addEventListener('click', beginLabelPhotoSelection)"), 'native picker opening must capture auth/view ownership');
assert.ok(showLogin.includes('labelPhotoSelectionGuard.invalidate()'), 'auth invalidation must reject late native picker results');
assert.ok(logoutHandler.includes('labelPhotoSelectionGuard.invalidate()'), 'logout start must reject late native picker results');
assert.ok(logoutHandler.includes("clearLocalLabelMedia('LOGOUT')"), 'logout must synchronously discard label media and Add ownership');
assert.ok(logoutHandler.indexOf("clearLocalLabelMedia('LOGOUT')") < logoutHandler.indexOf("await api('/api/auth/logout'"), 'logout cleanup must precede the network await');
assert.ok(logoutHandler.indexOf("$('#food-finder-modal').classList.add('hidden')") < logoutHandler.indexOf("await api('/api/auth/logout'"), 'logout must synchronously close Finder');
assert.ok(logoutHandler.indexOf("$('#food-review-modal').classList.add('hidden')") < logoutHandler.indexOf("await api('/api/auth/logout'"), 'logout must synchronously close Review');

let resolveOldDecode;
const ownerA = { id: 'A' };
const ownerB = { id: 'B' };
let currentOwner = ownerA;
let globalClears = 0;
const newerBlob = { marker: 'newer-preview' };
const raceContext = {
  labelPhotoSelectionOwner: ownerA,
  authViewGeneration: 1,
  labelFinderIsActive: () => true,
  labelPhotoSelectionGuard: { isCurrent: owner => owner === currentOwner },
  localLabelMedia: {
    sanitizedBlob: null,
    sanitizeSelected: () => new Promise(resolve => { resolveOldDecode = resolve; }),
  },
  clearLocalLabelMedia: () => { globalClears += 1; raceContext.localLabelMedia.sanitizedBlob = null; },
  clearStaleLabelPhotoInput: () => {},
  setLabelPhotoReady: () => {},
  setMessage: () => {},
};
vm.createContext(raceContext);
vm.runInContext(`async function handleLabelPhotoSelected() {${photoHandler}\n}`, raceContext);
const oldHandler = raceContext.handleLabelPhotoSelected();
await Promise.resolve();
currentOwner = ownerB;
raceContext.localLabelMedia.sanitizedBlob = newerBlob;
resolveOldDecode(true);
await oldHandler;
assert.equal(globalClears, 0, 'stale outer completion must not globally clear media');
assert.equal(raceContext.localLabelMedia.sanitizedBlob, newerBlob, 'stale outer completion must preserve newer preview');

const malformedManualContext = {
  Number,
  REVIEW_CUSTOM_MAP: [
    ['', 'calories_kcal'], ['', 'protein_g'], ['', 'carbs_g'], ['', 'fat_g'],
    ['', 'fiber_g'], ['', 'sugar_g'], ['', 'saturated_fat_g'], ['', 'sodium_mg'],
    ['', 'serving_quantity_g'],
  ],
  food: {
    calories_kcal: 200,
    protein_g: Number.NaN,
    carbs_g: 20,
    fat_g: 5,
    fiber_g: null,
    sugar_g: null,
    saturated_fat_g: null,
    sodium_mg: null,
    serving_quantity_g: 100,
  },
};
vm.createContext(malformedManualContext);
vm.runInContext(`function validateReviewCustomFood(food, { requireCalories = false } = {}) {${customValidation}\n    }`, malformedManualContext);
assert.match(
  malformedManualContext.validateReviewCustomFood(malformedManualContext.food, { requireCalories: true }),
  /finite, nonnegative/,
  'malformed non-empty Manual nutrient text must fail instead of becoming JSON null',
);
assert.match(
  malformedManualContext.validateReviewCustomFood({ ...malformedManualContext.food, protein_g: 10, calories_kcal: null }, { requireCalories: true }),
  /calories/i,
  'ordinary Manual Add must require valid calories',
);
assert.match(
  malformedManualContext.validateReviewCustomFood({ ...malformedManualContext.food, protein_g: 10, serving_quantity_g: 0 }, { requireCalories: true }),
  /greater than zero/,
  'present Manual serving grams must be positive',
);
assert.equal(
  malformedManualContext.validateReviewCustomFood({ ...malformedManualContext.food, protein_g: 10 }, { requireCalories: true }),
  '',
  'valid ordinary Manual numbers must remain accepted',
);

console.log('label submission route, locking, ownership, and lifecycle wiring checks passed');
