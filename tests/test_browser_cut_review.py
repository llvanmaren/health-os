"""Native Cut Review disclosure and Today navigation; synthetic payload only."""
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import evidence_dir, fullpage, lane  # noqa: F401
from tests.browser_bounds import bounded


@pytest.mark.parametrize("width", [390, 1440])
def test_cut_review_native_details_and_today_row(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    payload = client.get("/api/coaching/weekly-review").json()
    payload["cut_review"] = {"has_reviewed_week": False, "missing": ["Log weight 2+ times next week", "Log food on 4+ days"], "food_days": 0, "verdict": None}
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(page.locator("#today-weekly-review")).to_be_hidden()
    payload["cut_review"]["has_reviewed_week"] = True
    payload["cut_review"]["food_days"] = 2
    payload["safety"] = {"state": "abstained", "summary": "Recorded pain pauses adjustment review."}
    page.click('[data-target="overview-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(page.locator("#today-weekly-review")).to_be_visible()
    page.click("#today-weekly-review")
    expect(page.locator("#cut-review-card")).to_be_visible()
    expect(page.locator(".cut-review-headline")).to_have_text("Not enough data this week")
    # The gap itself fills the one action slot, and offers no goals control.
    expect(page.locator(".cut-review-action-text")).to_have_text("Log weight 2+ times next week")
    expect(page.locator(".cut-review-action-cta")).to_have_count(0)
    expect(page.locator(".cut-review-chart")).to_have_count(0)
    details = page.locator(".cut-review-details")
    expect(details).not_to_have_attribute("open", "")
    details.locator(":scope > summary").click()
    for heading in ("Previous recommendation", "Current proposal", "Safety context for reviewed weeks"):
        expect(details.get_by_role("heading", name=heading, exact=True)).to_be_visible()
    expect(details.locator(".weekly-review-sources")).to_have_count(2)
    expect(details.locator(".weekly-review-context-sources")).to_have_count(4)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@pytest.mark.parametrize("width", [390, 1440])
def test_cut_review_key_lifts_states(fullpage, width):
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    payload = client.get("/api/coaching/weekly-review").json()
    payload["safety"] = {"state": "clear"}
    cut = dict(has_reviewed_week=True, missing=[], food_days=6, verdict="On pace",
               change_kg_per_week=-0.6, change_pct_per_week=-0.7, strength_verdict="holding")
    payload["cut_review"] = cut
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    for status, label, css in [("up", "Up", "is-goal-met"), ("holding", "Holding", "is-goal-met"),
                               ("down", "Down", "is-over"), ("new", "New", "")]:
        cut["key_lifts"] = [{"exercise": "Bench <safe>", "status": status, "metric": "e1rm",
                             "best": {"weight_kg": 80, "reps": 5, "e1rm_kg": 93.3}},
                            {"exercise": "Pull-up", "status": "holding", "metric": "reps",
                             "best": {"weight_kg": None, "reps": 12, "e1rm_kg": None}}]
        page.evaluate(bounded("() => loadWeeklyReview()"))
        rows = page.locator(".cut-review-lifts li")
        expect(rows).to_have_count(2)
        expect(rows.first.locator(".goal-status")).to_have_text("↑ Up" if status == "up"
            else "→ Holding" if status == "holding"
            else "↓ Down" if status == "down" else "· New")
        assert label in rows.first.locator(".goal-status").inner_text()
        expect(rows.first).to_have_attribute("class", css)
        expect(rows.first).to_contain_text("Bench <safe>")
        expect(rows.first).to_contain_text("80 kg × 5 · e1RM 93.3 kg")
        expect(rows.nth(1)).to_contain_text("12 reps · bodyweight")
    expect(page.locator(".cut-review-strength")).to_have_text("lifts holding")
    training = page.locator(".cut-review-grid section").nth(2)
    training.locator("summary").click()
    expect(training).to_contain_text("within ±2.5 % counts as holding")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    cut["key_lifts"] = []
    cut["strength_verdict"] = None
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(training).to_contain_text("No workouts logged this week")
    expect(page.locator(".cut-review-strength")).to_have_count(0)
    del cut["key_lifts"]
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(training).to_contain_text("Key lifts unavailable")
    assert not errors


def _goal_payload(client, cut):
    payload = client.get("/api/coaching/weekly-review").json()
    payload["safety"] = {"state": "clear"}
    payload["cut_review"] = {"has_reviewed_week": True, "missing": [], "food_days": 6,
                             "change_kg_per_week": 0.3, "change_pct_per_week": 0.4, **cut}
    return payload


@pytest.mark.parametrize("width", [390, 1440])
def test_the_card_names_the_goal_and_keeps_every_other_block(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    cases = [
        ("lose", "Cut Review", "On pace", "met", "Cut on pace", "your goal is lose"),
        ("gain", "Lean-bulk Review", "Gaining on pace", "met", "Gaining on pace", "your goal is gain"),
        ("maintain", "Maintenance Review", "Drifting up", "watch", "Drifting up", "steady is staying within"),
    ]
    bands = {"lose": {"on_pace_min": -1.0, "on_pace_max": -0.25},
             "gain": {"on_pace_min": 0.25, "on_pace_max": 0.5},
             "maintain": {"on_pace_min": -0.25, "on_pace_max": 0.25}}
    payload = _goal_payload(client, {})
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    for goal, title, verdict, status, headline, band in cases:
        payload["cut_review"].update(goal=goal, goal_title=title, verdict=verdict,
                                     verdict_status=status, bands=bands[goal])
        page.evaluate(bounded("() => loadWeeklyReview()"))
        expect(page.locator("#cut-review-heading")).to_have_text(title)
        expect(page.locator(".cut-review-headline")).to_have_text(headline)
        weight = page.locator(".cut-review-grid section").first
        # One big pace number, not a sentence the phone can break apart.
        pace = weight.locator(".cut-review-big")
        expect(pace.locator("strong")).to_have_text("+0.4")
        expect(pace.locator(".cut-review-big-unit")).to_have_text("%/wk")
        expect(weight.locator(".cut-review-value")).to_have_text("+0.3 kg/week")
        # The one action slot restates which side of the band the week sat on.
        expect(page.locator(".cut-review-action-text")).to_have_text(
            "Inside your goal band this week." if status == "met"
            else "Outside your goal band this week.")
        expect(page.locator(".cut-review-action-cta")).to_have_count(1)
        assert page.locator(".cut-review-action-cta").bounding_box()["height"] >= 44
        expect(weight.locator(".goal-status")).to_have_text(verdict)
        expect(weight.locator(".cut-review-big")).to_have_class(
            "cut-review-big is-goal-met" if status == "met" else "cut-review-big is-over")
        expect(weight.locator("p").filter(has=page.locator(".goal-status"))).to_have_class(
            "is-goal-met" if status == "met" else "is-over")
        weight.locator("summary").click()
        expect(weight).to_contain_text(band)
        weight.locator("summary").click()
        # Food, training and key lifts belong to every goal, not just the cut.
        for section, text in ((1, "6/7 days logged"), (2, "workouts")):
            expect(page.locator(".cut-review-grid section").nth(section)).to_contain_text(text)
        expect(page.locator(".cut-review-goal-cta")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@pytest.mark.parametrize("width", [390, 1440])
def test_an_unanswered_goal_shows_pace_and_one_settings_pointer(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    payload = _goal_payload(client, {"goal": "unknown", "goal_title": "Weekly Review",
                                     "bands": None, "verdict": None, "verdict_status": None,
                                     "change_kg_per_week": -0.6, "change_pct_per_week": -0.8})
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(page.locator("#cut-review-heading")).to_have_text("Weekly Review")
    expect(page.locator(".cut-review-headline")).to_have_text("Week observed")
    weight = page.locator(".cut-review-grid section").first
    expect(weight.locator(".cut-review-big strong")).to_have_text("−0.8")
    expect(weight.locator(".cut-review-big-unit")).to_have_text("%/wk")
    expect(weight.locator(".cut-review-value")).to_have_text("−0.6 kg/week")
    # No verdict means no action slot: the Settings pointer is the whole ask.
    expect(page.locator(".cut-review-action")).to_have_count(0)
    expect(weight.locator(".goal-status")).to_have_count(0)
    cta = page.locator(".cut-review-goal-cta")
    expect(cta).to_have_count(1)
    expect(page.locator(".cut-review-goal-unset")).to_contain_text("No body weight goal is set")
    assert cta.bounding_box()["height"] >= 44
    weight.locator("summary").click()
    expect(weight).to_contain_text("no band applies and no verdict is shown")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    cta.click()
    expect(page.locator('[data-settings-view="coaching"]')).to_be_visible()
    expect(page.locator("#profile-weight-direction")).to_be_focused()
    assert not errors


def _chart_payload(client, goal="lose"):
    """A judged week with eight weeks of weigh-ins, day marks and lift series."""
    payload = client.get("/api/coaching/weekly-review").json()
    payload["safety"] = {"state": "clear"}
    week = payload["weeks"]["current_week"]
    end = date.fromisoformat(week["end"])
    points = []
    for index in range(16):
        day = (end - timedelta(days=(15 - index) * 3)).isoformat()
        points.append({"date": day, "weight_kg": round(80 - index * 0.12, 2),
                       "trend_kg": round(80 - index * 0.11, 3)})
    bands = {"lose": {"on_pace_min": -1.0, "on_pace_max": -0.25},
             "unknown": None}[goal]
    payload["cut_review"] = {
        "has_reviewed_week": True, "missing": [], "food_days": 6,
        "change_kg_per_week": -0.6, "change_pct_per_week": -0.7,
        "goal": goal, "goal_title": "Cut Review" if goal == "lose" else "Weekly Review",
        "bands": bands, "verdict": "On pace" if goal == "lose" else None,
        "verdict_status": "met" if goal == "lose" else None,
        "strength_verdict": "up",
        "weight_chart": {"unit": "kg", "weeks": 8, "trend_days": 7, "points": points},
        "key_lifts": [{"exercise": "Back Squat", "metric": "e1rm", "status": "up",
                       "best": {"weight_kg": 110, "reps": 5, "e1rm_kg": 128.3},
                       "series": [{"date": "2026-10-05", "value": 118, "in_week": False},
                                  {"date": "2026-10-12", "value": 123, "in_week": False},
                                  {"date": "2026-10-20", "value": 128.3, "in_week": True}]}],
    }
    week["nutrition"]["cut_goals"] = {
        "protein_target_g": 150, "protein_goal_days": 4, "calorie_target": 2900,
        "days": [{"date": (date.fromisoformat(week["start"]) + timedelta(days=offset)).isoformat(),
                  "logged": status != "none", "verified_protein_g": None, "status": status}
                 for offset, status in enumerate(
                     ["protein_met", "protein_met", "protein_under", "logged",
                      "none", "protein_met", "protein_met"])]}
    return payload


@pytest.mark.parametrize("width", [390, 1440])
def test_the_visual_review_draws_the_week_without_overflowing(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    payload = _chart_payload(client)
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    chart = page.locator(".cut-review-chart")
    expect(chart).to_have_count(1)
    expect(chart).to_have_attribute("role", "img")
    assert "8 weeks to" in chart.get_attribute("aria-label")
    # The goal band is the pace rail's job: nothing is shaded over the weigh-ins.
    expect(page.locator(".cut-review-chart-band")).to_have_count(0)
    expect(page.locator(".cut-review-chart-week")).to_have_count(1)
    expect(page.locator(".cut-review-chart-trend")).to_have_count(1)
    expect(page.locator(".cut-review-chart-dot")).to_have_count(16)
    # The band rail: both edges and the marker, on the axis the band is in.
    rail = page.locator(".cut-review-rail")
    expect(rail).to_have_count(1)
    expect(rail).to_have_class("cut-review-rail is-goal-met")
    expect(page.locator(".cut-review-rail-key")).to_have_text(
        "Goal band −1 to −0.25 %/wk. This week −0.7 %/wk.")
    band_box = page.locator(".cut-review-rail-band").bounding_box()
    mark_box = page.locator(".cut-review-rail-mark").bounding_box()
    # On pace at −0.7 puts the marker inside the shaded band.
    assert band_box["x"] <= mark_box["x"] <= band_box["x"] + band_box["width"], (band_box, mark_box)
    # One short caption, on one line, at the app's secondary text size — never
    # the caption size that was unreadable on the phone.
    key = page.locator(".cut-review-chart-key")
    expect(key).to_have_text("Line: weigh-ins. Grey line: 7-day average.")
    for selector in (".cut-review-chart-key", ".cut-review-rail-key"):
        size = page.evaluate(
            "selector => parseFloat(getComputedStyle(document.querySelector(selector)).fontSize)",
            selector)
        assert size >= 14, (selector, size)
    assert page.evaluate(
        "() => document.querySelector('.cut-review-chart-key').getClientRects().length") == 1
    # The long explanation is behind a native disclosure: closed, keyboard
    # reachable, a 44 px target, and it carries what the caption dropped.
    summary = page.locator("#cut-review-card .cut-explainer > summary").first
    expect(summary).to_have_text("How this is worked out")
    assert page.evaluate(
        "() => document.querySelector('#cut-review-card .cut-explainer').open") is False
    assert summary.bounding_box()["height"] >= 44, summary.bounding_box()
    summary.press("Enter")
    assert page.evaluate(
        "() => document.querySelector('#cut-review-card .cut-explainer').open") is True
    expect(page.locator("#cut-review-card .cut-explainer p").first).to_contain_text(
        "not drawn on the chart")
    # The chart is inside the card at both widths, and tall enough to read.
    box, card = chart.bounding_box(), page.locator("#cut-review-card").bounding_box()
    assert box["width"] <= card["width"] + 1, (box, card)
    assert box["height"] >= 80, box
    # Seven day marks, each the 10 px adherence dot of design spec 1.8 (S40)
    # and each carrying its own text.
    marks = page.locator(".cut-review-day-mark")
    expect(marks).to_have_count(7)
    assert marks.first.bounding_box()["width"] >= 10
    expect(page.locator(".cut-review-days li .sr-only").first).to_contain_text("at protein goal")
    # One sparkline, drawn only because the lift has more than one trained day.
    expect(page.locator(".cut-review-spark-line")).to_have_count(1)
    expect(page.locator(".cut-review-lifts .goal-status")).to_have_text("↑ Up")
    # The pace number and its unit stay on one line together.
    assert page.evaluate(
        "() => document.querySelector('.cut-review-big > strong').getClientRects().length") == 1
    assert page.evaluate(
        """() => {
          const n = document.querySelector('.cut-review-big > strong').getBoundingClientRect();
          const u = document.querySelector('.cut-review-big-unit').getBoundingClientRect();
          return Math.abs(n.bottom - u.bottom) < n.height;
        }""")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@pytest.mark.parametrize("width", [390])
def test_an_unanswered_goal_draws_the_line_with_no_band(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844})
    payload = _chart_payload(client, goal="unknown")
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(page.locator(".cut-review-chart-trend")).to_have_count(1)
    expect(page.locator(".cut-review-chart-band")).to_have_count(0)
    expect(page.locator(".cut-review-rail")).to_have_count(0)
    # The caption never carries the band statement now; the unset-goal line and
    # the disclosure do, in words.
    expect(page.locator(".cut-review-chart-key")).to_have_text(
        "Line: weigh-ins. Grey line: 7-day average.")
    expect(page.locator(".cut-review-goal-unset")).to_contain_text(
        "No body weight goal is set")
    page.locator("#cut-review-card .cut-explainer > summary").first.click()
    expect(page.locator("#cut-review-card .cut-explainer p").first).to_contain_text(
        "Your body weight goal is not set")
    expect(page.locator(".cut-review-goal-cta")).to_have_count(1)
    assert not errors


@pytest.mark.parametrize("width", [390])
def test_the_chart_animation_yields_to_reduced_motion(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844})
    payload = _chart_payload(client)
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.emulate_media(reduced_motion="reduce")
    page.evaluate(bounded("() => loadWeeklyReview()"))
    assert page.evaluate(
        "() => getComputedStyle(document.querySelector('.cut-review-chart-trend')).animationName"
    ) == "none"
    # Reduced motion shows the finished chart, not a hidden one.
    assert page.evaluate(
        "() => getComputedStyle(document.querySelector('.cut-review-chart-dot')).opacity") == "1"
    assert page.evaluate(
        "() => getComputedStyle(document.querySelector('.cut-review-chart-trend')).strokeDasharray"
    ) == "none"
    page.emulate_media(reduced_motion="no-preference")
    assert not errors
