import hashlib
import shutil
import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
WORKER = (ROOT / "app/static/service-worker.js").read_text(encoding="utf-8")


def _function(name: str, next_name: str) -> str:
    return APP.split(f"function {name}(", 1)[1].split(f"function {next_name}(", 1)[0]


def test_historical_edit_mode_is_explicit_and_hydrates_saved_facts_as_complete():
    hydrate = _function("applyWorkoutToForm", "refreshAfterMutation")
    assert "historicalWorkoutEdit = true;" in hydrate
    assert "activeTemplateKey = null;" in hydrate
    assert "{ ...item, done: true }" in hydrate
    assert 'id="workout-editor-mode" class="eyebrow hidden"' in HTML
    assert 'id="save-workout"' in HTML


def test_workout_payload_contains_only_checked_rows_and_never_recreates_missing_history():
    save = _function("saveWorkout", "reviewSetLine")
    assert "const performedSets = rawSets.filter(item => item.done);" in save
    assert "const setsToSave = performedSets.map(({ done, ...item }) => item);" in save
    assert "No completed sets to save yet." in save
    assert "Workout not found" not in save
    assert "api('/api/workouts', { method: 'POST'" not in save


def test_historical_edit_has_no_implicit_template_owner():
    active_template = _function("activeTemplate", "selectWorkoutTemplate")
    assert "workoutTemplates.find(template => template.key === activeTemplateKey) || null" in active_template
    assert "workoutTemplates[0]" not in active_template
    save = _function("saveWorkout", "reviewSetLine")
    assert "workoutDiffersFromTemplate(rawSets)" not in save
    assert "updateActiveTemplateFromShape(" not in save
    assert "Update the template to match it?" not in save
    assert "!wasHistoricalEdit && currentWorkoutIsFullTemplate()" in save


def _run_upgrade_harness(name: str, marker: str):
    node = shutil.which("node")
    assert node, "node runtime required for service-worker upgrade coverage"
    harness = ROOT / "tests/assets" / name
    result = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker in result.stdout


def test_v105_to_v106_service_worker_upgrade_is_exact_and_offline_safe():
    _run_upgrade_harness(
        "today_food_v105_service_worker_upgrade_check.mjs",
        "immutable v105 to v106 upgrade: 12 shell assets passed",
    )


def test_v106_to_v107_service_worker_upgrade_is_exact_and_offline_safe():
    _run_upgrade_harness(
        "food_card_v106_service_worker_upgrade_check.mjs",
        "immutable v106 to v107 upgrade: 12 shell assets passed",
    )


def test_v107_to_v108_service_worker_upgrade_is_exact_and_offline_safe():
    assert f"personal-health-os-v{SHELL_VERSION}" in WORKER
    _run_upgrade_harness(
        "mobile_nav_v107_service_worker_upgrade_check.mjs",
        "immutable v107 to v108 upgrade: 12 shell assets passed",
    )


