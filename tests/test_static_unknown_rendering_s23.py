"""S23 — the "Unknown" rendering pass: the contracts a static read can hold.

Backlog rows B5 and B16 of ~/work/FABLE-HOS-VISUAL-2026-11-04.md (shots e06,
p24, p25, p27, p29, p33, p34, w03). The rendered proofs are in
tests/test_browser_unknown_rendering_s23.py; the unit proofs live in
tests/assets/nutrient_knowledge_check.mjs and nutrition_presentation_check.mjs.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app/static/app.js").read_text()
CSS = (ROOT / "app/static/styles.css").read_text()
INDEX = (ROOT / "app/static/index.html").read_text()
DASH = "—"


def _nesting_depth(text: str, needle: str) -> int:
    """How many open blocks enclose `needle` — 0 means a base rule."""
    index = text.index(needle)
    return text[:index].count("{") - text[:index].count("}")


def test_the_dash_rule_is_declared_once_and_every_value_surface_derives_it():
    assert APP.count("const NUTRIENT_UNKNOWN_DASH = '%s';" % DASH) == 1
    assert APP.count("function nutrientDisplayText(view)") == 1
    assert "return { ...view, displayText: nutrientDisplayText(view) };" in APP
    # A nutrient with no number of any kind is the dash; a recorded or partial
    # number keeps its own words.
    assert "view.value == null && view.amountText == null && view.recordedText == null" in APP
    assert APP.count("recordedText: amount(recorded)") == 1
    assert APP.count("recordedText: recorded == null ? null : amount(recorded)") == 1


def test_a_dashed_value_still_names_itself_to_assistive_technology():
    assert "function nutrientUnknownAttributes(item)" in APP
    assert 'title="${nutrientEscapeHtml(item.text)}" aria-label="${nutrientEscapeHtml(item.text)}"' in APP
    assert '<span class="nutrient-value"${nutrientUnknownAttributes(item)}>${nutrientEscapeHtml(item.displayText)}</span>' in APP
    # S39: the day's energy is the summary shared with Today; a dash keeps its sentence.
    assert "const unknownAttrs = (item, shown) => empty || shown === item.text ? '' : ` title=\"${nutrientEscapeHtml(item.text)}\" aria-label=\"${nutrientEscapeHtml(item.text)}\"`;" in APP
    assert "${unknownAttrs(view, calorieText)}>${nutrientEscapeHtml(calorieText)}</strong>" in APP
    # The meal row's kcal value dashes while its aria-label keeps the sentences.
    assert "`<strong${nutrientUnknownAttributes(mealSummary[0])}>${nutrientEscapeHtml(mealSummary[0].displayText)}</strong>`" in APP
    assert "const accessible = [`Calories ${mealSummary[0].text}`" in APP


def test_an_empty_day_says_nothing_logged_yet_rather_than_unknown():
    assert APP.count("<strong>Nothing logged yet</strong>") == 2
    assert "No food logged</strong>" not in APP
    assert "No food entries</strong>" not in APP
    # An empty day has nothing incomplete about it: no blocked-progress copy
    # and no incompleteness note.
    # S39 (spec §2.12): an empty day is that one line; the numbers and the
    # incompleteness note belong to a day with something logged.
    assert "el.innerHTML = isEmpty ? '<p class=\"nutrition-empty\"><strong>Nothing logged yet</strong></p>'" in APP
    assert "${macroPresentation.knownCount < macroPresentation.totalCount ?" in APP


def test_the_incomplete_sentence_is_about_the_four_macros_only():
    assert "const macroPresentation = nutrientPresentation(nutrition, ['calories', 'protein_g', 'carbs_g', 'fat_g']);" in APP
    assert APP.count("Some nutrition data is incomplete") == 1


def test_one_coverage_line_per_screen_not_one_per_row():
    # The two disclaimer sentences are opt-in, and only the day summary opts in.
    assert APP.count("{ aggregate = false, disclaimers = false } = {}") == 1
    assert APP.count("disclaimers: true") == 1
    assert "nutrientDisclosureMarkup(nutrition, allKeys, 'Daily details', { aggregate: hasEntries, disclaimers: true })" in APP
    assert "const note = disclaimers && hasCoverageExceptions ?" in APP
    assert "const scope = disclaimers ? '<p class=\"nutrient-coverage-scope\"" in APP
    # No per-row coverage line under a dash, and no coverage line per entry.
    assert "${item.disclosureStatus && item.displayText === item.text ?" in APP
    assert "statusKeys: allKeys })}</div>" not in APP
    assert "'Incomplete nutrient data'" not in APP


def test_the_library_heading_no_longer_stands_alone():
    assert "<summary>Library &amp; copy tools</summary>" not in INDEX
    assert '<section id="nutrition-library" class="nutrition-secondary-tools" aria-labelledby="nutrition-library-heading">' in INDEX
    # S39: the heading is the Library list group's visible header (spec §2.1).
    assert '<h2 id="nutrition-library-heading" class="nutrition-group-title">Library</h2>' in INDEX
    assert INDEX.count('id="nutrition-library"') == 1
    # Nothing tries to open a section that is no longer a disclosure.
    assert "$('#nutrition-library').open" not in APP
    assert "#nutrition-library > summary" not in CSS


def test_the_photo_file_control_is_dressed_at_every_width():
    rule = ":is(.label-photo-picker, .plate-photo-picker) input[type=file]::file-selector-button {"
    assert CSS.count(rule) == 1
    assert _nesting_depth(CSS, rule) == 0, "the styled file control must not sit behind a media query"
    body = CSS[CSS.index(rule) + len(rule):CSS.index("}", CSS.index(rule))]
    assert "var(--surface-2)" in body and "var(--ink)" in body and "var(--border)" in body
    assert "#" not in body, "monochrome tokens only"
