"""S24 — Trends copy, Today tidy, first-run (B11 + B17 + B15).

Static regression tests for the shipped shell. Every assertion here names one
backlog row of ``~/work/FABLE-HOS-VISUAL-2026-11-04.md``; the interactive half
(what the Weight row says, what the first-run review card says, what the
exploration row hides) lives in ``test_browser_trends_today_copy_s24.py``.
"""
from pathlib import Path

from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app/static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
SHELL = INDEX + "\n" + SCRIPT
CSS = (STATIC / "styles.css").read_text(encoding="utf-8")
PROPOSAL = (STATIC / "four-week-training-proposal.js").read_text(encoding="utf-8")


def _overview() -> str:
    return INDEX[INDEX.index('id="overview-panel"'):INDEX.index('<section id="workouts-panel"')]


def _trends() -> str:
    return INDEX[INDEX.index('<section id="trends-panel"'):INDEX.index('<section id="settings-panel"')]


# --------------------------------------------------------------------------- #
# B11 — copy pass on Trends
# --------------------------------------------------------------------------- #

def test_b11_kcal_averages_are_quoted_as_whole_calories():
    # "2229.4 kcal average" claimed a tenth of a calorie the food labels the
    # average is built from never carried (designer 11, p56).
    assert "String(nutrition.verified_average_calories) + ' kcal average'" not in SCRIPT
    assert "String(Math.round(nutrition.verified_average_calories)) + ' kcal average'" in SCRIPT
    assert "String(nutrition.verified_average_calories) + ' kcal · '" not in SCRIPT
    assert "String(previousNutrition.verified_average_calories) + ' kcal · '" not in SCRIPT
    assert SCRIPT.count("Math.round(nutrition.verified_average_calories)") == 2
    assert SCRIPT.count("Math.round(previousNutrition.verified_average_calories)") == 1
    # Protein keeps its tenth of a gram: a gram is a meaningful protein step.
    assert "String(nutrition.verified_average_protein_g) + ' g protein · '" in SCRIPT


def test_b11_the_body_metric_row_says_log_weight_not_log_a_re_weigh():
    assert "Log a re-weigh" not in SHELL
    row = INDEX[INDEX.index('id="body-metric-entry"'):]
    assert "<strong>Log weight</strong>" in row[:row.index("</summary>")]
    assert "weight_data_caution: 'Log weight'," in SCRIPT


def test_b11_the_two_jargon_disclosures_carry_plain_headings():
    trends = _trends()
    assert "Current split audit" not in SHELL
    assert "28-day stabilization block" not in SHELL
    assert "<strong>Your training split</strong>" in trends
    assert "<strong>Your next four weeks</strong>" in trends
    assert 'aria-label="Your training split"' in trends
    assert 'aria-label="Your next four weeks"' in trends
    # The status line and the two blocked-reason sentences name the same thing
    # the heading does, so no screen quotes a label that no longer exists.
    assert "Loading your training split…" in SCRIPT
    assert "Couldn't load your training split." in SCRIPT
    assert "your training split has not been reviewed yet." in PROPOSAL.lower()
    assert "safety state of your training split" in PROPOSAL


def test_b11_more_recorded_measurements_sits_behind_one_row():
    trends = _trends()
    start = trends.index('<details id="trends-exploration"')
    card = trends[start:trends.index("</details>\n", trends.index('id="explore-strength-list"'))]
    assert 'class="card trend-disclosure"' in card
    assert 'data-trends-disclosure="true"' in card
    assert 'data-state="idle"' in card
    summary = card[card.index("<summary"):card.index("</summary>")]
    assert '<strong id="trends-exploration-heading">More recorded measurements</strong>' in summary
    # The window and the load status stay readable with the row closed; the
    # five charts are what the row hides.
    assert 'id="trends-exploration-window"' in summary
    assert 'id="trends-exploration-status"' in summary
    body = card[card.index('<div class="trend-disclosure-body">"'.rstrip('"')):]
    assert 'class="exploration-grid"' in body
    assert 'id="trends-exploration-retry"' in body
    # Still inside Coaching details, and still displayed at every width (S21).
    assert trends.index("Coaching details") < start
    assert "#trends-panel #trends-exploration { display: block; }" in CSS
    # The shared disclosure padding owns the card now.
    assert "#trends-exploration { display: block; padding:" not in CSS


# --------------------------------------------------------------------------- #
# B17 — Today tidy
# --------------------------------------------------------------------------- #

def test_b17_today_carries_exactly_one_disclosure():
    overview = _overview()
    assert overview.count("<details") == 1
    assert 'id="today-details"' in overview
    assert '<details class="all-stats-card">' not in INDEX
    assert '<h3 id="all-stats-heading">All stats</h3>' in overview
    assert '.all-stats-card > summary' not in CSS
    assert ".all-stats-card > h3" in CSS


def test_b17_recent_meals_lead_with_the_food_not_the_meal_name():
    # Inverted hierarchy: "Lunch" was the headline and "Olive oil" the caption
    # (designer 8, p02/p03).
    row = SCRIPT[SCRIPT.index("async function loadTodayRecentMeals"):]
    row = row[:row.index("function renderTodayStatus")]
    assert "<strong>${escapeHtml(entry.food_name)}</strong><span>${escapeHtml(entry.meal)}</span>" in row
    assert "<strong>${escapeHtml(entry.meal)}</strong>" not in row


def test_b17_the_weight_row_quotes_the_reviews_own_first_to_last_change():
    block = SCRIPT.split("// >>> WEIGHT_CHANGE_SINCE", 1)[1].split("// <<< WEIGHT_CHANGE_SINCE", 1)[0]
    # The series is the weekly review's weight chart, so Today never computes a
    # change of its own and never reads anything extra to show one.
    assert "(chart && Array.isArray(chart.points) ? chart.points : [])" in block
    assert "if (!points.length) return '';" in block
    # Two distinct recorded days or no sentence, and the window ends at the
    # weigh-in this row's own first line quotes.
    assert "if (!(last.date > first.date)) return '';" in block
    assert "latest && latest.date > first.date ? latest : points[points.length - 1]" in block
    assert "typeof latestWeighIn !== 'undefined' ? latestWeighIn : null" in block
    assert "weightChangeSinceSentence((payload.cut_review || {}).weight_chart, latest)" in block
    assert "kg since ${since}" in block
    assert "api(" not in block and "fetch(" not in block
    # Set by the weekly review read, cleared by its failure path and by logout.
    assert SCRIPT.count("      setTodayWeightChangeLine(payload);") == 1
    assert SCRIPT.count("setTodayWeightChangeLine(null)") == 2
    # A plain status refresh re-states the row, so it carries the line it did
    # not compute instead of blanking it.
    assert "const weightDetail = $('#today-weigh-detail')?.textContent || '';" in SCRIPT


def test_b17_a_count_of_one_exercise_is_singular():
    assert "} exercises`" not in SCRIPT
    assert "function exerciseCountLabel(count) {" in SCRIPT
    assert "`${count} exercise${count === 1 ? '' : 's'}`" in SCRIPT
    assert SCRIPT.count("exerciseCountLabel(") == 3


# --------------------------------------------------------------------------- #
# B15 — first-run polish
# --------------------------------------------------------------------------- #

def test_b15_settings_opens_without_a_stray_saved_foods_status():
    loader = SCRIPT[SCRIPT.index("async function loadMyFoods("):]
    loader = loader[:loader.index("async function editMyFood(")]
    assert "'No saved foods yet.'" not in loader
    assert "setMessage('#my-foods-status', myFoods.foods.length || !query ? '' : 'No matching foods.');" in loader
    # The sentence moved to the list it describes.
    render = SCRIPT[SCRIPT.index("function renderMyFoods() {"):SCRIPT.index("async function loadMyFoods(")]
    assert "No saved foods yet." in render
    assert "No matching foods." in render


def test_b15_the_login_card_states_the_value_once():
    card = INDEX[INDEX.index('id="login-card"'):INDEX.index('id="login-form"')]
    assert '<p class="login-value">' in card
    sentence = card[card.index('<p class="login-value">') + len('<p class="login-value">'):card.index("</p>")]
    assert sentence.count(".") == 1 and sentence.endswith(".")
    for word in ("weekly review", "your own logs"):
        assert word in sentence
    # Exactly one value sentence, and the access note is still there.
    assert card.count('class="login-value"') == 1
    assert "before viewing or logging private health data" in card


def test_b15_a_first_review_is_one_card_not_six_unavailable_numbers():
    body = SCRIPT[SCRIPT.index("function cutReviewSummaryMarkup(payload) {"):]
    body = body[:body.index("function weeklyReviewMarkup(payload)")]
    first_run = body[:body.index("const previous =")]
    # The server's explicit `false`, never a missing field: a payload written
    # before `has_reviewed_week` existed still reads as the card it shipped as.
    assert "cut.has_reviewed_week === false" in first_run
    assert "(((cut.weight_chart || {}).points || []).length)" in first_run
    assert "Log weight twice and food on four days to get your first review" in first_run
    assert 'class="cut-review-summary cut-review-first-run"' in first_run
    # The one card makes no claim the week cannot support.
    for negative in ("Not enough weigh-ins", "No protein goal set", "Average kcal unavailable",
                     "No calorie goal set", "/7 days logged"):
        assert negative not in first_run
