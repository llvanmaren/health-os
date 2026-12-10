from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_distinct_editor_and_recovery_controls():
    html = (ROOT / "app/static/index.html").read_text()
    script = (ROOT / "app/static/app.js").read_text()
    assert "Edit logged entry" in html
    assert "Only this diary entry changes" in html
    for action in (
        "edit-nutrition-entry",
        "repeat-nutrition-entry",
        "delete-nutrition-entry",
        "undo-nutrition-entry",
    ):
        assert f'data-action="{action}"' in script
    assert 'aria-label="Edit logged entry' in script
    assert 'aria-label="Duplicate' in script
    assert 'aria-label="Delete' in script
    assert 'aria-label="Undo' in script


def test_editor_auth_cleanup_and_review_wiring():
    script = (ROOT / "app/static/app.js").read_text()
    assert script.count("clearEntryCorrection();") >= 3
    assert "$('#entry-correction-form').addEventListener('submit'" in script
    assert "$('#entry-correction-save').addEventListener('click'" in script
    assert "expected_revision: activeReview.revision" in script


def test_editor_uses_non_overlapping_scroll_body_and_safe_footer():
    html = (ROOT / "app/static/index.html").read_text()
    styles = (ROOT / "app/static/styles.css").read_text()
    worker = (ROOT / "app/static/service-worker.js").read_text()
    assert "const UI_PATCH = 'offline-today-1';" in worker
    assert 'class="food-sheet entry-correction-sheet"' in html
    assert 'class="entry-correction-scroll"' in html
    assert 'class="entry-correction-actions"' in html
    assert 'form="entry-correction-form"' in html
    assert "#entry-correction-fields" in styles
    fieldset = styles.split("#entry-correction-fields {", 1)[1].split("}", 1)[0]
    assert "border: 0" in fieldset
    actions = styles.split(".entry-correction-actions {", 1)[1].split("}", 1)[0]
    assert "safe-area-inset-bottom" in actions
    assert "flex: 0 0 auto" in actions
