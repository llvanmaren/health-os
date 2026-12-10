"""Static contract for non-destructive session expiry and PWA upgrades (Task 5).

Two client defects motivated this slice:

* every API ``401`` was handled ad hoc, so an expired session could leave the
  in-memory CSRF token and rendered private content in place, or strand the
  user on a screen with no explanation;
* ``controllerchange`` reloaded the page unconditionally, so a deployment could
  destroy an open review sheet, a half-typed form, or an in-progress workout.

These tests pin the shipped source contract; the deterministic Node harnesses
under ``tests/assets`` drive the extracted state machines.
"""

import re
import shutil
import subprocess

from pathlib import Path

from current_asset_contract import current_asset_url

import pytest
from shell_version import shell_version

ROOT = Path(__file__).resolve().parents[1]
INDEX_DOCUMENT = (ROOT / "app/static/index.html").read_text()
INDEX_PRIMITIVES = (ROOT / "app/static/shared-primitives.js").read_text()
INDEX_SCRIPT = (ROOT / "app/static/app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_PRIMITIVES + "\n" + INDEX_SCRIPT


SHELL_VERSION = shell_version()

HARNESSES = [
    "vision_confirmation_check.mjs",
    "session_expiry_check.mjs",
    "session_expiry_teardown_check.mjs",
    "pwa_update_state_check.mjs",
    "update_ready_dom_check.mjs",
    "pantry_purchase_v75_service_worker_upgrade_check.mjs",
    "pantry_shopping_v74_dom_check.mjs",
    "pantry_purchase_v75_dom_check.mjs",
    # Pins the media contract this slice changed. It had no pytest wrapper at
    # all, so a full green suite could hide a broken vision harness; it is run
    # from here now precisely so that cannot happen again.
    "vision_review_dom_check.mjs",
]


@pytest.mark.parametrize("harness_name", HARNESSES)
def test_task5_node_harness_passes(harness_name: str) -> None:
    node = shutil.which("node")
    assert node, "node runtime required for the Task 5 session/PWA harnesses"
    harness = ROOT / "tests/assets" / harness_name
    assert harness.exists(), harness
    proc = subprocess.run(
        [node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False
    )
    assert proc.returncode == 0, f"{harness_name} failed:\n{proc.stdout}\n{proc.stderr}"


def test_shell_and_cache_advance_coherently_to_v75() -> None:
    """Every versioned anchor must agree; a half-bumped shell serves mixed assets."""
    sw = (ROOT / "app/static/service-worker.js").read_text()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in sw
    assert current_asset_url(INDEX, "styles.css")
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in sw
    for asset in ("label-capture.js", "meal-photo.js",
                  "four-week-training-proposal.js", "vision-review.js"):
        assert f"'/static/{asset}?v={SHELL_VERSION}'" in sw, asset
    versions = set(re.findall(r"personal-health-os-v(\d+)", sw))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", sw))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", INDEX))
    assert versions == {str(SHELL_VERSION)}, versions
    # The cache name must advance exactly once: never reuse a shipped name.
    assert "personal-health-os-v69" not in sw
    assert "?v=69" not in INDEX and "?v=69" not in sw


def test_update_media_clearing_follows_the_non_destructive_rule() -> None:
    """Media is cleared when the shell is replaced, not when the signal lands.

    Clearing on the signal destroyed a local photo the user was still working on
    while the page kept running, which is exactly what this slice forbids.
    """
    handler = INDEX.split("function handleServiceWorkerUpdate() {", 1)[1].split("\n    }", 1)[0]
    for call in ("clearVisionSession", "clearLocalLabelMedia", "clearLocalMealPhoto"):
        assert call not in handler, f"{call} must not fire on the update signal itself"
    reload_fn = INDEX.split("function reloadForUpdate() {", 1)[1].split("\n    }", 1)[0]
    assert "clearUpdateMedia();" in reload_fn
    assert reload_fn.index("clearUpdateMedia();") < reload_fn.index("window.location.reload()")
    # An unfinished local photo workflow defers the update instead of dying.
    blockers = INDEX.split("function collectUpdateBlockers() {", 1)[1].split("\n    }", 1)[0]
    for marker in ("media:label-photo", "media:plate-photo", "media:vision-review"):
        assert marker in blockers, marker


def test_submitting_a_form_does_not_mark_it_clean() -> None:
    """A request leaving is not a save succeeding.

    Clearing on ``submit`` would let a deployment reload over input whose save
    failed or is still in flight. A successful mutation handler, explicit reset,
    or sign-out may clear the form only after that transition is known.
    """
    assert not re.search(r"addEventListener\('submit',[^\n]*dirtyForms\.clear", INDEX)
    reset_handler = INDEX.split("appCard.addEventListener('reset'", 1)[1].split("\n    }, true);", 1)[0]
    assert "dirtyForms.clear(formId);" in reset_handler
    assert "editingBodyMetricId = null;" in reset_handler
    body_save = INDEX.split("function bodyOperationRequest() {", 1)[1].split("\n    $('#body-form')", 1)[0]
    assert "formRevision: dirtyForms.revision('body-form')," in body_save
    assert "dirtyForms.clearIfUnchanged('body-form', operation.formRevision);" in body_save
    assert body_save.index("api(operation.path") < body_save.index("dirtyForms.clearIfUnchanged('body-form'")
    body_submit = INDEX.split("$('#body-form').addEventListener('submit'", 1)[1].split("\n    });", 1)[0]
    assert "event.preventDefault();" in body_submit
    assert "submitBodyMetric();" in body_submit
    show_login = INDEX.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    assert "document.querySelectorAll('#app-card form').forEach(form => form.reset());" in show_login
    assert "editingBodyMetricId = null;" in show_login
    assert "dirtyForms.clearAll();" in show_login


def test_session_expiry_policy_block_is_exported_from_the_shell() -> None:
    assert "// >>> SESSION_EXPIRY" in INDEX
    assert "// <<< SESSION_EXPIRY" in INDEX
    assert "class SessionExpiryPolicy" in INDEX


def test_every_401_reaches_the_central_expiry_handler() -> None:
    """Private-data 401s expire sessions; login recovery owns its 401s."""
    handled = re.findall(r"status === 401", INDEX)
    routed = re.findall(r"status === 401\) (?:\{ )?expireSession", INDEX)
    # Since Task 8 the shared API client owns one of those branches. It does not
    # decide anything itself: it hands the path straight back to app.js, which
    # wires the injected hook to the very same ``expireSession``.
    injected = re.findall(r"status === 401\) (?:\{ )?onUnauthorized\(path\)", INDEX)
    assert len(injected) == 1
    assert "onUnauthorized: path => { expireSession(path); }," in INDEX
    # ``loadStatus`` keeps its own 401 branch so a cold start without a cookie
    # stays silent instead of announcing an expiry that never happened.
    cold_start = INDEX.count(
        "if (!expireSession('/api/auth/status')) showLogin();"
    )
    assert cold_start == 1
    login_block = INDEX.split("let csrfToken = null;", 1)[1].split("const statusSummary", 1)[0]
    login_recovery = len(re.findall(r"status === 401", login_block))
    assert login_recovery == 3
    assert len(handled) == len(routed) + len(injected) + cold_start + login_recovery, (
        "every 401 branch must be owned by expiry or bounded login recovery"
    )


def test_the_shared_wrapper_clears_private_state_before_the_login_surface() -> None:
    show_login = INDEX.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    body = show_login.strip().splitlines()
    assert body[0].strip().startswith("//"), "the teardown order deserves an explanation"
    assert "csrfToken = null;" in show_login
    assert "clearVisionSession('SESSION_END')" in show_login
    assert "clearLocalLabelMedia('LOGOUT')" in show_login
    assert "clearLocalMealPhoto('LOGOUT')" in show_login
    # The credential must be dropped before any awaited work can run.
    assert show_login.index("csrfToken = null;") < show_login.index("loginCard.classList.remove")


def test_update_ready_affordance_exists_and_is_reachable() -> None:
    """The Node harness stubs ``$``, so only this can catch a missing element.

    Every id the shell wires a listener to must actually be in the document, or
    the inline script throws at load and the whole app dies.
    """
    for element_id in ("update-ready", "update-ready-detail", "update-ready-apply", "update-ready-later"):
        assert f'id="{element_id}"' in INDEX, element_id
    banner = INDEX.split('<div id="update-ready"', 1)[1].split("</div>", 1)[0]
    assert 'role="status"' in banner, "the affordance must announce itself"
    assert 'aria-live="polite"' in banner, "...politely, without stealing focus"
    assert 'class="update-ready hidden"' in INDEX, "it starts concealed"
    assert "<button type=\"button\" id=\"update-ready-apply\">" in INDEX
    # It must be a sibling of #app-card: the food-capture flow marks appCard's
    # children inert, which would make a nested affordance unreachable.
    assert INDEX.index('<div id="update-ready"') < INDEX.index('<section id="app-card"')
    assert INDEX.index('<div id="update-ready"') > INDEX.index('<main class="shell">')


def test_update_ready_is_styled_above_dialogs_and_keeps_tap_targets() -> None:
    css = (ROOT / "app/static/styles.css").read_text()
    assert ".update-ready {" in css
    rule = css.split(".update-ready {", 1)[1].split("}", 1)[0]
    assert "position: fixed" in rule
    # Above the modal backdrop (60) and the workout keypad (80), so the control
    # stays visible in exactly the states that caused the deferral.
    assert "z-index: 90" in rule
    assert ".update-ready-actions button { min-height: var(--tap); }" in css


def test_controllerchange_no_longer_reloads_unconditionally() -> None:
    assert "window.location.reload()" not in INDEX.split("// >>> PWA_UPDATE_UI", 1)[0], (
        "the only reload path must be the update state machine's"
    )
    assert INDEX.count("navigator.serviceWorker.addEventListener('controllerchange'") == 1
    assert "addEventListener('controllerchange', handleServiceWorkerUpdate)" in INDEX
    assert "visionControllerChangeHandled" not in INDEX, "the ad hoc reload guard is replaced"


def test_logout_ends_the_session_epoch_before_the_network_round_trip() -> None:
    logout = INDEX.split("$('#logout').addEventListener('click'", 1)[1].split("\n    });", 1)[0]
    assert "sessionExpiry.invalidate();" in logout
    assert logout.index("sessionExpiry.invalidate();") < logout.index("await api('/api/auth/logout'")
    assert logout.index("csrfToken = null;") < logout.index("await api('/api/auth/logout'")
