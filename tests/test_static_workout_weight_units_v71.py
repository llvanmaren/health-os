from test_delivery_identity_v110 import assert_content_digest_identity

from pathlib import Path
import subprocess
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]
INDEX_DOCUMENT = (ROOT / "app/static/index.html").read_text()
INDEX_SCRIPT = (ROOT / "app/static/app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
SW = (ROOT / "app/static/service-worker.js").read_text()


def test_workout_exposes_persistent_kg_lb_control():
    assert 'id="workout-weight-units"' in INDEX
    assert 'data-workout-weight-unit="kg"' in INDEX
    assert 'data-workout-weight-unit="lb"' in INDEX
    assert "health-os-workout-weight-unit-v1" in INDEX
    assert "aria-pressed" in INDEX


def test_workout_converts_display_input_to_canonical_kg():
    workout_sets = INDEX[INDEX.index("function workoutSets()"):INDEX.index("function workoutSummaryHtml()")]
    assert "weight_kg: canonicalWorkoutWeightForInput" in workout_sets
    assert "const weightKg = workoutWeightToKg(display, unit);" in INDEX
    assert "numberOrNull(row.querySelector('.set-weight').value)" not in workout_sets
    assert "data-weight-kg" in INDEX
    assert "workoutWeightFromKg" in INDEX


def test_weight_unit_harness_passes():
    completed = subprocess.run(
        ["node", str(ROOT / "tests/assets/workout_weight_units_check.mjs")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "workout weight unit checks passed" in completed.stdout


def test_v71_shell_cache_is_coherent():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SW
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SW
    assert "personal-health-os-v70" not in SW
