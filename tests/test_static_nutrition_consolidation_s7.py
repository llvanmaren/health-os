"""Static regression tests for S7 — Nutrition reorder + capture consolidation.

Nutrition now leads with one coherent capture entry (Search/Scan/Manual as
modes of the same food finder, matching the pattern the "Can't scan? Add a
custom food" link already used), then the diary, with Copy a past
day/meal, Saved meals, Recipes, and the manual day-totals fallback
collapsed below. Redundant manual Refresh buttons are removed app-wide
wherever switchTab()'s tab-entry refresh (or an existing change-triggered
refresh) already guarantees a current read.
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import re
import shutil
import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")


def _region(start_marker, end_marker, text=INDEX):
    return text.split(start_marker, 1)[1].split(end_marker, 1)[0]


def _nutrition_region():
    return _region('<section id="nutrition-panel"', '<section id="trends-panel"')


def test_capture_card_leads_before_dashboard_diary_and_collapsed_tools():
    nutrition = _nutrition_region()
    capture_index = nutrition.index('id="open-food-search"')
    dashboard_index = nutrition.index('id="nutrition-dashboard"')
    diary_index = nutrition.index('id="nutrition-diary"')
    copy_index = nutrition.index('class="copy-nutrition-card"')
    saved_index = nutrition.index('class="saved-meals-card"')
    recipes_index = nutrition.index('class="recipes-card"')
    manual_totals_index = nutrition.index('class="manual-nutrition-card"')
    # S39: the day's summary group ends with its Add food button, before the diary.
    assert dashboard_index < capture_index < diary_index < copy_index
    assert copy_index < saved_index < recipes_index < manual_totals_index


def test_single_coherent_capture_entry_no_duplicate_top_level_tiles():
    nutrition = _nutrition_region()
    # Exactly one primary capture affordance in the tab body (the finder
    # modal's own internal Search/Scan/Manual tabs are a different DOM
    # region and are not "duplicated competing primary areas").
    assert nutrition.count('class="capture-action') == 1
    assert 'id="open-barcode-scan"' not in nutrition
    assert 'id="nutrition-entry-form"' not in INDEX
    assert 'class="manual-food-details"' not in INDEX
    assert 'id="food-meal"' not in INDEX
    assert 'id="food-calories"' not in INDEX
    assert 'id="food-name"' not in INDEX
    # The manual day-totals fallback is a distinct capability (whole-day
    # override, not per-food capture) and must survive unchanged.
    assert 'id="nutrition-form"' in nutrition
    assert 'id="copy-latest-nutrition"' in nutrition


def test_finder_modal_keeps_manual_mode_and_adds_local_label_mode_as_fourth_tab():
    finder = _region('id="food-finder-modal"', '<section id="food-review-modal"')
    assert 'id="finder-mode-search"' in finder
    assert 'id="finder-mode-scan"' in finder
    assert 'id="finder-mode-manual"' in finder
    assert 'id="finder-mode-label"' in finder
    assert finder.count('role="tab"') == 4
    assert 'id="finder-manual-mode"' in finder
    assert 'id="finder-manual-start"' not in finder


def test_manual_tab_reuses_the_existing_review_custom_food_flow():
    fn = _region("function setFinderMode(mode, { preservePlateReview = false } = {}) {", "\n    }\n")
    assert "manual" in fn
    assert "$('#finder-manual-mode')" in fn
    assert "openReview({ name: '', source: 'user' }, { custom: true, meal: $('#finder-meal').value })" in fn


def test_review_modal_gains_an_optional_notes_field_used_on_submit():
    review = _region('id="food-review-modal"', '<section id="repeat-review-modal"')
    assert 'id="review-notes-input"' in review
    submit = _region("async function submitReview() {", "\n    }\n")
    assert "$('#review-notes-input')" in submit
    assert "notes: ''" not in submit


def test_five_redundant_refresh_buttons_removed_app_wide():
    for element_id in (
        "refresh-nutrition-diary",
        "refresh-saved-meals",
        "refresh-recipes",
        "refresh-workouts",
        "refresh-history",
    ):
        assert f'id="{element_id}"' not in INDEX, f"{element_id} button markup must be removed"
        assert f"$('#{element_id}')" not in INDEX, f"{element_id} must have no remaining JS wiring"


def test_saved_and_recipe_archived_toggles_still_self_refresh():
    # These controls already re-fetch on 'change'; removing their
    # neighboring Refresh button must not touch that existing contract.
    assert "$('#saved-meals-archived').addEventListener('change'" in INDEX
    assert "$('#recipes-archived').addEventListener('change'" in INDEX


def test_tab_entry_refresh_still_covers_every_panel_that_lost_a_refresh_button():
    switch_tab = _region("function switchTab(targetId) {", "function renderList")
    assert "if (targetId === 'nutrition-panel')" in switch_tab
    assert "loadNutritionDiary()" in _region("if (targetId === 'nutrition-panel')", ";\n      if", switch_tab)
    workouts_switch = _region("if (targetId === 'workouts-panel')", "if (targetId === 'nutrition-panel')", switch_tab)
    assert "loadWorkoutTabData()" in workouts_switch
    trends_switch = _region("if (targetId === 'trends-panel')", "if (targetId === 'workouts-panel')", switch_tab)
    assert "loadHistory().catch" in trends_switch
    assert "loadCurrentSplitAudit(authViewGeneration)" in trends_switch


def test_repeat_review_focus_fallback_no_longer_targets_a_removed_refresh_button():
    assert "$('#refresh-nutrition-diary')" not in INDEX
    assert "else $('#open-food-search')?.focus();" in INDEX
    assert "(landed || $('#open-food-search'))?.focus();" in INDEX


def test_nutrition_confirmation_message_lives_in_the_leading_capture_card():
    nutrition = _nutrition_region()
    capture_section = _region('id="open-food-search"', '<section class="card nutrition-card"', nutrition)
    assert 'id="nutrition-message"' in capture_section


def test_food_capture_dialog_focus_containment_is_wired_to_real_lifecycle():
    open_finder = _region("function openFoodFinder(", "function closeFoodFinder")
    close_finder = _region("function closeFoodFinder()", "function setFinderMode")
    open_review = _region("function openReview(", "function closeFoodReview")
    close_review = _region("function closeFoodReview(", "function startFoodEdit")
    show_login = _region("function showLogin(", "function showApp")
    assert "setFoodCaptureActiveModal($('#food-finder-modal'))" in open_finder
    assert "clearFoodCaptureBackgroundInert();" in close_finder
    assert "setFoodCaptureActiveModal($('#food-review-modal'))" in open_review
    assert "clearFoodCaptureBackgroundInert();" in close_review
    assert "clearFoodCaptureBackgroundInert();" in show_login
    assert "$('#food-finder-modal').addEventListener('keydown'" in INDEX
    assert "$('#food-review-modal').addEventListener('keydown'" in INDEX


def test_v54_shell_cache_is_coherent():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "personal-health-os-v52" not in SERVICE_WORKER
    assert "styles.css?v=52" not in INDEX


def test_capture_button_and_finder_manual_button_meet_the_tap_floor():
    styles = (STATIC / "styles.css").read_text(encoding="utf-8")
    assert re.search(r"\.capture-action\s*\{[^}]*min-height:\s*(\d+)px", styles)
    min_height = int(re.search(r"\.capture-action\s*\{[^}]*min-height:\s*(\d+)px", styles).group(1))
    assert min_height >= 44


def test_static_nutrition_finder_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for the nutrition finder DOM harness")
    harnesses = (
        Path(__file__).parent / "assets" / "nutrition_finder_manual_check.mjs",
        Path(__file__).parent / "assets" / "food_capture_dialog_focus_check.mjs",
    )
    for harness in harnesses:
        proc = subprocess.run([node, str(harness)], cwd=STATIC.parent.parent, text=True, capture_output=True, check=False)
        assert proc.returncode == 0, f"{harness.name} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
