"""No-browser checks of the lifecycle harness, not native acceptance."""
import json
import subprocess
import pytest
import test_browser_nutrition_edit_lifecycle as lifecycle


class Pump:
    def __init__(self, monkeypatch, callback):
        self.now = 0
        self.waits = []
        self.callback = callback
        monkeypatch.setattr(lifecycle.time, 'monotonic', lambda: self.now / 1000)

    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)
        self.now += milliseconds
        self.callback(self.now)


def test_delayed_real_response_capture_is_waited_for(monkeypatch):
    held = []
    page = Pump(monkeypatch, lambda now: held.append('captured') if now == 275 else None)
    lifecycle.wait_for_save_state(page, lambda: len(held) == 1,
                                  lambda: {'held': len(held)}, 'capture', timeout_ms=500)
    assert page.now == 275  # Beyond the old 200ms assumption, not the entire deadline.
    assert held == ['captured']


def test_missing_capture_times_out_with_pending_diagnostic(monkeypatch):
    page = Pump(monkeypatch, lambda now: None)
    with pytest.raises(AssertionError, match='capture.*fetching'):
        lifecycle.wait_for_save_state(page, lambda: False,
                                      lambda: {'phase': 'fetching', 'held': 0},
                                      'capture', timeout_ms=210)
    assert page.now == 210
    assert sum(page.waits) == pytest.approx(210)
    assert 0 < page.waits[-1] <= 10 + 1e-9


def test_pending_post_release_completion_cannot_pass(monkeypatch):
    page = Pump(monkeypatch, lambda now: None)
    with pytest.raises(AssertionError, match='released save completion.*settled'):
        lifecycle.wait_for_save_state(page, lambda: False,
                                      lambda: {'started': 1, 'settled': 0},
                                      'released save completion', timeout_ms=100)
    assert page.now == 100


@pytest.mark.parametrize('reject', [False, True])
def test_probe_observes_entire_original_handler_without_masking_late_write(reject):
    # Node's EventTarget exercises the exact init script; no HTTP/native result
    # is synthesized or claimed. The late write deliberately models a regression.
    script = r"""
const assert = require('node:assert/strict');
global.window = global;
const originalAdd = EventTarget.prototype.addEventListener;
// Insert the fixed repository-owned probe verbatim, never external input.
PROBE;
const button = new EventTarget(); button.id = 'review-save-edit';
let release, bodyRead, calls = 0, owner = 'second owner', receiver, eventSeen;
const response = new Promise(resolve => {release = resolve});
const body = new Promise(resolve => {bodyRead = resolve});
const failure = new Error('original rejection');
const unhandled = new Promise(resolve => process.once('uncaughtException', resolve));
button.addEventListener('click', async function(event) {
  receiver = this; eventSeen = event; calls++;
  await response;
  await body;
  owner = 'stale overwrite';
  if (REJECT) throw failure;
});
assert.equal(EventTarget.prototype.addEventListener, originalAdd);
const event = new Event('click'); button.dispatchEvent(event);
assert.equal(receiver, button); assert.equal(eventSeen, event); assert.equal(calls, 1);
assert.deepEqual(window.__nutritionSaveCompletion, {started: 1, settled: 0});
(async () => {
  release(); await new Promise(resolve => setImmediate(resolve));
  assert.equal(window.__nutritionSaveCompletion.settled, 0, 'response alone is insufficient');
  assert.equal(owner, 'second owner');
  bodyRead(); await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(window.__nutritionSaveCompletion, {started: 1, settled: 1});
  assert.equal(owner, 'stale overwrite', 'observer must not hide a stale mutation');
  if (REJECT) assert.equal(await unhandled, failure, 'original failure stays observable');
  console.log('whole-handler completion and late write observed');
})().catch(error => {console.error(error); process.exitCode = 1});
""".replace('PROBE', lifecycle.SAVE_COMPLETION_PROBE).replace('REJECT', json.dumps(reject))
    result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'whole-handler completion and late write observed' in result.stdout
