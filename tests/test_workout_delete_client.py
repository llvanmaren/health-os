import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]


def _block(source: str, name: str) -> str:
    return source.split(f"// >>> {name}\n", 1)[1].split(f"// <<< {name}", 1)[0]


def _node(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["node", str(ROOT / script)], cwd=ROOT, text=True, capture_output=True, check=False
    )


def test_workout_review_undo_shell_contract_and_v102_are_coherent():
    html = (ROOT / "app/static/index.html").read_text()
    js = (ROOT / "app/static/app.js").read_text()
    css = (ROOT / "app/static/styles.css").read_text()
    sw = (ROOT / "app/static/service-worker.js").read_text()

    for element_id in (
        "workout-delete-review", "workout-delete-review-fields", "workout-delete-review-sets",
        "workout-delete-review-message", "workout-delete-cancel", "workout-delete-confirm",
        "workout-delete-retry", "workout-undo-region", "workout-undo", "workout-undo-retry",
        "workout-correction-status",
    ):
        assert html.count(f'id="{element_id}"') == 1, element_id
    # The review is an app-level dialog, so it is visible from Workouts and Trends.
    assert html.index('id="workout-delete-review"') < html.index('id="repeat-review-modal"')
    assert 'id="workout-history" class="list-group" tabindex="-1"' in html
    assert 'id="history-lists" class="history-grid" tabindex="-1"' in html
    for name in (
        "workoutCorrectionRequest", "workoutUndoRemainingMs", "attemptWorkoutCorrection",
        "finishWorkoutCorrection", "openWorkoutDeleteReview", "closeWorkoutDeleteReview",
        "confirmWorkoutDelete", "undoWorkoutDelete", "expireWorkoutUndo", "clearWorkoutCorrection",
        "workoutIsOpenForEditing",
    ):
        assert f"function {name}(" in js, name

    block = _block(js, "WORKOUT_DELETE_UNDO")
    assert "AbortController" not in block and ".abort(" not in block and "signal:" not in block
    assert "Storage.setItem" not in block and "indexedDB" not in block
    assert "WORKOUT_CORRECTION_UNCERTAIN_MS = 15000" in block
    assert "operation:workout-correction-" in js and "operation:workout-undo-active" in js
    assert "dialog:workout-delete-review" in js
    assert "blocked-workout-correction" in js and "blocked-workout-undo" in js
    assert "'#repeat-review-modal', '#body-delete-review', '#workout-delete-review'" in js
    assert js.count("clearWorkoutCorrection({ authTeardown: true })") == 2
    assert "api(`/api/workouts/${button.dataset.id}`, { method: 'DELETE' })" not in js
    assert js.count('data-action="delete-workout" data-server-write data-online-required') == 2
    assert "workout-delete-review-sets" in css

    # Narrow v101 prerequisite repair: the body deadline no longer aborts transport.
    body_block = _block(js, "BODY_DELETE_UNDO")
    assert "AbortController" not in body_block and ".abort(" not in body_block
    assert "BODY_CORRECTION_UNCERTAIN_MS = 15000" in body_block

    assert f'app.js?v={SHELL_VERSION}' in html and f'styles.css?v={SHELL_VERSION}' in html and '?v=102' not in html
    assert f"CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}'" in sw
    for asset in ("styles.css", "label-capture.js", "meal-photo.js", "four-week-training-proposal.js", "vision-review.js", "shared-primitives.js", "app.js"):
        assert f"'/static/{asset}?v={SHELL_VERSION}" in sw


def test_node_workout_ownership_harness():
    result = _node("tests/assets/workout_delete_undo_check.mjs")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "presentation-only deadline; guarded late completion" in result.stdout


def test_immutable_v101_to_v102_service_worker_upgrade():
    result = _node("tests/assets/workout_delete_v101_service_worker_upgrade_check.mjs")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "immutable v101 to v102 upgrade: 12 shell assets passed" in result.stdout
