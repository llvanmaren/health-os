// Deterministic regression harness for the Finder's latest-request ownership
// guard (issue #22 phase 3). Covers personal-catalog, CNF, and USDA search
// requests sharing one ownership record: generation, auth/view epoch, the
// visible Finder mode, and the normalized query must all still match the
// *live* state before a response is allowed to reach the DOM — not just the
// captured snapshot from when the request was dispatched.
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';

const source = fs.readFileSync(path.join(process.cwd(), 'app/static/app.js'), 'utf8');
const match = source.match(/\/\/ >>> FINDER_SEARCH_GUARD([\s\S]*?)\/\/ <<< FINDER_SEARCH_GUARD/);
assert.ok(match, 'FINDER_SEARCH_GUARD marker block not found in app.js');
const FinderSearchGuard = new Function(`${match[1]}\nreturn FinderSearchGuard;`)();

function live(overrides = {}) {
  return { authGeneration: 1, mode: 'search', query: 'apple', ...overrides };
}

// 1) Monotonic generations: a newer begin() supersedes an older token even
//    against otherwise-matching live state.
{
  const guard = new FinderSearchGuard();
  const tokenA = guard.begin(live());
  const tokenB = guard.begin(live());
  assert.notEqual(tokenA, tokenB);
  assert.equal(guard.isCurrent(tokenA, live()), false, 'superseded token A must not be current');
  assert.equal(guard.isCurrent(tokenB, live()), true, 'the newest token B must be current');
}

// 2) Out-of-order responses: A dispatched, then B dispatched (query changed);
//    even if A's response resolves LAST, it must never be treated as current.
{
  const guard = new FinderSearchGuard();
  const tokenA = guard.begin(live({ query: 'apple' }));
  const tokenB = guard.begin(live({ query: 'apples' }));
  // B resolves first.
  assert.equal(guard.isCurrent(tokenB, live({ query: 'apples' })), true);
  // A resolves late.
  assert.equal(guard.isCurrent(tokenA, live({ query: 'apples' })), false, 'a late response for A must never render');
}

// 3) A mode switch invalidates a token even without an explicit invalidate()
//    call, by re-checking *live* mode rather than trusting the captured one.
{
  const guard = new FinderSearchGuard();
  const token = guard.begin(live({ mode: 'search' }));
  assert.equal(guard.isCurrent(token, live({ mode: 'search' })), true);
  assert.equal(guard.isCurrent(token, live({ mode: 'scan' })), false, 'a mode switch must invalidate the in-flight request');
}

// 4) A query change (fresh keystroke) invalidates a token by live query.
{
  const guard = new FinderSearchGuard();
  const token = guard.begin(live({ query: 'apple' }));
  assert.equal(guard.isCurrent(token, live({ query: 'apple pie' })), false, 'a changed query must invalidate the in-flight request');
}

// 5) Auth/session epoch change (logout/expiry) invalidates every token.
{
  const guard = new FinderSearchGuard();
  const token = guard.begin(live({ authGeneration: 1 }));
  assert.equal(guard.isCurrent(token, live({ authGeneration: 2 })), false, 'a session change must invalidate the in-flight request');
}

// 6) Explicit invalidate() (close finder / new finder open) drops any token.
{
  const guard = new FinderSearchGuard();
  const token = guard.begin(live());
  guard.invalidate();
  assert.equal(guard.isCurrent(token, live()), false, 'invalidate() must drop the current token');
  assert.equal(guard.isCurrent(null, live()), false, 'a null token is never current');
}

console.log('cnf finder request ownership: all race/gating assertions passed');
