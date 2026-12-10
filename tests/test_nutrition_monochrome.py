"""Presentation-only contracts; real density/theme causality is exercised by the external authenticated runner."""
from pathlib import Path
import os

ROOT = Path(os.environ.get('NUTRITION_SOURCE_ROOT', Path(__file__).resolve().parents[1]))


def test_neutral_theme_and_local_reference_font():
    """The accent is the ink in both themes again.

    The Ledger redesign (2026-11-09) briefly made the accent indigo; Ink
    (design sprint slice 1, owner decision 2026-11-12) returns it to the
    monochrome ink/paper pair (#111113 light, #f5f5f7 dark) and collapses
    the --c-nutrition hue onto ink. The exact values plus their measured
    contrast live in tests/test_static_semantic_tokens.py and
    tests/test_static_theme_contrast.py. What stays asserted here is the part
    this file owns -- the locally-hosted reference font and the two
    Nutrition presentation rules.
    """
    css = (ROOT / 'app/static/styles.css').read_text()
    assert '--accent: #111113;' in css
    assert '--accent: #f5f5f7;' in css
    assert '--c-nutrition: var(--ink-2);' in css
    for retired in ('#4F46E5', '#818CF8', '#C2410C', '#FB923C'):
        assert retired not in css, f'retired hue {retired} is back in styles.css'
    assert "url('/static/fonts/archivo-var-latin.woff2')" in css
    assert '#nutrition-panel .capture-sub { display: none; }' in css
    assert '#nutrition-panel .food-entry-content .nutrient-compact { display: flex;' in css


def test_routine_coverage_is_inside_day_disclosure_and_foods_precede_meal_report():
    js = (ROOT / 'app/static/app.js').read_text()
    assert "const dailyDetails = details.replace('</summary>'" in js
    assert '<div class="dashboard-knowledge">${dailyDetails}</div>' in js
    assert 'Some nutrition data is incomplete' in js
    assert '<div class="meal-group-body">${rows}${nutrientDisclosureMarkup(group' in js
    # The day disclosure owns the screen's coverage line; an entry row carries
    # its values and nothing about coverage.
    assert "'calories', 'protein_g', 'carbs_g', 'fat_g'], { status: false })}</div>" in js
    assert "statusKeys: allKeys })}</div>" not in js


def test_repeat_review_status_is_monochrome():
    css = (ROOT / 'app/static/styles.css').read_text()
    assert '#nutrition-panel #copy-message { color: var(--text-secondary); }' in css
