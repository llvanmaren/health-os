"""Regression tests for mobile typography + control-contrast (issue #33),
updated for the S2 light-first theme + dark parity slice.

These lock in the fixes from the phone-first typography/contrast audit so they
cannot silently regress:

* the reported white-on-white **Start camera** control (and the other controls
  on the finder/review/exercise-picker/readiness sheets) now meet WCAG AA
  against their real surfaces in the *default* (light) theme,
* a single coherent set of semantic type + surface/ink tokens exists — the
  sheets no longer force a separate `--w-*` light-surface island; they consume
  the same tokens as the rest of the app (dissolved in S2),
* 44px touch targets and the manual barcode fallback are preserved,
* the static shell cache-bust is bumped consistently for the CSS change.

Contrast is computed from the *actual* token values parsed out of styles.css,
so the assertions track whatever colors ship rather than duplicated constants.
The dual light/dark contrast matrix for every primary-action pair lives in
tests/test_static_theme_contrast.py; this file keeps the original light-theme
control-level assertions this audit finding was pinned against.
"""

from test_delivery_identity_v110 import assert_content_digest_identity
import re
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC_DIR = Path(__file__).resolve().parent.parent / "app" / "static"
STYLES = STATIC_DIR / "styles.css"
INDEX_HTML = STATIC_DIR / "index.html"
SERVICE_WORKER = STATIC_DIR / "service-worker.js"

WHITE = "#ffffff"


def read(path: Path) -> str:
    raw = path.read_bytes()
    return raw.decode("utf-8")


# --------------------------------------------------------------------------
# WCAG relative-luminance / contrast helpers (stdlib only)
# --------------------------------------------------------------------------

def _hex_to_rgb(value: str) -> tuple:
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))


def _relative_luminance(hex_color: str) -> float:
    channels = []
    for raw in _hex_to_rgb(hex_color):
        c = raw / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: str, b: str) -> float:
    la, lb = _relative_luminance(a), _relative_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def root_block() -> str:
    return read(STYLES).split(":root {", 1)[1].split("\n}\n", 1)[0]


def css_token(name: str, block: str | None = None) -> str:
    """Return the hex value of a `--token` declared in the given block
    (default: the light `:root` block, i.e. the first declaration)."""
    haystack = block if block is not None else root_block()
    match = re.search(rf"{re.escape(name)}\s*:\s*(#[0-9a-fA-F]{{3,6}})\s*;", haystack)
    assert match, f"expected token {name} to be defined with a hex value"
    return match.group(1)


# --------------------------------------------------------------------------
# The reported defect: Start/Stop camera controls on the light scanner sheet
# --------------------------------------------------------------------------

def test_start_camera_control_is_visible_on_light_sheet():
    css = read(STYLES)
    # Start camera uses the shared accent/on-accent-ink pair, which is
    # theme-aware (dark theme flips to dark-on-light-accent automatically).
    assert "#start-scan {" in css, "Start camera needs an explicit accent treatment"
    assert "background: var(--accent); color: var(--accent-ink);" in css
    ratio = contrast_ratio(css_token("--accent-ink"), css_token("--accent"))
    assert ratio >= 4.5, f"Start camera label (--accent-ink on --accent) only {ratio:.2f}:1"


def test_stop_and_secondary_controls_legible_on_sheets():
    css = read(STYLES)
    assert ".food-sheet .secondary" in css and ".exercise-picker-sheet .secondary" in css
    ratio = contrast_ratio(css_token("--ink"), css_token("--surface-2"))
    assert ratio >= 4.5, f"secondary button text only {ratio:.2f}:1 on the sheet surface"


def test_sheet_messages_and_placeholders_meet_aa():
    css = read(STYLES)
    assert ".food-sheet .message.ok" in css and ".food-sheet .message.error" in css
    assert contrast_ratio(css_token("--success"), WHITE) >= 4.5
    assert contrast_ratio(css_token("--danger"), WHITE) >= 4.5
    # Danger buttons stay readable if a sheet ever renders one.
    assert contrast_ratio(css_token("--danger"), css_token("--danger-bg")) >= 4.5
    # Placeholder text on light inputs.
    assert contrast_ratio(css_token("--ink-3"), WHITE) >= 4.5


def test_readiness_card_and_sheet_have_explicit_contrast_contracts():
    css = read(STYLES)
    card = css.split(".readiness-card {", 1)[1].split("}", 1)[0]
    sheet = css.split(".readiness-sheet {", 1)[1].split("}", 1)[0]
    assert "background: var(--surface-2)" in card
    assert "color: var(--ink)" in sheet
    assert "background: var(--surface)" in sheet
    assert ".readiness-sheet .secondary" in css
    assert ".readiness-sheet .message.ok" in css
    assert ".readiness-sheet .message.error" in css
    assert ".readiness-sheet input::placeholder" in css
    assert ".readiness-sheet :focus-visible" in css
    assert contrast_ratio(css_token("--ink"), css_token("--surface-2")) >= 4.5
    assert contrast_ratio(css_token("--ink-2"), css_token("--surface-2")) >= 4.5
    assert contrast_ratio(css_token("--ink"), WHITE) >= 4.5


def test_readiness_sheet_no_longer_forces_a_fixed_light_color_scheme():
    # S1/pre-S2 pinned the readiness sheet to `color-scheme: light` because it
    # was a separately-themed white island. S2 dissolves that island — the
    # sheet now follows the app's own light/dark theme like every other card.
    sheet = read(STYLES).split(".readiness-sheet {", 1)[1].split("}", 1)[0]
    assert "color-scheme: light" not in sheet


def test_white_readiness_sheet_rethemes_form_text_and_controls():
    css = read(STYLES)
    for selector in (
        ".readiness-sheet input",
        ".readiness-sheet select",
        ".readiness-sheet textarea",
        ".readiness-sheet label",
        ".readiness-sheet .readiness-scale legend",
        ".readiness-sheet .modal-head h2",
    ):
        assert selector in css
    modal_head = css.split(".readiness-sheet .modal-head {", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: minmax(0,1fr) 44px" in modal_head
    assert "align-items: center" in modal_head
    save = css.split("#save-readiness {", 1)[1].split("}", 1)[0]
    assert "background: var(--accent)" in save
    assert "color: var(--accent-ink)" in save
    assert contrast_ratio(css_token("--accent-ink"), css_token("--accent")) >= 4.5
    selected = css.split('.readiness-scale button[aria-pressed="true"] {', 1)[1].split("}", 1)[0]
    assert "background: var(--accent)" in selected
    assert "color: var(--accent-ink)" in selected
    focus = css.split(".readiness-sheet :focus-visible {", 1)[1].split("}", 1)[0]
    assert "outline: 2px solid var(--focus)" in focus
    assert "outline-offset: 2px" in focus


def test_light_surface_links_meet_aa():
    css = read(STYLES)
    # Sheet action links (New / Add / "Can't scan?…") use the accessible accent.
    assert re.search(r"\.sheet-close,\s*\.sheet-link\s*\{[^}]*var\(--accent\)", css)
    assert contrast_ratio(css_token("--accent"), WHITE) >= 4.5


# --------------------------------------------------------------------------
# Coherent semantic token layer
# --------------------------------------------------------------------------

def test_semantic_type_scale_tokens_present():
    css = read(STYLES)
    for token in ("--fs-eyebrow", "--fs-caption", "--fs-label", "--fs-h2", "--fs-h3", "--fw-bold"):
        assert f"{token}:" in css, f"missing type token {token}"
    # And they are actually wired into the primitives, not just declared.
    # S16: the one h2 rule consumes --fs-h2 through its --type-section alias,
    # so the scale has a single declaration site and a single consumer name.
    assert "--type-section: var(--fs-h2);" in css
    assert "font-size: var(--type-section)" in css
    assert "font-size: var(--fs-label)" in css


def test_the_ledger_type_scale_is_absolute_and_has_a_13px_floor():
    """Nothing under 13px, ever -- the Ledger readability floor.

    The scale is declared in px rather than rem because the floor is
    absolute: a .78rem caption was 12.48px on a default root and that is what
    the 2026-11 design review kept reporting as unreadable. Both app sheets
    are swept here, so a new sub-13px literal fails before it ships.
    """
    root = root_block()
    expected = {
        "--fs-caption": 13, "--fs-label": 15, "--fs-body": 17,
        "--fs-h3": 20, "--fs-h2": 24, "--fs-h1": 32, "--fs-display": 44,
    }
    for token, px in expected.items():
        assert re.search(rf"{re.escape(token)}:\s*{px}px\s*;", root), f"{token} must be {px}px"
    assert re.search(r"--fs-eyebrow:\s*var\(--fs-caption\)\s*;", root)
    for sheet in (STYLES, STATIC_DIR / "weight-explorer.css"):
        for raw, unit in re.findall(r"font-size:\s*([0-9.]+)(rem|px|em)\s*[;}]", read(sheet)):
            px = float(raw) * 16 if unit in ("rem", "em") else float(raw)
            assert px >= 13, f"{sheet.name}: font-size {raw}{unit} resolves to {px}px, below the 13px floor"


# --------------------------------------------------------------------------
# Design sprint slice 2 (S34): one family, four weights, tracking by size,
# one surface, flat chrome. DESIGN-SPEC §1.2, §1.5, §1.6, §2.1, §2.4, §2.8, §2.9.
# --------------------------------------------------------------------------

def _rules(css: str):
    """(selector, body) for every innermost rule in the sheet."""
    return [(m.group(1).strip().split("\n")[-1].strip(), m.group(2))
            for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)]


def _rule(css: str, selector: str) -> str:
    """Body of the first rule whose selector is exactly `selector` at a line start."""
    match = re.search(rf"(?m)^{re.escape(selector)} \{{([^}}]*)\}}", css)
    assert match, f"no rule for {selector}"
    return match.group(1)


def test_one_family_token_and_no_literal_font_stacks():
    css = read(STYLES)
    root = root_block()
    assert re.search(r'--font-sans:\s*Archivo, system-ui, -apple-system, "Segoe UI", sans-serif;', root)
    stacks = [v.strip() for v in re.findall(r"font-family:\s*([^;}]+)", css)]
    # The @font-face descriptor names the family; every rule consumes the token.
    assert stacks.count("Archivo") == 1, stacks
    assert all(v in ("Archivo", "var(--font-sans)", "inherit") for v in stacks), stacks
    assert "Inter," not in css


def test_body_has_no_negative_tracking_a_wider_word_space_and_no_global_tabular_figures():
    """Archivo's word space is narrow; at -.011em "Log food" read "Logfood"."""
    css = read(STYLES)
    bodies = [b for sel, b in _rules(css) if sel == "body"]
    assert bodies, "no body rule"
    joined = ";".join(bodies)
    assert "letter-spacing: 0" in joined and "word-spacing: .06em" in joined
    assert "tabular-nums" not in joined
    assert "letter-spacing: -.011em" not in css
    # Tabular figures move to the things whose digits change or line up.
    tabular = css.split(":is(.workout-number", 1)[1].split("}", 1)[0]
    for name in ("#workout-elapsed", "#rest-time", ".workout-week-stats", ".nutrition-calories"):
        assert name in tabular, name
    assert "font-variant-numeric: tabular-nums" in tabular


def test_four_weights_as_tokens_and_no_literal_weights():
    css = read(STYLES)
    root = root_block()
    for token, value in (("--fw-regular", 400), ("--fw-medium", 500), ("--fw-semibold", 600), ("--fw-bold", 650)):
        assert re.search(rf"{token}:\s*{value}\s*;", root), f"{token} must be {value}"
    assert "--fw-heavy" not in css
    literal = [w for w in re.findall(r"font-weight:\s*([^;}]+)", css) if not w.strip().startswith("var(--fw-")]
    # Only the @font-face range descriptor may name raw numbers.
    assert literal == ["400 800"], literal


def test_tracking_depends_on_size_and_the_eyebrow_is_gone():
    css = read(STYLES)
    root = root_block()
    for token, value in (("--ls-display", "-.03em"), ("--ls-h1", "-.025em"), ("--ls-h2", "-.02em"), ("--ls-h3", "-.012em")):
        assert re.search(rf"{token}:\s*{re.escape(value)}\s*;", root), f"{token} must be {value}"
    assert "--ls-eyebrow" not in css
    # Negative tracking only through the size tokens; never a stray literal.
    assert not re.findall(r"letter-spacing:\s*-", css)
    # No uppercase labels (§1.2 rule 2): group headers are sentence case.
    assert "text-transform: uppercase" not in css


def test_card_headings_are_one_group_header_style_on_every_tab():
    css = read(STYLES)
    head = css.split("#app-card :is(.ledger-card-head :is(h2, h3), .ledger-eyebrow),", 1)[1].split("}", 1)[0]
    for selector in ("#settings-panel .settings-group > h2", "#trends-panel .trends-history h3",
                     "#workouts-panel .workout-session-rail > h3"):
        assert selector in head, selector
    for decl in ("font-size: var(--fs-label)", "font-weight: var(--fw-semibold)", "color: var(--ink-2)",
                 "letter-spacing: 0", "text-transform: none"):
        assert decl in head, decl
    assert "font-size: var(--fs-label)" in _rule(css, ".ledger-eyebrow")
    # The per-panel size overrides that made one level three sizes are gone.
    assert "#day-loop-rail > .ledger-card-head h2 { font-size" not in css
    assert "#today-now > .today-next-heading { margin: 0; font-size" not in css
    # An exercise name is an h3, not a hero heading.
    assert "#workouts-panel .exercise-head h3 { font-size: var(--fs-h3);" in css


RADIUS_SCALE = {"--radius-sm": 10, "--radius": 14, "--radius-lg": 20, "--radius-sheet": 28}


def test_radii_collapse_onto_the_five_step_scale():
    css = read(STYLES)
    root = root_block()
    for token, px in RADIUS_SCALE.items():
        assert re.search(rf"{re.escape(token)}:\s*{px}px\s*;", root), f"{token} must be {px}px"
    assert re.search(r"--radius-pill:\s*999px\s*;", root)
    tokens = r"var\(--radius(?:-sm|-lg|-sheet|-pill)?\)"
    allowed = re.compile(rf"^(0|inherit|{tokens}|{tokens} {tokens} 0 0)$")
    for selector, body in _rules(css):
        for value in re.findall(r"border-radius:\s*([^;}]+)", body):
            value = value.strip()
            if value == "3px":
                # §2.7: the one exception is the rounded end of a progress bar.
                assert re.search(r"track|bar|progress", selector), f"{selector}: 3px is for progress bars only"
                continue
            assert allowed.match(value), f"{selector}: border-radius {value} is not on the scale"


def test_one_surface_cards_have_no_border_and_no_shadow():
    css = read(STYLES)
    card = _rule(css, ".card")
    assert "border: 0" in card and "box-shadow: none" in card
    assert "border-radius: var(--radius-lg)" in card
    # The per-card outline overrides do not come back.
    for selector in ("#workouts-panel > :is(.recent-card, .workout-template-management-card)",
                     "#workouts-panel > .cardio-card", "#workouts-panel .workout-week.card.ledger-hero",
                     "#nutrition-panel .nutrition-secondary-tools > .card"):
        for body in [b for sel, b in _rules(css) if sel == selector]:
            assert "border: 1px" not in body and "border-color" not in body, selector


def test_base_button_is_flat_quick_and_dims_when_disabled():
    css = read(STYLES)
    base = _rule(css, "button")
    assert "box-shadow: none" in base
    assert "transition: transform var(--dur-fast) var(--ease), background var(--dur-fast) var(--ease);" in base
    assert "button:disabled { opacity: .4; pointer-events: none; }" in css


def test_tab_bar_is_flat_with_no_notch_and_an_ink_active_tab():
    css = read(STYLES)
    assert ".tab-button::before" not in css and "tab-nav > button::before" not in css
    nav = _rule(css, ".tab-nav")
    assert "backdrop-filter" not in nav and "color-mix" not in nav
    assert "background: var(--surface)" in nav
    active = _rule(css, ".tab-button.active")
    assert "color: var(--ink)" in active and "background: transparent" in active
    assert ".tab-button.active .tab-icon svg { stroke-width: 2.1; }" in css
    assert ".tab-button:is(:hover, :active) { background: transparent; }" in css
    # The v105 contract: labels never break; the bar wraps instead.
    label = _rule(css, ".tab-label")
    assert "white-space: nowrap" in label and "max(var(--fs-caption), .8125rem)" in label


def test_desktop_sidebar_is_flat_with_a_wordmark_and_one_grey_active_item():
    css = read(STYLES)
    assert "linear-gradient(135deg, var(--accent)" not in css
    assert ".sidebar-brand > span { display: none; }" in css
    active = css.split("#app-card:not(.hidden) > .tab-nav > button.active {", 1)[1].split("}", 1)[0]
    assert "background: var(--surface-3)" in active and "color: var(--ink)" in active
    item = css.split("#app-card:not(.hidden) > .tab-nav > button { flex: 0 0 auto;", 1)[1].split("}", 1)[0]
    # The spec draws 40px items; the app keeps its 44px target floor, which
    # test_browser_today_showcase and the desktop composition tests enforce.
    assert "min-height: var(--tap)" in item and "border-radius: var(--radius-sm)" in item


def test_page_gutter_sets_the_phone_shell_width():
    css = read(STYLES)
    assert css.count("2 * var(--page-gutter)") >= 3
    assert "calc(100% - 28px)" not in css and "100% - 16px" not in css and "100% - 18px" not in css


def test_theme_soft_and_ink_tokens_present():
    # The tokens S2 introduced to dissolve --w-* while keeping AA contrast:
    # tinted accent surfaces, on-status inks, and status-tinted backgrounds.
    for token in (
        "--accent-soft-bg",
        "--accent-soft-border",
        "--focus-ring",
        "--accent-ink",
        "--success-ink",
        "--success-bg",
        "--danger-bg",
    ):
        assert f"{token}:" in read(STYLES), f"missing S2 token {token}"


def test_w_star_control_tokens_are_dissolved():
    css = read(STYLES)
    for token in (
        "--w-accent-strong",
        "--w-secondary-bg",
        "--w-secondary-ink",
        "--w-danger-ink",
        "--w-ok-ink",
        "--w-placeholder",
    ):
        assert f"{token}:" not in css, f"{token} should be dissolved in S2, not redeclared"


# --------------------------------------------------------------------------
# Preserved behavior: touch targets, focus, manual fallback, markup
# --------------------------------------------------------------------------

def test_touch_targets_preserved():
    css = read(STYLES)
    assert "--tap: 44px" in css, "44px touch-target token must be preserved"
    # The camera controls keep the full 44px target (the .compact size is 40px).
    assert re.search(r"\.scan-controls \.secondary\s*\{[^}]*min-height:\s*var\(--tap\)", css)


def test_visible_focus_state_on_light_sheets():
    css = read(STYLES)
    assert ":focus-visible" in css
    assert re.search(r"\.food-sheet :focus-visible[^{]*\{[^}]*outline-color", css)


def test_scanner_controls_and_manual_fallback_markup_intact():
    html = read(INDEX_HTML)
    assert 'id="start-scan"' in html and 'id="stop-scan"' in html
    # The permanent manual entry fallback must remain regardless of styling.
    assert 'id="barcode-manual-form"' in html and 'id="barcode-input"' in html


# --------------------------------------------------------------------------
# Static shell cache-bust bumped consistently for the CSS change
# --------------------------------------------------------------------------

def test_cache_bust_bumped_consistently():
    html = read(INDEX_HTML)
    sw = read(SERVICE_WORKER)
    assert_content_digest_identity()
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in sw
    assert f"personal-health-os-v{SHELL_VERSION}" in sw
    # No stale previous-version references linger anywhere in the shell.
    assert "v=27" not in html and "v=27" not in sw
    assert "personal-health-os-v27" not in sw
