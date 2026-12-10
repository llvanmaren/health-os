from pathlib import Path
import shutil
import subprocess
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


ROOT = Path(__file__).resolve().parents[1]
INDEX_DOCUMENT = (ROOT / "app/static/index.html").read_text()
INDEX_SCRIPT = (ROOT / "app/static/app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
CSS = (ROOT / "app/static/styles.css").read_text()
SW = (ROOT / "app/static/service-worker.js").read_text()


def test_label_mode_is_local_only_accessible_and_routes_to_editable_review():
    assert 'id="finder-mode-label"' in INDEX
    assert 'id="finder-label-mode"' in INDEX
    assert 'id="label-photo-input" type="file"' in INDEX
    assert 'accept="image/*"' in INDEX
    assert 'capture=' not in INDEX  # camera or photo library
    assert 'id="label-preview-canvas"' in INDEX
    assert "Photo analysis is off." in INDEX
    assert 'id="label-analyse" type="button" data-online-required disabled>Read label</button>' in INDEX_DOCUMENT
    assert "Automatic reading is off" not in INDEX_DOCUMENT
    assert "No upload occurs" not in INDEX_DOCUMENT
    assert "cannot delete a copy saved by your camera, Photos, or the operating system" not in INDEX_DOCUMENT
    for retired in ("label-confirm-cancel", "label-confirm-send"):
        assert f'id="{retired}"' not in INDEX_DOCUMENT
    assert "$('#label-analyse').addEventListener('click', () => requestVisionConfirmation('label'));" in INDEX_SCRIPT
    assert 'id="label-review-manually"' in INDEX
    assert 'id="label-discard"' in INDEX
    assert 'id="label-review-provenance"' in INDEX


def test_label_media_script_has_bounded_metadata_stripping_and_no_persistence_or_upload():
    script = (ROOT / "app/static/label-capture.js").read_text()
    assert "MAX_SOURCE_BYTES" in script and "MAX_DECODED_PIXELS" in script
    assert "canvas.toBlob" in script
    assert "input.value = ''" in script
    assert "URL.createObjectURL" not in script
    assert "localStorage" not in script
    assert "indexedDB" not in script
    assert "caches." not in script
    assert "fetch(" not in script
    assert "FormData" not in script


def test_label_shell_is_coherent_v71_and_api_bypass_remains():
    assert f"/static/styles.css?v={SHELL_VERSION}" in INDEX
    assert f"/static/label-capture.js?v={SHELL_VERSION}" in INDEX
    assert f"/static/four-week-training-proposal.js?v={SHELL_VERSION}" in INDEX
    assert f"personal-health-os-v{SHELL_VERSION}" in SW
    assert f"/static/styles.css?v={SHELL_VERSION}" in SW
    assert f"/static/label-capture.js?v={SHELL_VERSION}" in SW
    assert "url.pathname.startsWith('/api/')" in SW


def test_label_controls_have_mobile_containment_and_touch_floor():
    assert ".label-photo-actions" in CSS
    assert ".label-photo-actions button" in CSS
    assert "min-height: var(--tap)" in CSS
    assert ".label-preview-canvas" in CSS
    assert "max-width: 100%" in CSS


def test_four_finder_modes_use_a_balanced_two_by_two_mobile_grid():
    selector_rule = CSS.split(".finder-mode-toggle {", 1)[1].split("}", 1)[0]
    tab_rule = CSS.split(".mode-tab {", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in selector_rule
    assert "min-width: 0" in tab_rule
    assert "min-height: var(--tap)" in tab_rule
    assert "white-space: nowrap" not in tab_rule


def test_label_review_exposes_swiss_eu_basis_energy_salt_and_unknown_contract():
    assert 'id="label-value-basis"' in INDEX
    assert '<option value="per_100g">Per 100 g</option>' in INDEX
    assert '<option value="per_serving">Per serving</option>' in INDEX
    assert 'id="label-energy-unit"' in INDEX
    assert '<option value="kj">kJ</option>' in INDEX
    assert 'id="review-salt-input"' in INDEX
    assert "Decimal commas are accepted" in INDEX
    assert "Unknown — required before Add" in INDEX
    for selector in ("review-cal-input", "review-protein-input", "review-carbs-input", "review-fat-input"):
        assert f'id="{selector}" type="text"' in INDEX


def test_executable_label_state_media_and_dialog_harnesses():
    node = shutil.which("node")
    assert node, "node runtime required for label capture harnesses"
    for name in (
        "label_capture_state_check.mjs",
        "label_capture_media_check.mjs",
        "label_capture_dialog_check.mjs",
    ):
        harness = ROOT / "tests/assets" / name
        proc = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
        assert proc.returncode == 0, f"{name} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
