"""Shell and integration assertions complement executable DOM/browser checks."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def app():
    return (ROOT / "app/static/app.js").read_text()


def html():
    return (ROOT / "app/static/index.html").read_text()


def css():
    return (ROOT / "app/static/styles.css").read_text()


def test_queue_shell_controls_and_ephemeral_notice():
    for identifier in (
        "review-queue-button",
        "meal-draft-panel",
        "meal-draft-date",
        "meal-draft-meal",
        "meal-draft-items",
        "meal-draft-totals",
        "meal-draft-submit",
        "meal-draft-back",
        "meal-draft-discard",
    ):
        assert f'id="{identifier}"' in html()
    assert 'class="s6-meal-details"><summary>Details</summary><p>Personal-catalog foods only, up to 20. Reload loses this list.' in app()
    assert "Reload loses this list" not in html()
    assert 'id="meal-draft-title" tabindex="-1"' in html()


def test_queue_actions_and_auth_teardown_wired():
    for event in (
        "$('#review-queue-button').addEventListener('click', addReviewToMealDraft)",
        "$('#review-meal-draft').addEventListener('click', showMealDraftReview)",
        "$('#meal-draft-submit').addEventListener('click', submitMealDraft)",
    ):
        assert event in app()
    teardown = (
        app()
        .split("function showLogin(message = '') {", 1)[1]
        .split("function showApp", 1)[0]
    )
    assert "clearMealDraft()" in teardown
    assert (
        "rememberMealFinder();"
        in app()
        .split("function openReview(food, options = {})", 1)[1]
        .split("function setReviewSubmitting", 1)[0]
    )


def test_dark_supporting_text_and_placeholders_use_brighter_role():
    assert re.search(r"\.today-now p\s*\{[^}]*color: var\(--ink-2\)", css())
    rules = re.findall(r"([^{}]*::placeholder[^{}]*)\{([^}]+)\}", css())
    assert rules
    assert "--text-secondary: var(--ink-2)" in css()
    for selector, body in rules:
        expected = "var(--text-secondary)" if ".s6-sheet" in selector else "var(--ink-2)"
        assert f"color: {expected}" in body


def test_secondary_macro_density_and_queue_reachability():
    macro = re.search(r"\.nutrition-macro\s*\{([^}]*)\}", css()).group(1)
    assert "min-width: 0" in macro
    grid = re.search(r"\.nutrition-macros\s*\{([^}]*)\}", css()).group(1)
    assert "grid-template-columns: repeat(3, minmax(0, 1fr))" in grid
    assert '.nutrition-day-details' in css()
    renderer = app().split("function renderNutritionDashboard(", 1)[1].split("function macroLine(", 1)[0]
    assert 'class="nutrient-details nutrition-day-details" data-disclosure-key="day"' in renderer
    assert 'Daily details' in renderer
    assert ".meal-draft-panel" in css() and "env(safe-area-inset-bottom" in css()
    calories = re.search(r"\.nutrition-calories\s*\{([^}]*)\}", css()).group(1)
    assert "min-width: 0" in calories
    assert 'class="nutrition-calories"' in app()


def test_selected_date_and_queue_executable_contracts():
    for harness in ("reliable_meal_date_check.mjs", "reliable_meal_queue_check.mjs"):
        subprocess.run(
            ["node", str(ROOT / "tests/assets" / harness)],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )


def test_diary_heading_and_mutation_refresh_share_selected_date():
    assert "Today’s food" not in html()
    assert 'id="nutrition-diary-heading"' in html()
    assert "$('#nutrition-diary-heading').textContent = `Food diary · ${date}`" in app()
    loader = app().split("async function loadNutritionDiary() {", 1)[1].split("function renderWorkoutHistory", 1)[0]
    assert "$('#nutrition-panel').classList.contains('hidden')" in loader
    submit = app().split("async function submitMealDraft() {", 1)[1].split("// <<< MEAL_DRAFT", 1)[0]
    # The commit response already carries the authoritative diary for the date it
    # was written to, so the add renders that and then asks for one refresh:
    # S15 made loadStatus the single owner of the paired Nutrition read, so the
    # add no longer requests the same diary and summary a second time.
    assert "renderNutritionDiary(result.diary)" in submit
    assert "loadNutritionDiary()" not in submit
    assert submit.index("renderNutritionDiary(result.diary)") < submit.index("loadStatus().catch(() => {});")
    status_loader = app().split("async function loadStatus({", 1)[1].split("\n    function ", 1)[0]
    assert "if (!skipNutrition && !$('#nutrition-panel').classList.contains('hidden')) {" in status_loader
    assert "supportingLoads.push(loadNutritionDiary().catch(() => {}));" in status_loader


def test_nutrition_primary_copy_does_not_claim_historical_selection_is_today():
    panel = (
        html()
        .split('id="nutrition-panel"', 1)[1]
        .split('id="pantry-shopping-card"', 1)[0]
    )
    assert "Today’s nutrition" not in panel
    assert "today’s calories" not in panel


def test_explicit_logout_clears_queue_before_network_round_trip():
    block = (
        app()
        .split("$('#logout').addEventListener('click', async () => {", 1)[1]
        .split("await api('/api/auth/logout'", 1)[0]
    )
    assert "clearMealDraft();" in block


def test_selected_date_loader_accepts_actual_status_contract():
    import json
    import os
    from datetime import date

    from app import main

    # This calls the actual read model on conftest's synthetic DB, without IPC.
    status = main.status(user={"username": "owner", "csrf_token": "synthetic"},
                         status_date=date(2026, 1, 2))
    assert status["today"] == "2026-01-02"
    subprocess.run(
        ["node", str(ROOT / "tests/assets/reliable_meal_date_check.mjs")],
        cwd=ROOT,
        check=True,
        capture_output=True,
        env={**os.environ, "HEALTH_OS_SYNTHETIC_STATUS": json.dumps(status)},
    )
