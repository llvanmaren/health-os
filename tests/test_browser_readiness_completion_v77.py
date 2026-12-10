"""Browser regression for readiness completion at mobile widths."""
from pathlib import Path

import pytest

pw_api = pytest.importorskip("playwright.sync_api")
sync_playwright = pw_api.sync_playwright

ROOT = Path(__file__).resolve().parent.parent
STYLES = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")


@pytest.mark.parametrize("width,font_size", [(320, 16), (430, 16), (320, 24), (430, 24)])
def test_readiness_completion_resolved_mobile_layout(width: int, font_size: int) -> None:
    markup = f"""
    <style>{STYLES}</style>
    <main class="today-command-center">
      <div id="readiness-completion" class="readiness-completion">
        <p>Check-in saved for today.</p>
        <button class="readiness-completion-dismiss" type="button">×</button>
      </div>
    </main>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 932})
        page.set_content(markup)
        page.evaluate("size => { document.documentElement.style.fontSize = `${size}px`; }", font_size)
        metrics = page.locator("#readiness-completion").evaluate(
            """row => {
              const paragraph = row.querySelector('p');
              const dismiss = row.querySelector('button');
              return {
                overflow: row.scrollWidth - row.clientWidth,
                rowWidth: row.getBoundingClientRect().width,
                paragraphWidth: paragraph.getBoundingClientRect().width,
                dismissWidth: dismiss.getBoundingClientRect().width,
                dismissHeight: dismiss.getBoundingClientRect().height,
                computedDismissWidth: getComputedStyle(dismiss).width,
              };
            }"""
        )
        browser.close()

    assert metrics["overflow"] == 0
    assert metrics["paragraphWidth"] >= 120
    assert metrics["dismissWidth"] == 44
    assert metrics["dismissHeight"] >= 44
    assert metrics["computedDismissWidth"] == "44px"
