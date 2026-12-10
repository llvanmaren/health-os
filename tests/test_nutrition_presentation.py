"""Executable renderer contract for the approved Nutrition presentation slice."""

from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_nutrition_presentation_renderer() -> None:
    result = subprocess.run(
        ["node", str(ROOT / "tests/assets/nutrition_presentation_check.mjs")],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "nutrition presentation all checks passed" in result.stdout
