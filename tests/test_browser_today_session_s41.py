"""S41: Today names the next session and starts it (design spec §3.1, §4).

Real FastAPI handlers behind the browser, a fresh synthetic DB per test. The
plan's ``session`` field drives the hero only when its task is training; Start
goes through the Workouts tab's own Start; a pain or rest lead action, no
saved templates, a workout already today, and a draft in progress all keep
the old hero. Every assertion on the session hero fails on the S40/S42 base.
"""
import json
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from app import db
from test_browser_my_foods_management import lane, fullpage, evidence_dir  # noqa: F401

TEMPLATES = [
    {"key": "upper-a", "title": "Upper A", "exercises": [{"name": "Bench press", "sets": 3}, {"name": "Barbell row", "sets": 3}]},
    {"key": "lower-a", "title": "Lower A", "exercises": [
        {"name": "Back squat", "sets": 3}, {"name": "Romanian deadlift", "sets": 3}, {"name": "Leg curl", "sets": 2}]},
    {"key": "upper-b", "title": "Upper B", "exercises": [{"name": "Incline press", "sets": 3}]},
]


def _local_today(page):
    return date.fromisoformat(page.evaluate("localDateYmd()"))


def _seed(page, *, templates=True, done=(("Upper A", 2), ("Lower A", 5), ("Upper B", 3))):
    today = _local_today(page)
    with db.connect() as conn:
        # A weekly target the rolling count is under, so the lead action is the
        # training gap. No effective date: in effect on every day.
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES ('goals', ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps({"workouts_per_week": 6}),),
        )
        if templates:
            conn.execute(
                "INSERT INTO app_settings(key, value, updated_at) VALUES ('workout_templates', ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps({"templates": TEMPLATES}),),
            )
        for title, days_ago in done:
            cursor = conn.execute(
                "INSERT INTO workouts(date, title) VALUES (?, ?)",
                ((today - timedelta(days=days_ago)).isoformat(), title),
            )
            conn.execute(
                "INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg) VALUES (?, 'Bench press', 1, 5, 60)",
                (cursor.lastrowid,),
            )
    return today


def _checkin(page, client, today, **answers):
    # The browser's login went through this client's cookie jar, so the live
    # CSRF token is the page's own.
    headers = {"X-CSRF-Token": page.evaluate("csrfToken")}
    body = {"request_id": f"s41-checkin-{len(answers)}-{today.isoformat()}", "date": today.isoformat(), **answers}
    response = client.put("/api/readiness", json=body, headers=headers)
    assert response.status_code in (200, 201), response.text


def _open_today(page, width=430):
    page.set_viewport_size({"width": width, "height": 932 if width < 1000 else 900})
    with page.expect_response(lambda r: "/api/today/plan" in r.url):
        page.click("[data-target=overview-panel]")
    expect(page.locator("#today-now-action")).not_to_have_text("Checking today...")


def _label(day, today):
    return f"{day:%a} {day.day} {day:%b}" + (f" {day.year}" if day.year != today.year else "")


def _hero_button(page):
    return page.locator("#today-now-cta button")


@pytest.mark.parametrize("width", [430, 1440])
def test_hero_names_the_least_recent_session(fullpage, width):
    page, _, _, errors = fullpage
    today = _seed(page)
    _open_today(page, width)
    expect(page.locator("#today-now-action")).to_have_text("Lower A")
    last = today - timedelta(days=5)
    expect(page.locator("#today-now-why")).to_have_text(
        f"Last done {_label(last, today)}. Back squat and Romanian deadlift lead.")
    button = _hero_button(page)
    expect(button).to_have_count(1)
    expect(button).to_have_text("Start workout")
    expect(button).to_have_attribute("data-now-session", "lower-a")
    expect(page.locator("#today-now-freshness")).to_be_hidden()
    for word in ("scheduled", "today's session", "rotation", "Schedule your next workout"):
        expect(page.locator("#today-now")).not_to_contain_text(word)
    box = button.bounding_box()
    assert box["height"] >= 44, box
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if width >= 1000:
        # Desktop: the same hero, text left and the button right.
        text = page.locator("#today-now-action").bounding_box()
        assert box["x"] > text["x"] + text["width"], (box, text)
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_never_done_template_comes_first(fullpage, width):
    page, _, _, errors = fullpage
    _seed(page, done=(("Upper A", 2), ("Lower A", 5)))
    _open_today(page)
    expect(page.locator("#today-now-action")).to_have_text("Upper B")
    expect(page.locator("#today-now-why")).to_have_text("Not done yet. Incline press leads.")
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_start_workout_begins_that_session_locally(fullpage, width):
    page, _, _, errors = fullpage
    _seed(page)
    _open_today(page)
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method != "GET" else None)
    _hero_button(page).click()
    expect(page.locator("#workouts-panel")).to_be_visible()
    blocks = page.locator("#sets .exercise-block")
    expect(blocks).to_have_count(3)
    assert blocks.evaluate_all("els => els.map(e => e.dataset.exercise)") == [
        "Back squat", "Romanian deadlift", "Leg curl"]
    expect(page.locator("#workout-title")).to_have_value("Lower A")
    expect(page.locator("#active-workout-title")).to_have_text("Lower A")
    draft = page.evaluate("() => JSON.parse(localStorage.getItem(workoutDraftKey))")
    assert draft["active"] is True and draft["title"] == "Lower A", draft
    # A draft on this phone only: nothing was written to the server.
    assert not [url for url in writes if "/api/" in url], writes
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM workouts WHERE title = 'Lower A'").fetchone()[0] == 1
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_draft_in_progress_resumes_and_never_starts_a_second(fullpage, width):
    page, _, _, errors = fullpage
    _seed(page)
    _open_today(page)
    _hero_button(page).click()
    expect(page.locator("#sets .exercise-block")).to_have_count(3)
    # Back on Today with a live session: the old hero, which only navigates.
    _open_today(page)
    expect(page.locator("#today-now-cta [data-now-session]")).to_have_count(0)
    expect(page.locator("#today-now-cta [data-plan-action=training_gap]")).to_have_count(1)
    _hero_button(page).click()
    expect(page.locator("#workouts-panel")).to_be_visible()
    expect(page.locator("#sets .exercise-block")).to_have_count(3)
    # After a reload the draft is on the device only: Today keeps the old
    # hero and Choose workout lands on Resume, not on a new session.
    page.reload()
    expect(page.locator("#app-card")).to_be_visible()
    _open_today(page)
    expect(page.locator("#today-now-cta [data-now-session]")).to_have_count(0)
    _hero_button(page).click()
    expect(page.locator("#resume-workout")).to_be_visible()
    expect(page.locator("#sets .exercise-block")).to_have_count(0)
    draft = page.evaluate("() => JSON.parse(localStorage.getItem(workoutDraftKey))")
    assert draft["title"] == "Lower A", draft
    assert not errors


@pytest.mark.parametrize("width", [430])
@pytest.mark.parametrize("answers", [{"pain_status": "present", "pain_note": "Synthetic knee"}, {"intent": "rest"}],
                         ids=["pain", "rest"])
def test_pain_or_rest_lead_action_keeps_the_old_hero(fullpage, width, answers):
    page, client, _, errors = fullpage
    today = _seed(page)
    _checkin(page, client, today, **answers)
    _open_today(page)
    expect(page.locator("#today-now-cta [data-now-session]")).to_have_count(0)
    for title in ("Upper A", "Lower A", "Upper B"):
        expect(page.locator("#today-now-action")).not_to_have_text(title)
    expect(page.locator("#today-now")).not_to_contain_text("Start workout")
    assert not errors


@pytest.mark.parametrize("width", [430])
def test_no_templates_or_trained_today_keeps_the_old_hero(fullpage, width):
    page, _, _, errors = fullpage
    _seed(page, templates=False)
    _open_today(page)
    expect(page.locator("#today-now-cta [data-now-session]")).to_have_count(0)
    expect(page.locator("#today-now-cta [data-plan-action=training_gap]")).to_have_text("Choose workout")
    _seed(page, done=(("Mobility", 0),))
    _open_today(page)
    expect(page.locator("#today-now-cta [data-now-session]")).to_have_count(0)
    expect(page.locator("#today-now-action")).not_to_have_text("Lower A")
    assert not errors
