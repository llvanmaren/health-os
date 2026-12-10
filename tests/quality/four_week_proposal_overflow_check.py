from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "app" / "static" / "styles.css").read_text()
LONG_TITLE = "T" * 48
LONG_EXERCISE = "E" * 80
HTML = f"""<!doctype html><html><head><style>{CSS}</style></head><body>
<main style="width:100%;max-width:100%">
<div class="four-week-proposal-view"><div class="four-week-proposal-card">
<p class="four-week-proposal-boundary"><strong>Why hold steady?</strong> There is enough grounded evidence for a stable observation block, but not enough to prescribe an optimized schedule or progression.</p>
<p><strong>Window:</strong> 2026-08-30–2026-09-26 · 28 days.</p>
<p><strong>Four consecutive observation and review windows — not a workout schedule.</strong> No weekdays, frequency, or template rotation are assigned.</p>
<div class="four-week-proposal-weeks">
{''.join(f'<details class="four-week-proposal-week"><summary class="four-week-proposal-week-head"><span>Observation window {number}</span><span>2026-09-{number:02d}–2026-09-{number + 6:02d}</span></summary></details>' for number in range(1, 5))}
</div>
<details class="four-week-proposal-templates" open>
<summary>Current template facts</summary>
<div><section><h4>{LONG_TITLE}</h4><ul><li>{LONG_EXERCISE} · 12 sets per template occurrence</li></ul></section></div>
</details>
<details class="four-week-proposal-limits" open>
<summary>Not decided here</summary><p>{LONG_EXERCISE}</p><ul><li>{LONG_EXERCISE}</li></ul>
</details>
</div></div></main></body></html>"""

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    for width in (320, 430):
      for color_scheme in ("light", "dark"):
        page = browser.new_page(viewport={"width": width, "height": 932}, color_scheme=color_scheme)
        page.set_content(HTML)
        overflow = page.locator(".four-week-proposal-view *").evaluate_all(
            "els => els.filter(el => el.scrollWidth > el.clientWidth + 1).map(el => ({tag: el.tagName, cls: el.className, scrollWidth: el.scrollWidth, clientWidth: el.clientWidth}))"
        )
        assert not overflow, f"{width}px {color_scheme} proposal descendants overflow: {overflow}"
        assert page.get_by_text("Four consecutive observation and review windows — not a workout schedule.").is_visible()
        assert page.locator(".four-week-proposal-week:not([open])").count() == 4
        page.close()
    browser.close()

print("Your next four weeks 320/430 light/dark comprehension and overflow check passed")
