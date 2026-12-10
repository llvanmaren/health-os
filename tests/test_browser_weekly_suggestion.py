"""The weekly coaching suggestion on a real page (issue #29, S13).

Synthetic payloads only: the review GET and the decision POST are both
intercepted, so nothing here touches a real goal. What these prove is what a
static read cannot — the slot is readable and tappable at 390 px, the two
controls are 44 px rounded rects, Approve sends only the id the card rendered,
and a refused answer leaves the card exactly as it was.
"""
from datetime import date, timedelta

import json

import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import evidence_dir, fullpage, lane  # noqa: F401
from tests.browser_bounds import bounded

SUGGESTION = {
    "suggestion_id": "cd7a8cb24e1f6d8c",
    "kind": "calorie_change",
    "rule": "pace_outside_band",
    "reason": None,
    "headline": "Try −150 kcal next week",
    "detail": "3000 → 2850 kcal a day.",
    "calorie_delta_kcal": -150,
    "from_calorie_target": 3000,
    "to_calorie_target": 2850,
    "changes_calorie_target": True,
    "max_step_kcal": 150,
    "policy_id": "weekly_coaching_suggestion",
    "policy_version": "1",
    "content_schema_version": 1,
    "note": None,
    "note_provider": "off",
    "evidence": {},
    "open": True,
    "decided": None,
}


def _payload(client, **over):
    payload = client.get("/api/coaching/weekly-review").json()
    payload["safety"] = {"state": "clear"}
    week = payload["weeks"]["current_week"]
    suggestion = {**SUGGESTION, "week_start": week["start"], "week_end": week["end"]}
    payload["cut_review"] = {
        "has_reviewed_week": True, "missing": [], "food_days": 6,
        "goal": "gain", "goal_title": "Lean-bulk Review",
        "change_kg_per_week": 1.05, "change_pct_per_week": 1.48,
        "verdict": "Above your target pace", "verdict_status": "watch",
        "band_position": "above", "target_rate_kg_per_week": 0.2,
        "bands": {"direction": "gain", "unit": "percent_body_weight_per_week",
                  "on_pace_min": 0.14, "on_pace_max": 0.42, "source": "target_rate",
                  "target_rate_kg_per_week": 0.2, "tolerance_kg_per_week": 0.1,
                  "on_pace_min_kg": 0.1, "on_pace_max_kg": 0.3,
                  "reference_weight_kg": 71.0},
        "goal_weight": {"goal_weight_kg": 75.0, "current_weight_kg": 71.9,
                        "remaining_kg": 3.1, "state": "estimated", "reason": None,
                        "weeks": 3},
        "weight_chart": {"unit": "kg", "weeks": 8, "trend_days": 7, "points": []},
        "key_lifts": [], "strength_verdict": None,
        "suggestion": suggestion, "last_decision": None,
    }
    payload["cut_review"].update(over)
    return payload


@pytest.mark.parametrize("width", [390, 1440])
def test_the_suggestion_is_readable_and_tappable(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    payload = _payload(client)
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    slot = page.locator(".cut-review-suggestion")
    expect(slot).to_have_count(1)
    expect(slot.locator(".cut-review-action-text")).to_have_text("Try −150 kcal next week")
    expect(slot.locator(".cut-review-suggestion-detail")).to_have_text("3000 → 2850 kcal a day.")
    # Amber hold, always labelled in text. Never red.
    expect(slot).to_have_class("cut-review-action cut-review-suggestion is-over")
    # Both controls are 44 px rounded rects, never pills.
    controls = slot.locator(".cut-review-suggestion-decide")
    expect(controls).to_have_count(2)
    expect(controls.nth(0)).to_have_text("Approve")
    expect(controls.nth(1)).to_have_text("Not now")
    for index in range(2):
        box = controls.nth(index).bounding_box()
        assert box["height"] >= 44, box
        radius = page.evaluate(
            "i => getComputedStyle(document.querySelectorAll('.cut-review-suggestion-decide')[i])"
            ".borderRadius", index)
        assert radius not in ("", "999px", "50%"), radius
    # Readable text, never the caption size.
    for selector in (".cut-review-action-text", ".cut-review-suggestion-detail"):
        size = page.evaluate(
            "s => parseFloat(getComputedStyle(document.querySelector(s)).fontSize)", selector)
        assert size >= 14, (selector, size)
    # The owner's own band and destination are both quoted from the payload,
    # on the axis he wrote them in and rounded to something readable.
    expect(page.locator(".cut-review-rail-key")).to_have_text(
        "Goal band +0.1 to +0.3 kg/wk. This week +1.05 kg/wk.")
    weight = page.locator(".cut-review-grid section").first
    expect(weight.locator(".cut-review-goal-weight")).to_have_text(
        "goal 75 kg · ~3 weeks at this pace")
    weight.locator("summary").click()
    expect(weight).to_contain_text(
        "Band used: your own target of +0.20 kg a week, give or take 0.1 kg.")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@pytest.mark.parametrize("width", [390, 1440])
def test_approving_sends_only_the_id_the_card_rendered(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    payload = _payload(client)
    decided = json.loads(json.dumps(payload))
    decided["cut_review"]["suggestion"]["open"] = False
    decided["cut_review"]["suggestion"]["decided"] = {
        "week_start": payload["weeks"]["current_week"]["start"],
        "week_end": payload["weeks"]["current_week"]["end"],
        "suggestion_id": SUGGESTION["suggestion_id"], "kind": "calorie_change",
        "decision": "approved", "from_calorie_target": 3000,
        "to_calorie_target": 2850, "applied": True,
        "decided_at": "2026-11-01 09:00:00"}
    state = {"decided": False}
    posts = []

    def review(route):
        route.fulfill(json=decided if state["decided"] else payload)

    def decide(route):
        posts.append(json.loads(route.request.post_data))
        state["decided"] = True
        route.fulfill(json={"ok": True, "duplicate": False,
                            "decision": decided["cut_review"]["suggestion"]["decided"],
                            "goals": {"calorie_target": 2850}})

    page.route("**/api/coaching/weekly-review?*", review)
    page.route("**/api/coaching/weekly-suggestion/decision", decide)
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    page.locator(".cut-review-suggestion-decide").first.click()
    expect(page.locator(".cut-review-suggestion-decided")).to_have_text(
        "Approved · calorie goal 3000 → 2850 kcal.")
    expect(page.locator(".cut-review-suggestion-decide")).to_have_count(0)
    assert len(posts) == 1, posts
    assert sorted(posts[0]) == ["date", "decision", "request_id", "suggestion_id", "week_start"]
    assert posts[0]["decision"] == "approved"
    assert posts[0]["suggestion_id"] == SUGGESTION["suggestion_id"]
    assert posts[0]["week_start"] == payload["weeks"]["current_week"]["start"]
    assert not errors


@pytest.mark.parametrize("width", [390])
def test_declining_records_the_answer_and_closes_the_week(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844})
    payload = _payload(client)
    declined = json.loads(json.dumps(payload))
    declined["cut_review"]["suggestion"]["open"] = False
    declined["cut_review"]["suggestion"]["decided"] = {
        "week_start": payload["weeks"]["current_week"]["start"],
        "suggestion_id": SUGGESTION["suggestion_id"], "kind": "calorie_change",
        "decision": "not_now", "from_calorie_target": None,
        "to_calorie_target": None, "applied": False,
        "decided_at": "2026-11-01 09:00:00"}
    state = {"decided": False}
    posts = []
    page.route("**/api/coaching/weekly-review?*",
               lambda route: route.fulfill(json=declined if state["decided"] else payload))

    def decide(route):
        posts.append(json.loads(route.request.post_data))
        state["decided"] = True
        route.fulfill(json={"ok": True, "duplicate": False, "decision": {},
                            "goals": {"calorie_target": 3000}})

    page.route("**/api/coaching/weekly-suggestion/decision", decide)
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    page.locator(".cut-review-suggestion-decide").nth(1).click()
    expect(page.locator(".cut-review-suggestion-decided")).to_have_text(
        "Not now · nothing changed.")
    assert posts[0]["decision"] == "not_now"
    assert not errors


@pytest.mark.parametrize("width", [390])
def test_a_refused_answer_leaves_the_card_exactly_as_it_was(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844})
    payload = _payload(client)
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.route("**/api/coaching/weekly-suggestion/decision", lambda route: route.fulfill(
        status=409, json={"detail": "Reload the Weekly Review before deciding."}))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    before = page.locator(".cut-review-suggestion .cut-review-action-text").inner_text()
    page.locator(".cut-review-suggestion-decide").first.click()
    expect(page.locator(".cut-review-suggestion-status")).to_contain_text(
        "Reload the Weekly Review before deciding.")
    # The suggestion, and both controls, are still exactly what they were.
    expect(page.locator(".cut-review-suggestion .cut-review-action-text")).to_have_text(before)
    expect(page.locator(".cut-review-suggestion-decide")).to_have_count(2)
    for index in range(2):
        assert page.locator(".cut-review-suggestion-decide").nth(index).is_enabled()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@pytest.mark.parametrize("width", [390, 1440])
def test_last_weeks_decision_is_one_quiet_line_inside_the_card(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    payload = _payload(client, last_decision={
        "week_start": "2026-10-12", "week_end": "2026-10-18", "decision": "approved",
        "kind": "calorie_change", "applied": True, "from_calorie_target": 2900,
        "to_calorie_target": 3000, "action": "+100 kcal", "pace_kg_per_week": 0.22,
        "summary": "Last week: +100 kcal → pace +0.22 kg/wk"})
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    line = page.locator(".cut-review-last-decision")
    expect(line).to_have_count(1)
    expect(line).to_have_text("Last week: +100 kcal → pace +0.22 kg/wk")
    # Inside the suggestion card, not a loose line under it.
    expect(page.locator(".cut-review-suggestion .cut-review-last-decision")).to_have_count(1)
    assert page.evaluate(
        "() => document.querySelector('.cut-review-last-decision').closest("
        "'.cut-review-suggestion') !== null")
    size = page.evaluate(
        "() => parseFloat(getComputedStyle(document.querySelector('.cut-review-last-decision')).fontSize)")
    assert size >= 14, size
    # The card is one box: the line sits within its painted bounds.
    card = page.locator(".cut-review-suggestion").bounding_box()
    box = line.bounding_box()
    assert card["y"] <= box["y"] and box["y"] + box["height"] <= card["y"] + card["height"], (card, box)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@pytest.mark.parametrize("width", [390])
def test_a_week_with_no_suggestion_keeps_the_shipped_slot(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844})
    payload = _payload(client, suggestion=None)
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    expect(page.locator(".cut-review-suggestion")).to_have_count(0)
    expect(page.locator(".cut-review-action-text")).to_have_text(
        "Outside your goal band this week.")
    expect(page.locator(".cut-review-action-cta")).to_have_count(1)
    assert not errors


@pytest.mark.parametrize("width", [390])
def test_too_little_logging_asks_for_days_and_offers_no_calorie_number(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844})
    payload = _payload(client, suggestion={
        **SUGGESTION, "kind": "log_more_days", "rule": "too_few_food_days",
        "reason": "food_days", "headline": "Log more days first",
        "detail": "Food was logged on 3 days of 7. 5 is enough to suggest a calorie change.",
        "calorie_delta_kcal": None, "from_calorie_target": None,
        "to_calorie_target": None, "changes_calorie_target": False,
        "week_start": "2026-10-19", "week_end": "2026-10-25",
    })
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    slot = page.locator(".cut-review-suggestion")
    expect(slot.locator(".cut-review-action-text")).to_have_text("Log more days first")
    expect(slot).to_contain_text("5 is enough to suggest a calorie change.")
    assert "kcal" not in slot.inner_text()
    # Still decidable: a gap is an answer the owner can acknowledge. There is
    # nothing to approve here, so the primary control says so.
    controls = slot.locator(".cut-review-suggestion-decide")
    expect(controls).to_have_count(2)
    expect(controls.nth(0)).to_have_text("Got it")
    expect(controls.nth(1)).to_have_text("Not now")
    assert "Approve" not in slot.inner_text()
    assert not errors


@pytest.mark.parametrize("width", [390])
def test_an_on_track_week_reads_as_success_not_as_a_warning(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844})
    payload = _payload(client, verdict="On your target pace", verdict_status="met",
                       band_position="in", change_kg_per_week=0.2,
                       change_pct_per_week=0.28, suggestion={
        **SUGGESTION, "kind": "no_change", "rule": "on_track", "reason": None,
        "headline": "No change — keep going",
        "detail": "The week sat inside your band, so the plan stays as it is.",
        "calorie_delta_kcal": None, "from_calorie_target": None,
        "to_calorie_target": None, "changes_calorie_target": False,
        "week_start": "2026-10-19", "week_end": "2026-10-25",
    })
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    slot = page.locator(".cut-review-suggestion")
    expect(slot).to_have_class("cut-review-action cut-review-suggestion is-goal-met")
    expect(slot.locator(".cut-review-action-text")).to_have_text("No change — keep going")
    expect(slot.locator(".cut-review-suggestion-decide").nth(0)).to_have_text("Got it")
    assert "Approve" not in slot.inner_text()
    assert not errors


@pytest.mark.parametrize("width", [390])
def test_acknowledging_a_week_with_nothing_to_change_reads_as_noted(fullpage, width):  # noqa: F811
    """"Approve · nothing to change" was a contradiction; this says what happened."""
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844})
    acknowledged = {
        **SUGGESTION, "kind": "no_change", "rule": "on_track", "reason": None,
        "headline": "No change — keep going",
        "detail": "The week sat inside your band, so the plan stays as it is.",
        "calorie_delta_kcal": None, "from_calorie_target": None,
        "to_calorie_target": None, "changes_calorie_target": False,
    }
    payload = _payload(client, suggestion=acknowledged, verdict_status="met")
    week = payload["weeks"]["current_week"]
    payload["cut_review"]["suggestion"]["week_start"] = week["start"]
    decided = json.loads(json.dumps(payload))
    decided["cut_review"]["suggestion"]["open"] = False
    decided["cut_review"]["suggestion"]["decided"] = {
        "week_start": week["start"], "week_end": week["end"],
        "suggestion_id": SUGGESTION["suggestion_id"], "kind": "no_change",
        "decision": "approved", "from_calorie_target": None,
        "to_calorie_target": None, "applied": False,
        "decided_at": "2026-11-01 09:00:00"}
    state = {"decided": False}
    posts = []
    page.route("**/api/coaching/weekly-review?*",
               lambda route: route.fulfill(json=decided if state["decided"] else payload))

    def decide(route):
        posts.append(json.loads(route.request.post_data))
        state["decided"] = True
        route.fulfill(json={"ok": True, "duplicate": False, "decision": {}, "goals": {}})

    page.route("**/api/coaching/weekly-suggestion/decision", decide)
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    page.locator(".cut-review-suggestion-decide").first.click()
    line = page.locator(".cut-review-suggestion-decided")
    expect(line).to_have_text("Noted.")
    # Server semantics are untouched: the same recorded decision, new wording.
    assert posts[0]["decision"] == "approved"
    assert not errors


@pytest.mark.parametrize("width", [390, 1440])
def test_settings_offers_the_own_target_as_two_optional_fields(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    page.click('[data-target="settings-panel"]')
    page.click('[data-settings-open="coaching"]')
    expect(page.locator("#coaching-profile-card")).to_be_visible()
    rate = page.locator("#profile-target-rate")
    weight = page.locator("#profile-goal-weight")
    expect(rate).to_be_visible()
    expect(weight).to_be_visible()
    # Optional: both start blank, so nothing is a target until it is typed.
    expect(rate).to_have_value("")
    expect(weight).to_have_value("")
    for control in (rate, weight):
        assert control.bounding_box()["height"] >= 44, control.bounding_box()
    # The bounds the server enforces are the bounds the control offers.
    assert rate.get_attribute("min") == "-1" and rate.get_attribute("max") == "0.75"
    assert weight.get_attribute("min") == "20" and weight.get_attribute("max") == "400"
    expect(page.locator(".profile-hint")).to_contain_text("never changes it by itself")
    rate.fill("0.2")
    weight.fill("75")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors
