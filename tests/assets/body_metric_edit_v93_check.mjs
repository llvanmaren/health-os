import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8');
const primitives = fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8');
function extract(name) {
  const start = source.search(new RegExp(`(?:async )?function ${name}\\(`));
  assert.ok(start >= 0, `${name} must exist`);
  const brace = source.indexOf('{', source.indexOf(')', start));
  let depth = 0;
  for (let index = brace; index < source.length; index += 1) {
    if (source[index] === '{') depth += 1;
    if (source[index] === '}' && --depth === 0) return source.slice(start, index + 1);
  }
  throw new Error(`unterminated ${name}`);
}
function setup() {
  const elements = new Map();
  const calls = [];
  const $ = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      value: '', textContent: '', hidden: false, open: false,
      classList: { contains: () => true },
      focus() { context.focused = selector; },
    });
    return elements.get(selector);
  };
  const context = {
    console, window: {}, $, bodyMetricFeedbackGeneration: 0, editingBodyMetricId: null, bodyMetricRevision: 0,
    bodyMetricOperation: null, bodyMetricOperationSequence: 0, authViewGeneration: 1, csrfToken: 'synthetic-csrf', calls,
    localDateYmd: () => '2026-09-10',
    setValue: (s, v) => { $(s).value = v == null ? '' : String(v); },
    setNumberValue: (s, v) => { $(s).value = v == null ? '' : String(v); },
    setMessage: (s, v) => { $(s).textContent = v; },
    numberOrNull: v => v === '' ? null : Number(v), textOrEmpty: v => v.trim(),
    openBodyMetricEntry: () => { $('#body-metric-entry').open = true; $('#weight-kg').focus(); },
    api: async (...args) => { calls.push(args); return { id: 42, revision: 1 }; },
    loadStatus: async () => {}, loadHistory: async () => {},
    crypto: { randomUUID: () => '12345678-1234-1234-1234-123456789abc' }, AbortController, setTimeout, clearTimeout,
  };
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('    function localNoonFromYmd('), source.indexOf('    function updatePageHeader(')), context);
  vm.runInContext(primitives, context);
  vm.runInContext('this.dirtyForms = new window.HealthOSSharedPrimitives.DirtyFormTracker();', context);
  for (const name of ['applyBodyToForm', 'resetBodyMetricForm', 'newBodyOperationKey', 'bodyOperationRequest', 'syncBodyOperationUi', 'attemptBodyOperation', 'submitBodyMetric']) {
    vm.runInContext(extract(name), context);
  }
  return { context, $ };
}
const record = { id: 42, date: '2026-09-09', weight_kg: 81.4, body_fat_pct: 13.2, waist_cm: 83, notes: 'Synthetic fixture', revision: 0 };
function assertCreate(context, $) {
  assert.equal(context.editingBodyMetricId, null);
  assert.equal($('#body-date').value, '2026-09-10');
  for (const field of ['weight-kg', 'body-fat-pct', 'waist-cm', 'body-notes']) assert.equal($('#' + field).value, '');
  assert.equal($('#body-form-mode').textContent, '', 'create form omits redundant heading');
  assert.equal($('#body-save').textContent, 'Save body metric');
  assert.equal($('#body-cancel-edit').hidden, true);
  assert.equal($('#body-entry-shortcut').textContent, 'Log weight');
  assert.equal(context.dirtyForms.isDirty('body-form'), false);
}
{
  assert.match(html, /id="body-form-mode"/);
  assert.ok(html.indexOf('id="body-form-mode"') < html.indexOf('id="body-date"'));
  assert.match(html, /id="body-cancel-edit"[^>]*type="button"[^>]*hidden/);
  const { context, $ } = setup();
  context.resetBodyMetricForm();
  assertCreate(context, $);
  context.applyBodyToForm(record);
  assert.equal(context.editingBodyMetricId, 42);
  assert.equal($('#body-form-mode').textContent, 'Editing body metric from Wed 9 Sept');
  assert.equal($('#body-save').textContent, 'Save changes');
  assert.equal($('#body-cancel-edit').hidden, false);
  assert.equal($('#body-entry-shortcut').textContent, 'Continue editing body metric');
  $('#body-date').value = '2026-09-08';
  context.dirtyForms.note('body-form');
  assert.match($('#body-form-mode').textContent, /Wed 9 Sept/, 'mode identifies the chosen record, not a changed date field');
  $('#body-message').textContent = 'Stale error';
  const listener = source.match(/\$\('#body-cancel-edit'\)\.addEventListener\('click', ([^;]+);/);
  assert.ok(listener, 'cancel must be wired');
  vm.runInContext(`(${listener[1].slice(0, -1)})()`, context);
  assertCreate(context, $);
  assert.equal($('#body-message').textContent, '');
  assert.equal(context.focused, '#weight-kg');
  assert.equal($('#body-metric-entry').open, true);
  assert.equal(context.calls.length, 0, 'cancel must send no request');
}
// Server acknowledgment owns only the submitted revision, for both POST and PUT.
for (const editing of [false, true]) {
  const { context, $ } = setup();
  context.resetBodyMetricForm();
  if (editing) context.applyBodyToForm(record);
  else { $('#weight-kg').value = '82'; context.dirtyForms.note('body-form'); }
  await context.submitBodyMetric();
  assert.equal(context.calls[0][0], editing ? '/api/body-metrics/42' : '/api/body-metrics');
  assert.equal(context.calls[0][1].method, editing ? 'PUT' : 'POST');
  assertCreate(context, $);
  assert.equal($('#body-message').textContent, 'Saved body metric.');
}
for (const editing of [false, true]) {
  for (const field of ['body-date', 'weight-kg', 'body-fat-pct', 'waist-cm', 'body-notes']) {
    const { context, $ } = setup();
    context.resetBodyMetricForm();
    if (editing) context.applyBodyToForm(record);
    let resolve;
    context.api = () => new Promise(done => { resolve = done; });
    const pending = context.submitBodyMetric();
    $('#' + field).value = field === 'body-date' ? '2026-09-08' : '17';
    context.dirtyForms.note('body-form');
    resolve({});
    await pending;
    assert.equal($('#' + field).value, field === 'body-date' ? '2026-09-08' : '17');
    assert.equal(context.editingBodyMetricId, editing ? 42 : null);
    assert.equal(context.dirtyForms.isDirty('body-form'), true);
    assert.match($('#body-message').textContent, /Newer edits remain unsaved/);
    assert.equal($('#body-save').textContent, editing ? 'Save changes' : 'Save body metric');
  }
}
{
  const { context, $ } = setup();
  context.applyBodyToForm(record);
  context.api = async () => { throw new Error('Check your connection and retry.'); };
  await context.submitBodyMetric();
  assert.equal(context.editingBodyMetricId, 42);
  assert.equal($('#body-date').value, record.date);
  assert.equal($('#weight-kg').value, String(record.weight_kg));
  assert.equal($('#body-fat-pct').value, String(record.body_fat_pct));
  assert.equal($('#waist-cm').value, String(record.waist_cm));
  assert.equal($('#body-notes').value, record.notes);
  assert.equal($('#body-save').textContent, 'Save changes');
  assert.equal($('#body-cancel-edit').hidden, false);
  assert.equal(context.dirtyForms.isDirty('body-form'), true);
  assert.equal($('#body-message').textContent, 'Save result not confirmed. This retry is available only until reload; Retry save uses the same operation.');
}
{
  const { context, $ } = setup();
  context.applyBodyToForm(record);
  vm.runInContext(extract('planActionLogReweigh'), context);
  context.planActionLogReweigh();
  assertCreate(context, $);
  assert.equal($('#body-message').textContent, '');
  assert.equal(context.focused, '#weight-kg');
  assert.equal($('#body-metric-entry').open, true);
  assert.equal(context.calls.length, 0);
  assert.match(extract('planActionLogReweigh'), /resetBodyMetricForm\(\)/);
}
// Teardown/expiry must not put private error text back after the UI was cleared.
{
  const { context, $ } = setup();
  context.applyBodyToForm(record);
  context.api = async () => {
    context.resetBodyMetricForm({ open: false });
    throw Object.assign(new Error('Expired record context'), { staleSession: true });
  };
  await context.submitBodyMetric();
  assert.equal($('#body-message').textContent, '');
}
// Explicit cancel invalidates a pending save, including its eventual status text.
for (const fail of [false, true]) {
  const { context, $ } = setup();
  context.applyBodyToForm(record);
  let resolve, reject;
  context.api = () => new Promise((ok, bad) => { resolve = ok; reject = bad; });
  const pending = context.submitBodyMetric();
  context.resetBodyMetricForm();
  if (fail) reject(new Error('Old save failed')); else resolve({});
  await pending;
  assertCreate(context, $);
  assert.equal($('#body-message').textContent, '');
}
{
  const { context, $ } = setup();
  context.applyBodyToForm(record);
  let reject;
  context.api = () => new Promise((_, bad) => { reject = bad; });
  const pending = context.submitBodyMetric();
  $('#body-notes').value = 'Newer synthetic draft';
  context.dirtyForms.note('body-form');
  reject(new Error('Check your connection and retry.'));
  await pending;
  assert.equal(context.editingBodyMetricId, 42);
  assert.equal($('#body-notes').value, 'Newer synthetic draft');
  assert.match($('#body-message').textContent, /Save result not confirmed/);
}
// Acknowledged writes stay saved when a later refresh fails. Exercise both
// refresh sites with exactly one POST and one PUT, preserving the same target.
const refreshMessages = [];
for (const editing of [false, true]) {
  const { context, $ } = setup();
  context.resetBodyMetricForm();
  if (editing) context.applyBodyToForm(record);
  else { $('#weight-kg').value = '82'; context.dirtyForms.note('body-form'); }
  let acknowledge, rejectRefresh, refreshStarted;
  const started = new Promise(resolve => { refreshStarted = resolve; });
  context.api = (...args) => {
    context.calls.push(args);
    return new Promise(resolve => { acknowledge = resolve; });
  };
  $('#trends-panel').classList.contains = () => false;
  context[editing ? 'loadHistory' : 'loadStatus'] = () => {
    refreshStarted();
    return new Promise((_, reject) => { rejectRefresh = reject; });
  };
  const pending = context.submitBodyMetric();
  // Keep the PUT target owned by a newer revision across acknowledgment.
  $('#body-notes').value = 'Draft before acknowledgment';
  context.dirtyForms.note('body-form');
  acknowledge({});
  await started;
  assert.match($('#body-message').textContent, /^Saved submitted body metric/);
  const draft = {
    'body-date': '2026-09-08', 'weight-kg': '83', 'body-fat-pct': '14',
    'waist-cm': '84', 'body-notes': 'Newer draft during refresh',
  };
  for (const [field, value] of Object.entries(draft)) $('#' + field).value = value;
  context.dirtyForms.note('body-form');
  const revision = context.dirtyForms.revision('body-form');
  rejectRefresh(new Error('Refresh unavailable.'));
  await pending;
  assert.equal(context.calls.length, 1);
  assert.equal(context.calls[0][0], editing ? '/api/body-metrics/42' : '/api/body-metrics');
  assert.equal(context.calls[0][1].method, editing ? 'PUT' : 'POST');
  for (const [field, value] of Object.entries(draft)) assert.equal($('#' + field).value, value);
  assert.equal(context.dirtyForms.revision('body-form'), revision);
  assert.equal(context.dirtyForms.isDirty('body-form'), true);
  assert.equal(context.editingBodyMetricId, editing ? 42 : null);
  assert.equal($('#body-save').textContent, editing ? 'Save changes' : 'Save body metric');
  refreshMessages.push(`${editing ? 'PUT' : 'POST'}: ${$('#body-message').textContent}`);
}
assert.deepEqual(refreshMessages.filter(message => message.includes('was not saved')), [],
  'Acknowledged POST/PUT must never be reported as unsaved after refresh rejection');
for (const message of refreshMessages) {
  assert.match(message, /Saved submitted body metric/);
  assert.match(message, /Newer edits remain unsaved/);
  assert.match(message, /refresh.*Try refreshing again/i);
}
// Refresh feedback also respects the post-acknowledgment reset, cancel,
// target switch and stale-session boundaries.
for (const action of ['clean', 'new-draft', 'cancel', 'switch-target', 'stale-session']) {
  const { context, $ } = setup();
  context.applyBodyToForm(record);
  let rejectRefresh, refreshStarted;
  const started = new Promise(resolve => { refreshStarted = resolve; });
  context.loadStatus = () => {
    refreshStarted();
    return new Promise((_, reject) => { rejectRefresh = reject; });
  };
  const pending = context.submitBodyMetric();
  await started;
  assertCreate(context, $);
  if (action === 'new-draft') {
    $('#body-notes').value = 'New create draft';
    context.dirtyForms.note('body-form');
  } else if (action === 'cancel' || action === 'stale-session') {
    context.resetBodyMetricForm();
  } else if (action === 'switch-target') {
    context.applyBodyToForm({ ...record, id: 43 });
  }
  const message = $('#body-message').textContent;
  const revision = context.dirtyForms.revision('body-form');
  rejectRefresh(Object.assign(new Error('Refresh unavailable.'), { staleSession: action === 'stale-session' }));
  await pending;
  assert.equal(context.calls.length, 1);
  assert.equal(context.dirtyForms.revision('body-form'), revision);
  if (action === 'clean' || action === 'new-draft') {
    assert.match($('#body-message').textContent, /Saved submitted body metric.*Try refreshing again/);
    if (action === 'new-draft') {
      assert.equal($('#body-notes').value, 'New create draft');
      assert.equal(context.dirtyForms.isDirty('body-form'), true);
      assert.equal(context.editingBodyMetricId, null);
      assert.match($('#body-message').textContent, /Newer edits remain unsaved/);
    } else assertCreate(context, $);
  } else {
    assert.equal($('#body-message').textContent, message);
    if (action === 'switch-target') assert.equal(context.editingBodyMetricId, 43);
    else assertCreate(context, $);
  }
}
// A newer submit owns feedback even when the older acknowledged save is still
// refreshing the same target. Both refresh sites must preserve the newer error.
for (const refreshSite of ['loadStatus', 'loadHistory']) {
  const { context, $ } = setup();
  context.applyBodyToForm(record);
  const writes = [];
  context.api = (...args) => {
    context.calls.push(args);
    return new Promise((resolve, reject) => writes.push({ resolve, reject }));
  };
  let rejectRefresh, refreshStarted;
  const started = new Promise(resolve => { refreshStarted = resolve; });
  $('#trends-panel').classList.contains = () => false;
  context[refreshSite] = () => {
    refreshStarted();
    return new Promise((_, reject) => { rejectRefresh = reject; });
  };
  const older = context.submitBodyMetric();
  $('#body-notes').value = 'Draft before acknowledgment';
  context.dirtyForms.note('body-form');
  writes[0].resolve({});
  await started;
  assert.match($('#body-message').textContent, /^Saved submitted body metric/);
  $('#body-notes').value = 'Newer submitted draft';
  context.dirtyForms.note('body-form');
  $('#body-notes').focus();
  const revision = context.dirtyForms.revision('body-form');
  const newer = context.submitBodyMetric();
  writes[1].reject(new Error('Newer save failed'));
  await newer;
  assert.equal($('#body-message').textContent, 'Save result not confirmed. This retry is available only until reload; Retry save uses the same operation.');
  rejectRefresh(new Error('Older refresh failed'));
  await older;
  assert.deepEqual(context.calls.map(([path, options]) => [path, options.method]), [
    ['/api/body-metrics/42', 'PUT'], ['/api/body-metrics/42', 'PUT'],
  ], 'exactly two same-target PUTs must occur');
  assert.deepEqual(context.calls.map(([, options]) => JSON.parse(options.body).notes),
    [record.notes, 'Newer submitted draft']);
  assert.equal($('#body-notes').value, 'Newer submitted draft');
  assert.equal(context.editingBodyMetricId, 42);
  assert.equal(context.dirtyForms.revision('body-form'), revision);
  assert.equal(context.dirtyForms.isDirty('body-form'), true);
  assert.equal(context.focused, '#body-notes');
  assert.equal($('#body-message').textContent, 'Save result not confirmed. This retry is available only until reload; Retry save uses the same operation.',
    `${refreshSite}: older acknowledged refresh must not overwrite newer PUT failure (2 PUTs verified)`);
}
// Synchronous repeat activation is single-flight. It sends no second mutation,
// while the owned completion still preserves any newer draft and feedback.
for (const editing of [false, true]) {
  for (const changedRevision of [false, true]) {
    for (const olderFails of [false, true]) {
      const { context, $ } = setup();
      context.resetBodyMetricForm();
      if (editing) context.applyBodyToForm(record);
      else { $('#weight-kg').value = '82'; context.dirtyForms.note('body-form'); }
      let resolve, reject;
      context.api = (...args) => {
        context.calls.push(args);
        return new Promise((ok, bad) => { resolve = ok; reject = bad; });
      };
      const owned = context.submitBodyMetric();
      if (changedRevision) {
        $('#body-notes').value = 'Newer submitted draft';
        context.dirtyForms.note('body-form');
      }
      const notes = $('#body-notes').value;
      $('#body-notes').focus();
      await context.submitBodyMetric();
      assert.equal(context.calls.length, 1, 'repeat activation must not send while an operation is owned');
      if (olderFails) reject(new Error('Owned save failed')); else resolve({});
      await owned;
      const mutation = [editing ? '/api/body-metrics/42' : '/api/body-metrics', editing ? 'PUT' : 'POST'];
      assert.deepEqual(context.calls.map(([path, options]) => [path, options.method]), [mutation]);
      if (olderFails) {
        assert.match($('#body-message').textContent, /Save result not confirmed/);
        assert.equal($('#body-notes').value, notes);
        assert.equal(context.editingBodyMetricId, editing ? 42 : null);
        assert.equal(context.dirtyForms.isDirty('body-form'), true);
      } else if (changedRevision) {
        assert.match($('#body-message').textContent, /Newer edits remain unsaved/);
        assert.equal($('#body-notes').value, notes);
        assert.equal(context.editingBodyMetricId, editing ? 42 : null);
        assert.equal(context.dirtyForms.isDirty('body-form'), true);
      } else {
        assertCreate(context, $);
      }
      assert.equal(context.focused, '#body-notes');
    }
  }
}
// Cancelling or selecting a record starts a new feedback context even if the
// user returns to the very same target before an old mutation settles.
for (const cancel of [false, true]) {
  for (const fails of [false, true]) {
    const { context, $ } = setup();
    context.applyBodyToForm(record);
    let resolve, reject;
    context.api = (...args) => {
      context.calls.push(args);
      return new Promise((ok, bad) => { resolve = ok; reject = bad; });
    };
    const older = context.submitBodyMetric();
    if (cancel) context.resetBodyMetricForm();
    context.applyBodyToForm(record);
    const message = $('#body-message').textContent;
    const revision = context.dirtyForms.revision('body-form');
    if (fails) reject(new Error('Discarded save failed')); else resolve({});
    await older;
    assert.equal(context.calls.length, 1);
    assert.equal($('#body-message').textContent, message);
    assert.equal(context.editingBodyMetricId, 42);
    assert.equal(context.dirtyForms.revision('body-form'), revision);
    assert.equal(context.dirtyForms.isDirty('body-form'), true);
  }
}
console.log('Body metric v93 checks passed');
