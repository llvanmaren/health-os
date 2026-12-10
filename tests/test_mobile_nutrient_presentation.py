import re
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app/static/app.js").read_text()
CSS = (ROOT / "app/static/styles.css").read_text()
HTML = (ROOT / "app/static/index.html").read_text()
WORKER = (ROOT / "app/static/service-worker.js").read_text()


def test_compact_surfaces_use_progressive_nutrient_disclosure():
    required = (
        "nutrientPresentation(",
        "compactNutrientMarkup(",
        "nutrientDisclosureMarkup(",
        'class="nutrient-details"',
        'class="nutrient-compact"',
    )
    for marker in required:
        assert marker in APP

    legacy_expanded_calls = (
        "const dailyText = hasEntries ? nutrientSummaryText(diary)",
        "group.entries.length ? nutrientSummaryText(group)",
        "escapeHtml(nutrientSummaryText(entry))",
        "escapeHtml(mealDraftNutrients(entry))",
        "Meal total: ${nutrientSummaryText(reviewed",
        "escapeHtml(nutrientSummaryText(summary, Object.keys(NUTRIENT_UI)))",
    )
    for marker in legacy_expanded_calls:
        assert marker not in APP


def test_mobile_layout_prevents_overflow_and_separates_actions():
    required = (
        ".nutrient-details",
        ".nutrient-compact",
        ".nutrient-coverage-note",
        "overflow-x: hidden",
        "overflow-wrap: anywhere",
        ".food-entry > .mini-actions",
        "grid-template-columns: repeat(3, minmax(0, 1fr))",
        "min-height: 44px",
        "var(--space-2)",
        "#meal-draft-items",
        "#meal-draft-totals",
    )
    for marker in required:
        assert marker in CSS
    assert "word-break: break-all" not in CSS


def test_secondary_macros_reflow_at_mobile_widths():
    assert "@media (max-width: 430px)" in CSS
    # S39: the Nutrition summary is the one Today shows, so its macro row is
    # the shared .today-macro-bars: three shrinkable columns, and a value that
    # is a sentence wraps anywhere instead of overflowing.
    macros = re.search(r":is\(#overview-panel, #nutrition-panel\) \.today-macro-bars\s*\{([^}]*)\}", CSS).group(1)
    assert "grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr) minmax(0, 1fr)" in macros
    macro = re.search(r":is\(#overview-panel, #nutrition-panel\) \.today-macro\s*\{([^}]*)\}", CSS).group(1)
    assert "min-width: 0" in macro
    numbers = re.search(r"\.today-macro > \.today-macro-value\.is-incomplete\s*\{([^}]*)\}", CSS).group(1)
    assert "overflow-wrap: anywhere" in numbers
    renderer = APP.split("function renderNutritionDashboard(", 1)[1].split("function macroLine(", 1)[0]
    assert "${nutritionSummaryMarkup(nutrition, goals)}" in renderer
    summary = APP.split("function nutritionSummaryMarkup(", 1)[1].split("function progressBar(", 1)[0]
    assert "[['protein_g', 'Protein', protein], ['carbs_g', 'Carbs', null], ['fat_g', 'Fat', null]]" in summary
    assert 'class="nutrient-details nutrition-day-details" data-disclosure-key="day"' in renderer
    assert "Daily details" in renderer
    assert "Some nutrition data is incomplete" in renderer
    assert "Missing values are unknown, not zero." in APP


def test_pwa_shell_advances_coherently_to_v95():
    assert f"personal-health-os-v{SHELL_VERSION}" in WORKER
    assert "offline-today-1" in WORKER
    assert "?v=94" not in WORKER
    for asset in (
        "styles.css",
        "label-capture.js",
        "meal-photo.js",
        "four-week-training-proposal.js",
        "vision-review.js",
        "shared-primitives.js",
        "app.js",
    ):
        assert f"/static/{asset}?v={SHELL_VERSION}" in WORKER
        assert f"/static/{asset}?v={SHELL_VERSION}" in HTML
