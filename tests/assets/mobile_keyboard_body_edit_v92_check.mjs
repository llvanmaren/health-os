import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

function extractFunction(name) {
  const patterns = [`async function ${name}(`, `function ${name}(`];
  const start = patterns.map(pattern => source.indexOf(pattern)).find(index => index >= 0);
  assert.notEqual(start, undefined, `${name} must exist`);
  const brace = source.indexOf(') {', start) + 2;
  let depth = 0;
  let quote = null;
  let escaped = false;
  for (let index = brace; index < source.length; index += 1) {
    const char = source[index];
    if (escaped) { escaped = false; continue; }
    if (quote) {
      if (char === '\\') { escaped = true; continue; }
      if (char === quote) quote = null;
      continue;
    }
    // Comments are skipped before quotes are considered: an apostrophe in a
    // prose comment ("the owner's day") is not a string delimiter, and treating
    // it as one used to swallow the rest of the function and break extraction.
    if (char === '/' && source[index + 1] === '/') {
      const newline = source.indexOf('\n', index);
      assert.ok(newline >= 0, `unterminated line comment in ${name}`);
      index = newline;
      continue;
    }
    if (char === '/' && source[index + 1] === '*') {
      const end = source.indexOf('*/', index + 2);
      assert.ok(end >= 0, `unterminated block comment in ${name}`);
      index = end + 1;
      continue;
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue; }
    if (char === '{') depth += 1;
    if (char === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(start, index + 1);
    }
  }
  assert.fail(`could not extract ${name}`);
}

function classList() {
  const values = new Set();
  return {
    add: (...names) => names.forEach(name => values.add(name)),
    remove: (...names) => names.forEach(name => values.delete(name)),
    toggle(name, force) {
      const enabled = force === undefined ? !values.has(name) : Boolean(force);
      if (enabled) values.add(name);
      else values.delete(name);
      return enabled;
    },
    contains: name => values.has(name),
  };
}

// Software-keyboard detection must use visual viewport occlusion, not focus alone.
{
  const block = source.split('// >>> SOFTWARE_KEYBOARD_NAV', 2)[1]?.split('// <<< SOFTWARE_KEYBOARD_NAV', 1)[0];
  assert.ok(block, 'shipped SOFTWARE_KEYBOARD_NAV block must exist');
  const documentEvents = new Map();
  const windowEvents = new Map();
  const viewportEvents = new Map();
  const body = { classList: classList() };
  const oldPanel = { id: 'old-panel', classList: classList() };
  const nextPanel = { id: 'next-panel', classList: classList() };
  const input = {
    tagName: 'INPUT', type: 'number', disabled: false, readOnly: false,
    matches: selector => selector.includes('input'),
    closest: selector => selector === '.tab-panel.hidden' && oldPanel.classList.contains('hidden') ? oldPanel : null,
  };
  const button = { tagName: 'BUTTON', type: 'button', disabled: false, readOnly: false, closest: () => null };
  const visualViewport = {
    height: 800,
    width: 390,
    addEventListener: (name, callback) => viewportEvents.set(name, callback),
  };
  const document = {
    body,
    activeElement: null,
    addEventListener: (name, callback) => documentEvents.set(name, callback),
    querySelector: () => null,
    querySelectorAll: selector => selector === '.tab-panel' ? [oldPanel, nextPanel] : [],
  };
  const window = {
    innerHeight: 800,
    visualViewport,
    addEventListener: (name, callback) => windowEvents.set(name, callback),
  };
  const header = { '#page-title': {}, '#page-date': {} };
  const settleTimers = [];
  const context = { console, document, window, Promise, $: selector => header[selector],
    setTimeout: callback => { settleTimers.push(callback); return settleTimers.length; }, clearTimeout: () => {} };
  // Unrelated extracted legacy seam: real explorer integration has its own harness.
context.weightExplorer = { clear() {}, load() {} };
context.trendsExploration = { clear() {}, load() {} };
// Synthetic extraction dependency: tab persistence lives outside the extracted region.
context.rememberActiveTab = () => {};
vm.createContext(context);
  vm.runInContext(`${block}\nthis.syncKeyboard = syncSoftwareKeyboardNavigationState;`, context);

  assert.equal(body.classList.contains('software-keyboard-open'), false);
  document.activeElement = input;
  context.syncKeyboard();
  assert.equal(body.classList.contains('software-keyboard-open'), false, 'hardware-keyboard focus must retain navigation');

  visualViewport.height = 500;
  viewportEvents.get('resize')();
  assert.equal(body.classList.contains('software-keyboard-open'), true, 'software keyboard occlusion must hide navigation');

  visualViewport.height = 800;
  viewportEvents.get('resize')();
  assert.equal(body.classList.contains('software-keyboard-open'), false, 'viewport restoration must restore navigation even without blur');

  visualViewport.height = 500;
  document.activeElement = button;
  context.syncKeyboard();
  assert.equal(body.classList.contains('software-keyboard-open'), false, 'ordinary button focus must retain navigation');

  for (const control of [
    { tagName: 'INPUT', type: 'checkbox', disabled: false, readOnly: false, matches: selector => selector.includes('input'), closest: () => null },
    { tagName: 'INPUT', type: 'radio', disabled: false, readOnly: false, matches: selector => selector.includes('input'), closest: () => null },
    { tagName: 'INPUT', type: 'range', disabled: false, readOnly: false, matches: selector => selector.includes('input'), closest: () => null },
    { tagName: 'INPUT', type: 'file', disabled: false, readOnly: false, matches: selector => selector.includes('input'), closest: () => null },
    { tagName: 'INPUT', type: 'text', disabled: false, readOnly: true, matches: selector => selector.includes('input'), closest: () => null },
    { tagName: 'INPUT', type: 'text', disabled: true, readOnly: false, matches: selector => selector.includes('input'), closest: () => null },
    { tagName: 'SELECT', disabled: false, readOnly: false, matches: selector => selector.includes('select'), closest: () => null },
  ]) {
    document.activeElement = control;
    context.syncKeyboard();
    assert.equal(body.classList.contains('software-keyboard-open'), false, `${control.tagName}/${control.type || ''} must retain navigation`);
  }

  document.activeElement = input;
  context.syncKeyboard();
  assert.equal(body.classList.contains('software-keyboard-open'), true);
  // S48 (declared re-point): a tap on a sheet button blurs the field between
  // pointerdown and click, so focusout alone must not drop the keyboard
  // layout (the button would move out from under the finger). The keyboard
  // actually closing -- the visual viewport growing back -- clears it.
  document.activeElement = null;
  documentEvents.get('focusout')();
  assert.equal(body.classList.contains('software-keyboard-open'), true, 'focusout alone must hold the keyboard layout until the viewport changes');
  document.activeElement = button;
  documentEvents.get('focusin')({ type: 'focusin' });
  assert.equal(body.classList.contains('software-keyboard-open'), true, 'focus reaching a button under the open keyboard must hold the layout');
  assert.equal(typeof settleTimers.at(-1), 'function', 'a held layout must schedule a settle check');
  document.activeElement = input;
  documentEvents.get('focusin')({ type: 'focusin' });
  assert.equal(body.classList.contains('software-keyboard-open'), true, 'field to field keeps the keyboard layout');
  document.activeElement = null;
  documentEvents.get('focusout')();
  settleTimers.at(-1)();
  assert.equal(body.classList.contains('software-keyboard-open'), false, 'the settle check must clear a held layout with no field focused');
  document.activeElement = input;
  context.syncKeyboard();
  assert.equal(body.classList.contains('software-keyboard-open'), true);
  document.activeElement = null;
  documentEvents.get('focusout')();
  visualViewport.height = 800;
  viewportEvents.get('resize')({ type: 'resize' });
  assert.equal(body.classList.contains('software-keyboard-open'), false, 'the keyboard closing must clear keyboard navigation state');
  visualViewport.height = 500;

  document.activeElement = input;
  context.syncKeyboard();
  windowEvents.get('pagehide')();
  assert.equal(body.classList.contains('software-keyboard-open'), false, 'pagehide must clear keyboard navigation state');

  document.activeElement = input;
  context.syncKeyboard();
  assert.equal(body.classList.contains('software-keyboard-open'), true);
  // Include the shipped shared header and its local-date dependencies.
  vm.runInContext(source.split('// >>> TODAY_DATE_HELPERS')[1].split('// <<< TODAY_DATE_HELPERS')[0], context);
vm.runInContext(source.split('// >>> SETTINGS_VIEWS')[1].split('// <<< SETTINGS_VIEWS')[0], context);
  vm.runInContext(`${extractFunction('switchTab')}\nthis.runSwitchTab = switchTab;`, context);
  await context.runSwitchTab('next-panel');
  assert.equal(header['#page-title'].textContent, 'Today');
  assert.match(header['#page-date'].dateTime, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(oldPanel.classList.contains('hidden'), true, 'tab switch must hide the focused field panel');
  assert.equal(body.classList.contains('software-keyboard-open'), false, 'tab switch must restore navigation');

  visualViewport.width = 844;
  visualViewport.height = 390;
  context.syncKeyboard();
  assert.equal(body.classList.contains('software-keyboard-open'), false, 'orientation width changes must reset the baseline');
}

// The adjacent recent-metrics Edit action must populate and PUT the chosen record.
{
  const values = new Map();
  const element = selector => {
    if (!values.has(selector)) values.set(selector, { value: '', innerHTML: '', classList: { contains: () => false } });
    return values.get(selector);
  };
  const calls = { api: [], open: 0, message: [] };
  const record = {
    id: 42,
    date: '2026-09-09',
    weight_kg: 81.4,
    body_fat_pct: 13.2,
    waist_cm: 83,
    notes: 'Morning measurement',
    revision: 4,
  };
  const context = {
    console,
    latestHistory: { body_metrics: [record], nutrition_days: [], workouts: [] },
    bodyMetricFeedbackGeneration: 0, editingBodyMetricId: null, bodyMetricRevision: 0,
    bodyMetricOperation: null, bodyMetricOperationSequence: 0,
    csrfToken: 'synthetic-csrf', authViewGeneration: 1,
    localDateYmd: () => '2026-09-10',
    historyLists: { insertAdjacentHTML() {} },
    $: element,
    setValue: (selector, value) => { element(selector).value = value == null ? '' : String(value); },
    setNumberValue: (selector, value) => { element(selector).value = value == null ? '' : String(value); },
    numberOrNull: value => value === '' ? null : Number(value),
    textOrEmpty: value => String(value || '').trim(),
    dirtyForms: {
      note() {},
      clear() {},
      isDirty: () => false,
      revision: () => 7,
      clearIfUnchanged: () => true,
    },
    openBodyMetricEntry: () => { calls.open += 1; },
    setMessage: (...args) => calls.message.push(args),
    api: async (...args) => {
      calls.api.push(args);
      return { id: 42, revision: 5, duplicate: false, current_record: { state: 'present', body_metric: { id: 42, revision: 5 } } };
    },
    loadStatus: async () => {},
    loadHistory: async () => {},
    switchTab: async () => {},
    escapeHtml: value => String(value),
    crypto: { randomUUID: () => '12345678-1234-1234-1234-123456789abc' },
    AbortController, setTimeout, clearTimeout,
  };
  // Unrelated extracted legacy seam: real explorer integration has its own harness.
context.weightExplorer = { clear() {}, load() {} };
context.trendsExploration = { clear() {}, load() {} };
// Synthetic extraction dependency: tab persistence lives outside the extracted region.
context.rememberActiveTab = () => {};
vm.createContext(context);
  vm.runInContext([
    extractFunction('renderBodyMetricHistory'),
    extractFunction('localNoonFromYmd'),
    extractFunction('friendlyDate'),
    extractFunction('applyBodyToForm'),
    extractFunction('handleHistoryAction'),
    extractFunction('resetBodyMetricForm'),
    extractFunction('newBodyOperationKey'),
    extractFunction('bodyOperationRequest'),
    extractFunction('syncBodyOperationUi'),
    extractFunction('attemptBodyOperation'),
    extractFunction('submitBodyMetric'),
    'this.runRender = renderBodyMetricHistory;',
    'this.runHistoryAction = handleHistoryAction;',
    'this.runSubmit = submitBodyMetric;',
  ].join('\n'), context);

  context.runRender([record]);
  assert.match(element('#body-history').innerHTML, /data-action="edit-body" data-id="42"/);
  assert.match(element('#body-history').innerHTML, />Edit<\/button>/);

  await context.runHistoryAction({ target: { closest: () => ({ dataset: { action: 'edit-body', id: '42' } }) } });
  assert.equal(context.editingBodyMetricId, 42);
  assert.equal(element('#body-date').value, '2026-09-09');
  assert.equal(element('#weight-kg').value, '81.4');
  assert.equal(element('#body-fat-pct').value, '13.2');
  assert.equal(element('#waist-cm').value, '83');
  assert.equal(element('#body-notes').value, 'Morning measurement');
  assert.equal(calls.open, 1);
  assert.match(calls.message.at(-1)[1], /Editing body metric from Wed 9 Sept/);

  await context.runSubmit();
  assert.equal(context.editingBodyMetricId, null);
  assert.equal(element('#weight-kg').value, '');
  assert.equal(calls.message.at(-1)[1], 'Saved body metric.');
  assert.equal(calls.api[0][0], '/api/body-metrics/42');
  assert.equal(calls.api[0][1].method, 'PUT');
  assert.deepEqual(JSON.parse(calls.api[0][1].body), {
    date: '2026-09-09',
    weight_kg: 81.4,
    body_fat_pct: 13.2,
    waist_cm: 83,
    notes: 'Morning measurement',
    idempotency_key: 'body-12345678-1234-1234-1234-123456789abc',
    expected_revision: 4,
  });
}

console.log('Mobile keyboard and body-edit acceptance checks passed');
