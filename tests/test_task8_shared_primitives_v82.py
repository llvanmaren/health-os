"""Production-readiness Task 8: bounded shared frontend primitives (PWA v82).

These are contract + characterization tests for one behavior-preserving seam.
`app/static/shared-primitives.js` is a classic deferred script loaded immediately
before `app.js`; it owns exactly five primitives and nothing else:

    SessionExpiryPolicy + SESSION_EXPIRED_MESSAGE
    PwaUpdateState      + UPDATE_READY_MESSAGE
    DirtyFormTracker
    FoodCaptureFocusManager
    createApiClient + OfflineWriteError

`app.js` keeps the `api` function declaration, the mutable auth state, the
login/logout teardown, the update UI/blockers, the modal DOM/inert behavior, and
every domain renderer. The inventory tests below preserve the owner-accepted v82
surface plus the explicitly accepted later-slice additions. Slice 4 adds exactly
five saved-meal/recipe retry, status, and notes controls and their intended
listener substitutions. The accepted Nutrition/Today delta adds two static IDs,
one recovery selector/listener, and one lexical data-id (not DOM id) occurrence;
subtracting only these explicit additions preserves the baseline inventories.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

from current_asset_contract import current_asset_url

import pytest
from fastapi.testclient import TestClient

from app.main import app
from shell_version import shell_version

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")
WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")

SHELL_VERSION = shell_version()
PRIMITIVES_PATH = STATIC / "shared-primitives.js"

# Astra Slices 1-2 add body/Today Retry ownership and picker lifecycle controls;
# Slice 4 adds five saved-meal/recipe retry, status, and notes controls. Slice 5A
# adds semantic portion, destination, and catalog-details containers. v99 adds
# one explicit readiness-draft discard control and its click listener. v101 adds
# the bounded body-metric delete review, status, retry, and Undo controls plus the
# stable body-history focus return target. v102 adds the workout review/Undo
# controls, five explicit action listeners, and pagehide teardown.
# v103 adds independent manual summary review/Undo controls and six listeners.
# v105 adds workout date review and food commit context controls (eight IDs),
# five selector references, and one workout-date change listener. The owner
# uncertain-write guards add two buttons/IDs, two selectors, and two listeners.
# v106 adds one visible Today food destination ID and its selector reference.
STATIC_ID_COUNT = 541
STATIC_ID_SHA256 = "6864bd1f8f5357e660d3f155556b8c874d12c0e50363ef89da928e0fcfd33e3f"
# Accepted device repair removes only the diary's duplicate Undo data-id.
# This lexical inventory also matches data-id, not just actual DOM IDs.
GENERATED_ID_COUNT = 32
GENERATED_ID_SHA256 = "360310984646d38377a7654c774f8ddc609ecd30816a7e60f0c59a1bf3fa18f1"
SELECTOR_ID_COUNT = 448
SELECTOR_ID_SHA256 = "1d00021e1a23454dc2349517db8a32812b264288d9a8fc1835c72b363d593f24"
# Slice 4 adds one click listener: the inline Undo on a removed set.
LISTENER_COUNT = 262
LISTENER_SHA256 = "412447c8e07607c1c3404adc2dce136233a0ba296e00234cde20c9a4e5ee1cff"
LISTENER_TYPES = {'change': 24, 'click': 163, 'controllerchange': 1, 'dragend': 1, 'dragleave': 1, 'dragover': 1, 'dragstart': 1, 'drop': 1, 'focus': 1, 'focusin': 2, 'focusout': 1, 'hashchange': 1, 'input': 15, 'keydown': 9, 'load': 1, 'offline': 3, 'online': 3, 'pagehide': 9, 'pageshow': 2, 'pointercancel': 1, 'pointerdown': 2, 'pointerup': 1, 'reset': 2, 'resize': 1, 'scroll': 1, 'submit': 12, 'toggle': 1, 'visibilitychange': 1}

NAMESPACE_EXPORTS = (
    "SESSION_EXPIRED_MESSAGE",
    "SessionExpiryPolicy",
    "UPDATE_READY_MESSAGE",
    "PwaUpdateState",
    "DirtyFormTracker",
    "FoodCaptureFocusManager",
    "createApiClient",
    "OfflineWriteError",
    # S21/B12: the one place that knows the shape of a FastAPI `detail`, so a
    # pydantic 422 list stops reaching the screen as "[object Object]".
    "describeErrorDetail",
)


def _primitives() -> str:
    assert PRIMITIVES_PATH.is_file(), "Task 8 must add app/static/shared-primitives.js"
    return PRIMITIVES_PATH.read_text(encoding="utf-8")


def _digest(values: list[str]) -> str:
    return hashlib.sha256("\n".join(values).encode("utf-8")).hexdigest()


class _ScriptInventory(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.scripts.append(dict(attrs))


def _scripts() -> list[dict[str, str | None]]:
    parser = _ScriptInventory()
    parser.feed(INDEX)
    return parser.scripts


# --------------------------------------------------------------------------
# Script order and module system
# --------------------------------------------------------------------------


def test_shared_primitives_loads_immediately_before_the_application_script() -> None:
    sources = [script.get("src") for script in _scripts()]
    trends_loader = _scripts()[-3]
    assert "defer" in trends_loader and trends_loader.get("type") != "module"
    # The decoder is no longer a shell script: scanner.js fetches it, SRI pin
    # and all, on the first scanner open.
    assert not any("zxing" in (source or "") for source in sources)
    assert sources == [
        # S51: theme.js runs from <head> before the body (see test_cold_start_s15).
        current_asset_url(INDEX, "theme.js"),
        "/static/scanner.js",
        f"/static/label-capture.js?v={SHELL_VERSION}",
        f"/static/meal-photo.js?v={SHELL_VERSION}",
        f"/static/four-week-training-proposal.js?v={SHELL_VERSION}",
        f"/static/vision-review.js?v={SHELL_VERSION}",
        current_asset_url(INDEX, "weight-explorer.js"),
        current_asset_url(INDEX, "trends-exploration.js"),
        f"/static/shared-primitives.js?v={SHELL_VERSION}",
        current_asset_url(INDEX, "app.js"),
    ]
    # S51's theme.js (first) is the one non-deferred script; it touches no namespace app.js needs.
    assert all(("defer" in script or script.get("src") == sources[0]) and script.get("type") != "module" for script in _scripts())
    primitives_tag, app_tag = _scripts()[-2], _scripts()[-1]
    # Both are classic deferred scripts, so document order is execution order and
    # the namespace is guaranteed to exist before app.js runs.
    assert "defer" in primitives_tag, "shared-primitives.js must be deferred"
    assert "defer" in app_tag
    assert primitives_tag.get("type") != "module"
    assert app_tag.get("type") != "module"
    assert not re.search(r"\son[a-z]+\s*=", INDEX, flags=re.IGNORECASE)


def test_shared_primitives_is_a_classic_script_with_no_module_system() -> None:
    source = _primitives()
    assert not re.search(r"^\s*(?:import|export)\b", source, flags=re.MULTILINE)
    assert "require(" not in source
    assert "module.exports" not in source
    assert 'type="module"' not in INDEX
    assert "import(" not in source


# --------------------------------------------------------------------------
# Frozen namespace
# --------------------------------------------------------------------------


def test_shared_primitives_publishes_a_frozen_namespace_with_exact_exports() -> None:
    source = _primitives()
    assert "window.HealthOSSharedPrimitives" in source
    assert "Object.freeze(" in source
    for export in NAMESPACE_EXPORTS:
        assert re.search(rf"^\s*{export},?\s*$", source, flags=re.MULTILINE), export
    # No accidental extra surface: the namespace literal holds the five moved
    # primitives, the offline-write error type, the two public messages, and
    # the `detail` describer S21 added beside the request boundary that owns
    # the only other knowledge of an error payload's shape.
    literal = source.split("window.HealthOSSharedPrimitives", 1)[1]
    literal = literal.split("});", 1)[0]
    keys = re.findall(r"^\s{4}([A-Za-z_][\w]*),\s*$", literal, flags=re.MULTILINE)
    assert set(keys) == set(NAMESPACE_EXPORTS), keys
    assert len(keys) == len(NAMESPACE_EXPORTS)


def test_moved_primitives_left_app_js_and_now_live_in_shared_primitives() -> None:
    source = _primitives()
    moved = [
        "const SESSION_EXPIRED_MESSAGE =",
        "const SESSION_TRANSITION_PATHS =",
        "class SessionExpiryPolicy {",
        "const UPDATE_READY_MESSAGE =",
        "class PwaUpdateState {",
        "class DirtyFormTracker {",
        "class FoodCaptureFocusManager {",
        "function createApiClient(",
    ]
    for declaration in moved:
        assert declaration in source, f"shared-primitives.js must declare {declaration}"
        assert declaration not in APP_JS, f"app.js must not still declare {declaration}"


def test_shared_primitives_stops_at_the_required_boundary() -> None:
    """Nothing beyond the five primitives may move in this seam."""
    source = _primitives()
    # No DOM ownership, no renderers, no direct network or storage access.
    for forbidden in [
        "document.",
        "querySelector",
        "addEventListener",
        "localStorage",
        "sessionStorage",
        "innerHTML",
        "location.reload",
        "navigator.serviceWorker",
        "await fetch(",
    ]:
        assert forbidden not in source, f"shared-primitives.js must not contain {forbidden}"
    # Domain renderers and the update UI stay in app.js.
    for retained in [
        "function expireSession(path)",
        "function showLogin(",
        "// >>> PWA_UPDATE_BLOCKERS",
        "// >>> PWA_UPDATE_UI",
        "// >>> FOOD_CAPTURE_DIALOG_A11Y",
        "function setFoodCaptureActiveModal(modal)",
        "function renderStatus(",
        "function switchTab(targetId)",
    ]:
        assert retained in APP_JS, f"app.js must keep {retained}"
        assert retained not in source


def test_app_js_keeps_the_api_declaration_and_owns_mutable_auth_state() -> None:
    assert "async function api(path, options = {}) {" in APP_JS
    assert APP_JS.lstrip().startswith("let csrfToken = null;")
    assert "createApiClient({" in APP_JS
    # The single source of truth for the CSRF credential stays in app.js. The
    # module holds no mutable binding for it: it re-reads the app's live value
    # through the injected accessor on every request, so it can never go stale
    # or become a second source of truth.
    source = _primitives()
    assert "let csrfToken" not in source
    assert "var csrfToken" not in source
    assert source.count("const csrfToken = getCsrfToken();") == 1
    assignments = re.findall(r"(?<![\w.])csrfToken\s*=(?!=)", source)
    assert len(assignments) == 1, assignments
    assert "getCsrfToken:" in APP_JS
    # app.js declares the credential exactly once and nothing else does.
    assert APP_JS.count("let csrfToken") == 1


def test_existing_api_callers_are_untouched() -> None:
    """Every accepted caller still calls the same one-argument/two-argument api()."""
    calls = re.findall(r"(?<![\w.])api\(", APP_JS)
    # v101 adds the reviewed body correction commit; v102 replaces direct workout
    # DELETE with a reviewed workout delete review plus correction commit. v104
    # removes the unsafe historical-workout PUT-to-POST fallback.
    personal_editor = APP_JS.split('// >>> PERSONAL_FOOD_EDITOR', 1)[1].split('// <<< PERSONAL_FOOD_EDITOR', 1)[0]
    assert len(re.findall(r"(?<![\w.])api\(", personal_editor)) == 3
    select = APP_JS.split('async function selectUsdaFood(food)', 1)[1].split('function selectCnfFood', 1)[0]
    assert select.count('await api(`/api/foods/usda/${personalFdcId(food)}/personal-version`)') == 1
    assert select.count('await api(`/api/foods/${food.local_food_id}`)') == 1
    my_foods = APP_JS.split("// >>> MY_FOODS", 1)[1].split("// <<< MY_FOODS", 1)[0]
    assert len(re.findall(r"(?<![\w.])api\(", my_foods)) == 4
    photo_add = APP_JS.split('async function addPlateMeal()', 1)[1].split('async function sendConfirmedVisionPhoto', 1)[0]
    assert len(re.findall(r"(?<![\w.])api\(", photo_add)) == 1
    # S1 adds exactly two read-only overview callers: calendar-week totals and
    # Recent workout details. Keep the earlier caller count frozen.
    overview = APP_JS.split('async function loadWorkoutOverview(owns)', 1)[1].split('function renderSelectedWorkoutMeta', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", overview) == [
        'api(`/api/trends?end_date=${end}&days=7`).catch(() => null),',
        'api(`/api/workouts/${item.id}`).then(data => ({ ...item, sets: data.workout.sets, records: data.workout.records })).catch(() => item))),',
    ]
    correction = APP_JS.split('async function saveFoodEdit()', 1)[1].split('async function submitReview()', 1)[0]
    assert correction.count('api(`/api/foods/barcode/${reviewFood.barcode}/correction`') == 1
    recent = APP_JS.split('async function loadTodayRecentMeals(', 1)[1].split('function renderTodayStatus(', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", recent) == ['api(`/api/nutrition/${date}/entries`);']
    template_save = APP_JS.split('async function saveWorkoutAsTemplate()', 1)[1].split('function addExerciseGroup(', 1)[0]
    assert len(re.findall(r"(?<![\w.])api\(", template_save)) == 1
    assert "api('/api/workout-templates', { method: 'PUT'" in template_save
    previous = APP_JS.split('async function loadPreviousMealActions(', 1)[1].split('async function openPreviousMealReview(', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", previous) == ['api(`/api/nutrition/${sourceDate}/entries`);']
    # S13 adds exactly one caller: the owner's Approve / Not now on the one
    # weekly coaching suggestion, in its own COACHING_SUGGESTION block.
    suggestion = APP_JS.split('// >>> COACHING_SUGGESTION', 1)[1].split('// <<< COACHING_SUGGESTION', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", suggestion) == [
        "api('/api/coaching/weekly-suggestion/decision', {",
    ]
    # S13 step 2 adds exactly one more: the optional weekly note, in its own
    # COACHING_NOTE block. It is asked for after the card is already painted and
    # sends only the week and the suggestion id the card rendered.
    note = APP_JS.split('// >>> COACHING_NOTE', 1)[1].split('// <<< COACHING_NOTE', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", note) == [
        "api('/api/coaching/weekly-note', {",
    ]
    # S17 adds exactly three callers, all inside its own CARDIO_SESSIONS block:
    # the read-only list, one create-or-edit write, and one delete.
    cardio = APP_JS.split('// >>> CARDIO_SESSIONS', 1)[1].split('// <<< CARDIO_SESSIONS', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", cardio) == [
        "api('/api/cardio-sessions');",
        "api(editing ? `/api/cardio-sessions/${editing}` : '/api/cardio-sessions', {",
        "api(`/api/cardio-sessions/${sessionId}`, { method: 'DELETE' });",
    ]
    # S19 adds exactly five callers, all inside its own DAILY_CHECKLIST block:
    # the read-only day view, one tick, one add-or-rename, one archive-or-restore
    # and one reorder. Every write re-reads the day from its own reply.
    checklist = APP_JS.split('// >>> DAILY_CHECKLIST', 1)[1].split('// <<< DAILY_CHECKLIST', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", checklist) == [
        "api('/api/checklist');",
        "api(`/api/checklist/items/${itemId}/check`, {",
        "api(editing ? `/api/checklist/items/${editing}` : '/api/checklist/items', {",
        "api(`/api/checklist/items/${itemId}`, {",
        "api(`/api/checklist/items/${itemId}/position`, {",
    ]
    # S18 adds exactly three more, all inside its own SLEEP_NIGHTS block: the
    # read-only list, one save that edits the morning it is given, and one
    # delete. The PUT shares the save caller because moving a night to another
    # morning is the only thing the save cannot say as a POST.
    sleep = APP_JS.split('// >>> SLEEP_NIGHTS', 1)[1].split('// <<< SLEEP_NIGHTS', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", sleep) == [
        "api('/api/sleep-nights');",
        "api(moving ? `/api/sleep-nights/${editing}` : '/api/sleep-nights', {",
        "api(`/api/sleep-nights/${nightId}`, { method: 'DELETE' });",
    ]
    # S18B adds exactly one more, in its own WEIGHT_SHEET block: Today's Weight
    # row writes the weigh-in through the body-metrics route that already owns
    # it. No new endpoint, and the Trends re-weigh form's own callers are
    # untouched above.
    weight_sheet = APP_JS.split('// >>> WEIGHT_SHEET', 1)[1].split('// <<< WEIGHT_SHEET', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", weight_sheet) == [
        "api('/api/body-metrics', {",
    ]
    # S42 adds exactly three, all inside its own WORKOUT_SAVE_RETRY block: the
    # keyed create (the one the save path used to make inline, now sent and
    # re-sent from here) and the two existing history reads an old locked
    # draft is checked against.
    retry = APP_JS.split('// >>> WORKOUT_SAVE_RETRY', 1)[1].split('// <<< WORKOUT_SAVE_RETRY', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", retry) == [
        "api('/api/history?limit=30');",
        'api(`/api/workouts/${encodeURIComponent(candidate.id)}`);',
        "api('/api/workouts', { method: 'POST', body: pending.body, ...(controller ? { signal: controller.signal } : {}) }),",
    ]
    # S46 adds exactly seven, all inside its own S46_QUICK_ADD block: the one-tap
    # add's review and commit (the batch contract Review food already uses),
    # Undo's read, review and commit of the existing reviewed Delete, and the two
    # read-only diary days behind Repeat yesterday when Add food opens on Today.
    quick = APP_JS.split('// >>> S46_QUICK_ADD', 1)[1].split('// <<< S46_QUICK_ADD', 1)[0]
    assert re.findall(r"(?<![\w.])api\(`[^`]*`", quick) == [
        "api(`/api/nutrition/${date}/batch-review`",
        "api(`/api/nutrition/${owner.date}/batch`",
        "api(`/api/nutrition/entries/${id}/edit`",
        "api(`/api/nutrition/entries/${id}/correction-review`",
        "api(`/api/nutrition/entries/${id}/correction`",
        "api(`/api/nutrition/${sourceDate}/entries`",
        "api(`/api/nutrition/${date}/entries`",
    ]
    assert len(re.findall(r"(?<![\w.])api\(", quick)) == 7
    # S52 adds exactly one, inside its own LIFT_HISTORY block: the read-only
    # history of the one lift whose name was tapped in the session. The Trends
    # strength chart reads the same route through the weight explorer's own
    # injected reader, so it adds no caller here.
    lift = APP_JS.split('// >>> LIFT_HISTORY', 1)[1].split('// <<< LIFT_HISTORY', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", lift) == [
        "api(`/api/exercises/history?exercise=${encodeURIComponent(clean)}&limit=5`);",
    ]
    # S53 adds exactly three, inside the one-tap food Undo: the same entry read,
    # correction review and correction commit the restore sheet already made,
    # now run back to back by the client (no new route).
    undo = APP_JS.split('async function undoNutritionEntryDeletion(', 1)[1].split('\n    }\n', 1)[0]
    assert re.findall(r"(?<![\w.])api\([^\n]*", undo) == [
        "api(`/api/nutrition/entries/${id}/edit`);",
        "api(`/api/nutrition/entries/${id}/correction-review`, { method:'POST', body:JSON.stringify(body) });",
        "api(`/api/nutrition/entries/${id}/correction`, { method:'POST', body:JSON.stringify(submitted) });",
    ]
    assert len(calls) - 3 - 1 - 7 - 1 - 1 - 1 - 1 - 1 - 3 - 5 - 3 - 1 - 3 == 107  # One bounded, read-only Today diary projection.
    assert len(calls) - 3 - 1 - 7 - 1 - 1 - 1 - 1 - 1 - 3 - 2 - 4 - 1 - 2 - 1 - 3 - 5 - 3 - 1 - 3 == 94, len(calls)
    assert "apiClient(path, options)" in APP_JS


# --------------------------------------------------------------------------
# Coherent PWA v82 shell
# --------------------------------------------------------------------------


def test_v82_shell_precaches_shared_primitives_before_the_application_script() -> None:
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in WORKER
    assert f"'/static/shared-primitives.js?v={SHELL_VERSION}'" in WORKER
    assert f"'/static/app.js?v={SHELL_VERSION}&sha256=fdf9223d6e5432d53adf00ea200477fe02f5b8a4e1757842f61125c27cb40c59'" in WORKER
    shell = re.search(r"const APP_SHELL = \[([\s\S]*?)\];", WORKER)
    assert shell
    entries = re.findall(r"'([^']+)'", shell.group(1))
    assert entries.index(f"/static/shared-primitives.js?v={SHELL_VERSION}") + 1 == entries.index(
        f"/static/app.js?v={SHELL_VERSION}&sha256=fdf9223d6e5432d53adf00ea200477fe02f5b8a4e1757842f61125c27cb40c59"
    ), "the precache order must mirror the document load order"


def test_every_shell_version_anchor_advanced_coherently_to_v82() -> None:
    assert current_asset_url(INDEX, "styles.css")
    versions = set(re.findall(r"personal-health-os-v(\d+)", WORKER))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", WORKER))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", INDEX))
    assert versions == {str(SHELL_VERSION)}, versions


def test_shared_primitives_is_served_verbatim_under_script_src_self() -> None:
    with TestClient(app) as client:
        csp = client.get("/").headers["content-security-policy"]
        response = client.get(f"/static/shared-primitives.js?v={SHELL_VERSION}")

    script_policy = csp.split("script-src ", 1)[1].split(";", 1)[0]
    assert script_policy.split() == ["'self'"], "no inline-script allowance may be reintroduced"
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(("text/javascript", "application/javascript"))
    assert response.content == PRIMITIVES_PATH.read_bytes()


# --------------------------------------------------------------------------
# Bounded inventory characterization: v82 plus declared v83 loading IDs
# --------------------------------------------------------------------------


def test_generated_element_id_inventory_is_unchanged() -> None:
    # S7 reuses the existing review editor; no generated IDs/data-IDs added.
    generated = sorted(re.findall(r'\bid="([^"\n]*)"', APP_JS))
    recovery = APP_JS.split("function renderNutritionEntryRecovery(", 1)[1].split("\n    function", 1)[0]
    undo = re.findall(r'<button[^>]*data-action="undo-nutrition-entry"[^>]*>', recovery)
    assert len(undo) == 1
    # The dedicated recovery renderer is the sole Undo DOM-template owner.
    assert re.findall(r'<button[^>]*data-action="undo-nutrition-entry"[^>]*>', APP_JS) == undo
    assert 'data-id="${entry.id}"' in undo[0]
    assert not re.search(r'(?<![\w-])id=', undo[0])
    assert re.findall(r'\bid="([^"\n]*)"', recovery) == ["${entry.id}"]
    generated.remove("${entry.id}")
    # S26/B19: Edit/Duplicate/Delete moved behind one overflow toggle per diary
    # entry. The toggle carries the row's data-id so the actions it reveals are
    # unambiguous, and it mints no element id — the menu is its next sibling.
    overflow = re.findall(r'<button[^>]*data-action="entry-actions"[^>]*>', APP_JS)
    assert len(overflow) == 1
    assert 'aria-expanded="false"' in overflow[0]
    assert re.findall(r'\bid="([^"\n]*)"', overflow[0]) == ["${entry.id}"]
    assert not re.search(r'(?<![\w-])id=', overflow[0])
    assert 'class="entry-actions-menu"' in APP_JS
    generated.remove("${entry.id}")
    # This historical regex also counts data-id. S1 adds one on the Recent
    # disclosure to preserve its open state when detail hydration rerenders it.
    disclosures = re.findall(r'<details class="workout-history-detail"[^>]*>', APP_JS)
    assert len(disclosures) == 1
    assert re.findall(r'\bid="([^"\n]*)"', disclosures[0]) == ["${item.id}"]
    assert not re.search(r'(?<![\w-])id=', disclosures[0])
    # S17: a cardio row carries three data-ids — its own, Edit's and Delete's —
    # and mints no element id at all. This historical regex counts data-id too.
    cardio = APP_JS.split('// >>> CARDIO_SESSIONS', 1)[1].split('// <<< CARDIO_SESSIONS', 1)[0]
    assert re.findall(r'\bid="([^"\n]*)"', cardio) == ['${escapeHtml(String(item.id))}'] * 3
    assert not re.search(r'(?<![\w-])id="', cardio)
    for _ in range(3):
        generated.remove('${escapeHtml(String(item.id))}')
    # S19: a checklist row carries one data-id, each editor row four and each
    # archived row one. The block mints no element id either.
    checklist = APP_JS.split('// >>> DAILY_CHECKLIST', 1)[1].split('// <<< DAILY_CHECKLIST', 1)[0]
    assert re.findall(r'\bid="([^"\n]*)"', checklist) == [
        '${escapeHtml(String(item.id))}', *['${id}'] * 5
    ]
    assert not re.search(r'(?<![\w-])id="', checklist)
    generated.remove('${escapeHtml(String(item.id))}')
    for _ in range(5):
        generated.remove('${id}')
    assert len(generated) == GENERATED_ID_COUNT + 1
    generated.remove("${item.id}")
    assert len(generated) == GENERATED_ID_COUNT
    assert _digest(generated) == GENERATED_ID_SHA256
    # The extracted module renders nothing, so it may not mint an ID at all.
    assert not re.findall(r'\bid="', _primitives())


def test_event_listener_inventory_is_unchanged() -> None:
    assert APP_JS.count("document.querySelector('#settings-panel').addEventListener('click', event => {") == 1
    listeners = sorted(re.findall(r"addEventListener\(\s*'([^']+)'", APP_JS))
    assert APP_JS.count('$(\'#nutrition-entry-recovery\').addEventListener(\'click\', event => {\n      const button = event.target.closest(\'button[data-action="undo-nutrition-entry"]\');\n      if (button) undoNutritionEntryDeletion(button.dataset.id, button)\n        .catch(err => setMessage(\'#nutrition-message\', err.message, \'error\'));\n    });') == 1
    listeners.remove("click")
    listeners.remove("click")  # S3 delegated Settings child navigation.
    assert APP_JS.count("$('#finder-label-mode').addEventListener('click', event => {") == 1
    listeners.remove("click")  # S6b Photo Label/Meal choice; existing capture owners.
    assert APP_JS.count("window.addEventListener('pagehide', () => weightExplorer.clear());") == 1
    assert APP_JS.count("window.addEventListener('pageshow', event => {\n      if (event.persisted) weightExplorer.load();") == 1
    listeners.remove("pagehide")
    listeners.remove("pageshow")
    assert APP_JS.count("    [...REVIEW_CUSTOM_MAP.map(([s]) => s), '#review-name-input', '#review-brand-input', '#review-serving-label-input'].forEach(selector => $(selector).addEventListener('input', () => {\n      if (personalFoodEditor && !personalFoodEditor.submitted) { personalFoodEditor.review = null; $('#personal-food-changes').textContent = ''; syncPersonalEditor(); }\n    }));") == 1
    listeners.remove("input")
    my_foods = APP_JS.split('// >>> MY_FOODS', 1)[1].split('// <<< MY_FOODS', 1)[0]
    assert re.findall(r"addEventListener\(\s*'([^']+)'", my_foods) == ['submit', 'click', 'click', 'click']
    for added in ('submit', 'click', 'click', 'click'):
        listeners.remove(added)
    assert APP_JS.count("window.addEventListener('pagehide', () => trendsExploration.clear());") == 1
    assert APP_JS.count("window.addEventListener('pageshow', event => {\n      if (event.persisted) trendsExploration.load();") == 1
    listeners.remove("pagehide")
    listeners.remove("pageshow")
    # v116 added these three date-navigation listeners; preserve the frozen inventory.
    for handler in (
        "$('#nutrition-previous-day').addEventListener('click', () => navigateNutritionDay(-1));",
        "$('#nutrition-next-day').addEventListener('click', () => navigateNutritionDay(1));",
        "$('#nutrition-today').addEventListener('click', () => {\n      setSelectedDiaryDate(localDateYmd());\n      $('#nutrition-date').dispatchEvent(new Event('change'));\n      $('#nutrition-day-picker').open = false;\n      $('#nutrition-day-label').focus();\n    });",
    ):
        assert APP_JS.count(handler) == 1
        listeners.remove("click")
    # v117 adds live photo-item input, removal and explicit Add listeners.
    for handler, event in (
        ("input.addEventListener('input', () => {", 'input'),
        ("remove.addEventListener('click', () => {", 'click'),
        ("$('#plate-add').addEventListener('click', addPlateMeal);", 'click'),
    ):
        photo = APP_JS.split('function renderPlateEstimate(payload)', 1)[1].split('async function sendConfirmedVisionPhoto', 1)[0]
        assert photo.count(handler) == 1
        listeners.remove(event)
    # S2 selection details add one native listener factory for the existing
    # body Edit/Delete flows, without minting IDs or adding API callers.
    assert APP_JS.count("button.addEventListener('click', () => action === 'Edit'") == 1
    listeners.remove('click')
    # S6 friendly labels follow native input/change without changing transport.
    for event in ('input', 'change'):
        assert APP_JS.count(f"document.addEventListener('{event}', sync);") == 1
        listeners.remove(event)
    # v129 retires exactly four confirmation clicks; retain the frozen inventory.
    for kind in ('label', 'plate'):
        for action in ('cancel', 'send'):
            assert f"$('#{kind}-confirm-{action}').addEventListener(" not in APP_JS
            listeners.append('click')
        assert APP_JS.count(
            f"$('#{kind}-analyse').addEventListener('click', () => requestVisionConfirmation('{kind}'));"
        ) == 1
    # Lifter slice: explicit rest skip, RPE preference, per-row RPE and template save.
    for selector, event in (("$('#rest-skip')", 'click'), ("$('#workout-rpe-enabled')", 'change'),
                            ("$('#save-workout-template')", 'click'), ("row.querySelector('.rpe-picker')", 'click')):
        assert APP_JS.count(f"{selector}.addEventListener('{event}'") == 1
        listeners.remove(event)
    # Fast logging retires only the manual interstitial click.
    assert "$('#finder-manual-start').addEventListener(" not in APP_JS
    listeners.append('click')
    # S14 data export: one control press and one teardown of the blob URL the
    # downloaded file was handed to the browser through.
    for handler, event in (
        ("$('#export-data').addEventListener('click', downloadDataExport);", 'click'),
        ("window.addEventListener('pagehide', clearDataExportBlob);", 'pagehide'),
    ):
        assert APP_JS.count(handler) == 1
        listeners.remove(event)
    # S17 cardio: one Add, one Cancel, one form submit and one delegated list.
    for handler, event in (
        ("$('#add-cardio').addEventListener('click', () => openCardioForm(null));", 'click'),
        ("$('#cardio-cancel').addEventListener('click', () => {", 'click'),
        ("$('#cardio-form').addEventListener('submit', event => {", 'submit'),
        ("$('#cardio-list').addEventListener('click', event => {", 'click'),
    ):
        assert APP_JS.count(handler) == 1, handler
        listeners.remove(event)
    # S26/B19: Escape closes the diary entry's overflow menu where it stands,
    # without leaving the row or disturbing any sheet.
    for handler, event in (
        ("$('#nutrition-diary').addEventListener('keydown', event => {", 'keydown'),
        # S48: the menu is now a popover over the rows, so focus leaving it for
        # another control (Tab out) folds it instead of leaving it on top.
        ("$('#nutrition-diary').addEventListener('focusout', foldEntryActionsOnFocusLeave);", 'focusout'),
    ):
        assert APP_JS.count(handler) == 1, handler
        listeners.remove(event)
    # S19 checklist: one delegated Today list, one editor form, its Cancel and
    # one delegated editor list. The card's own Settings link is a navigation,
    # so it is handled by the Today panel's existing delegated listener.
    for handler, event in (
        ("$('#checklist-items').addEventListener('click', event => {", 'click'),
        ("$('#checklist-form').addEventListener('submit', event => {", 'submit'),
        ("$('#checklist-cancel').addEventListener('click', () => {", 'click'),
        ("$('#checklist-editor-list').addEventListener('click', event => {", 'click'),
    ):
        assert APP_JS.count(handler) == 1, handler
        listeners.remove(event)
    # S18 sleep: one rail row opens the sheet, one Close, one form submit, one
    # Delete, the sheet's own Escape/Tab trap, and the two time fields echoing
    # the length of the night being typed.
    for handler, event in (
        ("$('#today-log-sleep').addEventListener('click', openSleepSheet);", 'click'),
        ("$('#close-sleep').addEventListener('click', () => closeSleepSheet());", 'click'),
        ("$('#sleep-form').addEventListener('submit', event => {", 'submit'),
        ("$('#delete-sleep').addEventListener('click', deleteSleepNight);", 'click'),
        ("document.addEventListener('keydown', handleSleepDialogKeydown);", 'keydown'),
        ("$('#sleep-bed-time').addEventListener('input', renderSleepLengthEcho);", 'input'),
        ("$('#sleep-wake-time').addEventListener('input', renderSleepLengthEcho);", 'input'),
        # S20: the morning field is the one input that can change which night
        # the sheet is about, so it is followed rather than only read on Save.
        ("$('#sleep-wake-date').addEventListener('change', handleSleepWakeDateChange);", 'change'),
    ):
        assert APP_JS.count(handler) == 1, handler
        listeners.remove(event)
    # S18B: the note grows with what was typed into it, and Today's Weight row
    # opens its own sheet instead of the Trends disclosure — Close, submit, one
    # input that retires the idempotency key when a field is corrected, and the
    # sheet's own Escape/Tab trap, bound exactly as the sleep sheet's is.
    for handler, event in (
        ("$('#sleep-note').addEventListener('input', growSleepNote);", 'input'),
        ("$('#close-weight-sheet').addEventListener('click', () => closeWeightSheet());", 'click'),
        ("$('#weight-sheet-form').addEventListener('submit', event => {", 'submit'),
        ("$('#weight-sheet-form').addEventListener('input', () => { weightSheetKey = null; });", 'input'),
        ("document.addEventListener('keydown', handleWeightSheetKeydown);", 'keydown'),
    ):
        assert APP_JS.count(handler) == 1, handler
        listeners.remove(event)
    # Ledger slice 3 declares two listeners: the per-exercise "Edit sets"
    # toggle that is the only thing revealing .remove-set, and the one-shot
    # animationend that takes .just-done off a popped check.
    # Slice 4 declares two more: the per-exercise "Plates" toggle and the bar
    # label that cycles 20 / 15 / 10 kg on this device.
    for handler, event in (
        ("group.querySelector('.edit-sets').addEventListener('click', event => {", 'click'),
        ("check?.addEventListener('animationend', () => row.classList.remove('just-done'), { once: true });", 'animationend'),
        ("group.querySelector('.plates-toggle').addEventListener('click', togglePlatesStrip);", 'click'),
        ("$('#plates-bar').addEventListener('click', () => {", 'click'),
        # Slice 6: a history row's own toggle is what fades its body in, and
        # the one-shot animationend that clears `.just-opened` again.
        ("el.querySelectorAll('.workout-history-detail').forEach(row => row.addEventListener('toggle', markHistoryRowOpened));", 'toggle'),
        ("if (body) body.addEventListener('animationend', () => row.classList.remove('just-opened'), { once: true });", 'animationend'),
    ):
        assert APP_JS.count(handler) == 1, handler
        listeners.remove(event)
    # S30 declares one more: the keypad dock publishes its own height, the
    # rest band's height and the headroom the sticky exercise title parks
    # under, and a rotation changes all three at once.
    for handler, event in (
        ("window.addEventListener('resize', syncWorkoutDockMetrics);", 'resize'),
    ):
        assert APP_JS.count(handler) == 1, handler
        listeners.remove(event)
    # S31 declares one more, and it is passive: the dock closes with the set
    # it belongs to. Scrolled far enough from the exercise, the keypad was
    # still docked over an unrelated page and still reserving its own height
    # at the end of it -- the owner's "a black area appears at the bottom".
    for handler, event in (
        ("window.addEventListener('scroll', handleWorkoutScrollAway, { passive: true });",
         'scroll'),
    ):
        assert APP_JS.count(handler) == 1, handler
        listeners.remove(event)
    listeners.sort()
    assert len(listeners) == LISTENER_COUNT
    assert _digest(listeners) == LISTENER_SHA256
    assert Counter(listeners) == LISTENER_TYPES
    assert "addEventListener" not in INDEX
    assert "addEventListener" not in _primitives()


# --------------------------------------------------------------------------
# Executable Node harnesses
# --------------------------------------------------------------------------

HARNESSES = {
    "shared_primitives_namespace_check.mjs": "shared primitives namespace:",
    "shared_primitives_api_client_check.mjs": "shared primitives api client:",
    "shared_primitives_v82_service_worker_upgrade_check.mjs": (
        "old-v81 to new-v83 cold/offline service-worker upgrade passed"
    ),
}


@pytest.mark.parametrize("harness_name,expected", sorted(HARNESSES.items()))
def test_task8_node_harness_passes(harness_name: str, expected: str) -> None:
    node = shutil.which("node")
    assert node, "node runtime required for the Task 8 shared-primitives harnesses"
    harness = ROOT / "tests/assets" / harness_name
    assert harness.exists(), harness
    proc = subprocess.run(
        [node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False
    )
    assert proc.returncode == 0, f"{harness_name} failed:\n{proc.stdout}\n{proc.stderr}"
    assert expected in proc.stdout


