// S21/B12 — deterministic DOM harness for the one place raw strings become
// copy. Three artefacts reached the screen on the 2026-11-04 review:
//
//   p22  "Added Oats, rolled · Lunch on 2026-11-04."   a stored ISO date
//   p86  "Failed to fetch"                              the engine's own words
//   s01  "[object Object]"                              a pydantic 422 list
//
// Both halves are extracted from the shipped sources — `describeErrorDetail`
// by running app/static/shared-primitives.js, and the FRIENDLY_COPY /
// TODAY_DATE_HELPERS blocks out of app/static/app.js — so this exercises what
// ships rather than a reimplementation.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const read = name => fs.readFileSync(new URL(`../../app/static/${name}`, import.meta.url), 'utf8');

// --- the shared describer, from the real frozen namespace -------------------
const primitivesWindow = {};
vm.runInContext(read('shared-primitives.js'), vm.createContext({ console, window: primitivesWindow }));
const { describeErrorDetail } = primitivesWindow.HealthOSSharedPrimitives;
assert.equal(typeof describeErrorDetail, 'function', 'shared-primitives.js must export describeErrorDetail');

// --- the app's formatter, from the real marker blocks -----------------------
const app = read('app.js');
const block = name => {
  const match = app.match(new RegExp(`// >>> ${name}([\\s\\S]*?)// <<< ${name}`));
  assert.ok(match, `${name} marker block not found in app.js`);
  return match[1];
};
const context = { console };
vm.createContext(context);
context.describeErrorDetail = describeErrorDetail;
// S28/B14: the shell's connectivity banner, so the one-sentence rule below
// runs against the shipped lookup rather than a reimplementation of it.
const banner = { textContent: '' };
context.$ = selector => (selector === '#connectivity-banner' ? banner : null);
vm.runInContext(`${block('TODAY_DATE_HELPERS')}
${block('FRIENDLY_COPY')}
this.__exports = { friendlyMessage, friendlyDate, friendlyTodayText, OFFLINE_RETRY_MESSAGE, isNetworkErrorText, repeatsConnectivityBanner };`, context);
const { friendlyMessage, friendlyDate, OFFLINE_RETRY_MESSAGE, repeatsConnectivityBanner } = context.__exports;

const checks = [];
const check = (label, fn) => { try { fn(); checks.push(label); } catch (error) { console.error(`FAIL ${label}`); throw error; } };

// 1) describeErrorDetail: every shape FastAPI can answer with ------------------
check('a pydantic 422 list never stringifies as [object Object]', () => {
  const detail = [
    { type: 'float_parsing', loc: ['body', 'distance_km'], msg: 'Input should be a valid number', input: 'abc' },
    { type: 'missing', loc: ['body', 'duration_minutes'], msg: 'Field required' },
  ];
  const text = describeErrorDetail(detail, 'Request failed: 422');
  assert.doesNotMatch(text, /\[object Object\]/);
  assert.equal(text, 'Distance km: Input should be a valid number. Duration minutes: Field required.');
  // The same list reaching an Error the old way is exactly the defect.
  assert.equal(String(new Error(detail).message), '[object Object],[object Object]');
});

check('a plain string detail is returned unchanged', () => {
  assert.equal(describeErrorDetail('That morning has not happened yet.', 'x'), 'That morning has not happened yet.');
});

check('a structured {code, message} detail reads as its message', () => {
  assert.equal(describeErrorDetail({ code: 'media_too_large', message: 'Photo is too large.' }, 'x'), 'Photo is too large.');
});

check('an undescribable detail falls back instead of inventing copy', () => {
  for (const detail of [null, undefined, {}, [], [{ type: 'x' }], { code: 'nope' }]) {
    assert.equal(describeErrorDetail(detail, 'Request failed: 500'), 'Request failed: 500');
  }
});

check('a loc without a field name does not grow an empty prefix', () => {
  assert.equal(describeErrorDetail([{ loc: ['body'], msg: 'Value error' }], 'x'), 'Value error.');
  assert.equal(describeErrorDetail([{ msg: 'Value error' }], 'x'), 'Value error.');
});

check('identical messages are stated once, not repeated per field', () => {
  const detail = [{ msg: 'Field required' }, { msg: 'Field required' }];
  assert.equal(describeErrorDetail(detail, 'x'), 'Field required.');
});

// 2) friendlyMessage: dates, network errors, details --------------------------
check('a receipt names the day the way the rest of the app does', () => {
  const receipt = friendlyMessage('Added Oats, rolled · Lunch on 2026-11-04.');
  assert.equal(receipt, `Added Oats, rolled · Lunch on ${friendlyDate('2026-11-04')}.`);
  assert.doesNotMatch(receipt, /\b\d{4}-\d{2}-\d{2}\b/);
});

check('an error that names a day does the same', () => {
  const text = friendlyMessage('Could not load Nutrition for 2026-11-04.');
  assert.doesNotMatch(text, /\b\d{4}-\d{2}-\d{2}\b/);
  assert.match(text, /^Could not load Nutrition for /);
});

check('every engine wording for an unreachable network maps to the offline copy', () => {
  for (const raw of [
    'Failed to fetch',
    'NetworkError when attempting to fetch resource.',
    'Load failed',
    'network request failed',
    'The Internet connection appears to be offline.',
    '  failed to fetch  ',
  ]) {
    assert.equal(friendlyMessage(raw), OFFLINE_RETRY_MESSAGE, raw);
  }
  assert.equal(OFFLINE_RETRY_MESSAGE, 'Offline. Reconnect to load or save.');
});

check('a message that merely mentions fetching is left alone', () => {
  // The mapping is an exact match on the engine's own string, not a substring
  // sweep: real copy must never be replaced by the offline sentence.
  for (const raw of [
    'Failed to fetch the week because the server said no.',
    'Could not load follow-through: Request failed: 500',
    '',
  ]) {
    assert.equal(friendlyMessage(raw), raw);
  }
});

check('an Error object reaching a status writer is described, not stringified', () => {
  const detail = [{ loc: ['body', 'wake_date'], msg: 'Field required' }];
  assert.equal(friendlyMessage(detail), 'Wake date: Field required.');
  assert.doesNotMatch(friendlyMessage(detail), /\[object Object\]/);
});

check('null and undefined write an empty status, never "null"', () => {
  assert.equal(friendlyMessage(undefined), '');
  assert.equal(friendlyMessage(null), '');
});

// 3) the three writers really route through it --------------------------------
check('setMessage, setShellStatus and renderTabState all format their text', () => {
  // The body of a 4-space-indented function declaration, up to its own
  // closing brace at that indent. No brace scanning, so a brace inside a
  // comment or a string cannot mis-slice it.
  const body = name => {
    const parts = app.split(`function ${name}(`);
    assert.equal(parts.length, 2, `app.js must declare ${name} exactly once`);
    return parts[1].split('\n    }')[0];
  };
  assert.match(body('setMessage'), /const message = friendlyMessage\(text\);/);
  assert.match(body('setMessage'), /repeatsConnectivityBanner\(message\)/);
  assert.match(body('setShellStatus'), /el\.textContent = friendlyMessage\(text\);/);
  assert.match(body('renderTabState'), /escapeHtml\(friendlyMessage\(message\)\)/);
});

// 4) S28/B14: one offline sentence per screen ---------------------------------
check('a panel line that would only repeat the offline banner is suppressed', () => {
  banner.textContent = '';
  assert.equal(repeatsConnectivityBanner(OFFLINE_RETRY_MESSAGE), false, 'no banner, no suppression');
  banner.textContent = OFFLINE_RETRY_MESSAGE;
  assert.equal(repeatsConnectivityBanner(OFFLINE_RETRY_MESSAGE), true);
  // Everything that is not that exact sentence still reaches the owner, even
  // while offline: a server error, a receipt and the recovery line are theirs.
  for (const other of ['Back online.', 'Could not load Nutrition for Wed 4 Nov.',
                       'Connection restored. Retry to refresh.', '', 'Offline.']) {
    assert.equal(repeatsConnectivityBanner(other), false, other);
  }
  banner.textContent = '';
});

console.log(`friendly copy (S21/B12, S28/B14): ${checks.length} checks passed`);
