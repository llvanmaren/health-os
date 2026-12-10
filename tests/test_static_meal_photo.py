"""Static contract for plate-photo local capture plus confirmed review (#25/#143).

Selection and preview remain local-only. The only transmission path is the
separate explicit OpenAI confirmation and it never writes a diary row.
"""

from pathlib import Path

from current_asset_contract import current_asset_url
import re
import shutil
import subprocess
from shell_version import shell_version


ROOT = Path(__file__).resolve().parents[1]
INDEX_DOCUMENT = (ROOT / "app/static/index.html").read_text()
INDEX_SCRIPT = (ROOT / "app/static/app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
CSS = (ROOT / "app/static/styles.css").read_text()
SW = (ROOT / "app/static/service-worker.js").read_text()
SCRIPT = (ROOT / "app/static/meal-photo.js").read_text()

SHELL_VERSION = shell_version()


def test_meal_photo_script_is_loaded_by_the_shell_at_the_current_version():
    assert f'<script src="/static/meal-photo.js?v={SHELL_VERSION}" defer></script>' in INDEX
    # window.MealPhoto must exist before the inline app script constructs it.
    script_at = INDEX.index("/static/meal-photo.js")
    assert script_at < INDEX.index("new window.MealPhoto.LocalMealPhoto")


def test_shell_cache_is_coherent_and_precaches_the_new_plate_script():
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SW
    assert f"'/static/meal-photo.js?v={SHELL_VERSION}'" in SW
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SW
    assert f"'/static/label-capture.js?v={SHELL_VERSION}'" in SW
    assert current_asset_url(INDEX, "styles.css")
    assert f'/static/label-capture.js?v={SHELL_VERSION}' in INDEX
    # Every versioned anchor must agree; a half-bumped shell serves mixed assets.
    versions = set(re.findall(r"personal-health-os-v(\d+)", SW))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", SW))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", INDEX))
    assert versions == {str(SHELL_VERSION)}, versions
    assert "url.pathname.startsWith('/api/')" in SW


def test_plate_panel_is_local_only_and_states_the_analysis_boundary():
    assert 'id="plate-reference"' in INDEX
    assert 'id="plate-photo-input" type="file"' in INDEX
    assert 'accept="image/*"' in INDEX
    assert 'capture=' not in INDEX  # camera or photo library
    assert 'id="plate-preview-canvas"' in INDEX
    assert 'id="plate-discard"' in INDEX
    assert 'id="plate-analysis-headline"' in INDEX
    assert 'id="plate-analysis-detail"' in INDEX
    assert "Photo analysis is off." in INDEX
    assert "amounts stay measured, never guessed" not in INDEX


def test_plate_panel_exposes_one_tap_estimate():
    panel = INDEX_DOCUMENT.split('<details id="plate-reference"', 1)[1].split('id="finder-manual-mode"', 1)[0]
    assert "Confirm photo analysis?" not in panel
    assert "Estimated, not measured" not in panel
    assert 'id="plate-estimate-note"' in panel
    assert panel.index('id="plate-estimate-note"') < panel.index('id="plate-analyse"')
    assert '>Estimate meal</button>' in panel
    assert 'id="plate-confirm-send"' not in panel
    assert INDEX.count('id="plate-add"') == 1
    assert 'provider_confirmed: true' in INDEX_SCRIPT
    assert "openrouter" not in panel.lower()
    assert 'type="submit"' not in panel
    assert "<form" not in panel
    assert re.findall(r'<button[^>]*id="([^"]+)"', panel) == ["plate-discard", "plate-analyse"]


def test_no_provider_key_or_unapproved_router_appears_anywhere_in_the_shell():
    for blob, label in ((INDEX, "index.html"), (SCRIPT, "meal-photo.js"), (SW, "service-worker.js")):
        lowered = blob.lower()
        for banned in ("openrouter", "api_key", "apikey", "bearer ", "sk-"):
            assert banned not in lowered, f"{label} must not reference {banned!r}"
    assert "openai" not in INDEX_DOCUMENT.lower()
    assert "openai" not in SCRIPT.lower(), "local media sanitizer remains provider-neutral"


def test_plate_script_has_bounded_stripping_and_no_persistence_or_upload():
    assert "MAX_SOURCE_BYTES" in SCRIPT and "MAX_DECODED_PIXELS" in SCRIPT and "MAX_EDGE" in SCRIPT
    assert "canvas.toBlob" in SCRIPT
    assert "input.value = ''" in SCRIPT
    for banned in (
        "URL.createObjectURL", "localStorage", "sessionStorage", "indexedDB",
        "caches.", "fetch(", "FormData", "XMLHttpRequest", "sendBeacon",
        "navigator.", "crypto.subtle", "console.log",
    ):
        assert banned not in SCRIPT, f"plate media script must not reference {banned}"


def test_plate_media_is_owned_separately_from_label_media():
    label = (ROOT / "app/static/label-capture.js").read_text()
    assert "window.MealPhoto" not in label, "label capture must not depend on plate media"
    assert "window.LabelCapture" not in SCRIPT, "plate media must not depend on label capture"
    # Independent instances, guards, and clear paths in the shell.
    assert "new window.MealPhoto.LocalMealPhoto" in INDEX
    assert "new window.MealPhoto.MealPhotoSelectionGuard" in INDEX
    assert "new window.LabelCapture.LocalLabelMedia" in INDEX
    for event in ("'LOGOUT'", "'PAGEHIDE'", "'FINDER_CLOSED'", "'MODE_LEFT'"):
        assert f"clearLocalMealPhoto({event})" in INDEX, f"plate media must clear on {event}"


def test_plate_controls_are_mobile_contained_with_a_touch_floor():
    summary_rule = CSS.split(".plate-reference-summary {", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in summary_rule
    assert ".plate-preview-canvas" in CSS
    canvas_rule = CSS.split(".plate-preview-canvas {", 1)[1].split("}", 1)[0]
    assert "max-width: 100%" in canvas_rule
    assert "max-height:" in canvas_rule
    actions_rule = CSS.split(".plate-photo-actions button {", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in actions_rule
    assert "min-width: 0" in actions_rule
    picker_rule = CSS.split(".plate-photo-picker {", 1)[1].split("}", 1)[0]
    assert "min-width: 0" in picker_rule
    badge_rule = CSS.split(".plate-reference-badge {", 1)[1].split("}", 1)[0]
    # Dynamic Type / long-string safety: the badge wraps rather than overflowing.
    assert "white-space: nowrap" not in badge_rule
    # Theme-safe: semantic tokens only, no hard-coded colours.
    for rule in (summary_rule, badge_rule, canvas_rule):
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rule), f"hard-coded colour in {rule!r}"


def test_four_finder_modes_still_use_the_balanced_two_by_two_selector():
    """The plate panel must not have disturbed the shipped v66 selector."""
    selector_rule = CSS.split(".finder-mode-toggle {", 1)[1].split("}", 1)[0]
    tab_rule = CSS.split(".mode-tab {", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in selector_rule
    assert "min-width: 0" in tab_rule
    assert "min-height: var(--tap)" in tab_rule
    assert "white-space: nowrap" not in tab_rule
    for mode in ("search", "scan", "label", "manual"):
        assert f'id="finder-mode-{mode}"' in INDEX
    assert 'id="finder-mode-plate"' not in INDEX, "no fifth capture tab may be added"
    assert INDEX.count('class="mode-tab') == 4


def test_executable_plate_media_state_and_offline_upgrade_harnesses():
    node = shutil.which("node")
    assert node, "node runtime required for plate capture harnesses"
    for name in (
        "meal_photo_state_check.mjs",
        "meal_photo_media_check.mjs",
        "meal_photo_service_worker_upgrade_check.mjs",
        "meal_photo_layout_check.mjs",
    ):
        harness = ROOT / "tests/assets" / name
        proc = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
        assert proc.returncode == 0, f"{name} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_plate_confirmation_has_optional_ephemeral_note():
    confirm = INDEX_DOCUMENT.split('id="plate-analysis-controls"', 1)[1].split('id="plate-estimate"', 1)[0]
    assert 'Note for the estimate (optional)' in confirm
    assert re.search(r'<textarea[^>]*id="plate-estimate-note"[^>]*maxlength="200"', confirm)
    app = (ROOT / "app/static/app.js").read_text()
    clear = app.split("function clearLocalMealPhoto(", 1)[1].split("function beginPlatePhotoSelection", 1)[0]
    assert "$('#plate-estimate-note').value = ''" in clear
    assert "purpose === 'plate' ? { note:" in app
    rule = CSS.split(".plate-estimate-note textarea {", 1)[1].split("}", 1)[0]
    assert "font-size: 16px" in rule
    assert "min-height: 44px" in rule
