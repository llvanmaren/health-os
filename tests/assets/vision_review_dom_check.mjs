// Executable shell contract for the confirmed-photo OpenAI vision flow (#143).
//
// The two things this must prove are negative: no code path reaches an analyze
// endpoint except the explicit confirm-send button, and no provider-supplied
// string is ever written as markup.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8');
const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const sw = fs.readFileSync(new URL('../../app/static/service-worker.js', import.meta.url), 'utf8');

const SHELL_VERSION = Number(html.match(/\.(?:css|js)\?v=(\d+)/)[1]);

// --- coherent shell version -------------------------------------------------
const versions = new Set([
  ...sw.matchAll(/personal-health-os-v(\d+)/g),
  ...sw.matchAll(/\.(?:css|js)\?v=(\d+)/g),
  ...html.matchAll(/\.(?:css|js)\?v=(\d+)/g),
  ...app.matchAll(/\.(?:css|js)\?v=(\d+)/g),
].map(match => match[1]));
assert.deepEqual([...versions], [String(SHELL_VERSION)], `mixed shell versions: ${[...versions].join(', ')}`);
assert.ok(sw.includes(`'/static/vision-review.js?v=${SHELL_VERSION}'`), 'vision-review.js must be precached');
assert.ok(html.includes(`<script src="/static/vision-review.js?v=${SHELL_VERSION}" defer></script>`));
assert.ok(
  html.indexOf('/static/vision-review.js') < html.indexOf('/static/app.js'),
  'vision-review.js must load before the application script',
);
assert.ok(app.includes('window.VisionReview.'), 'the application script must still use VisionReview');

// --- the external application script ---------------------------------------
assert.ok(app.length > 10000, 'expected to find the external application script');

function functionBody(name) {
  const patterns = [
    `function ${name}(`,
    `async function ${name}(`,
  ];
  let start = -1;
  for (const pattern of patterns) {
    const at = app.indexOf(pattern);
    if (at !== -1) { start = at; break; }
  }
  assert.notEqual(start, -1, `the shell must define ${name}()`);
  const open = app.indexOf('{', start);
  let depth = 1;
  let cursor = open + 1;
  while (cursor < app.length && depth > 0) {
    const char = app[cursor];
    if (char === '{') depth += 1;
    else if (char === '}') depth -= 1;
    cursor += 1;
  }
  return app.slice(open, cursor);
}

// --- exactly one place may transmit a photo --------------------------------
const LABEL_ENDPOINT = '/api/nutrition-label/analyze';
const PLATE_ENDPOINT = '/api/nutrition/meal-photo/analyze';
for (const endpoint of [LABEL_ENDPOINT, PLATE_ENDPOINT]) {
  const hits = app.split(endpoint).length - 1;
  assert.equal(hits, 1, `${endpoint} must be referenced exactly once, found ${hits}`);
}

const sender = functionBody('sendConfirmedVisionPhoto');
assert.ok(sender.includes(LABEL_ENDPOINT) && sender.includes(PLATE_ENDPOINT),
  'both analyze endpoints must live inside the single confirmed-send function');

// No selection, capture, replacement, mode-entry, startup, retry, or lifecycle
// path may call the sender.
for (const name of [
  'handleLabelPhotoSelected',
  'handlePlatePhotoSelected',
  'beginLabelPhotoSelection',
  'beginPlatePhotoSelection',
  'clearLocalMealPhoto',
  'discardPlatePhoto',
  'loadMealPhotoCapabilities',
]) {
  const body = functionBody(name);
  assert.equal(body.includes('sendConfirmedVisionPhoto'), false,
    `${name}() must never send a photo automatically`);
  assert.equal(body.includes('/analyze'), false, `${name}() must not reference an analyze route`);
}

// Only the two primary click handlers request transmission.
for (const purpose of ['label', 'plate']) {
  assert.ok(app.includes(`$('#${purpose}-analyse').addEventListener('click', () => requestVisionConfirmation('${purpose}'))`));
  assert.ok(!html.includes(`id="${purpose}-confirm-send"`));
}
const action = functionBody('requestVisionConfirmation');
assert.ok(action.includes('visionConfirmation.confirm(visionConfirmationToken)'));
assert.ok(action.includes('sendConfirmedVisionPhoto(purpose, confirmed)'));
assert.equal(app.split('sendConfirmedVisionPhoto').length - 1, 2);
assert.ok(sender.includes('provider_confirmed: true'));
assert.ok(sender.includes("note: $('#plate-estimate-note').value"));

// --- estimated, never measured; review is mandatory ------------------------
const plateEstimate = html.slice(html.indexOf('id="plate-estimate"'), html.indexOf('</details>', html.indexOf('id="plate-estimate"')));
assert.ok(plateEstimate.includes('Review photo meal'));
assert.ok(!/estimated, not measured|nothing is logged/i.test(plateEstimate));
assert.equal(/\bauto[- ]?add\b/i.test(plateEstimate), false, 'the plate result must not offer an automatic add');

// The cautionary provenance copy is retired, while functional review remains.
assert.ok(app.includes("$('#label-review-provenance').classList.add('hidden')"));
assert.ok(!html.includes('Automatic reading is disabled: no photo is uploaded'));

// --- XSS: provider-derived strings are never written as markup -------------
for (const name of ['renderPlateEstimate', 'applyLabelVisionDraft']) {
  const body = functionBody(name);
  assert.equal(/\.innerHTML\s*=/.test(body), false, `${name}() must not assign innerHTML`);
  assert.equal(body.includes('insertAdjacentHTML'), false, `${name}() must not insert HTML`);
  assert.equal(body.includes('outerHTML'), false, `${name}() must not assign outerHTML`);
  assert.ok(body.includes('textContent'), `${name}() must render text via textContent`);
}

// --- stale/ownership rechecks happen after fetch AND after parse -----------
assert.ok(sender.includes('visionRequestGuard.isCurrent'), 'the sender must recheck ownership');
const recheckCount = sender.split('visionRequestGuard.isCurrent').length - 1;
assert.ok(recheckCount >= 2, `ownership must be rechecked after fetch and after parse, found ${recheckCount}`);
assert.ok(sender.includes('.settle('), 'the in-flight lock must always be released');

// --- every session-ending path clears media, confirmation, and review ------
for (const event of ['LOGOUT', 'PAGEHIDE', 'FINDER_CLOSED', 'MODE_LEFT', 'DISCARD']) {
  assert.ok(app.includes(`'${event}'`), `the shell must handle ${event}`);
}
const clearer = functionBody('clearVisionSession');
for (const call of ['visionConfirmation', 'visionRequestGuard', 'visionReviewSession']) {
  assert.ok(clearer.includes(call), `clearVisionSession() must reset ${call}`);
}
assert.ok(app.includes("window.addEventListener('pagehide'"), 'pagehide must be handled');

// The unconditional `handleVisionControllerChange` reload was replaced by the
// explicit update state machine (Task 5). Sensitive-media cleanup still happens
// on every service-worker replacement, but it is now owned by
// `reloadForUpdate()` — the moment this shell is genuinely swapped out —
// instead of firing the instant the update signal arrives. Clearing on the
// signal destroyed a photo the user was still working on while the page kept
// running; the deferred path must leave it untouched.
//
// The privacy envelope is unchanged: `/api/*` bypasses the worker, the media
// lives in this page rather than in the worker, and pagehide plus logout still
// clear everything. `tests/assets/update_ready_dom_check.mjs` drives the full
// decision matrix; this file pins the media contract that vision depends on.
const reloadForUpdate = functionBody('reloadForUpdate');
for (const marker of [
  "clearLocalLabelMedia('SERVICE_WORKER_UPDATE')",
  "clearLocalMealPhoto('SERVICE_WORKER_UPDATE')",
  "clearVisionSession('SERVICE_WORKER_UPDATE')",
  'window.location.reload()',
]) assert.ok(
  reloadForUpdate.includes(marker) || functionBody('clearUpdateMedia').includes(marker),
  `an update reload must include ${marker}`,
);

const lifecycleCalls = [];
vm.runInNewContext(
  [
    `function clearUpdateMedia() {${functionBody('clearUpdateMedia')}}`,
    `function reloadForUpdate() {${reloadForUpdate}}`,
    'reloadForUpdate();',
  ].join('\n'),
  {
    clearLocalLabelMedia: event => lifecycleCalls.push(`label:${event}`),
    clearLocalMealPhoto: event => lifecycleCalls.push(`plate:${event}`),
    clearVisionSession: event => lifecycleCalls.push(`vision:${event}`),
    window: { location: { reload: () => lifecycleCalls.push('reload') } },
  },
);
assert.deepEqual(lifecycleCalls, [
  'vision:SERVICE_WORKER_UPDATE',
  'label:SERVICE_WORKER_UPDATE',
  'plate:SERVICE_WORKER_UPDATE',
  'reload',
], 'every media owner must be cleared before the shell is replaced');

// A deferred update must not touch any of them.
const deferredCalls = [];
vm.runInNewContext(
  [
    `function clearUpdateMedia() {${functionBody('clearUpdateMedia')}}`,
    `function reloadForUpdate() {${reloadForUpdate}}`,
    `function handleServiceWorkerUpdate() {${functionBody('handleServiceWorkerUpdate')}}`,
    'handleServiceWorkerUpdate();',
  ].join('\n'),
  {
    collectUpdateBlockers: () => ['media:label-photo'],
    pwaUpdate: { noteUpdateReady: () => 'defer' },
    renderUpdateReady: () => {},
    document: { activeElement: null },
    clearLocalLabelMedia: event => deferredCalls.push(`label:${event}`),
    clearLocalMealPhoto: event => deferredCalls.push(`plate:${event}`),
    clearVisionSession: event => deferredCalls.push(`vision:${event}`),
    window: { location: { reload: () => deferredCalls.push('reload') } },
  },
);
assert.deepEqual(deferredCalls, [],
  'a deferred update must not discard the local photo the user is still working on');

assert.ok(app.includes("navigator.serviceWorker.addEventListener('controllerchange', handleServiceWorkerUpdate)"),
  'the service-worker lifecycle must wire the update handler');
assert.ok(!app.includes('handleVisionControllerChange'),
  'the ad hoc unconditional-reload handler must be gone');

console.log('vision review DOM contract ok');

// Execute the real consent renderer for both recipients and both photo purposes.
const visionSource = fs.readFileSync(new URL('../../app/static/vision-review.js', import.meta.url), 'utf8');
const nodes = new Map();
const rendered = {window: {}, $: selector => {
  if (!nodes.has(selector)) nodes.set(selector, {textContent: ''});
  return nodes.get(selector);
}};
vm.createContext(rendered);
vm.runInContext(visionSource, rendered);
vm.runInContext(`function renderVisionConsent(purpose, gate) ${functionBody('renderVisionConsent')}`, rendered);
for (const [providerId, name] of [['openai', 'OpenAI'], ['anthropic', 'Claude (Anthropic)']]) {
  for (const purpose of ['label', 'plate']) {
    rendered.renderVisionConsent(purpose, {providerId, reservationCents: 25});
    assert.equal(nodes.get(`#${purpose}-analyse`).textContent, purpose === 'plate' ? 'Estimate meal' : 'Read label');
  }
}
assert.ok(sender.includes('confirmedToken?.providerId !== gate.providerId'), 'changed recipient requires a fresh confirmation');
assert.ok(sender.includes('analysisErrorMessage(errorCode, providerId)'));
assert.ok(functionBody('applyLabelVisionDraft').includes('labelProvenance: providerId'));
