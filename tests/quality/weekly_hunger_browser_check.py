import re
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "app" / "static" / "styles.css").read_text()
APP = (ROOT / "app" / "static" / "app.js").read_text()
BLOCK = re.search(
    r"// >>> WEEKLY_REVIEW\n(?P<body>.*?)\n    // <<< WEEKLY_REVIEW",
    APP,
    re.DOTALL,
)
assert BLOCK, "weekly review source block not found"
SOURCE = BLOCK.group("body")
PAYLOAD = {
    "state": "ready",
    "weeks": {
        "current_week": {
            "start": "2026-08-24",
            "end": "2026-08-30",
            "workouts": {"status": "known", "completed_sessions": 3, "session_ids": [11, 12, 13], "session_dates": ["2026-08-24", "2026-08-25", "2026-08-30"]},
            "nutrition": {"calendar_days": 7},
            "body_weight": {},
            "readiness": {
                "energy": {"average": 4.0, "days": 3},
                "soreness": {"average": 2.0, "days": 2},
                "hunger": {"average": 3.5, "days": 2},
            },
        },
        "comparison_week": {
            "start": "2026-08-17",
            "end": "2026-08-23",
            "workouts": {"status": "known", "completed_sessions": 0, "session_ids": [], "session_dates": []},
            "nutrition": {"calendar_days": 7},
            "body_weight": {},
            "readiness": {"hunger": {"average": None, "days": 0}},
        },
    },
    "prior_cycle": {},
    "current_proposal": {"comparison": {}},
    "safety": {"state": "clear"},
}
HTML = f"""<!doctype html><html><head><meta name="viewport" content="width=device-width">
<style>{CSS}</style></head><body><main class="shell"><div id="weekly-review" class="weekly-review-view"></div></main></body></html>"""

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    scenarios = 0
    for width in (320, 360, 390, 430):
        for theme in ("light", "dark"):
            page = browser.new_page(viewport={"width": width, "height": 844}, color_scheme=theme)
            errors = []
            page.on(
                "console",
                lambda message, captured=errors: captured.append(message.text)
                if message.type == "error"
                else None,
            )
            page.on("pageerror", lambda error, captured=errors: captured.append(str(error)))
            page.set_content(HTML)
            page.evaluate(
            """({source, payload}) => {
              const escapeHtml = value => String(value)
                .replaceAll('&', '&amp;').replaceAll('<', '&lt;')
                .replaceAll('>', '&gt;').replaceAll('"', '&quot;')
                .replaceAll("'", '&#039;');
              const $ = selector => document.querySelector(selector);
              const render = new Function('$', 'escapeHtml',
                source + '\\nreturn weeklyReviewMarkup;')($, escapeHtml);
              document.querySelector('#weekly-review').innerHTML = render(payload);
            }""",
            {"source": SOURCE, "payload": PAYLOAD},
        )
            # Detailed weekly metrics live behind the Cut Review "Details" disclosure.
            page.locator(".cut-review-details > summary").click()
            hunger = page.locator(".weekly-review-metric", has_text="Hunger")
            assert hunger.count() == 2
            assert hunger.nth(0).locator("strong").inner_text() == "3.5 average · 2 check-ins"
            assert hunger.nth(1).locator("strong").inner_text() == "Unknown"
            sources = page.locator(".weekly-review-sources")
            assert sources.count() == 2
            assert sources.nth(0).locator("summary").inner_text() == "Training sources, 24 Aug to 30 Aug"
            assert sources.nth(1).locator("summary").inner_text() == "Training sources, 17 Aug to 23 Aug"
            assert sources.nth(0).locator("summary").evaluate("el => getComputedStyle(el).minHeight") == "44px"
            sources.nth(0).locator("summary").focus()
            assert sources.nth(0).locator("summary").evaluate("el => el === document.activeElement")
            sources.nth(0).locator("summary").press("Enter")
            assert sources.nth(0).locator("li").all_inner_texts() == [
                "24 Aug · Session ID 11", "25 Aug · Session ID 12", "30 Aug · Session ID 13"
            ]
            sources.nth(1).locator("summary").click()
            assert "No completed sessions recorded" in sources.nth(1).inner_text()
            overflow = page.locator("#weekly-review, #weekly-review *").evaluate_all(
            """els => els.filter(el => el.scrollWidth > el.clientWidth + 1)
              .map(el => ({tag: el.tagName, cls: el.className,
                scrollWidth: el.scrollWidth, clientWidth: el.clientWidth}))"""
        )
            assert not overflow, f"{width}px {theme} weekly review overflow: {overflow}"
            assert not errors, f"{width}px {theme} browser errors: {errors}"
            page.close()
            scenarios += 1
    browser.close()

print(f"weekly hunger mobile rendering and overflow checks passed: {scenarios} scenarios")
