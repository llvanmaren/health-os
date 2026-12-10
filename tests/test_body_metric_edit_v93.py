"""Explicit body metric mode, cancellation, and owned save completions."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app/static/app.js").read_text()
CSS = (ROOT / "app/static/styles.css").read_text()


def test_body_metric_state_machine():
    result = subprocess.run(
        ["node", "tests/assets/body_metric_edit_v93_check.mjs"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_body_mode_teardown_clears_record_date_and_restores_create_controls():
    teardown = APP.split("document.querySelectorAll('#app-card form')", 1)[0]
    assert "resetBodyMetricForm({ open: false });" in teardown
    # The existing teardown subsequently blanks every private form control.
    assert "else control.value = '';" in APP


def test_body_mode_controls_wrap_and_cancel_has_touch_floor():
    mode = CSS.split(".body-form-mode {", 1)[1].split("}", 1)[0]
    assert "overflow-wrap: anywhere" in mode
    cancel = CSS.split("#body-cancel-edit {", 1)[1].split("}", 1)[0]
    assert "min-height: 44px" in cancel
    assert "white-space: normal" in cancel
    assert "#body-cancel-edit[hidden] { display: none; }" in CSS


def test_body_mode_browser_geometry():
    import re
    from playwright.sync_api import sync_playwright

    html = (ROOT / "app/static/index.html").read_text()
    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.S)
    html = re.sub(r"<link\b[^>]*>", "", html)
    with sync_playwright() as browser_api:
        browser = browser_api.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        page.add_style_tag(content=CSS)
        page.evaluate("""() => {
          document.querySelector('#app-card').classList.remove('hidden');
          document.querySelectorAll('.tab-panel').forEach(p => p.classList.add('hidden'));
          document.querySelector('#trends-panel').classList.remove('hidden');
          document.querySelector('#body-metric-entry').open = true;
          document.querySelector('#body-form-mode').textContent = 'Editing body metric from 2026-09-09';
          document.querySelector('#body-save').textContent = 'Save changes';
          document.querySelector('#body-cancel-edit').hidden = false;
        }""")
        for width in [320, 390, 430]:
            page.set_viewport_size({"width": width, "height": 932})
            for size in ["100%", "200%"]:
                page.evaluate(
                    "size => document.documentElement.style.fontSize = size", size
                )
                for theme in ["light", "dark"]:
                    page.emulate_media(color_scheme=theme)
                    geometry = page.evaluate("""() => {
                      const form = document.querySelector('#body-form');
                      const cancel = document.querySelector('#body-cancel-edit');
                      return {
                        overflow: document.documentElement.scrollWidth > innerWidth,
                        clipped: [...form.querySelectorAll('input, textarea, button, p')].some(el => {
                          const r = el.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth;
                        }),
                        cancelHeight: cancel.getBoundingClientRect().height,
                        bounds: [...form.querySelectorAll('input, textarea, button, p')].map(el => [el.id, el.getBoundingClientRect().left, el.getBoundingClientRect().right]),
                      };
                    }""")
                    assert not geometry["overflow"], (width, size, theme, geometry)
                    assert not geometry["clipped"], (width, size, theme, geometry)
                    assert geometry["cancelHeight"] >= 44, (
                        width,
                        size,
                        theme,
                        geometry,
                    )
        browser.close()
