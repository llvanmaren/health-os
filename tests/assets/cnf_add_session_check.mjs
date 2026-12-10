// Deterministic regression harness for CnfAddSession (issue #22 phase 3): the
// state machine behind the CNF Review's "Add to diary" button. Mirrors the
// already-accepted LabelReviewSession shape so double-tap, retry-with-the-
// same-key, and a superseded (new review opened) in-flight response are all
// provably handled without a DOM or network.
import fs from 'node:fs';
import assert from 'node:assert/strict';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const match = source.match(/\/\/ >>> CNF_ADD_SESSION([\s\S]*?)\/\/ <<< CNF_ADD_SESSION/);
assert.ok(match, 'CNF_ADD_SESSION marker block not found in app.js');
const CnfAddSession = new Function(`${match[1]}\nreturn CnfAddSession;`)();

// 1) A fresh review owns a fresh key; requestAdd() hands back the current
//    generation as a submission token.
{
  const session = new CnfAddSession();
  const gen = session.begin('cnf-key-1');
  const token = session.requestAdd();
  assert.equal(token, gen);
  assert.equal(session.key, 'cnf-key-1');
}

// 2) Double tap: a second requestAdd() while already submitting is refused,
//    so a rapid double-click can only ever produce one in-flight POST.
{
  const session = new CnfAddSession();
  session.begin('cnf-key-2');
  const first = session.requestAdd();
  assert.notEqual(first, null);
  const second = session.requestAdd();
  assert.equal(second, null, 'a second Add while submitting must be refused');
}

// 3) Retry after a recoverable error reuses the SAME key (no new begin()).
{
  const session = new CnfAddSession();
  session.begin('cnf-key-3');
  const token1 = session.requestAdd();
  assert.equal(session.fail(token1), true);
  const token2 = session.requestAdd();
  assert.notEqual(token2, null, 'a retry after failure must be allowed');
  assert.equal(session.key, 'cnf-key-3', 'the idempotency key must not change on retry');
}

// 4) A stale in-flight response (session discarded/re-begun) must not be
//    accepted as success or failure.
{
  const session = new CnfAddSession();
  session.begin('cnf-key-4');
  const staleToken = session.requestAdd();
  session.discard(); // user cancelled / a new review opened
  assert.equal(session.succeed(staleToken), false, 'a stale success must be rejected');
  assert.equal(session.fail(staleToken), false, 'a stale failure must be rejected');
}

// 5) Success is terminal: a subsequent stray response cannot re-fire it.
{
  const session = new CnfAddSession();
  session.begin('cnf-key-5');
  const token = session.requestAdd();
  assert.equal(session.succeed(token), true);
  assert.equal(session.succeed(token), false, 'success must be reported exactly once');
}

console.log('cnf add session: all idempotency/race assertions passed');
