"""S47: the weekly review shows estimated maintenance calories; synthetic data only.

One line ("Estimated maintenance: 2,650–2,900 kcal/day") beside the suggestion,
with its inputs behind "How this is worked out", or one quiet line naming what
is still missing. Every number is quoted from the server's payload.
"""
from datetime import date

import pytest
from playwright.sync_api import expect

from app import db
from app import weekly_review as wr
from test_browser_nutrition_desktop_composition import evidence_dir, fullpage, lane  # noqa: F401
from test_browser_cut_review import _chart_payload
from tests.browser_bounds import bounded

ESTIMATE = {
    "state": "estimated", "derivation": "intake_minus_least_squares_weight_trend_v1",
    "changes_targets": False,
    "rule": {"lookback_days": 28, "min_days": 14, "min_logged_share": 0.8, "min_weigh_ins": 6,
             "kcal_per_kg": 7700, "logging_allowance_share": 0.05, "round_kcal": 50},
    "window": {"start": "2026-10-19", "end": "2026-11-08", "days": 21},
    "logged_days": 19, "logged_share": 0.905, "weigh_ins": 9,
    "average_intake_kcal": 2410, "trend_kg_per_week": -0.35, "trend_se_kg_per_week": 0.146,
    "trend_allowance_kcal": 160, "logging_allowance_kcal": 121,
    "low_kcal": 2650, "high_kcal": 2900, "missing": [],
}

NOT_ENOUGH = {
    "state": "not_enough_data", "changes_targets": False,
    "rule": ESTIMATE["rule"], "window": {"start": "2026-10-30", "end": "2026-11-08", "days": 10},
    "logged_days": 9, "weigh_ins": 4,
    "missing": [{"gate": "days", "have": 10, "need": 14, "of_days": None},
                {"gate": "weigh_ins", "have": 4, "need": 6, "of_days": None}],
}


def _ink(page, token):
    return page.evaluate("""name => { const probe = document.createElement('span');
        probe.style.color = `var(${name})`; document.body.append(probe);
        const value = getComputedStyle(probe).color; probe.remove(); return value; }""", token)


def _open_review(page, payload):
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(page.locator(".cut-review-headline")).to_be_visible()


@pytest.mark.parametrize("width", [430, 1440])
def test_the_estimate_is_one_line_with_its_working_behind_a_disclosure(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932 if width == 430 else 900})
    payload = _chart_payload(client)
    payload["maintenance_estimate"] = ESTIMATE
    _open_review(page, payload)
    block = page.locator("#cut-review-card .cut-review-maintenance")
    expect(block).to_have_count(1)
    line = block.locator(".cut-review-maintenance-line")
    expect(line).to_have_text("Estimated maintenance: 2,650–2,900 kcal/day")
    # Beside the suggestion slot, above the three metric sections.
    order = page.evaluate("""() => {
        const card = document.querySelector('#cut-review-card');
        const block = card.querySelector('.cut-review-maintenance');
        const action = card.querySelector('.cut-review-action');
        const grid = card.querySelector('.cut-review-grid');
        return {afterAction: !!(action.compareDocumentPosition(block) & Node.DOCUMENT_POSITION_FOLLOWING),
                beforeGrid: !!(block.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING)};
    }""")
    assert order == {"afterAction": True, "beforeGrid": True}, order
    # Monochrome: ink text, no goal or accent colour on the number.
    assert line.evaluate("el => getComputedStyle(el).color") in (_ink(page, "--ink"), _ink(page, "--ink-2"))
    how = block.locator("details.cut-explainer")
    expect(how).not_to_have_attribute("open", "")
    summary = how.locator(":scope > summary")
    expect(summary).to_have_text("How this is worked out")
    assert summary.bounding_box()["height"] >= 44
    summary.click()
    text = how.inner_text()
    for quoted in ("the 21 days 19 Oct–8 Nov", "logged on 19 of them (90%)", "weighed in on 9",
                   "every food on it has known calories", "2,410 kcal a day", "−0.35 kg a week",
                   "straight line fitted through every weigh-in",
                   "average intake − weight trend per day × 7,700 kcal",
                   "Range: 2,650–2,900 kcal/day", "±160 kcal for the trend", "±121 kcal for food logs",
                   "off by 5%", "nearest 50", "never changes your targets or the weekly suggestion"):
        assert quoted in text, (quoted, text)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@pytest.mark.parametrize("width", [430, 1440])
def test_thin_data_is_one_quiet_line_naming_what_is_missing(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 932 if width == 430 else 900})
    payload = _chart_payload(client)
    payload["maintenance_estimate"] = NOT_ENOUGH
    _open_review(page, payload)
    block = page.locator("#cut-review-card .cut-review-maintenance")
    expect(block.locator("p")).to_have_count(1)
    expect(block).to_have_text(
        "Not enough data yet for a maintenance estimate (needs 14 days, most days logged, "
        "6 weigh-ins). Still short: 10 of 14 days · 4 of 6 weigh-ins.")
    expect(block.locator("details")).to_have_count(0)
    assert "kcal" not in block.inner_text()
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_the_real_server_review_carries_the_estimate_line(fullpage, width):  # noqa: F811
    # No stub: the lane's synthetic database holds a few foods from October and
    # one weigh-in added here in the reviewed week (so the card is past its
    # first-run sentence); the server says not enough data, gate by gate.
    page, _client, _calls, errors = fullpage
    page.set_viewport_size({"width": 430, "height": 932})
    local_today = date.fromisoformat(page.evaluate("localDateYmd()"))
    reviewed = wr.week_windows(local_today)["current_week"]
    with db.connect() as conn:
        conn.execute("INSERT INTO body_metrics(date, weight_kg, notes) VALUES (?, 80.4, '')",
                     (reviewed["start"],))
        conn.commit()
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    block = page.locator("#cut-review-card .cut-review-maintenance")
    expect(block).to_contain_text("Not enough data yet for a maintenance estimate")
    expect(block).to_contain_text("1 of 6 weigh-ins")
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_implausible_or_missing_estimates_show_no_number(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": 430, "height": 932})
    payload = _chart_payload(client)
    payload["maintenance_estimate"] = dict(ESTIMATE, state="implausible", low_kcal=None, high_kcal=None)
    _open_review(page, payload)
    block = page.locator("#cut-review-card .cut-review-maintenance")
    expect(block).to_contain_text("No maintenance estimate this week")
    assert "Estimated maintenance" not in block.inner_text()
    # An older server sends no key: the card has no maintenance line at all.
    payload.pop("maintenance_estimate")
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(page.locator("#cut-review-card .cut-review-maintenance")).to_have_count(0)
    assert not errors
