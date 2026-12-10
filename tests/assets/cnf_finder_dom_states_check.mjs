// Deterministic DOM-state harness for the CNF Finder results section (issue
// #22 phase 3): loading, no-matches, not-imported, offline, error+retry, and
// a rendered result row with attribution + licence link. Extracts the real
// shipped render functions from app/static/app.js so this exercises exactly
// what ships, not a reimplementation.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const match = source.match(/\/\/ >>> CNF_FINDER_RENDER([\s\S]*?)\/\/ <<< CNF_FINDER_RENDER/);
assert.ok(match, 'CNF_FINDER_RENDER marker block not found in app.js');

class FakeElement {
  constructor() { this.innerHTML = ''; this.__cnf = undefined; }
}
const elements = { '#cnf-search-results': new FakeElement() };
function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
}
function fmtNutrient(value) {
  if (value == null || value === '' || isNaN(Number(value))) return null;
  const num = Number(value);
  return Number.isInteger(num) ? String(num) : String(Math.round(num * 10) / 10);
}
const context = {
  console,
  $: selector => elements[selector] ?? (() => { throw new Error(`unexpected selector ${selector}`); })(),
  escapeHtml,
  fmtNutrient,
};
vm.createContext(context);
vm.runInContext(`${match[1]}
this.__exports = {
  cnfResultMarkup, cnfAttributionMarkup, renderCnfSearchLoading, renderCnfSearchMessage,
  renderCnfSearchError, renderCnfSearchOffline, clearCnfResults, renderCnfSearchResults,
};`, context);
const fns = context.__exports;

const CANDIDATE = {
  reference_food_id: 1, food_code: 10, name_en: 'Apple, raw', name_fr: 'Pomme, crue',
  attribution: 'Contains information licensed under the Open Government Licence – Canada.',
  source_url: 'https://food-nutrition.canada.ca/cnf-fce/index-eng.jsp',
  licence_url: 'https://open.canada.ca/en/open-government-licence-canada',
  nutrients: { calories_kcal: 52 },
  portions: [{ portion_id: 100, label_en: '1 medium (182 g)', label_fr: '1 moyenne (182 g)', gram_weight: 182 }],
  addable: true,
  missing_requirements: [],
  review_fingerprint: 'a'.repeat(64),
};

// --- blank/short query and query_too_short: no CNF section -----------------
fns.clearCnfResults();
assert.equal(elements['#cnf-search-results'].innerHTML, '');
fns.renderCnfSearchResults({ available: false, reason: 'query_too_short', query: 'a', foods: [] });
assert.equal(elements['#cnf-search-results'].innerHTML, '', 'a too-short query must render no CNF section');

// --- loading: compact role=status ------------------------------------------
fns.renderCnfSearchLoading();
assert.match(elements['#cnf-search-results'].innerHTML, /role="status"/);
assert.match(elements['#cnf-search-results'].innerHTML, /Searching/i);

// --- not-imported: nothing, and still distinguishable from a no-match ------
// S21/B12. CNF is an optional reference import; when it is absent the finder
// used to answer every single search with a card stating a server
// configuration fact (visual review p19). It renders nothing now, and stale
// candidates from a previous query must not survive the switch. "No matches"
// below is the case that still speaks, which is what keeps the two apart.
elements['#cnf-search-results'].innerHTML = '<div>stale candidate markup</div>';
elements['#cnf-search-results'].__cnf = [CANDIDATE];
fns.renderCnfSearchResults({ available: false, reason: 'not_imported', query: 'apple', foods: [] });
assert.equal(elements['#cnf-search-results'].innerHTML, '', 'an un-imported CNF must render no card at all');
assert.equal(elements['#cnf-search-results'].__cnf.length, 0);
assert.doesNotMatch(elements['#cnf-search-results'].innerHTML, /not imported|isn.t imported/i);

// --- explicit no-matches (available true, empty foods) ----------------------
fns.renderCnfSearchResults({ available: true, query: 'zucchini', foods: [] });
assert.match(elements['#cnf-search-results'].innerHTML, /no cnf 2026 matches/i);
assert.equal(elements['#cnf-search-results'].__cnf.length, 0);

// --- offline: clears stale candidates, says reconnect -----------------------
elements['#cnf-search-results'].innerHTML = '<div>stale candidate markup</div>';
fns.renderCnfSearchOffline();
assert.doesNotMatch(elements['#cnf-search-results'].innerHTML, /stale candidate/);
assert.match(elements['#cnf-search-results'].innerHTML, /offline/i);
assert.match(elements['#cnf-search-results'].innerHTML, /reconnect/i);

// --- generic error: inline Retry, role=alert --------------------------------
fns.renderCnfSearchError();
assert.match(elements['#cnf-search-results'].innerHTML, /role="alert"/);
assert.ok(elements['#cnf-search-results'].innerHTML.includes('id="cnf-search-retry"'), 'a generic error must offer an inline Retry control');

// --- a real result row: name + "CNF 2026", no favorite control -------------
fns.renderCnfSearchResults({ available: true, query: 'apple', source_version: '2026', archive_sha256: 'x', foods: [CANDIDATE] });
const html = elements['#cnf-search-results'].innerHTML;
assert.match(html, /Apple, raw/);
assert.match(html, /CNF 2026/);
assert.doesNotMatch(html, /favorite-toggle/, 'CNF rows must not offer a favorite control before promotion');
assert.equal(elements['#cnf-search-results'].__cnf.length, 1);

// --- incomplete foods remain inspectable, but Review must own the Add block -
const INCOMPLETE = {
  ...CANDIDATE,
  reference_food_id: 2,
  name_en: 'Apple, Gala, raw, with skin',
  addable: false,
  missing_requirements: ['sugar_g'],
};
fns.renderCnfSearchResults({ available: true, query: 'apple', source_version: '2026', archive_sha256: 'x', foods: [INCOMPLETE] });
const incompleteHtml = elements['#cnf-search-results'].innerHTML;
assert.match(incompleteHtml, /button[^>]+data-cnf-index="0"/i, 'incomplete reference food must still open Review');
assert.doesNotMatch(incompleteHtml, /data-cnf-index="0"[^>]*disabled/i, 'reference rows must not silently become unclickable');
assert.match(incompleteHtml, /Reference only/i, 'non-addable status must be explicit before Review');

// --- attribution + licence URL, rel=noopener noreferrer, no endorsement ----
assert.ok(html.includes(CANDIDATE.attribution), 'the exact server attribution text must be shown');
assert.ok(html.includes(CANDIDATE.licence_url));
assert.match(html, /rel="noopener noreferrer"/);
assert.doesNotMatch(html.toLowerCase(), /endorse/);

console.log('cnf finder dom states: all state assertions passed');
