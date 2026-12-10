"""Astra Slice 2 executable picker and Today recovery contracts."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "app/static/index.html").read_text()


def _run_node(name: str, success: str) -> None:
    node = shutil.which("node")
    assert node, "node is required for the executable Slice 2 contracts"
    completed = subprocess.run(
        [node, str(ROOT / "tests/assets" / name)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert success in completed.stdout


def test_exercise_picker_lifecycle_contract() -> None:
    _run_node(
        "exercise_picker_lifecycle_check.mjs",
        "exercise picker lifecycle contract passed",
    )


def test_today_retry_recovery_contract() -> None:
    _run_node(
        "today_retry_recovery_check.mjs",
        "Today retry recovery contract passed",
    )


def test_picker_has_persistent_custom_name_label_and_exposed_filters() -> None:
    picker = INDEX.split('<section id="exercise-picker-modal"', 1)[1].split("</section>", 1)[0]
    assert '<label for="new-exercise-name">Exercise name</label>' in picker
    assert 'id="new-exercise-name"' in picker
    assert 'id="new-exercise-name-error"' in picker
    assert 'aria-describedby="new-exercise-name-error"' in picker
    assert 'class="picker-filters" aria-hidden="true"' not in picker


def test_today_error_has_one_stable_whole_container_owner() -> None:
    assert INDEX.count('id="today-status-error"') == 1
    assert 'id="today-status-error" class="snapshot-error hidden" role="alert"' in INDEX
    assert 'id="today-status-error-message"' in INDEX
    assert INDEX.count('id="today-status-retry"') == 1
