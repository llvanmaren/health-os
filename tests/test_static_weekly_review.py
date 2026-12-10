"""Settings Weekly Review UI contract (issue #29, PWA v59).

S16 settled the feature name: one capitalisation, "Cut Review"/"Weekly Review",
server and client, so the heading, the nav row and the goal titles agree.
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text()
INDEX_SCRIPT = (STATIC / "app.js").read_text()
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text()
SERVICE_WORKER = (STATIC / "service-worker.js").read_text()
START = "// >>> WEEKLY_REVIEW"
END = "// <<< WEEKLY_REVIEW"


def block():
    assert START in INDEX and END in INDEX
    return INDEX.split(START, 1)[1].split(END, 1)[0]


def test_settings_has_one_private_weekly_review_region_before_existing_controls():
    # The delivered heading is goal-neutral; the loader renames it to the goal
    # in effect once a payload arrives.
    assert 'id="cut-review-heading">Weekly Review</h2>' in INDEX
    assert "setCutReviewTitle(payload)" in INDEX
    assert 'class="trend-disclosure trend-disclosure-nested"' in INDEX
    assert 'id="weekly-review-status"' in INDEX
    assert 'id="weekly-review"' in INDEX
    assert 'aria-label="Weekly Review"' in INDEX
    assert INDEX.index('id="weekly-review"') < INDEX.index('id="weekly-recommendation"')


def test_loader_is_read_only_private_and_race_guarded():
    source = block()
    assert "async function loadWeeklyReview" in source
    assert "function clearWeeklyReview" in source
    assert "/api/coaching/weekly-review?date=" in source
    assert "weeklyReviewRequestId" in source
    assert "authViewGeneration" in source
    assert "logoutPending" in source
    assert "method:" not in source
    assert "localStorage" not in source and "sessionStorage" not in source


def test_copy_is_observational_and_unknown_stays_unknown():
    source = block().lower().replace("how this is worked out", "")
    assert "comparison_week" in source
    assert "previous complete week" in source
    for phrase in ("observation only", "missing days stay unknown", "you recorded", "logs show"):
        assert phrase in source
    for forbidden in (
        "worked", "did not work", "didn't work", "caused", "effective",
        "ineffective", "failed", "failure", "helped", "thanks to",
    ):
        assert forbidden not in source, forbidden


def test_both_complete_week_cards_render_hunger_with_its_own_count_or_unknown():
    source = block()
    assert "const hunger = readinessView.hunger || {};" in source
    assert "const previousHunger = previousReadiness.hunger || {};" in source
    assert source.count("weeklyReviewMetricMarkup('Hunger'") == 2
    assert "check-ins" in source
    assert "Unknown" in source


def test_new_policy_cycle_renders_a_complete_non_causal_outcome_review():
    source = block()
    for phrase in (
        "Outcome review", "What was proposed", "Decision recorded",
        "Expected sessions", "Canonical sessions logged",
        "User-confirmed follow-through", "Evaluation classification",
        "Safe next step",
        "This evaluates execution only. It does not establish strength, hypertrophy, or recovery changes",
    ):
        assert phrase in source
    assert "outcome_evaluation" in source
    assert "Apply" not in source


def test_review_refresh_preserves_unchanged_markup_but_clears_private_terminal_states():
    source = block()
    assert "weeklyReviewSignature" in source
    assert "el.hidden = true" in source
    assert "markup !== weeklyReviewSignature" in source
    assert "weeklyReviewSignature = ''" in source


def test_all_server_values_reaching_markup_are_escaped():
    source = block()
    markup = source.split("function weeklyReviewMetricMarkup", 1)[1].split(
        "function wireWeeklyReview", 1
    )[0]
    for expr in re.findall(r"\$\{([^}]*)\}", markup):
        assert "escapeHtml" in expr, expr


def test_cta_only_focuses_existing_decision_workflow_and_is_never_a_write():
    source = block()
    assert "weekly-review-proposal-cta" in source
    assert "scrollIntoView" in source
    assert "weekly-recommendation" in source
    assert "focus" in source
    assert "method:" not in source


def test_logout_and_trends_entry_own_the_review_lifecycle():
    assert "weeklyReviewRequestId += 1" in INDEX
    show_login = INDEX.split("function showLogin", 1)[1].split("function showApp", 1)[0]
    trends = INDEX.split("if (targetId === 'trends-panel')", 1)[1].split("\n      }", 1)[0]
    settings = INDEX.split("if (targetId === 'settings-panel')", 1)[1].split("\n      }", 1)[0]
    assert "clearWeeklyReview()" in show_login
    assert "loadWeeklyReview(authViewGeneration)" in trends
    assert "loadWeeklyReview" not in settings


def test_review_control_and_content_are_phone_safe():
    assert ".weekly-review-view" in STYLES
    assert ".weekly-review-card" in STYLES
    assert ".weekly-review-proposal-cta" in STYLES
    rule = STYLES.split(".weekly-review-proposal-cta", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in rule
    assert "min-width: 0" in STYLES
    assert "overflow-wrap: anywhere" in STYLES


def test_cached_shell_advances_all_assets_to_v110():
    assert f'styles.css?v={SHELL_VERSION}' in INDEX
    assert f"personal-health-os-v{SHELL_VERSION}" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "personal-health-os-v63" not in SERVICE_WORKER
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER
    assert "'/'," in SERVICE_WORKER


def test_weekly_review_advances_the_changed_application_asset_to_v110():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/app.js?v={SHELL_VERSION}&sha256=fdf9223d6e5432d53adf00ea200477fe02f5b8a4e1757842f61125c27cb40c59'" in SERVICE_WORKER
    assert "'/static/app.js?v=83'" not in SERVICE_WORKER
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER


def test_v110_weekly_context_sources_and_shell_are_coherent():
    assert "weeklyReviewContextSourcesMarkup(week, 'nutrition')" in INDEX
    assert "weeklyReviewContextSourcesMarkup(previous, 'readiness')" in INDEX
    assert f'styles.css?v={SHELL_VERSION}' in INDEX_DOCUMENT
    assert f"personal-health-os-v{SHELL_VERSION}" in SERVICE_WORKER
    assert f"'/static/app.js?v={SHELL_VERSION}&sha256=fdf9223d6e5432d53adf00ea200477fe02f5b8a4e1757842f61125c27cb40c59'" in SERVICE_WORKER
    styles = (Path(__file__).resolve().parents[1] / "app/static/styles.css").read_text()
    assert ":is(.weekly-review-sources, .weekly-review-context-sources) summary { cursor: pointer; min-height: 44px;" in styles
    assert ":is(.weekly-review-sources, .weekly-review-context-sources) summary:focus-visible" in styles


def test_v113_to_v116_offline_upgrade_harness_passes():
    node = shutil.which("node")
    assert node, "Node is required for the current offline upgrade gate"
    result = subprocess.run(
        [node, str(Path(__file__).parent / "assets" / "my_foods_layout_v113_to_v114_service_worker_upgrade_check.mjs")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert f"v113 to v{SHELL_VERSION} personal food upgrade: 13 shell assets passed" in result.stdout


def test_v108_to_v109_weekly_sources_upgrade_harness_passes():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, str(Path(__file__).parent / "assets" / "weekly_sources_v108_service_worker_upgrade_check.mjs")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "v108 to v109 weekly sources upgrade: 12 shell assets passed" in result.stdout


def test_v95_to_v96_service_worker_upgrade_harness_passes():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, str(Path(__file__).parent / "assets" / "weekly_hunger_v96_service_worker_upgrade_check.mjs")],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "upgrade passed" in result.stdout


def test_real_weekly_review_dom_harness_passes():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, str(Path(__file__).parent / "assets" / "weekly_review_dom_check.mjs")],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "checks passed" in result.stdout


def test_key_lift_rows_are_compact_labelled_and_explained():
    source = block()
    for copy in ("Key lifts unavailable", "No workouts logged this week", "lifts down — check recovery",
                 "within ±2.5 % counts as holding", "bodyweight lifts compare reps", "Epley:"):
        assert copy in source
    assert "Key lifts: next" not in source
    assert "escapeHtml(lift.exercise)" in source
    assert "escapeHtml(set)" in source and "escapeHtml(label)" in source
    assert "workoutWeightFromKg(value, unit)" in source
    assert ".cut-review-lifts" in STYLES


def test_the_review_is_worded_for_the_goal_the_owner_set():
    source = block()
    for title in ("Cut Review", "Lean-bulk Review", "Maintenance Review", "Weekly Review"):
        assert title in source, title
    # The band and its verdict come from the server; only the words are local.
    assert "cut.verdict_status" in source
    assert "cut.bands" in source
    assert "Band used: your goal is " in source
    assert "steady is staying within " in source
    # An unanswered goal reports the pace and points at Settings exactly once.
    assert source.count("cut-review-goal-cta") == 2  # rendered control + delegation
    assert "No body weight goal is set" in source
    assert "no band applies and no verdict is shown" in source
    assert "openSettingsView('coaching')" in source
    assert "#profile-weight-direction" in source
    # Muted, labelled colour only: nothing in this card may go red.
    assert "is-goal-met" in source and "is-over" in source
    assert "--danger" not in source and "error" not in source
    assert ".cut-review-goal-unset" in STYLES
    rule = STYLES.split(".cut-review-goal-cta", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in rule
    assert "border-radius: var(--radius)" in rule


def test_the_goal_pointer_adds_no_listener_and_writes_nothing():
    source = block()
    # One delegated click owns both navigation controls on the review region.
    assert source.count("addEventListener(") == 1
    assert "container.addEventListener('click', event => {" in source
    assert "weeklyReviewWired" in source
    assert "method:" not in source


def test_the_visual_review_is_inline_svg_over_server_numbers():
    source = block()
    # Charts are inline SVG assembled in this block: no library, no CDN, no
    # canvas, and no second request to draw them.
    assert "<svg class=\"cut-review-chart\"" in source
    assert "cut-review-spark" in source
    assert "cut-review-rail" in source
    for forbidden in ("http://", "https://", "createElement", "getContext", "import("):
        assert forbidden not in source, forbidden
    assert source.count("/api/coaching/weekly-review?date=") == 1
    # Every mark reads a payload field; the view holds no band, target or
    # smoothing constant of its own.
    for field in ("cut.weight_chart", "chart.points", "point.trend_kg",
                  "goals.days", "lift.series", "cut.bands", "cut.change_pct_per_week"):
        assert field in source, field
    # The goal band is quoted once, on the pace rail, and is never projected
    # into kilograms and shaded across the weight chart.
    assert "chart.band" not in source
    assert "cut-review-chart-band" not in source
    assert "cutChartNumber" in source and "Number.isFinite" in source
    # Too little data is a gap, never a drawn line.
    assert "if (points.length < 2) return '';" in source
    assert "if (series.length < 2) return '';" in source


def test_the_chart_caption_is_one_short_readable_line():
    """The owner could not read the caption on a 390 px phone.

    One short line at the app's secondary text size; everything longer sits
    behind the native "How this is worked out" disclosure.
    """
    source = block()
    caption = re.search(r"'<p class=\"cut-review-chart-key\">' \+ escapeHtml\((.*?)\) \+ '</p>'",
                        source, re.S)
    assert caption, "the chart caption should still be one escaped expression"
    words = re.findall(r"'([^']*)'", caption.group(1))
    # S40 (design spec 1.8): the weigh-ins are the ink line, the average the
    # grey line named in this key.
    assert words == ["Line: weigh-ins. Grey line: ", "-day average."], words
    # One line on a phone: the rendered caption stays well inside a 390 px row.
    assert len("".join(words) + "7") <= 44, words
    # The long version is behind a native disclosure, and still says the things
    # the caption no longer does.
    explainer = source.split("const explain =", 1)[1]
    assert '<details class="cut-explainer"><summary>How this is worked out</summary>' in explainer
    weight = explainer.split("Last minus first observed weight", 1)[1].split("explain(", 1)[0]
    for phrase in ("as a dot", "as the grey line", "the shaded column",
                   "not drawn on the chart", "Missing days stay unknown"):
        assert phrase in weight, phrase
    # Neither key is at the caption size any more, and both carry AA-safe ink.
    for selector in (".cut-review-chart-key", ".cut-review-rail-key"):
        rule = STYLES.split(selector + " {", 1)[1].split("}", 1)[0]
        assert "font-size: var(--fs-label)" in rule, selector
        assert "--fs-caption" not in rule, selector
        assert "color: var(--ink-2)" in rule, selector
    # The disclosure control is a 44 px keyboard-reachable target.
    summary = STYLES.split(".cut-review summary {", 1)[1].split("}", 1)[0]
    assert "min-height: 44px" in summary and "cursor: pointer" in summary
    assert ".cut-review summary:focus-visible" in STYLES


def test_the_visual_review_keeps_the_owner_style_rules():
    chart = STYLES.split("/* ---------- Visual weekly review (S12b) ----------", 1)[1]
    chart = chart.split("/* ---------- end visual weekly review (S12b)", 1)[0]
    # Rounded-rect, never a 999px pill, and the one control is a 44px target.
    assert "999px" not in chart
    assert "border-radius: 50%" not in chart
    rule = chart.split(".cut-review-action-cta", 1)[1].split("}", 1)[0]
    assert "min-height: var(--tap)" in rule and "border-radius: var(--radius)" in rule
    # Monochrome plus the existing muted success / amber hold tokens only.
    assert "--danger" not in chart
    for token in ("var(--ink)", "var(--ink-2)", "var(--ink-3)", "var(--success)",
                  "var(--signal-hold-fg)", "var(--border-strong)", "var(--goal-color)"):
        assert token in chart, token
    assert "#" not in chart.split("@keyframes", 1)[0] or "cubic-bezier" in chart
    # The draw-in animation is the only motion, and it yields to the setting.
    # The draw-in is the only motion. Ledger makes it a once-only entrance
    # (scoped under .is-entering, so a data refresh redraws nothing) and moves
    # the `animation: none` reduced-motion reset into the sheet's one global
    # block; what is left here is the pair of property resets that block
    # cannot make. Both halves are asserted, so the setting is still honoured.
    assert "@keyframes cut-review-draw" in chart
    assert ".is-entering .cut-review-chart-trend" in chart
    assert ".is-entering .cut-review-spark-line" in chart
    assert "@media (prefers-reduced-motion: reduce)" in chart
    reduced = chart.split("@media (prefers-reduced-motion: reduce) {", 1)[1].split("\n}", 1)[0]
    assert "stroke-dasharray: none" in reduced
    global_reduced = STYLES.split("@media (prefers-reduced-motion: reduce) {", 1)[1].split("\n}\n", 1)[0]
    assert "animation: none !important" in global_reduced
    # The pace number and its unit never break apart on a phone line.
    big = chart.split(".cut-review-big-unit", 1)[1].split("}", 1)[0]
    assert "white-space: nowrap" in big
    assert "white-space: nowrap" in chart.split(".cut-review-big > strong", 1)[1].split("}", 1)[0]


def test_the_one_action_slot_navigates_and_never_writes():
    source = block()
    assert "cut-review-action-cta" in source
    assert source.count("addEventListener(") == 1
    assert "openSettingsView('goals')" in source
    assert "#goal-calories" in source
    assert "method:" not in source
    # Placeholder copy is the server's own gate text or its own verdict side —
    # never an invented calorie or weight number.
    assert "escapeHtml(missing[0])" in source
    assert "Inside your goal band this week." in source
    assert "Outside your goal band this week." in source
    assert "kcal’" not in source
