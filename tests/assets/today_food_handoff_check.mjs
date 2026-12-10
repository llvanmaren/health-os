import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

// Execute the shipped label and click handlers with a clock that rolls over
// while the page remains open; no health data or network is involved.
const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const index = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8');
function block(start) {
  const begin = source.indexOf(start);
  assert.ok(begin >= 0, `missing ${start}`);
  const end = source.indexOf('\n    }', begin);
  assert.ok(end >= 0);
  return source.slice(begin, end + 6);
}
const dates = ['localNoonFromYmd', 'friendlyDate'].map(name => block(`function ${name}(`)).join('\n');
const labels = block('function updateTodayActionLabels(');
const destination = block('function todayFoodDestination() {');
const finder = block("function openFoodFinder(mode = 'search', opener = null,");
const syncDraft = block('function syncMealDraft() {');
const removeDraft = block('function removeMealDraftItem(index) {');
const visibility = block('function handleAppVisibilityChange() {');
const handler = source.slice(source.indexOf("$('#today-log-food').addEventListener('click',"), source.indexOf("$('#today-start-workout').addEventListener('click',"));
const review = source.slice(source.indexOf("      $('#review-meal').value = options.meal ||"), source.indexOf("      setValue('#review-notes-input', '');", source.indexOf("      $('#review-meal').value = options.meal ||")));
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    textContent: '', value: '', classList: { add() {}, remove() {}, contains() { return false; } },
    scrollTop: 0, attributes: {}, setAttribute(name, value) { this.attributes[name] = value; },
    getAttribute(name) { return this.attributes[name]; }, querySelectorAll() { return []; }, focus() {},
    replaceChildren(...children) { this.textContent = children.map(n => typeof n === 'string' ? n : n.textContent).join(''); },
    addEventListener(type, fn) { this[type] = fn; },
  });
  return elements.get(id);
}
let date = '2026-09-24';
let meal = 'Dinner';
let writes = 0;
const calls = [];
const context = {
  $: element,
  localDateYmd: () => date,
  defaultMealForNow: () => meal,
  currentWorkoutDraftIsResumable: () => false,
  setValue(id, value) { element(id).value = value; calls.push([id, value]); },
  finderSearchGuard: { invalidate() {} }, clearCnfResults() {},
  foodCaptureFocus: { openFinder() {} },
  mealDraft: { items: [], submitted: false }, syncMealDraft() {}, setFoodCaptureActiveModal() {}, setFinderMode() {},
  api() { writes++; throw Error('Today click must not call API'); },
  logoutPending: false,
  document: { visibilityState: 'visible', createElement(tag) {
    assert.equal(tag, 'span');
    return { textContent: '', append(...children) {
      this.textContent += children.map(n => typeof n === 'string' ? n : n.textContent).join('');
    } };
  } },
  navigator: { onLine: true },
  dismissWorkoutKeypad() {}, loadReadiness() {}, refreshCoachNoteForVisibleToday() {},
  refreshTodayPlanForVisibleToday() {}, loadCurrentSplitAudit() {}, loadFourWeekTrainingProposal() {},
  // S19: the daily checklist is its own read inside the Today tab load.
  loadChecklist: () => Promise.resolve(),
  authViewGeneration: 1,
};
vm.createContext(context);
vm.runInContext(`${dates}\n${destination}\n${labels}\n${finder}\n${syncDraft}\n${removeDraft}\n${visibility}\n${handler}`, context);
function assertFoodDestination(verb, meal, date) {
  assert.equal(element('#today-food-target').textContent, `${verb} food`);
  const name = element('#today-log-food').getAttribute('aria-label');
  assert.equal(name, `Food, ${verb} food · ${meal} · ${date}`);
  assert.doesNotMatch(name, /\d{4}-\d{2}-\d{2}/);
  assert.equal(element('#today-food-draft').textContent, verb === 'Continue' ? `Draft: ${meal} · ${date}` : '');
}
assert.match(index, /id="today-food-status"/);
context.updateTodayActionLabels();
assertFoodDestination('Log', 'dinner', 'Thu 24 Sept');
// A sleeping tab crosses midnight and the meal boundary without reloading.
date = '2026-09-25'; meal = 'Breakfast';
context.handleAppVisibilityChange();
assertFoodDestination('Log', 'breakfast', 'Fri 25 Sept');
element('#today-log-food').click();
assert.equal(element('#nutrition-date').value, '2026-09-25');
assert.equal(element('#finder-meal').value, 'Breakfast');
assertFoodDestination('Log', 'breakfast', 'Fri 25 Sept');
// Execute the shipped review destination assignment, reached by a finder item.
// Both destination controls remain editable through the existing review UI.
context.options = { meal: element('#finder-meal').value };
context.mealDraft = { date: '', meal: '' };
context.today = '2026-09-24'; // page-load snapshot must not win
context.syncReviewCommitContext = () => {};
vm.runInContext(review, context);
assert.equal(element('#review-date').value, '2026-09-25');
assert.equal(element('#review-meal').value, 'Breakfast');
element('#review-date').value = '2026-09-26';
element('#review-meal').value = 'Lunch';
assert.equal(element('#review-date').value, '2026-09-26');
assert.equal(element('#review-meal').value, 'Lunch');
assert.equal(writes, 0);
// A queued list retains its custom destination when Today is reopened, even
// after the clock has changed. Queuing another food must not be misdirected.
context.mealDraft = { items: [{}], date: '2026-09-21', meal: 'Snacks', submitted: false };
context.syncMealDraft();
assertFoodDestination('Continue', 'snack', 'Mon 21 Sept');
element('#today-log-food').click();
assert.equal(element('#nutrition-date').value, '2026-09-21');
assert.equal(element('#finder-meal').value, 'Snacks');
assert.equal(writes, 0);
// Removing the final item must release the draft destination too. Otherwise
// the Today CTA says today while openReview silently chooses the old date.
context.invalidateMealDraftReview = () => {};
context.renderMealDraftItems = () => context.syncMealDraft();
context.removeMealDraftItem(0);
assert.equal(context.mealDraft.items.length, 0);
assert.equal(context.mealDraft.date, '');
assert.equal(context.mealDraft.meal, '');
assertFoodDestination('Log', 'breakfast', 'Fri 25 Sept');
element('#today-log-food').click();
assert.equal(element('#nutrition-date').value, '2026-09-25');
assert.equal(element('#finder-meal').value, 'Breakfast');
context.options = { meal: element('#finder-meal').value };
vm.runInContext(review, context);
assert.equal(element('#review-date').value, '2026-09-25');
assert.equal(element('#review-meal').value, 'Breakfast');
context.logoutPending = true;
element('#today-log-food').click();
assert.equal(calls.length, 3, 'stale auth cannot navigate or reset diary date');
console.log('Today food handoff: rollover, meal, finder and no write passed');
