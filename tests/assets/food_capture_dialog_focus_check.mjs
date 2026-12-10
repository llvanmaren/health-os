import fs from 'node:fs';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const marker = html.match(/\/\/ >>> FOOD_CAPTURE_DIALOG_A11Y([\s\S]*?)\/\/ <<< FOOD_CAPTURE_DIALOG_A11Y/);
assert.ok(marker, 'FOOD_CAPTURE_DIALOG_A11Y marker block must exist');

class Attrs {
  constructor({ inert = false } = {}) { this.values = new Set(inert ? ['inert'] : []); }
  hasAttribute(name) { return this.values.has(name); }
  setAttribute(name) { this.values.add(name); }
  removeAttribute(name) { this.values.delete(name); }
}
function control(name) {
  return {
    name,
    focusCount: 0,
    closest: () => null,
    getClientRects: () => [{}],
    focus() { this.focusCount += 1; document.activeElement = this; },
  };
}
function modal(name, controls) {
  const el = new Attrs();
  el.name = name;
  el.controls = controls;
  el.classList = { contains: () => false };
  el.querySelectorAll = () => controls;
  return el;
}

const bodyClasses = new Set();
const document = {
  activeElement: null,
  body: { classList: {
    add: name => bodyClasses.add(name),
    remove: name => bodyClasses.delete(name),
    contains: name => bodyClasses.has(name),
  } },
};
const firstFinder = control('finder-first');
const lastFinder = control('finder-last');
const firstReview = control('review-first');
const lastReview = control('review-last');
const background = new Attrs();
const alreadyInert = new Attrs({ inert: true });
const finder = modal('finder', [firstFinder, lastFinder]);
const review = modal('review', [firstReview, lastReview]);
const appCard = { children: [background, alreadyInert, finder, review] };
const elements = {
  '#food-finder-modal': finder,
  '#food-review-modal': review,
};
const $ = selector => elements[selector];

// The generated function evaluates only the repository's own checked-in marker
// block, never user/network data; this matches the project's existing DOM harness pattern.
const helpers = new Function('appCard', '$', 'document', `${marker[1]}
return { setFoodCaptureActiveModal, clearFoodCaptureBackgroundInert, trapFoodCaptureFocus };`)(appCard, $, document);

helpers.setFoodCaptureActiveModal(finder);
assert.equal(bodyClasses.has('food-capture-open'), true, 'opening capture must lock background scrolling');
assert.equal(background.hasAttribute('inert'), true, 'opening Finder must inert the private background');
assert.equal(review.hasAttribute('inert'), true, 'inactive Review must be inert');
assert.equal(finder.hasAttribute('inert'), false, 'active Finder must remain interactive');
assert.equal(alreadyInert.hasAttribute('inert'), true, 'pre-existing inert state must be preserved');

let prevented = 0;
document.activeElement = firstFinder;
helpers.trapFoodCaptureFocus({ key: 'Tab', shiftKey: true, preventDefault: () => { prevented += 1; } }, finder);
assert.equal(lastFinder.focusCount, 1, 'Shift+Tab from first Finder control must wrap to last');
assert.equal(prevented, 1);

document.activeElement = lastFinder;
helpers.trapFoodCaptureFocus({ key: 'Tab', shiftKey: false, preventDefault: () => { prevented += 1; } }, finder);
assert.equal(firstFinder.focusCount, 1, 'Tab from last Finder control must wrap to first');
assert.equal(prevented, 2);

helpers.setFoodCaptureActiveModal(review);
assert.equal(finder.hasAttribute('inert'), true, 'Finder must become inert during Finder→Review transfer');
assert.equal(review.hasAttribute('inert'), false, 'Review must become the only interactive app child');
assert.equal(background.hasAttribute('inert'), true, 'background must stay inert through the transfer');

document.activeElement = firstReview;
helpers.trapFoodCaptureFocus({ key: 'Tab', shiftKey: true, preventDefault: () => { prevented += 1; } }, review);
assert.equal(lastReview.focusCount, 1, 'Shift+Tab from first Review control must wrap to last');

helpers.clearFoodCaptureBackgroundInert();
assert.equal(bodyClasses.has('food-capture-open'), false, 'closing capture must release background scrolling');
assert.equal(background.hasAttribute('inert'), false, 'closing capture must release background inertness');
assert.equal(finder.hasAttribute('inert'), false, 'closing capture must release Finder inertness');
assert.equal(review.hasAttribute('inert'), false, 'closing capture must release Review inertness');
assert.equal(alreadyInert.hasAttribute('inert'), true, 'closing capture must not remove pre-existing inertness');

console.log('food capture dialogs: inert transfer and focus wrapping passed');
