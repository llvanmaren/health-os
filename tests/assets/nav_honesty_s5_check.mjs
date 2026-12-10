import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

// Exercises the real shipped switchTab() (S5 nav-honesty slice) against a
// fake DOM standing in for the five real tab buttons/panels, proving that
// aria-current always tracks the single visible panel — no hidden second
// "stay active" target survives from the old six-tab shell.
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const fnSrc = html.split('function switchTab(targetId) {', 2)[1].split('\n    }\n', 1)[0];

const PANEL_IDS = ['overview-panel', 'nutrition-panel', 'workouts-panel', 'trends-panel', 'settings-panel'];

class FakeClassList {
  constructor(hidden) { this.values = new Set(hidden ? ['tab-panel', 'hidden'] : ['tab-panel']); }
  add(v) { this.values.add(v); }
  remove(v) { this.values.delete(v); }
  toggle(v, on) { on ? this.values.add(v) : this.values.delete(v); }
  contains(v) { return this.values.has(v); }
}

function makePanel(id) {
  return { id, classList: new FakeClassList(id !== 'overview-panel') };
}
function makeButton(target, active) {
  const attrs = new Map();
  if (active) attrs.set('aria-current', 'page');
  return {
    dataset: { target },
    classList: new FakeClassList(!active),
    setAttribute(name, value) { attrs.set(name, value); },
    removeAttribute(name) { attrs.delete(name); },
    getAttribute(name) { return attrs.has(name) ? attrs.get(name) : null; },
  };
}

const panels = PANEL_IDS.map(makePanel);
const buttons = PANEL_IDS.map(id => makeButton(id, id === 'overview-panel'));

const noop = () => Promise.resolve();
const nodes = new Map();
const $ = selector => {
  if (!nodes.has(selector)) nodes.set(selector, {value: '', innerHTML: '', textContent: '', classList: new FakeClassList(false)});
  return nodes.get(selector);
};
const context = {
  updatePageHeader: id => { $('#page-title').textContent = id; },
  $, api: async () => ({foods: [], has_more: false}),
  document: {
    querySelectorAll(selector) {
      if (selector === '.tab-panel') return panels;
      if (selector === '.tab-button') return buttons;
      throw new Error(`unexpected selector ${selector}`);
    },
  },
  historyLists: { innerHTML: '' },
  escapeHtml: s => s,
  loadHistory: noop,
  maybePromptWorkoutResume: () => {},
  loadWorkoutTabData: noop,
  loadStatus: noop,
  loadNutritionDiary: noop,
  loadSavedMeals: noop,
  loadRecipes: noop,
  loadPantry: noop,
  beginNutritionInitialHydration: () => {},
  finishNutritionInitialHydration: () => {},
  nutritionInitialHydrationComplete: false,
  nutritionInitialHydrationRequestId: 0,
  logoutPending: false,
  loadGoals: noop,
  loadCoachingProfile: () => {},
  loadCurrentSplitAudit: () => {},
  loadFourWeekTrainingProposal: () => {},
  loadWeeklyReview: () => {},
  loadWeeklyEligibility: () => {},
  loadWeeklyRecommendation: () => {},
  updateTodayActionLabels: () => {},
  refreshCoachNoteForVisibleToday: () => {},
  refreshTodayPlanForVisibleToday: () => {},
  // S19: the daily checklist is its own read inside the Today and Settings loads.
  loadChecklist: noop,
  authViewGeneration: 1,
  workoutTabReadyPromise: null,
  setMessage: () => {},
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
const myFoodsSource = html.split('// >>> MY_FOODS')[1].split("    $('#my-foods-search-form').addEventListener")[0];
vm.runInContext(myFoodsSource, context);
context.document.querySelector = () => null;
vm.runInContext(html.split('// >>> SETTINGS_VIEWS')[1].split('// <<< SETTINGS_VIEWS')[0], context);
vm.runInContext(`function switchTab(targetId) {${fnSrc}\n    }`, context);

function activeTargets() {
  return buttons.filter(b => b.getAttribute('aria-current') === 'page').map(b => b.dataset.target);
}
function visiblePanels() {
  return panels.filter(p => !p.classList.contains('hidden')).map(p => p.id);
}

for (const target of PANEL_IDS) {
  context.switchTab(target);
  assert.deepEqual(visiblePanels(), [target], `only ${target} should be visible`);
  assert.deepEqual(activeTargets(), [target], `aria-current must point only at ${target}`);
}

// Settings must be reachable as a true peer, not a "visually stay on Today"
// illusion: switching to it must not leave Today's button marked current.
context.switchTab('settings-panel');
assert.deepEqual(activeTargets(), ['settings-panel']);
assert.equal(buttons.find(b => b.dataset.target === 'overview-panel').getAttribute('aria-current'), null);

console.log('nav-honesty S5 switchTab DOM harness passed');

assert.ok(trendsLifecycle.clears > 0, "shipped lifecycle clears the explicit Trends dependency");
