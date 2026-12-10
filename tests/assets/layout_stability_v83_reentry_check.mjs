// Executable race contract for first Nutrition hydration (issue #196).
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const fnSrc = app.split('function switchTab(targetId) {', 2)[1].split('\n    }\n', 1)[0];

class FakeClassList {
  constructor(hidden = false) { this.values = new Set(hidden ? ['hidden'] : []); }
  add(value) { this.values.add(value); }
  remove(value) { this.values.delete(value); }
  toggle(value, on) { on ? this.values.add(value) : this.values.delete(value); }
}
const panels = ['overview-panel', 'nutrition-panel', 'workouts-panel', 'trends-panel', 'settings-panel']
  .map(id => ({ id, classList: new FakeClassList(id !== 'overview-panel') }));
const buttons = panels.map(panel => ({
  dataset: { target: panel.id },
  classList: new FakeClassList(),
  setAttribute() {}, removeAttribute() {},
}));

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}
const batches = [0, 1].map(() => Array.from({ length: 5 }, deferred));
let activeBatch = 0;
let loadIndex = 0;
const nextLoad = () => batches[activeBatch][loadIndex++].promise;
let finishCount = 0;
const header = { '#page-title': {}, '#page-date': {} };
const context = {
  $: selector => header[selector],
  document: { querySelectorAll: selector => selector === '.tab-panel' ? panels : buttons },
  nutritionInitialHydrationComplete: false,
  nutritionInitialHydrationRequestId: 0,
  authViewGeneration: 7,
  logoutPending: false,
  beginNutritionInitialHydration() {},
  finishNutritionInitialHydration() { finishCount += 1; },
  loadStatus: nextLoad,
  loadNutritionDiary: nextLoad,
  loadSavedMeals: nextLoad,
  loadRecipes: nextLoad,
  loadPantry: nextLoad,
  loadHistory() {}, maybePromptWorkoutResume() {}, loadWorkoutTabData() {},
  workoutTabReadyPromise: null, historyLists: { innerHTML: '' }, escapeHtml: value => value,
  loadGoals() {}, loadCoachingProfile() {}, loadCurrentSplitAudit() {},
  loadFourWeekTrainingProposal() {}, loadWeeklyReview() {}, loadWeeklyEligibility() {},
  loadWeeklyRecommendation() {}, updateTodayActionLabels() {}, refreshCoachNoteForVisibleToday() {},
  refreshTodayPlanForVisibleToday() {}, setMessage() {}, renderTabState() {},
  // S19: the daily checklist is its own read inside the Today tab load.
  loadChecklist: () => Promise.resolve(),
  console,
};
// Unrelated extracted legacy seam: real explorer integration has its own harness.
context.weightExplorer = { clear() {}, load() {} };
// Explicit synthetic extraction dependency, not a native API response.
const trendsLifecycle = { loads: 0, clears: 0 };
context.trendsExploration = { load() { trendsLifecycle.loads++; }, clear() { trendsLifecycle.clears++; } };
// Synthetic extraction dependency: tab persistence lives outside the extracted region.
context.rememberActiveTab = () => {};
vm.createContext(context);
// The shared header is an intentional switchTab dependency in S1.
vm.runInContext(app.split('// >>> TODAY_DATE_HELPERS')[1].split('// <<< TODAY_DATE_HELPERS')[0], context);
context.document.querySelector = () => null;
vm.runInContext(app.split('// >>> SETTINGS_VIEWS')[1].split('// <<< SETTINGS_VIEWS')[0], context);
vm.runInContext(`function switchTab(targetId) {${fnSrc}\n    }`, context);

context.switchTab('nutrition-panel');
assert.equal(header['#page-title'].textContent, 'Nutrition');
assert.match(header['#page-date'].dateTime, /^\d{4}-\d{2}-\d{2}$/);
context.switchTab('overview-panel');
assert.equal(header['#page-title'].textContent, 'Today');
activeBatch = 1;
loadIndex = 0;
context.switchTab('nutrition-panel');

batches[0].forEach(item => item.resolve());
await new Promise(setImmediate);
assert.equal(finishCount, 0, 'superseded hydration must not reveal Nutrition');
assert.equal(context.nutritionInitialHydrationComplete, false);

batches[1].forEach(item => item.resolve());
await new Promise(setImmediate);
assert.equal(finishCount, 1, 'latest hydration should reveal Nutrition exactly once');
assert.equal(context.nutritionInitialHydrationComplete, true);
console.log('PWA v83 Nutrition hydration re-entry race contract passed');

assert.ok(trendsLifecycle.clears > 0, "shipped lifecycle clears the explicit Trends dependency");
