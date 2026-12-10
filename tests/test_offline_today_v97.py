"""Focused v97 offline/Today/mobile-shell contracts."""
from pathlib import Path
import re
import shutil
import subprocess
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
INDEX = (STATIC / "index.html").read_text()
APP = (STATIC / "app.js").read_text()
CSS = (STATIC / "styles.css").read_text()
SW = (STATIC / "service-worker.js").read_text()
PRIMITIVES = (STATIC / "shared-primitives.js").read_text()


def test_v98_shell_cache_is_coherent_and_v97_is_absent():
    assert f"personal-health-os-v{SHELL_VERSION}" in SW
    assert "personal-health-os-v98" not in SW
    assert "personal-health-os-v96" not in SW
    for asset in ("styles.css", "label-capture.js", "meal-photo.js", "four-week-training-proposal.js", "vision-review.js", "shared-primitives.js", "app.js"):
        assert f"/static/{asset}?v={SHELL_VERSION}" in INDEX
        assert f"'/static/{asset}?v={SHELL_VERSION}" in SW


def test_request_boundary_has_typed_fail_closed_offline_write_guard():
    assert "class OfflineWriteError extends Error" in PRIMITIVES
    assert "this.code = 'OFFLINE_WRITE_BLOCKED'" in PRIMITIVES
    assert "isOnline" in PRIMITIVES
    fetch_at = PRIMITIVES.index("await fetchRequest")
    guard_at = PRIMITIVES.index("throw new OfflineWriteError")
    assert guard_at < fetch_at
    assert "!['GET', 'HEAD'].includes(method)" in PRIMITIVES
    assert "OfflineWriteError," in PRIMITIVES
    assert "isOnline: () => typeof navigator === 'undefined' || navigator.onLine !== false" in APP


def test_connectivity_owner_is_concise_quiets_duplicate_states_and_never_auto_retries():
    block = re.search(r"// >>> CONNECTIVITY_BANNER([\s\S]*?)// <<< CONNECTIVITY_BANNER", APP).group(1)
    # S21/B12 gave the sentence one home: a network error that is not an
    # `offline` event now resolves to the same copy, so it is a shared constant
    # the banner consumes rather than two literals that could drift apart.
    copy = re.search(r"// >>> FRIENDLY_COPY([\s\S]*?)// <<< FRIENDLY_COPY", APP).group(1)
    assert "const OFFLINE_RETRY_MESSAGE = 'Offline. Reconnect to load or save.';" in copy
    assert block.count("setConnectivityBanner(OFFLINE_RETRY_MESSAGE, 'offline')") == 2
    assert "Offline. Reconnect to load or save." not in block, (
        "the sentence must be the constant, not a third copy of the literal"
    )
    assert "Back online." in block
    assert "renderTodayStatusOffline()" in block
    assert "quietOfflineTopLevelStates()" in block
    assert "syncOnlineRequiredActions" in block
    online = re.search(r"function handleConnectivityOnline\(\) \{([\s\S]*?)\n    \}", block).group(1)
    for forbidden in ("loadStatus(", "loadHistory(", "loadGoals(", "fetch(", "api(", "submit"):
        assert forbidden not in online
    # S42 declares exactly two exceptions, each owned outside this block: a
    # workout save left pending goes again, and a session opened without
    # signal runs the normal sign-in check. Nothing else is refetched here.
    hooks = re.findall(r"if \(typeof (\w+) === 'function'\) (\w+)\(\);", online)
    assert [name for name, _ in hooks if name not in ("exposeTodayStatusRetry",)] == [
        "resumePendingWorkoutSave", "checkSignInAfterOfflineOpen",
    ]
    assert "exposeTodayStatusRetry()" in online


def test_today_offline_is_one_status_not_three_repeated_card_failures():
    block = re.search(r"function renderTodayStatusOffline\(\) \{([\s\S]*?)\n    \}", APP).group(1)
    assert block.count("Today's summary is unavailable offline.") == 1
    assert "Today's summary is unavailable offline." in block
    # S28/B14: the rows are no longer blanked. A row the server could not
    # refresh keeps the number the owner was reading a second earlier, and only
    # a row still holding a loading placeholder is cleared.
    assert "keepLastKnownTodayRail()" in block
    assert "setRailRow(" not in block
    assert "today-status-error" in block
    error = re.search(r"function renderTodayStatusError\([^)]*\) \{([\s\S]*?)\n    \}", APP).group(1)
    assert "navigator.onLine === false" in error
    assert "Couldn't load today's summary." in error
    # ...and the one apology is the banner's, written exactly once per path.
    assert error.count("Couldn't load today's summary.") == 1
    assert "setRailRow(" not in error
    assert "keepLastKnownTodayRail()" in error


def test_one_failed_today_read_writes_exactly_one_sentence():
    """B14 (designer #10, regular person #9; shots s04, p87).

    The six sentences were: the subtitle, the nutrition showcase, three rail
    rows and the banner -- plus the Up next card's two. Only the banner and
    the Up next card may speak, and the Up next card defers to the banner.
    """
    block = re.search(r"// >>> LAST_KNOWN_ON_FAILURE([\s\S]*?)// <<< LAST_KNOWN_ON_FAILURE", APP).group(1)
    for helper in ("isLoadingPlaceholder", "keepLastKnownText", "keepLastKnownTodayRail",
                   "keepLastKnownTodayShowcase", "keepLastKnownTodaySentence",
                   "todayStatusErrorVisible", "collapseTodayPlanError",
                   "rememberFoodLogged", "foodLoggedToday"):
        assert f"function {helper}(" in block, helper
    # Neither failure path invents a second apology anywhere on Today.
    for name in ("renderTodayStatusError", "renderTodayStatusOffline"):
        body = re.search(rf"function {name}\([^)]*\) \{{([\s\S]*?)\n    \}}", APP).group(1)
        assert "Couldn't load today's status." not in body
        assert "nutrition is unavailable" not in body
        assert "collapseTodayPlanError()" in body
    # The Up next card asks before it speaks.
    now_error = re.search(r"function renderNowCardError\(\) \{([\s\S]*?)\n    \}", APP).group(1)
    assert "if (todayStatusErrorVisible()) { renderNowCardFallback(null); return; }" in now_error
    # ...and it never reads "is food logged?" out of markup a refresh wipes:
    # clearTodayShowcase() deletes that attribute, so the fallback consults
    # the remembered day whenever the attribute is absent.
    fallback = re.search(r"function renderNowCardFallback\([^)]*\) \{([\s\S]*?)\n    \}", APP).group(1)
    assert "foodLoggedToday()" in fallback
    assert "marked === undefined" in fallback
    assert "const foodLogged = $('.today-nutrition-visual')" not in fallback
    nutrition = re.search(r"function renderTodayNutrition\([^)]*\) \{([\s\S]*?)\n    \}", APP).group(1)
    assert "rememberFoodLogged(data.today, !empty)" in nutrition


def test_a_failed_refresh_never_captions_data_that_is_on_screen():
    """B14 (p88): the two sentences that contradicted what the screen showed."""
    cardio = APP.split("async function loadCardioSessions", 1)[1].split("\n    }", 1)[0]
    assert "if (!cardioSessions.length) setMessage('#cardio-message'," in cardio
    week = re.search(r"async function loadWorkoutTabData\(\) \{([\s\S]*?)\n    \}", APP).group(1)
    assert "Loading this week" in week
    assert "restoreLastKnownWorkoutWeek();" in week
    overview = re.search(r"async function loadWorkoutOverview\(owns\) \{([\s\S]*?)\n    \}", APP).group(1)
    assert "This week is unavailable" not in overview
    assert "restoreLastKnownWorkoutWeek();" in overview
    # The week card leaves no empty box behind when nothing is known.
    assert ".workout-week-stats:empty { display: none; }" in CSS


def test_the_offline_sentence_has_one_home_on_the_screen():
    """B14 (p87, p88): five offline sentences on one screen, now one banner."""
    copy = re.search(r"// >>> FRIENDLY_COPY([\s\S]*?)// <<< FRIENDLY_COPY", APP).group(1)
    assert "function repeatsConnectivityBanner(text)" in copy
    assert "if (text !== OFFLINE_RETRY_MESSAGE) return false;" in copy
    writer = re.search(r"function setMessage\(id, text, kind = 'ok'\) \{([\s\S]*?)\n    \}", APP).group(1)
    assert "const message = friendlyMessage(text);" in writer
    assert "const muted = repeatsConnectivityBanner(message);" in writer
    assert "el.textContent = muted ? '' : message;" in writer


def test_offline_action_layer_is_accessible_and_preserves_domain_disabled_ownership():
    block = re.search(r"// >>> CONNECTIVITY_BANNER([\s\S]*?)// <<< CONNECTIVITY_BANNER", APP).group(1)
    assert "data-online-required" in INDEX
    assert "[data-online-required]" in block
    assert "aria-disabled" in block
    assert "offline-action-blocked" in block
    assert ".disabled =" not in block
    assert "event.preventDefault()" in block
    assert 'event.stopImmediatePropagation()' in APP


def test_all_photo_writes_cross_the_final_request_boundary_after_async_preparation():
    photo_send = APP.split('async function sendConfirmedVisionPhoto', 1)[1].split('// >>> MEAL_DRAFT', 1)[0]
    assert 'await window.VisionReview.sanitizedJpegBase64' in photo_send
    assert 'await api(endpoint, {' in photo_send
    assert 'fetch(endpoint' not in photo_send


def test_dynamic_server_actions_are_owned_and_new_nodes_are_synchronized_offline():
    required_dynamic_markers = (
        'data-action="delete-nutrition" data-server-write',
        'data-action="delete-body" data-server-write',
        'data-action="delete-workout" data-server-write',
        'id="save-weekly-recommendation" type="button" data-server-write',
        'data-decision="accept" data-server-write',
        'class="weekly-rec-modify-submit" type="button" data-server-write',
        'class="followthrough-confirm-yes followthrough-confirm-action" type="button" data-server-write',
        'data-meal-action="rename" data-server-write',
        'data-meal-action="archive" data-server-write',
        'data-pantry-op="restock" data-server-write',
        'data-pantry-op="archive" data-server-write',
        'data-shopping-op="purchase" data-online-required',
        'data-shopping-op="remove" data-server-write',
        'data-recipe-action="log" data-online-required',
        'data-recipe-action="edit" data-online-required',
        'data-recipe-action="rename" data-server-write',
        'data-recipe-action="archive" data-server-write',
        'data-favorite-index="${index}" data-server-write',
    )
    for marker in required_dynamic_markers:
        assert marker in APP, marker
    assert 'new MutationObserver(syncOnlineRequiredActions)' in APP
    assert "connectivityActionObserver.observe(document.body, { childList: true, subtree: true })" in APP
    canonical_shopping = APP.split('function shoppingItemRowElement', 1)[1].split('function renderCanonicalShoppingItem', 1)[0]
    assert "button.dataset.onlineRequired = ''" in canonical_shopping
    assert "button.dataset.serverWrite = ''" in canonical_shopping
    plate_estimate = APP.split('function renderPlateEstimate', 1)[1].split('async function sendConfirmedVisionPhoto', 1)[0]
    assert "find.dataset.onlineRequired = ''" in plate_estimate
    # Explicitly local controls must stay usable offline.
    for local_id in ("close-readiness", "cancel-workout", "discard-workout-draft", "label-discard", "plate-discard", "logout"):
        marker = re.search(fr'<(?:button|input)[^>]*id="{local_id}"[^>]*>', INDEX)
        assert marker, local_id
        assert "data-online-required" not in marker.group(0)


def test_mobile_day_loop_is_single_compact_column_through_430_and_two_by_two_above():
    assert re.search(r"\.day-loop-rail\s*\{[^}]*grid-template-columns:\s*repeat\(2, minmax\(0, 1fr\)\)", CSS, re.S)
    media = re.findall(r"@media \(max-width: 430px\) \{([\s\S]*?)\n\}", CSS)
    assert media
    mobile = "\n".join(media)
    assert re.search(r"\.day-loop-rail\s*\{[^}]*grid-template-columns:\s*minmax\(0, 1fr\)", mobile, re.S)
    row = re.search(r"\.day-loop-action-button\s*\{([^}]*)\}", mobile, re.S).group(1)
    assert re.search(r"min-height:\s*72px", row)
    assert re.search(r"grid-template-areas:\s*\"step copy action\"", row)
    pill = re.search(r"\.day-loop-action-button \.day-loop-action\s*\{([^}]*)\}", mobile, re.S).group(1)
    assert re.search(r"min-height:\s*(?:var\(--tap\)|44px)", pill)
    assert "white-space: normal" in pill
    assert "overflow-wrap: anywhere" in pill


def test_focused_node_contracts_pass():
    node = shutil.which("node")
    assert node
    for name, marker in (
        ("offline_request_boundary_v97_check.mjs", "offline request boundary: 8 checks passed"),
        ("offline_today_v96_service_worker_upgrade_check.mjs", "v96 fixture to v98 upgrade passed"),
    ):
        proc = subprocess.run([node, str(ROOT / "tests" / "assets" / name)], cwd=ROOT, text=True, capture_output=True)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert marker in proc.stdout
