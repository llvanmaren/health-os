import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const styles = fs.readFileSync(new URL('../../app/static/styles.css', import.meta.url), 'utf8');
const block = 'function suggestedTargetLineHtml(target) {'
  + html.split('function suggestedTargetLineHtml(target) {', 2)[1].split('    function addExerciseGroup', 1)[0];

function slotElement() {
  return {
    innerHTML: '', attrs: {}, writes: 0,
    setAttribute(name, value) { this.attrs[name] = value; },
  };
}
function exerciseGroup(name) {
  const group = { dataset: { exercise: name }, slot: null };
  const head = { insertAdjacentElement(_where, slot) { group.slot = slot; } };
  group.querySelector = selector => selector === '.exercise-head' ? head
    : selector === '.suggested-next-slot' ? group.slot : null;
  return group;
}

const blocks = [exerciseGroup('Bench <script>')];
const workoutInputs = [{ value: '82.5' }, { value: '5' }];
const pending = [];
const context = {
  console,
  suggestedTargetsRequestId: 0,
  suggestedTargets: {},
  authViewGeneration: 0,
  workoutActive: true,
  Set,
  encodeURIComponent,
  Number,
  localDateYmd: () => '2026-07-23',
  formatDateOnlyLocal: value => value,
  localizeWorkoutWeightText: value => String(value || ''),
  escapeHtml: value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
  $: selector => selector === '#workout-date' ? { value: '2026-07-20' } : null,
  document: {
    createElement: () => slotElement(),
    querySelectorAll(selector) {
      if (selector === '.exercise-block') return blocks;
      if (selector === '.suggested-next-slot') return blocks.map(group => group.slot).filter(Boolean);
      if (selector === '.workout-number') return workoutInputs;
      return [];
    },
  },
  api: path => new Promise((resolve, reject) => pending.push({ path, resolve, reject })),
  showLogin() { context.authViewGeneration += 1; context.clearSuggestedTargets(); },
};
vm.createContext(context);
vm.runInContext(block, context);

// Sparse/unavailable history is quiet: a live region may exist but has no bordered card.
context.suggestedTargets = { 'bench <script>': { exercise: 'Bench <script>', available: false } };
context.renderSuggestedTargetInto(blocks[0]);
assert.equal(blocks[0].slot.innerHTML, '');
assert.equal(blocks[0].slot.attrs.role, 'status');
assert.equal(blocks[0].slot.attrs['aria-live'], 'polite');

// Available server text is escaped, compact, and has clear source provenance.
context.suggestedTargets = {
  'bench <script>': {
    exercise: 'Bench <script>', available: true, target_display: '<b>80 kg × 6</b>',
    rationale: '<img src=x>', source: { date: '2026-07-10' }, history_count: 2,
  },
};
context.renderSuggestedTargetInto(blocks[0]);
assert(blocks[0].slot.innerHTML.includes('&lt;b&gt;80 × 6&lt;/b&gt;'));
assert(blocks[0].slot.innerHTML.includes('&lt;img src=x&gt;'));
assert(!blocks[0].slot.innerHTML.includes('<img'));
assert(blocks[0].slot.innerHTML.includes('Based on your top set from 2026-07-10'));
assert(blocks[0].slot.innerHTML.includes('<details'));
assert(blocks[0].slot.innerHTML.includes('aria-hidden="true"'));
assert(blocks[0].slot.innerHTML.includes('aria-label="Suggested next:'));
const unchanged = blocks[0].slot.innerHTML;
blocks[0].slot.innerHTML = unchanged.replace('<details ', '<details open ');
context.renderSuggestedTargetInto(blocks[0]);
assert(blocks[0].slot.innerHTML.includes('<details open '));

// Fetch includes the active hidden workout date and never writes set inputs.
const beforeInputs = workoutInputs.map(input => input.value);
let request = context.refreshSuggestedTargets();
let call = pending.shift();
assert(call.path.includes('date=2026-07-20'));
call.resolve({ targets: [{ exercise: 'Bench <script>', available: true, target_display: '82.5 kg × 6', rationale: 'one rep', source: {}, history_count: 1 }] });
await request;
assert.deepEqual(workoutInputs.map(input => input.value), beforeInputs);

// Latest request wins when an older response resolves last.
const older = context.refreshSuggestedTargets();
const oldCall = pending.shift();
const newer = context.refreshSuggestedTargets();
const newCall = pending.shift();
newCall.resolve({ targets: [{ exercise: 'Bench <script>', available: true, target_display: 'NEW', rationale: '', source: {}, history_count: 1 }] });
await newer;
oldCall.resolve({ targets: [{ exercise: 'Bench <script>', available: true, target_display: 'OLD', rationale: '', source: {}, history_count: 1 }] });
await older;
assert(blocks[0].slot.innerHTML.includes('NEW'));
assert(!blocks[0].slot.innerHTML.includes('OLD'));

// Logout/auth generation invalidation clears and blocks an in-flight response.
request = context.refreshSuggestedTargets();
call = pending.shift();
context.authViewGeneration += 1;
context.clearSuggestedTargets();
assert.equal(blocks[0].slot.innerHTML, '');
call.resolve({ targets: [{ exercise: 'Bench <script>', available: true, target_display: 'PRIVATE', rationale: '', source: {}, history_count: 1 }] });
await request;
assert.equal(blocks[0].slot.innerHTML, '');

// Shipped behavior hooks: Start/template application, Resume, add exercise, and rename all refresh.
const restoreBlock = html.split('function restoreWorkoutDraft()', 2)[1].split('function workoutTemplateShapeFromSets', 1)[0];
const addBlock = html.split('function addExercise(name', 2)[1].split('function workoutSets', 1)[0];
const renameBlock = html.split('async function renameExerciseEverywhere', 2)[1].split('async function loadExerciseLibrary', 1)[0];
assert(/\$\('#start-workout'\)\.addEventListener[\s\S]*?applyWorkoutTemplate[\s\S]*?\$\('#resume-workout'\)\.addEventListener/.test(html));
assert(/function applyWorkoutTemplate[\s\S]*?refreshSuggestedTargets\(\);[\s\S]*?function syncTemplateEditorText/.test(html));
assert(restoreBlock.includes('refreshSuggestedTargets()'));
assert(addBlock.includes('refreshSuggestedTargets()'));
assert(renameBlock.indexOf('clearSuggestedTargets()') < renameBlock.indexOf("api('/api/exercises/rename'"));
assert(renameBlock.lastIndexOf('refreshSuggestedTargets()') > renameBlock.indexOf('updateExerciseNameInDom'));
assert(html.split("$('#logout').addEventListener", 2)[1].split("$('#body-form')", 1)[0].includes('clearSuggestedTargets()'));
assert(html.split('function showLogin', 2)[1].split('function showApp', 1)[0].includes('clearSuggestedTargets()'));

// The hint participates in the wrapping exercise header, with no empty slot box.
assert(styles.includes('.suggested-next-slot:empty { display: none; }'));
assert(styles.includes('flex-wrap: wrap'));
console.log('workout target DOM behavior checks passed');
