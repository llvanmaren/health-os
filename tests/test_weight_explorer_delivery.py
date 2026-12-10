"""Narrow real-source initializer delivery isolation; not browser certification."""
from pathlib import Path
import shutil
import subprocess


def test_real_weight_explorer_app_initializer_and_missing_delivery():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    assert node
    result = subprocess.run([node, str(root / "tests/assets/weight_explorer_app_integration_check.mjs")], cwd=root, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "real app integration and unavailable delivery passed" in result.stdout
