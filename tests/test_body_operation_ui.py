from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "app/static/app.js"


def test_body_operation_browser_refresh_failure_is_observable() -> None:
    source = APP_JS.read_text(encoding="utf-8")
    assert "const statusRefreshed = await loadStatus();" in source
    assert "if (statusRefreshed === false) throw new Error('Body metric supporting refresh failed.');" in source
    assert "return statusRefreshed;" in source


def test_body_operation_ui_harness() -> None:
    result = subprocess.run(
        ["node", str(ROOT / "tests/assets/body_operation_check.mjs")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 synchronous request" in result.stdout


def test_selected_date_caption_and_operation_controls_are_wired():
    source = (ROOT / "app/static/app.js").read_text()
    html = (ROOT / "app/static/index.html").read_text()
    # S6: the selected date is shown by the friendly native-date overlay on the
    # .s6-form body form, so the create-mode caption is cleared, not repeated.
    assert "New body metric for ${selectedDate}" not in source
    assert '<form id="body-form" class="form two-col s6-form">' in html
    assert "document.querySelectorAll('.s6-sheet input[type=\"date\"], .s6-form input[type=\"date\"]')" in source
    assert "const value = input.value ? friendlyDate(input.value) : 'Choose date';" in source
    assert "$('#body-form-mode').textContent = `Editing body metric from ${friendlyDate(item.date)}`;" in source
    assert "#body-date').addEventListener('change'" in source
    assert 'id="body-retry-save"' in html
    assert "submitBodyMetric({ retry: true })" in source
    assert "bodyMetricOperation" in source
