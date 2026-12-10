"""Ledger slice 4: the per-side plate calculator, as a source contract.

The arithmetic itself is driven out of the shipped source by
``tests/assets/plate_math_check.mjs``; this file pins the things that make it
a *presentation* slice rather than a feature with a back end:

* it is inline in ``app.js``, in one marked block, with no new static file;
* it reads the weight already in the focused field and stores only a bar
  weight, on this device, next to the RPE preference;
* it adds no endpoint, no table and nothing to ``/api/export``;
* the strip lives in the keypad dock, which is already fixed, so revealing
  it cannot cost a layout shift;
* nothing in it drops below the 13px text floor or the 44px tap floor.
"""

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
INDEX = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
STYLES = (ROOT / "app/static/styles.css").read_text(encoding="utf-8")
BLOCK = APP.split("// >>> PLATE_MATH", 1)[1].split("// <<< PLATE_MATH", 1)[0]


def test_the_plate_math_is_one_marked_block_inline_in_app_js():
    assert APP.count("// >>> PLATE_MATH") == 1
    assert APP.count("// <<< PLATE_MATH") == 1
    # No new static file: the brief says inline, and a new asset would also
    # mean a new precache entry and a new digest to keep coherent.
    assert "plates.js" not in INDEX
    assert not (ROOT / "app/static/plates.js").exists()


def test_the_only_stored_state_is_a_device_bar_weight():
    assert "const workoutBarWeightKey = 'personal-health-os-bar-weight';" in BLOCK
    assert BLOCK.count("localStorage.setItem") == 1
    # Reads and writes are guarded, like every other device preference: a
    # browser with storage disabled must not break set entry.
    assert BLOCK.count("catch (_)") >= 3
    # Comments may name /api/export to explain why nothing goes there; code
    # may not reach for the network at all.
    code = "\n".join(line for line in BLOCK.splitlines() if not line.strip().startswith("//"))
    for forbidden in ("fetch(", "api(", "/api/", "csrf"):
        assert forbidden not in code, forbidden


def test_the_plate_sets_and_bar_cycles_are_the_owners_rack():
    assert "kg: [25, 20, 15, 10, 5, 2.5, 1.25]," in BLOCK
    assert "lb: [45, 35, 25, 10, 5, 2.5]," in BLOCK
    assert "const BAR_CYCLES = { kg: [20, 15, 10], lb: [45, 35] };" in BLOCK


def test_the_strip_is_docked_in_the_fixed_keypad_and_hidden_by_default():
    keypad = INDEX.split('<section id="workout-keypad"', 1)[1].split("</section>", 1)[0]
    assert '<div id="plates-strip" class="plates-strip" hidden>' in keypad
    for element in ('id="plates-target"', 'id="plates-chips"', 'id="plates-short"', 'id="plates-bar"'):
        assert element in keypad, element
    # The chips are an announced list, so a change of target is heard as well
    # as seen, and the shortfall is a status line rather than an alert.
    assert 'role="list" aria-live="polite"' in keypad
    assert 'id="plates-short" class="plates-short" role="status"' in keypad
    assert 'aria-label="Bar weight, tap to change"' in keypad
    assert ".workout-keypad .plates-strip[hidden] { display: none; }" in STYLES


def test_the_strip_only_renders_for_a_focused_weight_field_after_one_tap():
    assert "activeWorkoutInput?.classList?.contains('set-weight')" in BLOCK
    assert "if (!field || !platesRequestedThisSession) { strip.hidden = true; return; }" in BLOCK
    # Dismissing the keypad takes the strip with it; there is no state in
    # which the strip describes a field nobody is in.
    dismiss = APP.split("function dismissWorkoutKeypad() {", 1)[1].split("\n    }", 1)[0]
    assert "strip.hidden = true" in dismiss


def test_the_strip_respects_the_readability_and_tap_floors():
    strip = STYLES.split("Ledger — Plates per side (slice 4)", 1)[1]
    strip = strip.split("/* =====", 1)[0] if "/* =====" in strip else strip
    assert "max-height: 72px" in strip
    assert re.search(r"\.plate-chip \{[^}]*height: 28px", strip, re.S)
    for size in re.findall(r"font-size:\s*([^;]+)", strip):
        assert size.strip() in ("var(--fs-caption)", "var(--fs-label)"), size
    bar = strip.split("#plates-bar {", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in bar
    toggle = strip.split("#workouts-panel .plates-toggle {", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in toggle


def test_the_heaviest_plate_is_the_accent_chip():
    assert "plate === heaviest ? ' is-heavy' : ''" in BLOCK
    rule = STYLES.split(".plate-chip.is-heavy {", 1)[1].split("}", 1)[0]
    assert "background: var(--accent)" in rule
    assert "color: var(--accent-ink)" in rule


def test_nothing_about_plates_reaches_the_export_or_the_schema():
    export_module = (ROOT / "app/export.py").read_text(encoding="utf-8")
    assert "plate" not in export_module.lower()
    assert "bar-weight" not in export_module
    for path in ("app/main.py", "app/db.py"):
        source = (ROOT / path).read_text(encoding="utf-8")
        assert "plates_per_side" not in source
        assert "bar_weight" not in source


def test_plate_math_harness_passes():
    node = shutil.which("node")
    assert node, "node runtime required for the plate math harness"
    harness = ROOT / "tests/assets/plate_math_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "plate math contract passed" in proc.stdout
