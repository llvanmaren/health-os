// Executable Astra Slice 2 exercise-picker lifecycle contract.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8');
const lifecycleStart = app.indexOf('function openExercisePicker(');
const lifecycleEnd = app.indexOf('\n    function exerciseBodyPart', lifecycleStart);
const listenersStart = app.indexOf("$('#open-workout-exercise-picker').addEventListener", lifecycleEnd);
const listenersEnd = app.indexOf("\n    $('#workout-keypad').addEventListener", listenersStart);
assert.ok(lifecycleStart >= 0 && lifecycleEnd > lifecycleStart && listenersStart > lifecycleEnd && listenersEnd > listenersStart);
const source = `${app.slice(lifecycleStart, lifecycleEnd)}\n${app.slice(listenersStart, listenersEnd)}`;

class ClassList {
  constructor(...names) { this.values = new Set(names); }
  add(...names) { names.forEach(name => this.values.add(name)); }
  remove(...names) { names.forEach(name => this.values.delete(name)); }
  contains(name) { return this.values.has(name); }
  toggle(name, force) {
    const enabled = force === undefined ? !this.values.has(name) : Boolean(force);
    if (enabled) this.values.add(name); else this.values.delete(name);
    return enabled;
  }
}
class Element {
  constructor(id, { hidden = false, disabled = false } = {}) {
    this.id = id;
    this.value = '';
    this.textContent = '';
    this.disabled = disabled;
    this.classList = new ClassList(...(hidden ? ['hidden'] : []));
    this.attrs = new Map();
    this.listeners = new Map();
    this.children = [];
    this.parentElement = null;
  }
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }
  dispatch(type, init = {}) {
    const event = {
      target: this,
      currentTarget: this,
      key: '',
      shiftKey: false,
      defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() {},
      ...init,
    };
    for (const handler of this.listeners.get(type) || []) handler(event);
    for (const handler of document.listeners.get(type) || []) handler(event);
    return event;
  }
  focus() { document.activeElement = this; }
  setAttribute(name, value = '') { this.attrs.set(name, String(value)); }
  removeAttribute(name) { this.attrs.delete(name); }
  hasAttribute(name) { return this.attrs.has(name); }
  getAttribute(name) { return this.attrs.get(name) ?? null; }
  getClientRects() { return this.classList.contains('hidden') ? [] : [{}]; }
  closest(selector) {
    if (selector === '.hidden') {
      for (let node = this; node; node = node.parentElement) if (node.classList?.contains('hidden')) return node;
    }
    if (selector === '[inert]') {
      for (let node = this; node; node = node.parentElement) if (node.hasAttribute?.('inert')) return node;
    }
    return null;
  }
  querySelectorAll() { return this.controls || []; }
  replaceChildren() { this.children = []; }
}

const ids = [
  'exercise-picker-modal', 'exercise-picker-title', 'confirm-exercise-picker',
  'exercise-picker-search', 'body-part-filter', 'category-filter', 'sort-exercises',
  'new-exercise-form', 'new-exercise-name', 'new-exercise-name-error',
  'exercise-picker-list', 'close-exercise-picker', 'show-new-exercise',
  'open-workout-exercise-picker', 'open-template-exercise-picker',
];
const elements = Object.fromEntries(ids.map(id => [id, new Element(id)]));
const modal = elements['exercise-picker-modal'];
modal.classList.add('hidden');
modal.setAttribute('tabindex', '-1');
const form = elements['new-exercise-form'];
form.classList.add('hidden');
const controls = [
  elements['close-exercise-picker'], elements['show-new-exercise'], elements['confirm-exercise-picker'],
  elements['exercise-picker-search'], elements['new-exercise-name'], elements['body-part-filter'],
  elements['category-filter'], elements['sort-exercises'],
];
controls.forEach(control => { control.parentElement = modal; });
modal.controls = controls;
const background = new Element('background');
const preInert = new Element('resume-owner');
preInert.setAttribute('inert', '');
const appCard = { children: [background, preInert, modal] };
const timers = [];
const document = {
  activeElement: null,
  listeners: new Map(),
  body: { classList: new ClassList(), contains() { return true; } },
  querySelector(selector) {
    if (selector.startsWith('#')) return elements[selector.slice(1)] || null;
    if (selector === '.tab-button[data-target="workouts-panel"]') return elements['workouts-tab'] || null;
    return null;
  },
  querySelectorAll() { return []; },
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  },
};
elements['workouts-tab'] = new Element('workouts-tab');
const $ = selector => document.querySelector(selector);
const dirty = new Set();
const context = {
  console, document, appCard, $,
  historicalWorkoutSavePending: () => false,
  setTimeout(callback) { timers.push(callback); return timers.length; },
  requestAnimationFrame(callback) { timers.push(callback); return timers.length; },
  exercisePickerMode: 'workout', selectedExerciseName: '', pickerBodyPart: 'Any Body Part',
  pickerCategory: 'Any Category', pickerSort: 'name', exerciseLibrary: [], templateBuilderExercises: [],
  bodyPartOptions: [], categoryOptions: [], authViewGeneration: 3, logoutPending: false,
  exercisePickerGeneration: 0, exercisePickerInertedElements: [],
  exercisePickerInvokers: { workout: null, template: null },
  exercisePickerDrafts: {
    workout: { name: '', visible: false },
    template: { name: '', visible: false },
  },
  dirtyForms: {
    note(id) { dirty.add(id); }, clear(id) { dirty.delete(id); }, isDirty(id) { return dirty.has(id); },
  },
  renderExercisePickerList() {}, addExercise() {}, addTemplateExercise() {},
  cyclePickerFilter() {}, togglePickerSort() {},
};
vm.createContext(context);
vm.runInContext(`${source}\nthis.__picker = { openExercisePicker, closeExercisePicker, confirmPickerExercise };`, context);
function flushTimers() { while (timers.length) timers.shift()(); }
function key(key, shiftKey = false) { return modal.dispatch('keydown', { key, shiftKey }); }
const failures = [];
function check(name, callback) {
  try { callback(); } catch (error) { failures.push(`${name}: ${error.message}`); }
}

check('Escape uses close lifecycle and restores workout invoker', () => {
  const opener = elements['open-workout-exercise-picker'];
  opener.focus();
  opener.dispatch('click');
  flushTimers();
  assert.equal(document.activeElement, elements['exercise-picker-search'], 'open must focus Search');
  key('Escape');
  assert.equal(modal.classList.contains('hidden'), true, 'Escape must close the live picker');
  assert.equal(document.activeElement, opener, 'Escape must restore the actual workout invoker');
});

check('Shift+Tab wraps through dynamic visible controls', () => {
  elements['open-workout-exercise-picker'].dispatch('click');
  flushTimers();
  form.classList.remove('hidden');
  elements['confirm-exercise-picker'].disabled = false;
  elements['close-exercise-picker'].focus();
  const event = key('Tab', true);
  assert.equal(event.defaultPrevented, true, 'Shift+Tab at the first control must be trapped');
  assert.equal(document.activeElement, elements['sort-exercises'], 'last visible enabled dynamic control must receive focus');
  context.__picker.closeExercisePicker();
});

check('background inert ownership preserves another workflow', () => {
  elements['open-workout-exercise-picker'].dispatch('click');
  assert.equal(background.hasAttribute('inert'), true, 'picker must inert app background and navigation');
  assert.equal(preInert.hasAttribute('inert'), true);
  context.__picker.closeExercisePicker();
  assert.equal(background.hasAttribute('inert'), false, 'picker must release only inert it owns');
  assert.equal(preInert.hasAttribute('inert'), true, 'pre-existing inert must survive picker close');
});

check('dirty custom name stays in context and never crosses modes', () => {
  elements['open-workout-exercise-picker'].dispatch('click');
  elements['new-exercise-name'].value = 'Paused row';
  elements['new-exercise-name'].dispatch('input');
  context.__picker.closeExercisePicker();
  elements['open-workout-exercise-picker'].dispatch('click');
  assert.equal(elements['new-exercise-name'].value, 'Paused row');
  context.__picker.closeExercisePicker();
  elements['open-template-exercise-picker'].dispatch('click');
  assert.equal(elements['new-exercise-name'].value, '', 'workout draft must not transfer to template mode');
});

check('delayed open focus is generation guarded', () => {
  context.__picker.closeExercisePicker({ restoreFocus: false });
  elements['open-workout-exercise-picker'].dispatch('click');
  context.__picker.closeExercisePicker();
  elements['workouts-tab'].focus();
  flushTimers();
  assert.equal(document.activeElement, elements['workouts-tab'], 'expired focus callback must not steal focus');
});

if (failures.length) {
  console.error(failures.join('\n'));
  process.exitCode = 1;
} else {
  assert.match(html, /<label for="new-exercise-name">Exercise name<\/label>/);
  console.log('Astra Slice 2 exercise picker lifecycle contract passed');
}
