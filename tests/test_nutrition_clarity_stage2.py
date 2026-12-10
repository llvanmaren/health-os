"""Focused static regression contract for the stage-2 Nutrition clarity slice."""

from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app/static/app.js").read_text()
INDEX = (ROOT / "app/static/index.html").read_text()
CSS = (ROOT / "app/static/styles.css").read_text()


def test_goal_progress_and_nutrient_data_coverage_are_unambiguous() -> None:
    assert "Goal progress" in APP
    assert "Nutrient data coverage" in APP
    assert "Nutrient data coverage: complete" in APP
    assert "Coverage describes recorded nutrient data, not whether every meal was logged or a goal was met." in APP
    assert "status: knownCount === totalCount\n          ? 'Complete'" not in APP


def test_diary_has_compact_hierarchy_and_nearby_recovery_anchor() -> None:
    assert 'id="nutrition-entry-recovery"' in INDEX
    assert 'aria-live="polite"' in INDEX
    assert "renderNutritionEntryRecovery" in APP
    assert "data-action=\"undo-nutrition-entry\"" in APP
    assert ".nutrition-entry-recovery" in CSS
    assert "entry-recovery-action" in CSS


def test_stage2_node_rendering_contract() -> None:
    result = subprocess.run(
        ["node", str(ROOT / "tests/assets/nutrition_clarity_stage2_check.mjs")],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stage2 nutrition clarity checks passed" in result.stdout
