from test_delivery_identity_v110 import assert_content_digest_identity

from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]
STYLES = (ROOT / "app/static/styles.css").read_text(encoding="utf-8")
INDEX_DOCUMENT = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
SERVICE_WORKER = (ROOT / "app/static/service-worker.js").read_text(encoding="utf-8")


def test_ios_form_controls_and_grid_children_can_shrink_to_phone_width():
    assert "input, textarea, select { min-width: 0; max-width: 100%; }" in STYLES
    assert ".two-col > *, .review-grid > *, .review-controls > * { min-width: 0; }" in STYLES
    assert ".review-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));" in STYLES
    assert ".review-controls { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));" in STYLES


def test_phone_single_column_forms_use_zero_minimum_grid_track():
    assert ".two-col, .exercise-adder { grid-template-columns: minmax(0, 1fr); }" in STYLES


def test_phone_review_controls_use_single_column_after_desktop_rule():
    phone_rule = (
        "@media (max-width: 680px) {\n"
        "  .food-sheet { max-height: 90dvh; border-radius: var(--radius-sheet); }\n"
        "  .review-controls.two-col { grid-template-columns: minmax(0, 1fr); }"
    )
    assert phone_rule in STYLES
    assert STYLES.index(phone_rule) > STYLES.index(
        ".review-controls { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));"
    )


def test_food_editor_scroll_container_cannot_pan_sideways_on_ios():
    review_rule = STYLES.split(".review-body {", 1)[1].split("}", 1)[0]
    assert "overflow-y: auto" in review_rule
    assert "overflow-x: hidden" in review_rule
    assert "min-height: 0" in review_rule
    assert "overscroll-behavior: contain" in review_rule
    assert "-webkit-overflow-scrolling: touch" in review_rule
    assert ".review-body > * { min-width: 0; max-width: 100%; }" in STYLES
    assert ".review-per100 { width: 100%; table-layout: fixed; border-collapse: collapse; }" in STYLES
    assert ".review-totals, .totals-grid, .total-pill { min-width: 0; max-width: 100%; }" in STYLES


def test_v51_shell_cache_is_coherent_after_overflow_fix():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
