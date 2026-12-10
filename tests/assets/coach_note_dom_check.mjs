import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = 'function concealCoachNote() {' + html.split('function concealCoachNote() {', 2)[1].split('    function currentWorkoutDraftIsResumable', 1)[0];

class FakeClassList {
  constructor() { this.values = new Set(['hidden']); }
  add(v) { this.values.add(v); }
  remove(v) { this.values.delete(v); }
}
const el = {
  classList: new FakeClassList(), attrs: new Set(['hidden']), writes: 0, _html: '',
  setAttribute(name) { this.attrs.add(name); },
  removeAttribute(name) { this.attrs.delete(name); },
  hasAttribute(name) { return this.attrs.has(name); },
  set innerHTML(value) { this._html = value; this.writes += 1; },
  get innerHTML() { return this._html; },
};
function textEl() {
  return { textContent: '', innerHTML: '' };
}
const nowEls = {
  '#today-now-freshness': textEl(),
  '#today-now-action': textEl(),
  '#today-now-why': textEl(),
  '#today-now-cta': textEl(),
};
const appClasses = new FakeClassList();
appClasses.remove('hidden');
const overviewClasses = new FakeClassList();
overviewClasses.remove('hidden');
const appCard = { classList: appClasses };
const overview = { classList: overviewClasses };
const pending = [];
const context = {
  console,
  document: { visibilityState: 'visible' },
  appCard,
  coachingRequestId: 0,
  authViewGeneration: 0,
  logoutPending: false,
  renderedCoachSignature: '',
  renderedPlanSignature: '',
  pendingCoachContext: null,
  todayPlanAdviceState: 'fallback',
  $: selector => selector === '#today-coach' ? el : (selector === '#overview-panel' ? overview : (nowEls[selector] || null)),
  escapeHtml: value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
  localDateYmd: () => '2026-07-23',
  api: path => new Promise((resolve, reject) => pending.push({ path, resolve, reject })),
};
vm.createContext(context);
vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
vm.runInContext(block, context);

// Browser-local hour selects a deterministic coaching phase.
assert.equal(context.localCoachingPhase({ getHours: () => 10 }), 'morning');
assert.equal(context.localCoachingPhase({ getHours: () => 11 }), 'midday');
assert.equal(context.localCoachingPhase({ getHours: () => 16 }), 'midday');
assert.equal(context.localCoachingPhase({ getHours: () => 17 }), 'evening');

// A PWA-resume/Today refresh cannot repopulate coaching after Logout is clicked.
context.logoutPending = true;
context.refreshCoachNoteForVisibleToday();
await context.loadCoachNote('2026-07-23');
assert.equal(pending.length, 0);
context.logoutPending = false;

// Absent response stays hidden.
let request = context.loadCoachNote('2026-07-23');
const firstPending = pending.shift();
assert.match(firstPending.path, /date=2026-07-23&phase=(morning|midday|evening)$/);
firstPending.resolve({ context: { note: null } });
await request;
assert(el.hasAttribute('hidden'));

// Valid text is escaped and shown.
request = context.loadCoachNote('2026-07-23');
pending.shift().resolve({ context: { phase: 'evening', note: '<b>Action</b>', provenance: 'logged' } });
await request;
assert(!el.hasAttribute('hidden'));
assert(el.innerHTML.includes('Evening coach'));
assert(el.innerHTML.includes('&lt;b&gt;Action&lt;/b&gt;'));
assert.equal(nowEls['#today-now-freshness'].textContent, 'Optional');
assert.equal(nowEls['#today-now-action'].textContent, 'How are you feeling today?');
assert.match(nowEls['#today-now-cta'].innerHTML, /Check in/);

// An unchanged render does not rewrite the aria-live region.
const writes = el.writes;
context.renderCoachNote({ phase: 'evening', note: '<b>Action</b>', provenance: 'logged' });
assert.equal(el.writes, writes);

// Latest request wins even when the older response resolves last.
const older = context.loadCoachNote('2026-07-23');
const oldPending = pending.shift();
const newer = context.loadCoachNote('2026-07-24');
const newPending = pending.shift();
newPending.resolve({ context: { note: 'New', provenance: 'p' } });
await newer;
oldPending.resolve({ context: { note: 'Old', provenance: 'p' } });
await older;
assert(el.innerHTML.includes('New'));
assert(!el.innerHTML.includes('Old'));

// Current request failure clears private stale content.
request = context.loadCoachNote('2026-07-24');
pending.shift().reject(new Error('401'));
await request;
assert(el.hasAttribute('hidden'));
assert.equal(el.innerHTML, '');

console.log('coach DOM race/privacy checks passed');
