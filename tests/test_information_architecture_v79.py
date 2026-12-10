from __future__ import annotations

from test_delivery_identity_v110 import assert_content_digest_identity
import re
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text()
CSS = (ROOT / "app/static/styles.css").read_text()
APP = (ROOT / "app/static/app.js").read_text()
WORKER = (ROOT / "app/static/service-worker.js").read_text()


def _panel(panel_id: str, next_panel_id: str) -> str:
    start = INDEX.index(f'id="{panel_id}"')
    end = INDEX.index(f'id="{next_panel_id}"', start)
    return INDEX[start:end]


def test_today_leads_with_status_and_one_next_action_then_activity_rows() -> None:
    today = _panel("overview-panel", "workouts-panel")
    assert today.index('id="quick-actions-title"') < today.index('id="today-now"') < today.index('id="day-loop-rail"') < today.index('id="today-details"')
    rows = re.findall(r'<button id="([^"]+)"[^>]*data-loop-row="([^"]+)"[^>]*>(.*?)</button>', today, re.S)
    assert [(action_id, identity) for action_id, identity, _ in rows] == [
        ("today-log-food", "food"),
        ("today-start-workout", "train"),
        ("today-log-weigh", "weigh"),
        # S18: sleep is logged on the rail, before the check-in that asks how
        # the night felt, because it is the first thing known in the morning.
        ("today-log-sleep", "sleep"),
        ("open-readiness", "checkin"),
    ]
    assert [re.findall(r'class="day-loop-label">([^<]+)</(?:strong|span)>', body) for _, _, body in rows] == [["Food"], ["Workout"], ["Weight"], ["Sleep"], ["Check-in"]]
    assert 'class="day-loop-step"' not in today
    assert "Quick actions" not in today
    # S37 (spec §3.1): Food left the Log rows and is the Nutrition group's quiet
    # "Log food" button (same id, same listener, same finder); the other four
    # stay rows, each with a short verb at the right and a chevron.
    assert today.count('list-row settings-row" data-loop-row=') == 4
    nutrition = today[today.index('class="today-nutrition-card'):today.index('class="today-meals-card')]
    assert 'id="today-log-food"' in nutrition
    assert re.search(r'id="today-food-target">Log food</span>', rows[0][2])
    assert [re.findall(r'class="[^"]*list-row-value"[^>]*>([^<]+)</span>', body) for _, _, body in rows[1:]] == [["Start"], ["Log weight"], ["Log sleep"], ["Check in"]]
    assert all('class="list-chevron ledger-chev"' in body for _, _, body in rows[1:])
    assert "Guidance and daily stats" in today


def test_nutrition_has_one_primary_capture_and_status_surface() -> None:
    nutrition = _panel("nutrition-panel", "trends-panel")
    primary_start = nutrition.index('class="card ledger-hero is-nutrition nutrition-primary-card"')
    primary_end = nutrition.index("</section>", primary_start)
    primary = nutrition[primary_start:primary_end]
    assert 'id="open-food-search"' in primary
    assert 'id="nutrition-dashboard"' in primary
    assert nutrition.index('class="card ledger-hero is-nutrition nutrition-primary-card"') < nutrition.index('class="card nutrition-diary-card"')


def test_workouts_prioritize_start_or_resume_before_template_management() -> None:
    workouts = _panel("workouts-panel", "nutrition-panel")
    assert workouts.index('id="workout-resume-prompt"') < workouts.index('id="template-strip"')
    assert workouts.index('id="template-strip"') < workouts.index('id="workout-start-panel"')
    assert workouts.index('class="template-editor-card"') > workouts.index("recent-card")


def test_trends_owns_insights_before_measurement_controls() -> None:
    trends = _panel("trends-panel", "settings-panel")
    assert trends.index('id="weight-explorer"') < trends.index("coaching-details")
    assert trends.index('id="weight-explorer-list"') < trends.index("coaching-details")
    assert trends.index("coaching-details") < trends.index("weekly-insights-card")
    assert trends.index("weekly-insights-card") < trends.index("body-metric-card")
    for element_id in (
        "weekly-review",
        "weekly-eligibility",
        "weekly-recommendation",
        "recommendation-followthrough",
    ):
        assert f'id="{element_id}"' in trends


def test_settings_groups_account_preferences_and_security_without_insights() -> None:
    settings = _panel("settings-panel", "exercise-picker-modal")
    assert 'class="tab-panel app-stack hidden"' in settings
    assert 'data-settings-view="account"' in settings
    assert 'data-settings-view="goals"' in settings
    assert 'data-settings-view="password"' in settings
    assert 'id="weekly-review"' not in settings
    assert 'id="weekly-recommendation"' not in settings


def test_v79_shell_assets_and_styles_are_coherent() -> None:
    assert f"personal-health-os-v{SHELL_VERSION}" in WORKER
    assert_content_digest_identity()
    assert_content_digest_identity()
    assert f"/static/styles.css?v={SHELL_VERSION}" in WORKER
    assert f"/static/app.js?v={SHELL_VERSION}" in WORKER
    assert ".day-loop-step" in CSS
    assert ".quick-actions" in CSS


def test_workout_actions_use_the_44px_mobile_target() -> None:
    task7_css = CSS.split("Task 7 — B/A hybrid information architecture (v79).", 1)[1]
    assert ".template-chip," in task7_css
    assert ".quick-exercise" in task7_css
    assert ".rest-pill button" in task7_css
    assert task7_css.count("min-height: var(--tap)") >= 2
    assert "min-width: var(--tap)" in task7_css


def test_v79_deep_workout_controls_and_mobile_editor_layout_are_touch_safe() -> None:
    task7_css = CSS.split("Task 7 — B/A hybrid information architecture (v79).", 1)[1]
    assert 'class="previous-column-label" aria-label="Previous"' in APP
    required_rules = (
        ".previous-value { min-height: var(--tap);",
        ".done-set,\n.remove-set { min-width: var(--tap);",
        ".drag-handle,\n.template-remove { width: var(--tap); height: var(--tap);",
        ".template-edit { min-width: var(--tap); min-height: var(--tap);",
        ".template-reorder-controls { grid-template-columns: var(--tap) var(--tap);",
        ".template-reorder-controls button { width: var(--tap); height: var(--tap);",
        ".template-set-stepper { grid-template-columns: var(--tap) 24px var(--tap);",
        ".template-set-stepper button { width: var(--tap); height: var(--tap);",
        ".filter-pill { min-height: var(--tap);",
        ".previous-label-compact { display: none; }",
        ".previous-label-wide { display: none; }",
        ".previous-label-compact { display: inline; }",
        'grid-template-areas: "drag text remove" "reorder edit stepper";',
    )
    for rule in required_rules:
        assert rule in task7_css, rule


def test_primary_trend_labels_have_a_readable_mobile_floor() -> None:
    # v79 raised these labels to a readable floor on the phone only, leaving
    # the desktop base at 7-9px. S16 moved the floor into the base rules and
    # deleted the phone override. Ledger raises the floor again, from 11px to
    # 13px, and routes it through --fs-caption so there is one place left that
    # could ever lower it: every rule below must name that token, and the token
    # itself must be at least 13px. That is a higher floor than the 11px this
    # test used to assert, not a looser one.
    caption = re.search(r"--fs-caption:\s*(\d+)px\s*;", CSS)
    assert caption and int(caption.group(1)) >= 13, "--fs-caption is the readability floor"
    for selector in (".trend-axis-label", ".trend-point-label",
                     ".calendar-month-label", ".calendar-weekday-label", ".calendar-cell"):
        rules = [chunk.split("}", 1)[0] for chunk in CSS.split(selector + " ")[1:]
                 if chunk.lstrip().startswith("{")]
        sizes = [size for rule in rules for size in re.findall(r"font-size:\s*([^;]+)", rule)]
        assert sizes, selector
        for size in sizes:
            assert size.strip() == "var(--fs-caption)", f"{selector}: {size!r}"
        continue
        assert min(sizes) >= 11, (selector, sizes)
