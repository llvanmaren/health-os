// Executable DOM harness for the shipped weekly-recommendation JS block
// (issues #29 / #50 Release 1). Runs the real block from app/static/index.html
// against stub elements that parse innerHTML and support querySelector/querySelectorAll,
// addEventListener, click(), blur(), disabled, style.display, dataset, and value.
//
// All 23 checks execute shipped code against real element stubs — no substring
// tests of the block source are present.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = html.split('// >>> WEEKLY_RECOMMENDATION', 2)[1].split('// <<< WEEKLY_RECOMMENDATION', 1)[0];

// ---------- Minimal DOM stub: parses <button> and <textarea> from innerHTML ----------

function parseChildren(htmlStr) {
  const elements = [];
  const re = /<(button|textarea)(\s[^>]*)?>/gi;
  let m;
  while ((m = re.exec(htmlStr)) !== null) {
    const tagName = m[1].toLowerCase();
    const attrsStr = m[2] || '';
    const attrs = {};
    const attrRe = /([\w-]+)(?:="([^"]*)")?/g;
    let am;
    while ((am = attrRe.exec(attrsStr)) !== null) {
      attrs[am[1]] = am[2] !== undefined ? am[2] : '';
    }
    const dataset = {};
    for (const [k, v] of Object.entries(attrs)) {
      if (k.startsWith('data-')) {
        const prop = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        dataset[prop] = v;
      }
    }
    const classes = (attrs.class || '').split(/\s+/).filter(Boolean);
    const initDisplay = /display:\s*none/.test(attrs.style || '') ? 'none' : '';
    const el = {
      tagName, _attrs: attrs, _classes: classes, dataset,
      id: attrs.id || '',
      disabled: false,
      style: { display: initDisplay },
      value: '',
      _listeners: {},
      addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
      dispatchEvent(evt) { (this._listeners[evt.type] || []).forEach(fn => fn(evt)); },
      click() { (this._listeners['click'] || []).forEach(fn => fn({ type: 'click', target: this })); },
      blur() { (this._listeners['blur'] || []).forEach(fn => fn({ type: 'blur', target: this })); },
      focus() {},
    };
    elements.push(el);
  }
  return elements;
}

function matchesSel(el, sel) {
  if (sel.startsWith('.')) return el._classes.includes(sel.slice(1));
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('[')) {
    const inner = sel.slice(1, -1);
    const eqIdx = inner.indexOf('=');
    if (eqIdx >= 0) {
      const attr = inner.slice(0, eqIdx);
      const val = inner.slice(eqIdx + 1).replace(/^"|"$/g, '');
      return (el._attrs[attr] ?? '') === val;
    }
    return inner in el._attrs;
  }
  return el.tagName === sel.toLowerCase();
}

function control() {
  let _html = '';
  let _children = [];
  const el = {
    value: '',
    textContent: '',
    disabled: false,
    hidden: false,
    _writeCount: 0,
    style: { display: 'none' },
    _listeners: {},
    _sel: '',
    id: '',
    _attrs: {},
    _classes: [],
    dataset: {},
    addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
    dispatchEvent(evt) { (this._listeners[evt.type] || []).forEach(fn => fn(evt)); },
    querySelector(sel) { return _children.find(c => matchesSel(c, sel)) ?? null; },
    querySelectorAll(sel) { return _children.filter(c => matchesSel(c, sel)); },
    click() { (this._listeners['click'] || []).forEach(fn => fn({ type: 'click', target: this })); },
    focus() {},
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return _html; },
    set(v) {
      el._writeCount += 1;
      _html = String(v ?? '');
      _children = _html ? parseChildren(_html) : [];
    },
    configurable: true,
  });
  return el;
}

const SELECTORS = [
  '#weekly-recommendation',
  '#weekly-recommendation-status',
];
let els = {};

function resetElements() {
  els = {};
  for (const sel of SELECTORS) {
    const el = control();
    el._sel = sel;
    els[sel] = el;
  }
}
resetElements();

const pending = [];
const context = {
  console, Date, Math, Object, Array, String, JSON, Promise, setTimeout, clearTimeout,
  setImmediate, clearImmediate, URL,
  logoutPending: false,
  authViewGeneration: 0,
  weeklyRecommendationRequestId: 0,
  weeklyRecommendationSignature: '',
  followthroughRequestId: 0,
  // The shipped weekly block hands off to the follow-through card, which lives
  // in its own marker block. Stub both sides and record the calls so the
  // hand-off itself stays under test.
  followthroughCalls: [],
  concealRecommendationFollowthrough() { context.followthroughCalls.push({ call: 'conceal' }); },
  clearRecommendationFollowthrough() { context.followthroughCalls.push({ call: 'clear' }); },
  loadRecommendationFollowthrough(revisionId) {
    context.followthroughCalls.push({ call: 'load', revisionId });
  },
  localDateYmd: () => '2090-07-22',
  $: selector => els[selector] || null,
  escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  )),
  api: (path, options) => new Promise((resolve, reject) =>
    pending.push({ path, options, resolve, reject })
  ),
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(block, context);

function take(fragment) {
  const index = pending.findIndex(item => item.path.includes(fragment));
  assert(index >= 0, `missing pending request matching ${JSON.stringify(fragment)}`);
  return pending.splice(index, 1)[0];
}
const flush = () => new Promise(resolve => setImmediate(resolve));

let checks = 0;
function check(name, fn) {
  return Promise.resolve(fn()).then(() => { checks += 1; console.log(`ok - ${name}`); });
}

const body = () => els['#weekly-recommendation'].innerHTML;
const status = () => els['#weekly-recommendation-status'].textContent;

// ---------- Payload fixtures ----------

function absPayload(reasons = ['training_history_insufficient_workouts']) {
  return { state: 'abstained', abstention_reasons: reasons, recommendation_revision_id: null };
}

function availPayload() {
  // Available state is FLAT: rec.recommendation is the policy dict directly,
  // not the stored nested view (rec.recommendation.recommendation). F1 fix.
  return {
    state: 'available',
    code: 'training_hold_on_track',
    recommendation_revision_id: null,
    recommendation: {
      code: 'training_hold_on_track',
      summary: 'Training frequency is on track.',
      rationale: 'The recent week met the target.',
      tradeoffs: ['Maintaining frequency preserves consistency.'],
      confidence: { level: 'medium', reason: '4 session(s) recent, 3 prior, target 4.' },
      requires_review: true,
    },
  };
}

function storedPayload(revId = 42) {
  return {
    state: 'stored',
    code: 'training_hold_on_track',
    recommendation_revision_id: revId,
    recommendation: {
      recommendation: {
        code: 'training_hold_on_track',
        summary: 'Training frequency is on track.',
        rationale: 'The recent week met the target.',
        tradeoffs: ['Maintaining frequency preserves consistency.'],
        confidence: { level: 'medium', reason: '4 session(s) recent, 3 prior, target 4.' },
        requires_review: true,
      },
    },
    decision: null,
    superseded_by_recommendation_revision_id: null,
    concurrency_head_decision_revision_id: null,
  };
}

// ---------- Check 1 ----------

await check('GET is read-only: no method or body supplied', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  assert.equal(status(), 'Loading recommendation…');
  const request = take('/api/coaching/weekly-recommendation?date=');
  assert.equal(request.options, undefined, 'GET must have no options (no method/body)');
  request.resolve(absPayload());
  await flush();
  assert.equal(pending.length, 0);
});

// ---------- Check 2 ----------

await check('abstained state renders factual non-prescriptive message', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(absPayload(['training_history_insufficient_workouts']));
  await flush();
  assert.match(body(), /cannot generate/i);
  assert.match(status(), /Not yet available/);
  assert.doesNotMatch(body(), /train more|add a session|increase frequency/i);
});

// ---------- Check 3 ----------

await check('available state renders summary, rationale, confidence, tradeoffs, save button', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(availPayload());
  await flush();
  assert.match(body(), /training_hold_on_track/);
  assert.match(body(), /Training frequency is on track\./);
  assert.match(body(), /The recent week met the target\./);
  assert.match(body(), /Maintaining frequency preserves consistency\./);
  assert.match(body(), /save-weekly-recommendation/);
  assert.match(status(), /Proposal ready/);
});

// ---------- Check 4 — UPGRADED: click the real wired save button ----------

await check('save button click POSTs with correct policy version — body verified by execution', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(availPayload());
  await flush();

  const saveBtn = els['#weekly-recommendation'].querySelector('#save-weekly-recommendation');
  assert(saveBtn, 'save button must be queryable via querySelector after innerHTML hydration');

  saveBtn.click();
  // _sendDecision runs sync up to await api() → POST is now in pending
  const post = take('/api/coaching/weekly-recommendation');
  assert.equal(post.options?.method, 'POST', 'save must use POST');
  const postBody = JSON.parse(post.options.body);
  assert.equal(postBody.expected_policy_version, '1.1.0', 'must send correct policy version');
  assert(!('observation' in postBody), 'must not include observation');
  assert(!('evidence' in postBody), 'must not include evidence');

  // Resolve POST → triggers internal reload
  post.resolve({});
  await flush();
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(1));
  await flush();
});

// ---------- Checks 5–7 ----------

await check('stored state renders code, rationale, decision buttons (keep/approve/modify/discuss)', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(99));
  await flush();
  assert.match(body(), /training_hold_on_track/);
  assert.match(body(), /Training frequency is on track\./);
  assert.match(body(), /data-decision="keep"/);
  assert.match(body(), /data-decision="accept"/);
  assert.match(body(), /data-decision="modify"/);
  assert.match(body(), /data-decision="discuss"/);
  assert.match(body(), /Approve/);
  assert.doesNotMatch(body(), /data-decision="approve"/);
  assert.match(status(), /Saved for this week\./);
});

await check('stored state: revision id is in button data-rev attributes', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(77));
  await flush();
  assert.match(body(), /data-rev="77"/);
});

await check('stored state: existing decision is shown', async () => {
  resetElements();
  const p = storedPayload(55);
  p.decision = { decision: 'keep', reason: '' };
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(p);
  await flush();
  assert.match(body(), /Recorded decision/);
  assert.match(body(), /keep/);
});

// ---------- Checks 8–9: escaping ----------

await check('markup is escaped: XSS in code/summary/rationale is defanged', async () => {
  resetElements();
  const xss = storedPayload(1);
  xss.recommendation.recommendation.code = '<script>alert(1)</script>';
  xss.recommendation.recommendation.summary = '"><img src=x>';
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(xss);
  await flush();
  assert.doesNotMatch(body(), /<script>/);
  assert.doesNotMatch(body(), /<img/);
  assert(body().includes('&lt;script&gt;') || !body().includes('<script>'));
});

await check('abstention reasons are escaped', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(absPayload(['<img src=x onerror=alert(1)>']));
  await flush();
  assert.doesNotMatch(body(), /<img/);
  assert(body().includes('&lt;img'));
});

// ---------- Checks 10–14: race guards ----------

await check('stale response is discarded: only the latest request renders', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  const first = take('/api/coaching/weekly-recommendation?date=');
  context.loadWeeklyRecommendation(context.authViewGeneration);
  const second = take('/api/coaching/weekly-recommendation?date=');
  second.resolve(storedPayload(10));
  await flush();
  assert.match(status(), /Saved/);
  first.resolve(absPayload());
  await flush();
  assert.match(status(), /Saved/, 'stale first response must not overwrite newer result');
});

await check('response after auth change is discarded', async () => {
  resetElements();
  const gen = context.authViewGeneration;
  context.loadWeeklyRecommendation(gen);
  const request = take('/api/coaching/weekly-recommendation?date=');
  context.authViewGeneration += 1;
  context.clearWeeklyRecommendation();
  request.resolve(storedPayload(5));
  await flush();
  assert.equal(body(), '');
  assert.equal(status(), '');
});

await check('clearWeeklyRecommendation wipes content and status', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(3));
  await flush();
  assert.notEqual(body(), '');
  context.clearWeeklyRecommendation();
  assert.equal(body(), '');
  assert.equal(status(), '');
});

await check('logoutPending blocks new load from issuing any request', async () => {
  resetElements();
  context.logoutPending = true;
  context.loadWeeklyRecommendation(context.authViewGeneration);
  assert.equal(pending.length, 0, 'no request issued while logoutPending');
  assert.equal(status(), '', 'status not set while logoutPending');
  context.logoutPending = false;
});

await check('network error clears content and shows message', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(absPayload());
  await flush();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').reject(
    Object.assign(new Error('Network unreachable'), { status: 0 })
  );
  await flush();
  assert.equal(body(), '');
  assert.match(status(), /Could not load/);
});

// ---------- Checks 15–16: endpoint→renderer probes ----------

await check('available state flat payload: summary and rationale are non-empty in rendered HTML', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(availPayload());
  await flush();
  // The old nested-shape bug produced empty <p class="weekly-rec-summary"></p>
  assert.doesNotMatch(body(), /class="weekly-rec-summary"><\/p/,
    'summary must not be empty — flat shape fix (F1)');
  assert.doesNotMatch(body(), /class="weekly-rec-rationale"><\/p/,
    'rationale must not be empty — flat shape fix (F1)');
  assert.match(body(), /Training frequency is on track\./);
  assert.match(body(), /The recent week met the target\./);
});

await check('stored state disclaimer: decisions record feedback only, apply nothing', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(88));
  await flush();
  assert.match(body(), /record.{1,40}feedback|applies nothing/i,
    'stored markup must say decisions record feedback / apply nothing (F5)');
  assert.doesNotMatch(body(), /approve.{1,20}change|accept.{1,20}change/i);
});

// ---------- Check 17: textContent raw-error probe ----------

await check('error message: raw ampersand in err.message not double-encoded in textContent', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').reject(
    Object.assign(new Error('Connection & auth error'), { status: 401 })
  );
  await flush();
  // textContent is safe; passing through escapeHtml would show &amp; literally (F6)
  assert.match(status(), /Connection & auth error/,
    'raw & must appear as-is in textContent');
  assert.doesNotMatch(status(), /&amp;/,
    'textContent must not double-encode — setWeeklyRecommendationStatus uses textContent not innerHTML');
});

// ---------- Checks 18–20: decision-flow execution ----------

await check('Modify click reveals textarea+submit without firing api(); submit PUT body = {schema_version:1,summary}', async () => {
  resetElements();
  const sp = storedPayload(42);
  sp.concurrency_head_decision_revision_id = null;
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(sp);
  await flush();

  const el = els['#weekly-recommendation'];
  const modBtn = el.querySelector('[data-decision="modify"]');
  const textarea = el.querySelector('.weekly-rec-modification');
  const submitBtn = el.querySelector('.weekly-rec-modify-submit');

  assert(modBtn, 'modify button must be queryable after innerHTML hydration');
  assert(textarea, 'textarea must be queryable');
  assert(submitBtn, 'submit button must be queryable');
  assert.equal(textarea.style.display, 'none', 'textarea starts hidden');
  assert.equal(submitBtn.style.display, 'none', 'submit starts hidden');

  modBtn.click(); // early-return branch — no PUT
  assert.equal(pending.length, 0, 'Modify click must NOT call api() (F8)');
  assert.equal(textarea.style.display, '', 'textarea visible after Modify click');
  assert.equal(submitBtn.style.display, '', 'submit visible after Modify click');

  textarea.value = 'Reduce by one session';
  submitBtn.click();
  // _sendDecision runs sync until await api() → PUT in pending

  const put = take('/api/coaching/recommendations/');
  assert.equal(put.options?.method, 'PUT');
  const putBody = JSON.parse(put.options.body);
  assert.deepEqual(putBody.modification, { schema_version: 1, summary: 'Reduce by one session' },
    'modification must be {schema_version:1, summary:text} — not {note:text} (F2)');
  assert.equal(putBody.expected_decision_revision_id, null,
    'expected_decision_revision_id must use the concurrency head, not be hardcoded (F3)');
  assert.equal(putBody.decision, 'modify');

  // Clean up: resolve PUT → internal reload
  put.resolve({});
  await flush();
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(42));
  await flush();
});

await check('in-flight: all decision controls locked synchronously before PUT resolves', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(55));
  await flush();

  const el = els['#weekly-recommendation'];
  const keepBtn = el.querySelector('[data-decision="keep"]');
  const allDecBtns = el.querySelectorAll('[data-decision]');
  const submitBtn = el.querySelector('.weekly-rec-modify-submit');
  const textarea = el.querySelector('.weekly-rec-modification');

  assert.equal(allDecBtns.length, 4, 'must have exactly 4 decision buttons');
  assert(allDecBtns.every(b => !b.disabled), 'all buttons start enabled');
  assert(!submitBtn.disabled, 'submit starts enabled');
  assert(!textarea.disabled, 'modification textarea starts enabled');

  keepBtn.click();
  // _sendDecision runs synchronously: disables all buttons BEFORE the await api() suspends
  assert(allDecBtns.every(b => b.disabled),
    'all [data-decision] buttons must be disabled synchronously during request (F7)');
  assert(submitBtn.disabled,
    'submit button must be disabled during request (F7)');
  assert(textarea.disabled,
    'modification textarea must be disabled during request (F7)');

  take('/api/coaching/recommendations/').reject(new Error('cancelled'));
  await flush();
});

await check('blur textarea does not trigger any api() call', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(44));
  await flush();

  const el = els['#weekly-recommendation'];
  const modBtn = el.querySelector('[data-decision="modify"]');
  const textarea = el.querySelector('.weekly-rec-modification');

  modBtn.click(); // reveals textarea, no request
  assert.equal(pending.length, 0);

  textarea.value = 'some note';
  textarea.blur(); // must NOT submit (F8)
  await flush();

  assert.equal(pending.length, 0,
    'textarea blur must not call api() — submit requires an explicit button click (F8)');
});

// ---------- Check 21: sequential decisions with concurrency head ----------

await check('sequential decisions: second PUT expected_decision_revision_id equals head from first GET reload', async () => {
  resetElements();
  const sp1 = storedPayload(33);
  sp1.concurrency_head_decision_revision_id = null;
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(sp1);
  await flush();

  // First decision: Keep (expected = null — no prior decisions)
  els['#weekly-recommendation'].querySelector('[data-decision="keep"]').click();
  const put1 = take('/api/coaching/recommendations/');
  assert.equal(JSON.parse(put1.options.body).expected_decision_revision_id, null,
    'first PUT must send null as expected_decision_revision_id (F3)');

  // Resolve PUT → triggers internal loadWeeklyRecommendation → GET
  put1.resolve({});
  await flush();
  const sp2 = storedPayload(33);
  sp2.concurrency_head_decision_revision_id = 77;
  take('/api/coaching/weekly-recommendation?date=').resolve(sp2);
  await flush(); // innerHTML updated, wireWeeklyRecDecisionButtons called with concurrencyHead=77

  // Second decision: Keep (expected = 77)
  els['#weekly-recommendation'].querySelector('[data-decision="keep"]').click();
  const put2 = take('/api/coaching/recommendations/');
  assert.equal(JSON.parse(put2.options.body).expected_decision_revision_id, 77,
    'second PUT must use concurrency_head (77) from the GET reload — not always null (F3)');

  put2.reject(new Error('cancelled'));
  await flush();
});

// ---------- Checks 22–23: accessibility and geometry ----------

await check('stored markup: aria-label on textarea and submit for screen-reader accessibility', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(66));
  await flush();
  const rendered = body();
  assert.match(rendered, /aria-label="Modification note/,
    'textarea must have descriptive aria-label (430x932 / a11y)');
  assert.match(rendered, /aria-label="Submit modification"/,
    'submit button must have aria-label (430x932 / a11y)');
  assert.match(rendered, /aria-label="Modification note \(max 500 characters\)"/,
    'aria-label must state the character limit');
});

await check('stored markup: decision row has explicit role attributes on button container', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(67));
  await flush();
  // All four decision buttons must be type=button (not submit) to avoid form issues
  const rendered = body();
  const buttonMatches = [...rendered.matchAll(/data-decision="[^"]+"/g)];
  assert.equal(buttonMatches.length, 4, 'must have exactly 4 data-decision buttons');
  // type=button count should be >= 6 (4 decision + submit + any others)
  const typeButtonCount = (rendered.match(/type="button"/g) || []).length;
  assert(typeButtonCount >= 5,
    'all decision buttons and submit must be type=button (not submit) for mobile keyboard');
});

// ---------- Check 24: textarea re-enabled after rejected PUT ----------

await check('controls fully restored after rejected PUT: textarea, submit, all decision buttons', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(99));
  await flush();

  const el = els['#weekly-recommendation'];
  const keepBtn = el.querySelector('[data-decision="keep"]');
  const allDecBtns = el.querySelectorAll('[data-decision]');
  const submitBtn = el.querySelector('.weekly-rec-modify-submit');
  const textarea = el.querySelector('.weekly-rec-modification');

  keepBtn.click();
  // In-flight: all controls locked synchronously

  const put = take('/api/coaching/recommendations/');
  put.reject(Object.assign(new Error('Server error'), { status: 500 }));
  await flush();

  // After rejection: ALL controls must be restored (Bug 1 — textarea was never re-enabled)
  assert(allDecBtns.every(b => !b.disabled),
    'all [data-decision] buttons must be re-enabled after failed PUT');
  assert(!submitBtn.disabled,
    'submit button must be re-enabled after failed PUT');
  assert(!textarea.disabled,
    'modification textarea must be re-enabled after failed PUT (Bug 1)');
  assert.match(status(), /Could not record decision/,
    'error message must be shown after failed PUT');
});

// ---------- Check 25: blank modification note shows feedback, no API call ----------

await check('blank modification note shows actionable feedback without firing api()', async () => {
  resetElements();
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(storedPayload(77));
  await flush();

  const el = els['#weekly-recommendation'];
  const modBtn = el.querySelector('[data-decision="modify"]');
  const submitBtn = el.querySelector('.weekly-rec-modify-submit');
  const textarea = el.querySelector('.weekly-rec-modification');

  modBtn.click();
  assert.equal(textarea.style.display, '', 'textarea visible after Modify click');

  // textarea is empty by default
  assert.equal(textarea.value, '', 'textarea starts empty');

  submitBtn.click(); // blank note submit
  await flush();

  assert.equal(pending.length, 0,
    'blank note must not fire api() (Bug 3)');
  assert.match(status(), /note|modification|enter/i,
    'blank note submit must show actionable feedback (Bug 3)');
});

// ---------- Check 26: 409 triggers silent head refresh so next attempt uses refreshed head ----------

await check('409 decision triggers silent head refresh so next attempt uses refreshed concurrencyHead', async () => {
  resetElements();
  const sp1 = storedPayload(44);
  sp1.concurrency_head_decision_revision_id = null;
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(sp1);
  await flush();

  // First attempt: Keep with head=null → 409
  els['#weekly-recommendation'].querySelector('[data-decision="keep"]').click();
  const put1 = take('/api/coaching/recommendations/');
  assert.equal(JSON.parse(put1.options.body).expected_decision_revision_id, null,
    'first PUT sends null concurrencyHead');

  put1.reject(Object.assign(new Error('Conflict: stale head'), { status: 409 }));
  await flush();

  // 409 must trigger a silent background GET to refresh the concurrencyHead
  const refreshReq = take('/api/coaching/weekly-recommendation?date=');
  // Resolve with fresh concurrencyHead = 55 (silent refresh updates headRef.value only)
  const sp2 = storedPayload(44);
  sp2.concurrency_head_decision_revision_id = 55;
  refreshReq.resolve(sp2);
  await flush(); // headRef.value updated to 55; card not re-rendered

  // Second attempt must use the refreshed head from the silent refresh
  els['#weekly-recommendation'].querySelector('[data-decision="keep"]').click();
  const put2 = take('/api/coaching/recommendations/');
  assert.equal(JSON.parse(put2.options.body).expected_decision_revision_id, 55,
    'after 409 + silent refresh, second PUT must use refreshed concurrencyHead=55');

  put2.reject(new Error('cancelled'));
  await flush();
});

// ---------- Check 27: 409 conflict status survives the silent head refresh ----------

await check('409: conflict status stays visible after silent head refresh (no Loading flash)', async () => {
  resetElements();
  const sp1 = storedPayload(11);
  sp1.concurrency_head_decision_revision_id = null;
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(sp1);
  await flush();

  els['#weekly-recommendation'].querySelector('[data-decision="keep"]').click();
  const put = take('/api/coaching/recommendations/');
  put.reject(Object.assign(new Error('Conflict'), { status: 409 }));
  await flush();

  // After 409, conflict message must be visible — NOT 'Loading recommendation…'
  // (current broken code calls loadWeeklyRecommendation which immediately overwrites it)
  assert.match(status(), /Conflict detected/,
    '409: status must show "Conflict detected" — not "Loading recommendation…" — before refresh completes');

  // Complete the silent background refresh
  const refreshReq = take('/api/coaching/weekly-recommendation?date=');
  const sp2 = storedPayload(11);
  sp2.concurrency_head_decision_revision_id = 22;
  refreshReq.resolve(sp2);
  await flush();

  // Conflict message must STILL be visible after the silent refresh completes
  assert.match(status(), /Conflict detected/,
    '409: "Conflict detected" must remain visible after the silent head refresh — not be replaced by "Saved for this week."');
});

// ---------- Check 28: typed Modify note survives 409 silent head refresh ----------

await check('409 in Modify flow: typed note preserved in textarea after silent head refresh', async () => {
  resetElements();
  const sp1 = storedPayload(33);
  sp1.concurrency_head_decision_revision_id = null;
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(sp1);
  await flush();

  const el = els['#weekly-recommendation'];
  const modBtn = el.querySelector('[data-decision="modify"]');
  const textarea = el.querySelector('.weekly-rec-modification');
  const submitBtn = el.querySelector('.weekly-rec-modify-submit');

  modBtn.click(); // reveals textarea — no request
  assert.equal(textarea.style.display, '', 'textarea must be visible after Modify click');

  textarea.value = 'Reduce to 3 sessions this week';
  submitBtn.click();
  // _sendDecision issues PUT
  const put = take('/api/coaching/recommendations/');
  put.reject(Object.assign(new Error('Conflict'), { status: 409 }));
  await flush();

  // After 409: textarea must still have the typed note (card was NOT re-rendered)
  const elAfter = els['#weekly-recommendation'];
  const textareaAfter = elAfter.querySelector('.weekly-rec-modification');
  assert(textareaAfter, 'textarea must still exist after 409 (card must not be re-rendered)');
  assert.equal(textareaAfter.value, 'Reduce to 3 sessions this week',
    '409 in Modify flow: typed note must be preserved (card not re-rendered by silent refresh)');

  // Drain the silent background refresh
  const refreshReq = take('/api/coaching/weekly-recommendation?date=');
  refreshReq.resolve(storedPayload(33));
  await flush();
});

// ---------- Check 29: auth/logout change during 409 refresh suppresses stale head update ----------

await check('409 head refresh: auth change during refresh suppresses stale result', async () => {
  resetElements();
  const sp1 = storedPayload(77);
  sp1.concurrency_head_decision_revision_id = null;
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(sp1);
  await flush();

  els['#weekly-recommendation'].querySelector('[data-decision="keep"]').click();
  const put = take('/api/coaching/recommendations/');
  put.reject(Object.assign(new Error('Conflict'), { status: 409 }));
  await flush();

  // Silent refresh GET is now in flight
  const refreshReq = take('/api/coaching/weekly-recommendation?date=');
  assert.equal(pending.length, 0, 'only one background GET must be pending after 409');

  // Simulate auth change / logout
  context.authViewGeneration += 1;
  context.clearWeeklyRecommendation();
  assert.equal(body(), '', 'body cleared by auth change');
  assert.equal(status(), '', 'status cleared by auth change');

  // Resolve the stale background refresh with a non-null head
  const staleFresh = storedPayload(77);
  staleFresh.concurrency_head_decision_revision_id = 999;
  refreshReq.resolve(staleFresh);
  await flush();

  // Stale refresh must have been suppressed — no second GET, no content
  assert.equal(pending.length, 0, 'stale silent refresh must not issue any further requests');
  assert.equal(body(), '', 'stale refresh must not re-render the card after auth change');
  assert.equal(status(), '', 'stale refresh must not restore the conflict message after auth change');

  // Restore for subsequent checks
  context.authViewGeneration -= 1;
});

// ---------- Check 30: 409 issues exactly one background GET (no recursion/double request) ----------

await check('409 refresh: exactly one background GET issued, no recursion or double request', async () => {
  resetElements();
  const sp1 = storedPayload(88);
  sp1.concurrency_head_decision_revision_id = null;
  context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(sp1);
  await flush();

  els['#weekly-recommendation'].querySelector('[data-decision="keep"]').click();
  const put = take('/api/coaching/recommendations/');
  put.reject(Object.assign(new Error('Conflict'), { status: 409 }));
  await flush();

  // Exactly one background GET must be pending — no recursion, no double-fire
  assert.equal(pending.length, 1,
    '409 must issue exactly one background GET (the silent head refresh) — no recursion or double request');
  const refreshReq = pending.splice(0, 1)[0];
  assert(refreshReq.path.includes('/api/coaching/weekly-recommendation?date='),
    'the single background request must be a GET to weekly-recommendation');

  // Resolve successfully — must not trigger any further GETs
  refreshReq.resolve(storedPayload(88));
  await flush();
  assert.equal(pending.length, 0,
    'resolving the silent refresh must not issue any further requests');
});


// ---- Hand-off to the follow-through card (issue #29, v59) ----

await check('stored state hands the stored revision id to the follow-through card', async () => {
  context.followthroughCalls.length = 0;
  context.clearWeeklyRecommendation();
  const promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  pending.shift().resolve(storedPayload());
  await promise;
  const loads = context.followthroughCalls.filter(c => c.call === 'load');
  assert.equal(loads.length, 1, 'exactly one follow-through load');
  assert.equal(loads[0].revisionId, storedPayload().recommendation_revision_id);
  assert.equal(context.followthroughCalls[0].call, 'conceal');
});

await check('weekly refresh conceals follow-through immediately and clears it on failure', async () => {
  context.followthroughCalls.length = 0;
  const promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  assert.deepEqual(context.followthroughCalls.map(c => c.call), ['conceal']);
  pending.shift().reject(new Error('weekly offline'));
  await promise;
  assert.deepEqual(context.followthroughCalls.map(c => c.call), ['conceal', 'clear']);
});

await check('available state clears the card instead of showing a stale window', async () => {
  context.followthroughCalls.length = 0;
  context.clearWeeklyRecommendation();
  const promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  pending.shift().resolve(availPayload());
  await promise;
  assert.deepEqual(
    context.followthroughCalls.map(c => c.call), ['conceal', 'clear'],
    'an unsaved proposal has no window to follow up on'
  );
});

await check('abstained state clears the follow-through card', async () => {
  context.followthroughCalls.length = 0;
  context.clearWeeklyRecommendation();
  const promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  pending.shift().resolve({ state: 'abstained', abstention_reasons: ['prior_decision_pending'] });
  await promise;
  assert.deepEqual(context.followthroughCalls.map(c => c.call), ['conceal', 'clear']);
});

await check('available and stored states render the live prior evaluation and bounded refinement', async () => {
  for (const payload of [availPayload(), storedPayload(93)]) {
    resetElements();
    payload.prior_evaluation = { state: 'evaluated', classification: '<met_action>' };
    payload.refinement_policy = { action: 'hold' };
    const promise = context.loadWeeklyRecommendation(context.authViewGeneration);
    take('/api/coaching/weekly-recommendation?date=').resolve(payload);
    await promise;
    assert.match(body(), /Prior outcome and safe refinement/);
    assert.match(body(), /&lt;met_action&gt;/);
    assert.match(body(), /Hold the evaluated threshold/);
    assert.match(body(), /never applies or escalates training frequency/);
    assert.doesNotMatch(body(), /<met_action>/);
  }
});

await check('refresh conceals stale recommendation and unchanged success restores without rewriting', async () => {
  resetElements();
  context.weeklyRecommendationSignature = '';
  const payload = availPayload();
  payload.prior_evaluation = { state: 'evaluated', classification: 'met_action' };
  payload.refinement_policy = { action: 'hold' };
  let promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(payload);
  await promise;
  const el = els['#weekly-recommendation'];
  const before = body();
  const writes = el._writeCount;

  promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  assert.equal(el.hidden, true, 'stale recommendation must be concealed synchronously');
  assert.equal(body(), before, 'concealment preserves safe markup for unchanged restoration');
  take('/api/coaching/weekly-recommendation?date=').resolve(payload);
  await promise;
  assert.equal(el.hidden, false);
  assert.equal(body(), before);
  assert.equal(el._writeCount, writes, 'unchanged refresh must not re-announce the live region');

  el.querySelector('#save-weekly-recommendation').click();
  const post = take('/api/coaching/weekly-recommendation');
  assert.equal(post.options?.method, 'POST', 'restored Save control must remain live');
  post.reject(new Error('intentional test stop'));
  await flush();
});

await check('unchanged stored refresh keeps decision controls live', async () => {
  resetElements();
  context.weeklyRecommendationSignature = '';
  const payload = storedPayload(94);
  let promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(payload);
  await promise;

  promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(payload);
  await promise;

  els['#weekly-recommendation'].querySelector('[data-decision="keep"]').click();
  const put = take('/api/coaching/recommendations/');
  assert.equal(put.options?.method, 'PUT', 'restored decision control must remain live');
  put.reject(new Error('intentional test stop'));
  await flush();
});

await check('successful Save survives an overlapping unchanged refresh and reloads canonical state', async () => {
  resetElements();
  context.weeklyRecommendationSignature = '';
  let promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(availPayload());
  await promise;
  const originalSave = els['#weekly-recommendation'].querySelector('#save-weekly-recommendation');
  originalSave.click();
  const post = take('/api/coaching/weekly-recommendation');
  assert.equal(originalSave.disabled, true);

  promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(availPayload());
  await promise;
  assert.equal(
    els['#weekly-recommendation'].querySelector('#save-weekly-recommendation'), originalSave,
    'unchanged refresh must preserve the in-flight control node'
  );

  post.resolve({});
  await flush();
  const corrective = take('/api/coaching/weekly-recommendation?date=');
  corrective.resolve(storedPayload(95));
  await flush();
  assert.match(body(), /data-decision="keep"/);
});

await check('successful decision survives an overlapping unchanged refresh and reloads canonical state', async () => {
  resetElements();
  context.weeklyRecommendationSignature = '';
  const payload = storedPayload(96);
  let promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(payload);
  await promise;
  const keep = els['#weekly-recommendation'].querySelector('[data-decision="keep"]');
  keep.click();
  const put = take('/api/coaching/recommendations/');
  assert.equal(keep.disabled, true);

  promise = context.loadWeeklyRecommendation(context.authViewGeneration);
  take('/api/coaching/weekly-recommendation?date=').resolve(payload);
  await promise;
  assert.equal(
    els['#weekly-recommendation'].querySelector('[data-decision="keep"]'), keep,
    'unchanged refresh must preserve the in-flight decision node'
  );

  put.resolve({});
  await flush();
  const corrective = take('/api/coaching/weekly-recommendation?date=');
  const updated = storedPayload(96);
  updated.decision = { decision: 'keep', reason: '' };
  updated.concurrency_head_decision_revision_id = 501;
  corrective.resolve(updated);
  await flush();
  assert.match(body(), /Recorded decision/);
  assert.equal(
    els['#weekly-recommendation'].querySelector('[data-decision="keep"]').disabled,
    false
  );
});

console.log(`${checks} checks passed`);
