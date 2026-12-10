"""Static contract for the mobile purchased-to-stock v75 sheet."""
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text()
INDEX_SCRIPT = (STATIC / "app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text()
SW = (STATIC / "service-worker.js").read_text()


def region(start, end, text=INDEX):
    return text.split(start, 1)[1].split(end, 1)[0]


def test_review_purchase_sheet_has_explicit_unselected_actions_and_target():
    assert 'id="purchase-review-sheet"' in INDEX
    sheet = region('id="purchase-review-sheet"', '</section>')
    assert 'role="dialog"' in sheet and 'aria-modal="true"' in sheet
    assert 'id="purchase-review-close"' in sheet
    assert 'id="purchase-review-snapshot"' in sheet
    assert 'name="purchase-action"' in sheet
    assert sheet.count('name="purchase-action"') == 3
    assert 'checked' not in sheet
    assert 'value="restock_existing"' in sheet
    assert 'value="add_new"' in sheet
    assert 'value="mark_only"' in sheet
    assert "Restock existing pantry item" in sheet
    assert "Add as new pantry item" in sheet
    assert "without changing Pantry" in sheet
    assert 'id="purchase-restock-candidates"' in sheet
    assert 'id="purchase-add-new-preview"' in sheet
    assert 'id="purchase-review-confirm"' in sheet
    assert 'id="purchase-review-error"' in sheet and 'tabindex="-1"' in sheet


def test_shopping_rows_open_review_instead_of_calling_legacy_complete():
    fn = region("function shoppingItemRowHtml(", "\n    }", INDEX)
    assert "Review purchase" in fn and "Mark purchased only" not in fn
    handler = region("$('#shopping-list').addEventListener", "\n    });", INDEX)
    assert "openPurchaseReview" in handler
    assert "completeShoppingItem" not in handler


def test_sheet_contract_has_retry_stability_ownership_lock_and_canonical_success():
    block = region("// >>> PANTRY_PURCHASE_V75", "// <<< PANTRY_PURCHASE_V75")
    assert "crypto.randomUUID()" in block
    assert "purchaseReviewRequestId" in block
    assert "purchaseReviewOwner" in block
    assert "purchaseSubmitPending" in block
    assert "setPurchaseReviewLocked(true)" in block
    assert "event.key === 'Escape'" in block and "purchaseSubmitPending" in block
    assert "setPurchaseBackgroundInert" in block
    assert "trapPurchaseFocus" in block
    assert "renderCanonicalPurchaseResult" in block
    assert block.index("renderCanonicalPurchaseResult") < block.index("await loadPantry()")
    assert "reload" in block.lower()
    assert "error.focus" in block
    assert "ariaHidden: node.getAttribute('aria-hidden')" in block
    assert "if (force && purchaseSubmitPending) setPurchaseReviewLocked(false)" in block
    assert "refreshedTarget?.focus" in block


def test_session_end_force_closes_purchase_review_and_invalidates_async_owner():
    show_login = region("function showLogin(", "\n    }", INDEX)
    assert "closePurchaseReview(true, false)" in show_login


def test_purchase_candidate_renderer_escapes_text_and_shows_exact_quantities():
    block = region("// >>> PANTRY_PURCHASE_V75", "// <<< PANTRY_PURCHASE_V75")
    assert "escapeHtml(review.shopping.name)" in block
    assert "escapeHtml(review.shopping.quality_notes)" in block
    assert "escapeHtml(candidate.pantry_item.name)" in block
    assert "candidate.current_quantity" in block and "candidate.resulting_quantity" in block
    assert "pantry_review_fingerprint" in block


def test_purchase_controls_have_tap_floor_safe_area_and_mobile_containment():
    css = region("/* >>> PANTRY_PURCHASE_V75", "/* <<< PANTRY_PURCHASE_V75", STYLES)
    assert "min-height: var(--tap)" in css
    assert "env(safe-area-inset-bottom)" in css
    assert "max-width: 100%" in css
    assert "overflow-wrap: anywhere" in css


def test_v75_shell_is_coherent():
    for path in ("styles.css", "label-capture.js", "meal-photo.js", "four-week-training-proposal.js", "vision-review.js"):
        assert f'/static/{path}?v={SHELL_VERSION}' in INDEX
        assert f"'/static/{path}?v={SHELL_VERSION}" in SW
    assert f"personal-health-os-v{SHELL_VERSION}" in SW
    assert "personal-health-os-v74" not in SW
