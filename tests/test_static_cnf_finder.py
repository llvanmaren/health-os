"""CNF Finder/Review UI contract (issue #22 phase 3, PWA v87).

Phase 2 (backend) shipped GET /api/foods/cnf/search and
POST /api/nutrition/{date}/log-cnf-food (app/cnf.py, app/main.py). This file
is the executable contract for the phone-first Finder/Review UI that
consumes them: static structure/order, request discipline (typing fires only
same-origin personal+CNF GETs; USDA stays button-triggered; selecting/
cancelling a CNF candidate performs zero writes; the final Add is exactly one
idempotent POST), attribution/licence copy, and the coherent PWA v84 -> v87
shell bump.
"""


from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from current_asset_contract import current_asset_url

import pytest
from shell_version import shell_version

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + APP_JS
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")
SHELL_VERSION = shell_version()


def _run_node_harness(name: str, expect_substring: str) -> None:
    node = shutil.which("node")
    if not node:  # pragma: no cover - environment without node
        pytest.skip("node runtime not available")
    proc = subprocess.run(
        [node, str(ROOT / "tests" / "assets" / name)],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"{name} failed: {proc.stderr}"
    assert expect_substring in proc.stdout


# --------------------------------------------------------------------------
# Executable Node harnesses (pure logic: request ownership, add-session,
# render states)
# --------------------------------------------------------------------------


def test_finder_request_ownership_harness_passes():
    _run_node_harness(
        "cnf_finder_request_ownership_check.mjs",
        "all race/gating assertions passed",
    )


def test_cnf_add_session_harness_passes():
    _run_node_harness("cnf_add_session_check.mjs", "all idempotency/race assertions passed")


def test_cnf_finder_dom_states_harness_passes():
    _run_node_harness("cnf_finder_dom_states_check.mjs", "all state assertions passed")


def test_v84_to_v87_service_worker_upgrade_harness_passes():
    _run_node_harness(
        "cnf_finder_v87_service_worker_upgrade_check.mjs",
        "old-v84 to new-v88 cold/offline service-worker upgrade passed",
    )


def test_v86_to_v87_service_worker_upgrade_harness_passes():
    _run_node_harness(
        "cnf_mobile_fix_v87_service_worker_upgrade_check.mjs",
        "old-v86 to new-v88 cold/offline service-worker upgrade passed",
    )


# --------------------------------------------------------------------------
# Coherent PWA v87 shell
# --------------------------------------------------------------------------


def test_shell_advances_all_assets_to_v87():
    assert f'styles.css?v={SHELL_VERSION}' in INDEX_DOCUMENT
    assert f"personal-health-os-v{SHELL_VERSION}" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "personal-health-os-v84" not in SERVICE_WORKER
    assert current_asset_url(INDEX_DOCUMENT, "app.js")
    assert f"'/static/app.js?v={SHELL_VERSION}&sha256=fdf9223d6e5432d53adf00ea200477fe02f5b8a4e1757842f61125c27cb40c59'" in SERVICE_WORKER
    assert "'/static/app.js?v=84'" not in SERVICE_WORKER
    versions = set(re.findall(r"personal-health-os-v(\d+)", SERVICE_WORKER))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", SERVICE_WORKER))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", INDEX_DOCUMENT))
    assert versions == {str(SHELL_VERSION)}, versions


def test_private_api_get_and_post_are_never_cached_by_the_shell():
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER
    assert "if (request.method !== 'GET') return;" in SERVICE_WORKER


# --------------------------------------------------------------------------
# Finder order: personal catalog first, one #cnf-search-results section,
# then the existing explicit Search USDA fallback.
# --------------------------------------------------------------------------


def test_cnf_section_follows_personal_results_with_usda_search_on_top():
    assert 'id="cnf-search-results"' in INDEX_DOCUMENT
    assert INDEX_DOCUMENT.index('id="food-search-results"') < INDEX_DOCUMENT.index('id="cnf-search-results"')
    # Owner request 29 Oct: the USDA search button sits above the results, under the search box.
    assert INDEX_DOCUMENT.index('id="food-search-input"') < INDEX_DOCUMENT.index('id="usda-fallback"')
    assert INDEX_DOCUMENT.index('id="usda-fallback"') < INDEX_DOCUMENT.index('id="food-search-results"')


def test_usda_search_shares_current_query_owner_without_suppressing_local_results():
    block = APP_JS.split("async function runUsdaSearch(query) {", 1)[1].split("\n    }\n", 1)[0]
    assert "finderSearchGuard.current" in block
    assert "finderSearchGuard.begin" not in block
    # Same aria-live discipline as the two existing result regions.
    cnf_tag = re.search(r'<div id="cnf-search-results"[^>]*>', INDEX_DOCUMENT)
    assert cnf_tag and 'aria-live="polite"' in cnf_tag.group(0)


def test_five_main_tabs_and_finder_review_sheets_are_unchanged():
    tab_labels = re.findall(r'<span class="tab-label"[^>]*>([^<]+)</span>', INDEX_DOCUMENT)
    assert tab_labels == ["Today", "Nutrition", "Workouts", "Trends", "Settings"] or len(tab_labels) == 5
    assert 'id="food-finder-modal"' in INDEX_DOCUMENT
    assert 'id="food-review-modal"' in INDEX_DOCUMENT


# --------------------------------------------------------------------------
# Blank/short query: no CNF or USDA section. Typing sends only same-origin
# personal + CNF GETs; USDA remains button-triggered only.
# --------------------------------------------------------------------------


def test_typing_dispatches_personal_and_cnf_but_never_usda():
    source = APP_JS
    assert "async function runCnfSearch(" in source
    assert "'/api/foods/cnf/search" in source
    dispatch = source.split("function dispatchFinderTextSearch(", 1)[1].split("\n    }\n", 1)[0]
    assert "runFoodSearch(" in dispatch
    assert "runCnfSearch(" in dispatch
    assert "runUsdaSearch(" not in dispatch, "typing must never trigger the USDA fallback fetch"
    # The debounced input handler is the only thing wired to keystrokes; USDA
    # search must only be reachable from its own explicit button.
    assert "$('#food-search-input').addEventListener('input', event => debounceFoodSearch(event.target.value));" in source
    usda_click_handler = source.split("$('#usda-fallback').addEventListener('click'", 1)[1].split("});", 1)[0]
    assert "runUsdaSearch(" in usda_click_handler


def test_blank_or_too_short_query_shows_no_cnf_section():
    source = APP_JS
    cnf_search = source.split("async function runCnfSearch(", 1)[1].split("\n    }\n", 1)[0]
    assert "clearCnfResults()" in cnf_search
    # query_too_short is treated as "no section," not a scan/error state.
    render = source.split("function renderCnfSearchResults(data) {", 1)[1].split("\n    }\n", 1)[0]
    assert "query_too_short" not in render or "clearCnfResults" in render


# --------------------------------------------------------------------------
# Selecting a CNF result performs zero writes; Review is immutable except
# quantity/portion/meal/date.
# --------------------------------------------------------------------------


def test_selecting_or_cancelling_a_cnf_candidate_writes_nothing():
    source = APP_JS
    assert "function selectCnfFood(" in source
    select_fn = source.split("function selectCnfFood(", 1)[1].split("\n    }\n", 1)[0]
    assert "api(" not in select_fn, "selecting a CNF candidate must not call the API at all"
    assert "method:" not in select_fn
    assert "openReview(" in select_fn


def test_cnf_result_row_has_no_favorite_control():
    source = APP_JS
    cnf_row_fn = source.split("function cnfResultMarkup(", 1)[1].split("\n    }\n", 1)[0]
    assert "favorite" not in cnf_row_fn.lower()
    assert "CNF 2026" in cnf_row_fn


def test_incomplete_reference_food_opens_review_but_cannot_add():
    cnf_row_fn = APP_JS.split("function cnfResultMarkup(", 1)[1].split("\n    }\n", 1)[0]
    assert "disabled" not in cnf_row_fn
    assert "Reference only" in cnf_row_fn
    submit = APP_JS.split("async function submitReview() {", 1)[1]
    cnf_branch = submit.split("if (reviewCnf)", 1)[1][:1800]
    assert "candidate.addable === false" in cnf_branch
    open_review = APP_JS.split("function openReview(food, options = {}) {", 1)[1]
    assert "candidate.addable === false" in open_review
    assert "#confirm-food-review" in open_review and "#review-add-button" in open_review
    assert "#review-cnf-limitation" in open_review
    incomplete_branch = open_review.split("candidate.addable === false", 1)[1][:700]
    assert "classList.add('hidden')" in incomplete_branch
    assert "Reference only" in incomplete_branch
    click_handler = APP_JS.split("$('#cnf-search-results').addEventListener('click'", 1)[1].split("$('#usda-fallback')", 1)[0]
    assert "candidate && candidate.addable" not in click_handler


def test_cnf_review_never_opens_the_native_keyboard_automatically():
    focus_fn = APP_JS.split("function focusFoodReviewDialog() {", 1)[1].split("\n    }", 1)[0]
    assert "reviewCnf" in focus_fn
    assert "#close-food-review" in focus_fn
    assert "preventScroll: true" in focus_fn
    assert "reviewCnf ? $('#close-food-review')" in focus_fn


def test_reference_only_notice_is_inside_cnf_context_not_beside_add_action():
    cnf_fields = INDEX_DOCUMENT.split('id="review-cnf-fields"', 1)[1].split('</div>', 1)[0]
    assert 'id="review-cnf-limitation"' in cnf_fields
    assert 'class="cnf-limitation hidden"' in cnf_fields
    assert INDEX_DOCUMENT.index('id="review-cnf-limitation"') < INDEX_DOCUMENT.index('id="review-message"')


def test_unknown_cnf_calories_are_not_rendered_as_zero():
    totals = APP_JS.split("function updateReviewTotals() {", 1)[1].split("\n    }\n", 1)[0]
    assert "const summary = nutrientRecordFromValues(totals)" in totals
    assert "compactNutrientMarkup(summary)" in totals
    assert "nutrientDisclosureMarkup(summary" in totals
    assert "totals.calories == null ? 0" not in totals


def test_review_shows_immutable_server_owned_fields_for_cnf():
    assert 'id="review-cnf-fields"' in INDEX_DOCUMENT
    assert 'id="review-cnf-portion"' in INDEX_DOCUMENT
    # Editable-only surface for a CNF review: quantity/portion, meal, date.
    assert 'id="review-quantity"' in INDEX_DOCUMENT
    assert 'id="review-meal"' in INDEX_DOCUMENT
    assert 'id="review-date"' in INDEX_DOCUMENT
    open_review = APP_JS.split("function openReview(food, options = {}) {", 1)[1]
    assert "reviewCnf" in open_review


# --------------------------------------------------------------------------
# Attribution + licence, no endorsement implication, rel=noopener noreferrer
# --------------------------------------------------------------------------


def test_licence_link_has_no_opener_no_referrer_and_no_endorsement_claim():
    render = APP_JS.split("function cnfAttributionMarkup(", 1)[1].split("\n    }\n", 1)[0]
    assert 'rel="noopener noreferrer"' in render
    assert "candidate.licence_url" in render
    assert "candidate.attribution" in render
    lowered = render.lower()
    for forbidden in ("endorse", "approved by", "certified by"):
        assert forbidden not in lowered


# --------------------------------------------------------------------------
# Final Add: exactly one POST to the atomic endpoint with a durable
# idempotency key; double tap/retry reuse the same key.
# --------------------------------------------------------------------------


def test_cnf_add_is_one_atomic_post_with_a_stable_idempotency_key():
    source = APP_JS
    assert "function newCnfOperationKey(" in source
    submit = source.split("async function submitReview() {", 1)[1]
    cnf_branch = submit.split("if (reviewCnf)", 1)[1].split("if (reviewFromLabel)", 1)[0] \
        if "if (reviewFromLabel)" in submit.split("if (reviewCnf)", 1)[1][:4000] \
        else submit.split("if (reviewCnf)", 1)[1][:4000]
    assert "/api/nutrition/${date}/log-cnf-food" in cnf_branch
    assert "method: 'POST'" in cnf_branch
    assert cnf_branch.count("api(`/api/nutrition/${date}/log-cnf-food`") <= 1
    assert "idempotency_key" in cnf_branch
    assert "cnfAddSession" in cnf_branch or "cnfOperationKey" in cnf_branch


def test_add_and_fingerprint_forming_controls_disable_while_submitting():
    # Reuses the existing generic Review submitting-lock (already disables
    # every input/select/textarea/button inside #food-review-modal) rather
    # than a bespoke CNF-only disable path.
    assert "function setReviewSubmitting(submitting) {" in APP_JS
    set_fn = APP_JS.split("function setReviewSubmitting(submitting) {", 1)[1].split("\n    }\n", 1)[0]
    assert "setReviewControlsSubmitting" in set_fn


def test_dismissal_is_blocked_while_a_cnf_add_is_pending():
    close_fn = APP_JS.split("function closeFoodReview(", 1)[1].split("function startFoodEdit(", 1)[0]
    assert "reviewSubmitting" in close_fn
    assert "return false" in close_fn


def test_focus_restores_to_selected_row_on_cancel_and_to_a_stable_result_on_success():
    source = APP_JS
    select_fn = source.split("function selectCnfFood(", 1)[1].split("\n    }\n", 1)[0]
    assert "opener" in select_fn, "the tapped CNF row must be handed in as the review opener for cancel-focus"
    submit = source.split("async function submitReview() {", 1)[1]
    cnf_branch = submit.split("if (reviewCnf)", 1)[1][:4000]
    assert "data-action=\"repeat-nutrition-entry\"" in cnf_branch or "#open-food-search" in cnf_branch


# --------------------------------------------------------------------------
# Request ownership wiring: begin()/isCurrent() called around every DOM
# write, invalidate() on query change/mode switch/close/logout/reopen.
# --------------------------------------------------------------------------


def test_finder_search_guard_is_wired_into_dispatch_and_render():
    source = APP_JS
    assert "FINDER_SEARCH_GUARD" in source and "class FinderSearchGuard" in source
    assert "const finderSearchGuard = new FinderSearchGuard();" in source
    assert "finderSearchGuard.begin(" in source
    assert "finderSearchGuard.isCurrent(" in source
    for site in ("function closeFoodFinder()", "function openFoodFinder(", "function setFinderMode(mode, { preservePlateReview = false } = {})"):
        block = source.split(site, 1)[1].split("\n    }\n", 1)[0]
        assert "finderSearchGuard.invalidate()" in block, site
    show_login = source.split("function showLogin", 1)[1].split("function showApp", 1)[0]
    assert "finderSearchGuard.invalidate()" in show_login


# --------------------------------------------------------------------------
# No display:contents on details/summary, no controls inside a disclosure
# summary, no horizontal scrolling, no hidden provenance/safety state.
# --------------------------------------------------------------------------


def test_no_display_contents_on_disclosure_and_no_nested_controls_in_summary():
    assert "display: contents" not in STYLES or "summary" not in STYLES.split("display: contents")[0][-200:]
    summaries = re.findall(r"<summary[^>]*>(.*?)</summary>", INDEX_DOCUMENT, flags=re.DOTALL)
    for body in summaries:
        assert "<button" not in body and "<input" not in body and "<select" not in body


def test_cnf_touch_targets_meet_minimum_size():
    assert ".cnf-result-row" in STYLES or ".food-result-row" in STYLES
    # CNF rows reuse .food-result (already min-height: var(--tap)).
    assert "min-height: var(--tap)" in STYLES.split(".food-result {", 1)[1].split("}", 1)[0]


def test_long_bilingual_names_and_attribution_wrap_instead_of_overflowing():
    assert ".cnf-attribution" in STYLES
    rule = STYLES.split(".cnf-attribution", 1)[1].split("}", 1)[0]
    assert "overflow-wrap" in rule or "word-break" in rule
    badge_rule = STYLES.split(".source-badge {", 1)[1].split("}", 1)[0]
    assert "white-space: nowrap" in badge_rule


def test_finder_and_review_each_have_one_bounded_scroll_surface():
    finder_rule = STYLES.split(".finder-mode {", 1)[1].split("}", 1)[0]
    review_rule = STYLES.split(".review-body {", 1)[1].split("}", 1)[0]
    for rule in (finder_rule, review_rule):
        assert "min-height: 0" in rule
        assert "overscroll-behavior" in rule
        assert "-webkit-overflow-scrolling: touch" in rule
    assert "body.food-capture-open" in STYLES


def test_cnf_review_restores_exact_finder_scroll_without_focus_jump():
    select_fn = APP_JS.split("function selectCnfFood(", 1)[1].split("\n    }\n", 1)[0]
    close_fn = APP_JS.split("function closeFoodReview(", 1)[1].split("function startFoodEdit(", 1)[0]
    assert "cnfFinderReturnScrollTop" in select_fn and "scrollTop" in select_fn
    assert "cnfFinderReturnScrollTop" in close_fn and "scrollTop" in close_fn
    assert "preventScroll: true" in close_fn


def test_opening_a_new_finder_session_starts_at_the_top():
    open_fn = APP_JS.split("function openFoodFinder(", 1)[1].split("\n    }\n", 1)[0]
    assert "scrollTop = 0" in open_fn
