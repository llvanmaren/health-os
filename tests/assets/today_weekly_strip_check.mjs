import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = html.split('// >>> TODAY_WEEKLY_STRIP', 2)[1].split('// <<< TODAY_WEEKLY_STRIP', 1)[0];

class FakeClassList {
  constructor(hidden = true) { this.values = new Set(hidden ? ['hidden'] : []); }
  add(v) { this.values.add(v); }
  remove(v) { this.values.delete(v); }
  contains(v) { return this.values.has(v); }
}

function fakeStrip() {
  return {
    innerHTML: '',
    classList: new FakeClassList(true),
    attrs: new Set(['hidden']),
    setAttribute(name) { this.attrs.add(name); },
    removeAttribute(name) { this.attrs.delete(name); },
    hasAttribute(name) { return this.attrs.has(name); },
  };
}

const strip = fakeStrip();
const pending = [];
const context = {
  console,
  Object,
  String,
  todayWeeklyStripRequestId: 0,
  authViewGeneration: 0,
  logoutPending: false,
  encodeURIComponent,
  $: selector => selector === '#weekly-today-strip' ? strip : null,
  escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  )),
  api: (path, options) => new Promise((resolve, reject) => pending.push({ path, options, resolve, reject })),
};
vm.createContext(context);
vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
vm.runInContext(block, context);

function take(fragment) {
  const index = pending.findIndex(item => item.path.includes(fragment));
  assert(index >= 0, `missing pending ${fragment}`);
  return pending.splice(index, 1)[0];
}
const flush = () => new Promise(resolve => setImmediate(resolve));

function assertVisible() {
  assert.equal(strip.hasAttribute('hidden'), false);
  assert.equal(strip.classList.contains('hidden'), false);
}

context.renderTodayWeeklyStrip({
  state: 'abstained',
  abstention_reasons: ['prior_decision_pending'],
  recommendation_revision_id: null,
});
assertVisible();
assert.match(strip.innerHTML, /<details>/);
assert.match(strip.innerHTML, /<summary>Weekly decision needed<\/summary>/);
assert.match(strip.innerHTML, /review or resolve the current proposal in Settings/i);
assert.doesNotMatch(strip.innerHTML, /record more data|log more data/i);

context.renderTodayWeeklyStrip({
  state: 'abstained',
  abstention_reasons: ['evaluation_window_open'],
  recommendation_revision_id: null,
});
assertVisible();
assert.match(strip.innerHTML, /Weekly follow-up in progress/);
assert.match(strip.innerHTML, /monitor the evaluation window/i);
assert.doesNotMatch(strip.innerHTML, /record more data|log more data/i);

context.renderTodayWeeklyStrip({
  state: 'abstained',
  abstention_reasons: ['training_history_insufficient_workouts', '<img src=x onerror=alert(1)>'],
  recommendation_revision_id: null,
});
assertVisible();
assert.match(strip.innerHTML, /Weekly coaching needs more context/);
assert.match(strip.innerHTML, /Settings shows what is missing/);
assert.doesNotMatch(strip.innerHTML, /<img src=x/i);
assert.doesNotMatch(strip.innerHTML, /&lt;img src=x onerror=alert\(1\)&gt;/);
assert.doesNotMatch(strip.innerHTML, /training_history_insufficient_workouts/);
assert.doesNotMatch(strip.innerHTML, /0 of|1 of|2 of|3 of|4 of|5 of|6 of|7 of|14 of|21-day/i);

context.renderTodayWeeklyStrip({
  state: 'abstained',
  abstention_reasons: ['future_server_code', 'unknown <b>debug</b>'],
  recommendation_revision_id: null,
});
assertVisible();
assert.match(strip.innerHTML, /Weekly coaching needs more context/);
assert.match(strip.innerHTML, /Settings shows what is missing/);
assert.doesNotMatch(strip.innerHTML, /future_server_code|unknown &lt;b&gt;debug&lt;\/b&gt;|unknown <b>debug<\/b>/);

let load = context.loadTodayWeeklyStrip('2090-07-22', context.authViewGeneration);
let req = take('/api/coaching/weekly-recommendation?date=');
assert.equal(req.options, undefined, 'Today weekly strip must only issue a GET');
req.resolve({ state: 'abstained', abstention_reasons: ['prior_decision_pending'] });
await load;
assertVisible();
assert.equal(pending.length, 0);

load = context.loadTodayWeeklyStrip('2090-07-23', context.authViewGeneration);
req = take('/api/coaching/weekly-recommendation?date=');
req.reject(new Error('offline'));
await load;
assert.equal(strip.hasAttribute('hidden'), true);
assert.equal(strip.classList.contains('hidden'), true);
assert.equal(strip.innerHTML, '');

context.renderTodayWeeklyStrip({ state: 'stored', recommendation: { recommendation: { summary: 'Saved <b>summary</b>' } } });
assertVisible();
assert.match(strip.innerHTML, /Saved &lt;b&gt;summary&lt;\/b&gt;/);

context.logoutPending = true;
await context.loadTodayWeeklyStrip('2090-07-24', context.authViewGeneration);
assert.equal(pending.length, 0);

console.log('Today weekly strip abstained/GET/privacy checks passed');
