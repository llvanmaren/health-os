import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app" / "static" / "index.html").read_text()
APP_JS = (ROOT / "app" / "static" / "app.js").read_text()
CSS = (ROOT / "app" / "static" / "styles.css").read_text()


def _offset(source: str, needle: str) -> int:
    position = source.find(needle)
    assert position >= 0, f"missing {needle!r}"
    return position


def _hex_rgb(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(character * 2 for character in value)
    return tuple(int(value[index:index + 2], 16) / 255 for index in (0, 2, 4))


def _linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _contrast(foreground: str, background: str) -> float:
    fg_luminance = sum(weight * _linear(channel) for weight, channel in zip((0.2126, 0.7152, 0.0722), _hex_rgb(foreground)))
    bg_luminance = sum(weight * _linear(channel) for weight, channel in zip((0.2126, 0.7152, 0.0722), _hex_rgb(background)))
    lighter, darker = sorted((fg_luminance, bg_luminance), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _theme_tokens(theme: str) -> dict[str, str]:
    if theme == "light":
        block = re.search(r":root\s*\{(?P<body>.*?)\n\}", CSS, re.DOTALL).group("body")
    else:
        media = re.search(r"@media \(prefers-color-scheme: dark\)\s*\{(?P<body>.*?)\n\}", CSS, re.DOTALL)
        assert media
        root = re.search(r":root\s*\{(?P<body>.*?)\n  \}", media.group("body"), re.DOTALL)
        assert root
        block = root.group("body")
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{3,8})\s*;", block))


def test_catalog_review_reuses_single_controls_and_authoritative_totals_node():
    for element_id in (
        "confirm-food-review",
        "review-add-button",
        "review-quantity",
        "review-unit",
        "review-totals",
        "review-per100",
        "review-edit-food",
        "review-catalog-details",
        "review-facts-body",
    ):
        assert INDEX.count(f'id="{element_id}"') == 1

    assert INDEX.count('id="review-portion-controls"') == 1
    assert INDEX.count('id="review-destination-controls"') == 1
    # S26/B10: exactly one disclosure covers "the rest", and the quick-portion
    # segmented control that repeated Amount + Unit is gone for good.
    assert INDEX.count("Nutrient facts &amp; source") == 1
    assert "Food details and source" not in INDEX
    assert "review-portion-presets" not in INDEX
    assert "portion-presets" not in INDEX and "portion-presets" not in CSS
    assert "data-portion-amount" not in APP_JS
    assert APP_JS.count("$('#confirm-food-review').addEventListener('click', submitReview)") == 1
    assert APP_JS.count("$('#review-add-button').addEventListener('click', submitReview)") == 1


def test_catalog_review_dom_has_semantic_portion_destination_and_details_regions():
    assert _offset(INDEX, 'id="review-portion-controls"') < _offset(INDEX, 'id="review-destination-controls"')
    # B10: Amount/Unit, then Meal/date, then the numbers the Add button quotes.
    assert _offset(INDEX, 'id="review-destination-controls"') < _offset(INDEX, 'id="review-totals"')
    details = re.search(r'<details id="review-catalog-details"[^>]*>(?P<body>.*?)</details>', INDEX, re.DOTALL)
    assert details, "ordinary catalog review needs a native details disclosure"
    assert " open" not in details.group(0).split(">", 1)[0]
    assert '<summary>Nutrient facts &amp; source</summary>' in details.group("body")
    assert 'id="review-facts-body"' in details.group("body")


def test_catalog_layout_moves_existing_reference_nodes_without_cloning():
    assert "function configureCatalogReviewLayout" in APP_JS
    assert "function restoreReviewLayout" in APP_JS
    # Successor: keep Edit directly reachable, outside the collapsed source details.
    configure = APP_JS[APP_JS.index("function configureCatalogReviewLayout()"):
                       APP_JS.index("const CATALOG_ADD_UNCERTAIN_MS")]
    restore = APP_JS[APP_JS.index("function restoreReviewLayout()"):
                     APP_JS.index("function configureCatalogReviewLayout()")]
    assert "reviewCatalogDetails.append(reviewFactsBody, $('#review-source-badge'), reviewPer100);" in configure
    # B10: the totals the Add button quotes follow the destination it writes to.
    assert "$('#review-notes-details').before($('#review-totals'));" in configure
    assert "$('#review-destination-controls').before($('#review-totals'));" not in configure
    assert "$('#review-portion-controls').before(reviewEditFood);" in configure
    assert "reviewCatalogDetails.open = false" in configure
    assert "reviewCatalogDetails.classList.remove('hidden')" in configure
    assert "reviewCatalogDetails.append(reviewPer100, reviewEditFood)" not in configure
    assert "$('#review-portion-controls').before(reviewPer100, reviewEditFood);" in restore
    assert "reviewCatalogDetails.open = false" in restore
    assert "reviewCatalogDetails.classList.add('hidden')" in restore
    marker = APP_JS[APP_JS.index("// >>> CATALOG_ADD"):APP_JS.index("// <<< CATALOG_ADD")]
    assert ".cloneNode(" not in marker
    assert ".review-heading').after($('#review-totals'))" not in APP_JS


def test_catalog_totals_lead_with_server_reviewed_portion_and_completeness():
    render = APP_JS[APP_JS.index("function renderCatalogAdd"):APP_JS.index("async function reviewCatalogAdd")]
    assert "reviewed-portion" in render
    assert "compactNutrientMarkup(review" in render
    assert "statusKeys: Object.keys(NUTRIENT_UI)" in render
    # B10: the nutrient list is the body of the one disclosure, not a second
    # disclosure nested inside the visible totals.
    assert "nutrientFactsMarkup(review" in render
    assert "nutrientDisclosureMarkup(" not in render
    assert "reviewFactsBody.innerHTML = nutrientFactsMarkup(review" in render
    assert render.index("reviewed-portion") < render.index("compactNutrientMarkup") < render.index("nutrientFactsMarkup")
    assert "reviewed-outcome" not in render
    assert "review-completeness" not in render


def test_amount_and_unit_invalidate_one_owned_review_for_both_add_controls():
    marker = APP_JS[APP_JS.index("// >>> CATALOG_ADD"):APP_JS.index("// <<< CATALOG_ADD")]
    assert "owner.review = null" in marker
    assert "syncCatalogAdd()" in marker
    assert "CATALOG_ADD_PRIMARY.disabled" in marker
    assert "CATALOG_ADD_SECONDARY.disabled" in marker
    assert "reviewCatalogAdd(); return;" in marker


def test_scoped_secondary_text_uses_existing_semantic_ink_with_aa_contrast():
    assert re.search(r"\.status-grid span\s*\{[^}]*color:\s*var\(--ink-2\)", CSS, re.DOTALL)
    assert re.search(r"\.catalog-add-review #review-totals p\s*\{[^}]*color:\s*var\(--ink-2\)", CSS, re.DOTALL)

    for theme in ("light", "dark"):
        tokens = _theme_tokens(theme)
        assert _contrast(tokens["ink-2"], tokens["surface-2"]) >= 4.5
        assert _contrast(tokens["ink-2"], tokens["surface"]) >= 4.5


def test_food_commit_context_and_single_visible_action_contract():
    assert 'id="review-commit-context"' in INDEX
    assert 'id="review-commit-name"' in INDEX
    assert 'id="review-commit-amount"' in INDEX
    assert 'id="review-commit-destination"' in INDEX
    assert 'id="review-commit-action"' in INDEX
    assert 'Add to diary' in INDEX
    assert INDEX.count('id="review-add-button"') == 1
    assert 'function syncReviewCommitContext()' in APP_JS
    assert 'syncReviewCommitContext();' in APP_JS
    assert '.review-commit-bar' in CSS
