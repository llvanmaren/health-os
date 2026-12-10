"""Astra S4 client ownership contracts for saved-meal and recipe reuse."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app/static/app.js").read_text()
HTML = (ROOT / "app/static/index.html").read_text()


def test_both_reuse_flows_have_explicit_review_confirm_retry_status_controls():
    for prefix in ("apply-meal", "recipe-log"):
        assert f'id="{prefix}-preview"' in HTML
        assert f'id="{prefix}-confirm-btn"' in HTML
        assert f'id="{prefix}-retry-btn"' in HTML
        assert f'id="{prefix}-operation-status"' in HTML
    assert 'id="recipe-log-notes"' in HTML


def test_preview_signatures_bind_source_destination_amount_notes_and_auth_generation():
    block = re.search(
        r"// >>> NUTRITION_REUSE_OPERATIONS([\s\S]*?)// <<< NUTRITION_REUSE_OPERATIONS",
        APP,
    )
    assert block, "shared saved-meal/recipe operation owner block is required"
    source = block.group(1)
    for token in (
        "sourceId", "date", "meal", "amount", "notes", "authViewGeneration",
        "review_fingerprint", "idempotency_key",
    ):
        assert token in source
    assert "JSON.stringify" in source


def test_submissions_freeze_exact_bytes_use_timeout_and_classify_definite_errors():
    assert "15000" in APP
    assert "frozenBody" in APP
    assert re.search(r"\[400,\s*404,\s*409,\s*422,\s*428\]", APP)
    assert "Retry sends this exact saved operation" in APP
    assert "No retry is sent automatically" in APP


def test_close_input_auth_and_source_switch_invalidate_or_block_late_owners():
    for token in (
        "invalidateSavedMealReview", "invalidateRecipeLogReview",
        "clearSavedMealOperation", "clearRecipeLogOperation",
        "savedMealPreviewSequence", "recipePreviewGate",
        "authViewGeneration",
    ):
        assert token in APP
    assert "Operation unresolved" in APP


def test_success_renders_server_owned_context_once_without_consuming_meal_draft():
    assert "renderReuseContextsOnce" in APP
    assert "renderCorrectionContexts" in APP
    reuse_block = re.search(
        r"// >>> NUTRITION_REUSE_OPERATIONS([\s\S]*?)// <<< NUTRITION_REUSE_OPERATIONS",
        APP,
    ).group(1)
    assert "clearMealDraft" not in reuse_block
    assert "mealDraft.items" not in reuse_block
    assert "refresh failed" in reuse_block.lower()


def test_supporting_refresh_ownership_snapshots_selected_diary_not_mutation_target():
    assert APP.count("const selectedDiaryDate = $('#nutrition-date').value;") == 2
    assert APP.count(
        "RefreshOwner.begin(generation, selectedDiaryDateEpoch, selectedDiaryDate)"
    ) == 2
    assert "RefreshOwner.begin(generation, result.target.date)" not in APP


def test_selected_date_and_all_same_surface_feedback_advance_refresh_ownership():
    listener_start = APP.index("$('#nutrition-date').addEventListener('change'")
    date_listener = APP[listener_start:APP.index("$('#nutrition-diary').addEventListener", listener_start)]
    assert "savedMealRefreshOwner.invalidate()" in date_listener
    assert "recipeLogRefreshOwner.invalidate()" in date_listener
    assert "setSavedMealMessage" in APP
    assert "setRecipeMessage" in APP
    assert APP.count("setMessage('#saved-meal-message'") == 1
    assert APP.count("setMessage('#recipe-message'") == 1


def test_selected_date_epoch_tracks_user_and_dedicated_programmatic_transitions():
    assert "function setSelectedDiaryDate(value)" in APP
    assert "advanceSelectedDiaryDateEpoch(normalized);" in APP
    listener_start = APP.index("$('#nutrition-date').addEventListener('change'")
    date_listener = APP[listener_start:APP.index("$('#nutrition-diary').addEventListener", listener_start)]
    assert "advanceSelectedDiaryDateEpoch($('#nutrition-date').value)" in date_listener
    assert "if (id === '#nutrition-date') return setSelectedDiaryDate(value);" in APP


def test_submitted_and_uncertain_reuse_operations_are_pwa_update_blockers():
    blockers = re.search(
        r"// >>> PWA_UPDATE_BLOCKERS([\s\S]*?)// <<< PWA_UPDATE_BLOCKERS", APP
    ).group(1)
    assert "savedMealOperation" in blockers
    assert "recipeLogOperation" in blockers
    assert "operation:saved-meal-" in blockers
    assert "operation:recipe-log-" in blockers


def test_input_listeners_invalidate_immediately_before_new_preview():
    assert re.search(
        r"\['#apply-meal-date',\s*'#apply-meal-meal'\][\s\S]*?invalidateSavedMealReview",
        APP,
    )
    assert re.search(
        r"\['#recipe-log-date',\s*'#recipe-log-meal',\s*'#recipe-log-portions',\s*'#recipe-log-notes'\][\s\S]*?invalidateRecipeLogReview",
        APP,
    )
