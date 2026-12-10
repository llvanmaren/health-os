"""Focused executable contract for the approved premium Nutrition disclosure slice."""

from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_nutrition_premium_disclosures() -> None:
    result = subprocess.run(
        ["node", str(ROOT / "tests/assets/nutrition_premium_disclosures_check.mjs")],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "nutrition premium disclosures all checks passed" in result.stdout
