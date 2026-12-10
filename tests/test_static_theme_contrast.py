"""Dual-theme (light + dark) contrast matrix for the S2 slice
(fable-ui-audit-2026-08-25.md §7/§9/§11/§12 S2, issue #41).

The audit found four AA contrast failures on light-surface primary actions:
Save current workout / the active template chip, the workout keypad's Next
button, Finish, and Add Exercises (§5 finding 4). S2's mandate is to fix all
four "by construction" — i.e. by routing every primary action through the
shared --accent/--accent-ink and --success/--success-ink token pairs rather
than a hardcoded hex, so the fix is structural and cannot silently regress to
a mismatched pairing again.

This file computes WCAG 2.2 contrast ratios directly from the *actual*
:root (light) and `@media (prefers-color-scheme: dark)` (dark) token values
in styles.css — never from duplicated hex constants — for every primary
action pair in the app, in both themes. Normal text must be >=4.5:1; large
text and non-text UI/focus indicators must be >=3:1 (WCAG 2.2 AA 1.4.3 /
1.4.11).

S16 note: until the token blocks were collapsed into one, the first `:root`
this file reads was a set of deep-blue declarations a second `:root` further
down the sheet overrode name for name, so every ratio below was scored
against values no browser ever painted. The numbers now describe the shipped
monochrome shell, and the field border — the 1.4:1 that made inputs look
read-only — is asserted here as its own pair.
"""

import re
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "app" / "static"
STYLES = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
INDEX = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
MANIFEST = (STATIC_DIR / "manifest.webmanifest").read_text(encoding="utf-8")

ROOT_BLOCK = STYLES.split(":root {", 1)[1].split("\n}\n", 1)[0]
DARK_BLOCK = STYLES.split("@media (prefers-color-scheme: dark) {", 1)[1].split("\n}\n", 1)[0]

AA_NORMAL_TEXT = 4.5
AA_LARGE_TEXT_OR_UI = 3.0


# --------------------------------------------------------------------------
# WCAG relative-luminance / contrast helpers (stdlib only), extended to
# resolve rgba() tokens by compositing over a caller-supplied background.
# --------------------------------------------------------------------------

def _hex_to_rgb(value: str) -> tuple:
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))


def _relative_luminance(rgb: tuple) -> float:
    channels = []
    for raw in rgb:
        c = raw / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio_rgb(rgb_a: tuple, rgb_b: tuple) -> float:
    la, lb = _relative_luminance(rgb_a), _relative_luminance(rgb_b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _token_raw_value(name: str, block: str) -> str:
    match = re.search(rf"(?<![\w-]){re.escape(name)}\s*:\s*([^;]+);", block)
    if not match and block is not ROOT_BLOCK:
        # Custom properties cascade: the dark @media block only overrides the
        # names it redeclares, so an unlisted token (e.g. --focus) still
        # resolves through the light :root declaration.
        match = re.search(rf"(?<![\w-]){re.escape(name)}\s*:\s*([^;]+);", ROOT_BLOCK)
    assert match, f"token {name} not declared in :root or the dark theme block"
    return match.group(1).strip()


def resolve_rgb(name: str, block: str, background_rgb: tuple) -> tuple:
    """Resolve a `--token` name to an rgb tuple within one theme block,
    compositing an rgba() value over background_rgb, and recursively following
    var(--other-token) indirection (e.g. --focus: var(--accent))."""
    value = _token_raw_value(name, block)
    if value.startswith("var("):
        return resolve_rgb(value[4:-1].strip(), block, background_rgb)
    if value.startswith("#"):
        return _hex_to_rgb(value)
    rgba_match = re.match(r"rgba\((\d+),(\d+),(\d+),([0-9.]+)\)", value)
    assert rgba_match, f"unsupported token value for {name}: {value!r}"
    r, g, b = (int(rgba_match.group(i)) for i in (1, 2, 3))
    alpha = float(rgba_match.group(4))
    return tuple(
        round(alpha * top + (1 - alpha) * bottom)
        for top, bottom in zip((r, g, b), background_rgb)
    )


THEMES = {"light": ROOT_BLOCK, "dark": DARK_BLOCK}


def ratio_for(fg_token: str, bg_token: str, theme: str) -> float:
    block = THEMES[theme]
    surface_rgb = resolve_rgb("--surface", block, (255, 255, 255))
    bg_rgb = resolve_rgb(bg_token, block, surface_rgb)
    fg_rgb = resolve_rgb(fg_token, block, bg_rgb)
    return contrast_ratio_rgb(fg_rgb, bg_rgb)


# --------------------------------------------------------------------------
# The four previously-failing primary actions (audit §5 finding 4), each
# asserted to route through a shared token pair *and* to meet AA in both
# themes computed from that pair's real values.
# --------------------------------------------------------------------------

PREVIOUSLY_FAILING_CONTROLS = [
    (
        "Save current workout (.workout-card .primary-action)",
        ".workout-card .primary-action { background: var(--accent); color: var(--accent-ink); }",
        "--accent-ink",
        "--accent",
    ),
    (
        "Active template chip (.template-chip.active)",
        ".template-chip.active { background: var(--accent); color: var(--accent-ink); border-color: var(--accent); }",
        "--accent-ink",
        "--accent",
    ),
    (
        "Workout keypad Next (.keypad-actions .keypad-next)",
        ".keypad-actions .keypad-next { grid-column: 1 / -1; background: var(--accent); color: var(--accent-ink); font-size: 1.05rem; }",
        "--accent-ink",
        "--accent",
    ),
    (
        "Finish (.finish-green)",
        ".finish-green { background: var(--success); color: var(--success-ink); border-radius: var(--radius); padding: 12px 22px; }",
        "--success-ink",
        "--success",
    ),
    (
        "Add Exercises (.add-exercises-wide)",
        ".add-exercises-wide { background: var(--accent-soft-bg); color: var(--accent); border: 1px solid var(--accent-soft-border); }",
        "--accent",
        "--accent-soft-bg",
    ),
]


def test_previously_failing_controls_route_through_the_named_token_pair():
    for name, exact_rule, _fg, _bg in PREVIOUSLY_FAILING_CONTROLS:
        assert exact_rule in STYLES, f"{name} must declare exactly: {exact_rule!r}"


def test_previously_failing_controls_meet_aa_in_both_themes():
    for name, _rule, fg_token, bg_token in PREVIOUSLY_FAILING_CONTROLS:
        for theme in ("light", "dark"):
            ratio = ratio_for(fg_token, bg_token, theme)
            assert ratio >= AA_NORMAL_TEXT, (
                f"{name} only {ratio:.2f}:1 ({fg_token} on {bg_token}) in {theme} theme"
            )


# --------------------------------------------------------------------------
# Every other primary-action foreground/background pair in the app, in both
# themes — the "extend the computed-contrast test to every primary-action
# pair" requirement (§9/§13).
# --------------------------------------------------------------------------

# Ledger (owner-approved 2026-11-09). Every colour-on-surface combination the
# redesign can paint is listed here, so a new one has to be measured before it
# ships. The 4.5 floor applies to all of them because each strong hue is
# text-grade by construction -- it carries text, icons and fills alike.
PRIMARY_ACTION_PAIRS = [
    ("generic primary button", "--accent-ink", "--accent"),
    ("accent text on a card", "--accent", "--surface"),
    ("accent text on the page", "--accent", "--bg"),
    ("accent text on a control track", "--accent", "--surface-2"),
    ("accent text on its own soft tint", "--accent", "--accent-soft-bg"),
    ("accent pressed fill", "--accent-ink", "--accent-pressed"),
    ("nutrition text/icon on a card", "--c-nutrition", "--surface"),
    ("nutrition text/icon on its soft tint", "--c-nutrition", "--c-nutrition-soft"),
    ("body-weight text/line on a card", "--c-body", "--surface"),
    ("body-weight text/icon on its soft tint", "--c-body", "--c-body-soft"),
    ("recovery text/icon on a card", "--c-recovery", "--surface"),
    ("recovery text/icon on its soft tint", "--c-recovery", "--c-recovery-soft"),
    ("success text (Saved, PR note) on a card", "--success", "--surface"),
    ("success text on the page", "--success", "--bg"),
    ("danger text on a card", "--danger", "--surface"),
    ("caption on the accent hero tint", "--ink-3", "--accent-soft-bg"),
    ("caption on the nutrition hero tint", "--ink-3", "--c-nutrition-soft"),
    ("caption on the body-weight hero tint", "--ink-3", "--c-body-soft"),
    ("workout target pill", "--signal-hold-fg", "--signal-hold-bg"),
    ("workout signal-up pill", "--signal-up-fg", "--signal-up-bg"),
    ("tab-button.active", "--accent-ink", "--accent"),
    ("secondary button", "--ink", "--surface-2"),
    ("danger button", "--danger", "--danger-bg"),
    ("Start camera (#start-scan)", "--accent-ink", "--accent"),
    ("Save readiness (#save-readiness)", "--accent-ink", "--accent"),
    ("Review add (#review-add-button)", "--accent-ink", "--accent"),
    ("readiness scale selected", "--accent-ink", "--accent"),
    # Ink: the done set and its index fill --success with --success-ink.
    ("done-set filled", "--success-ink", "--success"),
    ("done-set index filled", "--success-ink", "--success"),
    ("success text on its own soft tint", "--success", "--success-bg"),
    ("hold text on a card", "--signal-hold-fg", "--surface"),
    ("selected row text on the accent soft tint", "--ink", "--accent-soft-bg"),
    ("source badge (official)", "--success", "--success-bg"),
    ("source badge (user)", "--accent", "--accent-soft-bg"),
]


def test_every_primary_action_pair_meets_aa_normal_text_in_both_themes():
    for name, fg_token, bg_token in PRIMARY_ACTION_PAIRS:
        for theme in ("light", "dark"):
            ratio = ratio_for(fg_token, bg_token, theme)
            assert ratio >= AA_NORMAL_TEXT, (
                f"{name} only {ratio:.2f}:1 ({fg_token} on {bg_token}) in {theme} theme"
            )


# --------------------------------------------------------------------------
# UI components / focus indicators need only the lower 3:1 floor (1.4.11),
# but must still clear it against every surface they can appear on.
# --------------------------------------------------------------------------

# Non-text UI at the lower 3:1 floor (1.4.11): inactive icons and chevrons,
# control edges, and the fills that carry progress.
UI_PAIRS = [
    ("inactive icon / chevron on a card", "--ink-4", "--surface"),
    ("inactive icon / chevron on the page", "--ink-4", "--bg"),
    ("inactive icon / chevron on a control track", "--ink-4", "--surface-2"),
    ("accent fill (bar, dot, ring) on a card", "--accent", "--surface"),
    ("accent fill on an unfilled track", "--accent", "--surface-3"),
    ("nutrition bar fill on its track", "--c-nutrition", "--surface-3"),
    ("body-weight chart line on a card", "--c-body", "--surface"),
]


def test_every_ledger_ui_pair_meets_the_non_text_floor_in_both_themes():
    for name, fg_token, bg_token in UI_PAIRS:
        for theme in ("light", "dark"):
            ratio = ratio_for(fg_token, bg_token, theme)
            assert ratio >= AA_LARGE_TEXT_OR_UI, (
                f"{name} only {ratio:.2f}:1 ({fg_token} on {bg_token}) in {theme} theme"
            )


def test_no_rule_sets_text_colour_to_ink_4():
    """--ink-4 is 3.4:1 on a card: a legal outline, an illegal text colour.

    v1 of the Ledger used it for inactive tab labels, "not recorded" phrases,
    done-set ghosts and the Mon-Sun day letters; all of those are --ink-3 now.
    The exemptions are the selectors where the declaration colours a stroke,
    a glyph-only chevron or a shadow rather than a run of text.
    """
    offenders = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", STYLES):
        if "color: var(--ink-4)" not in body:
            continue
        if any(token in selector for token in ("svg", "chev", "::before", "::after", ".ico")):
            continue
        offenders.append(selector.strip())
    assert not offenders, f"--ink-4 may not colour text: {offenders}"


def test_focus_outline_meets_ui_contrast_floor_against_surfaces_in_both_themes():
    for theme in ("light", "dark"):
        for surface_token in ("--surface", "--surface-2", "--bg"):
            ratio = ratio_for("--focus", surface_token, theme)
            assert ratio >= AA_LARGE_TEXT_OR_UI, (
                f"--focus only {ratio:.2f}:1 against {surface_token} in {theme} theme"
            )


# --------------------------------------------------------------------------
# Body text tokens against the page canvas, in both themes.
# --------------------------------------------------------------------------

def test_ink_tiers_meet_aa_against_bg_and_surface_in_both_themes():
    for theme in ("light", "dark"):
        for bg_token in ("--bg", "--surface", "--surface-2"):
            assert ratio_for("--ink", bg_token, theme) >= AA_NORMAL_TEXT
            assert ratio_for("--ink-2", bg_token, theme) >= AA_NORMAL_TEXT
    # ink-3 is the caption/meta tier. Ledger puts captions on hero tints as
    # well as on the page, so the loop covers the three tints a hero can use
    # (recovery is tiles only -- it is never a hero and never carries a
    # caption, which is why it is not in this list).
    for theme in ("light", "dark"):
        for bg_token in ("--bg", "--surface", "--surface-2",
                         "--accent-soft-bg", "--c-nutrition-soft", "--c-body-soft"):
            assert ratio_for("--ink-3", bg_token, theme) >= AA_NORMAL_TEXT, (
                f"--ink-3 on {bg_token} in {theme}"
            )


# --------------------------------------------------------------------------
# Dual theme-color <meta> tags and coherent manifest colors (item 6).
# --------------------------------------------------------------------------

def test_dual_theme_color_meta_tags_present_with_media_attributes():
    # The browser chrome quotes the canvas the app actually paints (--bg in
    # each theme), not the superseded deep-blue one.
    assert re.search(
        r'<meta name="theme-color" content="#f5f5f7" media="\(prefers-color-scheme: light\)" />',
        INDEX,
    )
    assert re.search(
        r'<meta name="theme-color" content="#08080a" media="\(prefers-color-scheme: dark\)" />',
        INDEX,
    )
    for theme, declared in (("light", "#f5f5f7"), ("dark", "#08080a")):
        block = ROOT_BLOCK if theme == "light" else DARK_BLOCK
        assert _token_raw_value("--bg", block) == declared, (
            f"the {theme} theme-color meta must equal --bg"
        )
    # No single unconditional theme-color meta left over from the dark-first shell.
    assert not re.search(r'<meta name="theme-color" content="#0d1321"\s*/>', INDEX)


def test_manifest_colors_match_the_light_first_canvas():
    assert '"background_color": "#f5f5f7"' in MANIFEST
    assert '"theme_color": "#f5f5f7"' in MANIFEST


def test_root_color_scheme_supports_both_themes():
    assert "color-scheme: light dark;" in ROOT_BLOCK


# --------------------------------------------------------------------------
# Independent-review repair: the workout keypad was still a forced-dark
# island (#171c1f/#fff/#25303a/#0f172a + stale rgba focus/success/danger
# tints) that never followed the light/dark token remap. Guard by construction.
# --------------------------------------------------------------------------

RETIRED_ISLAND_LITERALS = [
    "#171c1f",
    "#25303a",
    "rgba(255,255,255,.08)",
    "rgba(14,165,233,.18)",
    "rgba(252,165,165,.34)",
    "rgba(134,239,172,.14)",
]


def test_retired_hardcoded_island_literals_are_gone():
    for literal in RETIRED_ISLAND_LITERALS:
        assert literal not in STYLES, f"legacy hardcoded literal {literal!r} must be replaced with a semantic token"


def test_workout_keypad_uses_semantic_surface_and_ink_tokens():
    keypad = STYLES.split(".workout-keypad {", 1)[1].split("}", 1)[0]
    assert "background: var(--surface)" in keypad
    assert "color: var(--ink)" in keypad
    assert "box-shadow: var(--shadow-md)" in keypad
    active = STYLES.split(".workout-keypad button:active {", 1)[1].split("}", 1)[0]
    assert "background: var(--surface-2)" in active
    actions = STYLES.split(".keypad-actions button {", 1)[1].split("}", 1)[0]
    assert "background: var(--surface-2)" in actions
    focus = STYLES.split(".workout-number:focus {", 1)[1].split("}", 1)[0]
    assert "box-shadow: inset 0 0 0 2px var(--focus)" in focus
    assert "border:" not in focus
    assert "outline: 0" in focus


def test_workout_keypad_meets_aa_in_both_themes():
    for theme in ("light", "dark"):
        ratio = ratio_for("--ink", "--surface", theme)
        assert ratio >= AA_NORMAL_TEXT, f"keypad text only {ratio:.2f}:1 in {theme} theme"


# --------------------------------------------------------------------------
# S16: editable fields. Audit finding 7 measured the field border at roughly
# 1.4:1 against white, which is the root cause of the repeated "fields don't
# look editable" findings (A15/A33/A39). --border-input is a non-text UI
# boundary, so its floor is 3:1 (1.4.11) — against the card it sits on, the
# page canvas, and its own fill.
# --------------------------------------------------------------------------

INPUT_BORDER_BACKGROUNDS = ("--surface", "--surface-2", "--surface-3", "--bg")


def test_input_border_meets_the_ui_contrast_floor_on_every_surface_in_both_themes():
    for theme in ("light", "dark"):
        for bg_token in INPUT_BORDER_BACKGROUNDS:
            ratio = ratio_for("--border-input", bg_token, theme)
            assert ratio >= AA_LARGE_TEXT_OR_UI, (
                f"--border-input only {ratio:.2f}:1 against {bg_token} in {theme} theme"
            )


def test_the_old_field_border_would_not_have_passed_that_floor():
    # Guards the fix against a silent revert to --border, and records why the
    # new token exists rather than a tweak to the old one: --border is a
    # surface *separator*, which legitimately sits below the 3:1 UI floor.
    assert ratio_for("--border", "--surface", "light") < AA_LARGE_TEXT_OR_UI


def test_the_set_table_well_is_the_one_scoped_exception_to_the_input_border():
    """Spec §2.5: the set-table well (weight and reps) has no border -- its
    column header, its position and a 2px ink focus ring identify it. The
    exception is limited to those two fields in a set row; no other workout
    input may drop --border-input."""
    well = "#workouts-panel #sets .strong-set-line :is(input.set-weight, input.set-reps)"
    body = STYLES.split(well + " {", 1)[1].split("}", 1)[0]
    assert "border: 0;" in body and "background: var(--surface-2);" in body
    focus = STYLES.split(well + ":focus {", 1)[1].split("}", 1)[0]
    assert "box-shadow: 0 0 0 2px var(--ink);" in focus
    for selector, rule in re.findall(r"([^{}]+)\{([^{}]*)\}", STYLES):
        selector = re.sub(r"/\*.*?\*/", "", selector, flags=re.S).strip()
        if "#workouts-panel" not in selector or not re.search(r"(?<![\w-])border:\s*(0|none)\b", rule):
            continue
        if re.search(r"\binput\b|set-weight|set-reps|workout-number", selector):
            assert selector == well, f"only the set-table well may drop the input border: {selector}"


def test_inputs_and_selects_route_through_the_input_border_token():
    for rule in (
        "input, textarea {\n  width: 100%; border: 1px solid var(--border-input);",
        # S21/B4 (review N17). The generic `select` — Settings coaching, the
        # nutrition day form, workout prefs — was the one editable control
        # still drawing --border at 1.4:1 while the text input beside it drew
        # --border-input, which is exactly the "doesn't look editable" finding
        # S16 was supposed to have closed (visual review p79, p80).
        "select {\n  width: 100%; border: 1px solid var(--border-input);",
        ".food-sheet input, .food-sheet select { background: var(--surface); border-color: var(--border-input); color: var(--ink); }",
        ".readiness-sheet input, .readiness-sheet select, .readiness-sheet textarea { background: var(--surface); border-color: var(--border-input); color: var(--ink); }",
        "#food-review-modal #review-quantity { border: 1px solid var(--border-input);",
    ):
        assert rule in STYLES, f"editable fields must consume --border-input: {rule!r}"


def test_training_calendar_grey_ramp_keeps_its_session_counts_legible():
    # The ramp stopped being blue tints in S16; the counts printed on it still
    # have to read as normal text.
    for theme in ("light", "dark"):
        for level in ("--heat-1", "--heat-2"):
            ratio = ratio_for("--heat-count-ink", level, theme)
            assert ratio >= AA_NORMAL_TEXT, (
                f"calendar count on {level} only {ratio:.2f}:1 in {theme} theme"
            )
        ratio = ratio_for("--accent-ink", "--heat-3", theme)
        assert ratio >= AA_NORMAL_TEXT, f"calendar count on --heat-3 only {ratio:.2f}:1 in {theme}"


def test_snapshot_error_border_uses_semantic_danger_token():
    assert ".snapshot-error { border-color: var(--danger-bg); }" in STYLES


def test_weekly_eligibility_possible_verdict_uses_semantic_success_token():
    rule = STYLES.split(".weekly-eligibility-verdict.is-possible {", 1)[1].split("}", 1)[0]
    assert "background: var(--success-bg)" in rule
    assert "color: var(--success)" in rule


# --------------------------------------------------------------------------
# Ink (design sprint slice 1): the accent is the ink, so a rule that fills
# with it and also sets a text colour must set --accent-ink -- anything else
# is black on black in light and white on white in dark. Rules that fill
# without a text colour are bars, marks and lines with no text, or set the
# text colour in a sibling rule, and are named here with the reason.
# --------------------------------------------------------------------------

ACCENT_FILLS_WITHOUT_TEXT = {
    # the base button sets color: var(--accent-ink) itself (checked below)
    ".progress-fill": "a progress bar fill",
    ".nutrition-calorie-progress > span": "a progress bar fill",
    "#workouts-panel .rest-pill.rest-ready": "its span/strong/button colours are set by the next two rules",
    "#workouts-panel .rest-pill.card.rest::before": "the countdown line, no text",
    "#workouts-panel .week-day.is-trained .week-day-mark": "a 10px day mark, no text",
}


def _accent_fill_rules():
    sheet = re.sub(r"/\*.*?\*/", "", STYLES, flags=re.S)
    for selector, body in re.findall(r"([^{}@]+)\{([^{}]*)\}", sheet):
        if re.search(r"(?<![\w-])background(-color)?:\s*var\(--(accent|accent-pressed|heat-3)\)", body):
            yield " ".join(selector.split()), body


def test_every_accent_fill_sets_accent_ink_text_or_carries_no_text():
    seen = set()
    for selector, body in _accent_fill_rules():
        colour = re.search(r"(?<![\w-])color:\s*([^;]+);", body)
        if colour:
            assert colour.group(1).strip() == "var(--accent-ink)", (
                f"{selector} fills with the accent but sets text to {colour.group(1)}"
            )
            continue
        if selector.startswith(":hover") or selector.endswith(":hover") or ":active" in selector:
            continue  # a state of a rule that already pairs the two
        assert selector in ACCENT_FILLS_WITHOUT_TEXT or selector == "button", (
            f"{selector} fills with the accent but declares no text colour; "
            "pair it with --accent-ink or name it in ACCENT_FILLS_WITHOUT_TEXT"
        )
        seen.add(selector)
    assert seen >= set(ACCENT_FILLS_WITHOUT_TEXT), sorted(set(ACCENT_FILLS_WITHOUT_TEXT) - seen)
    ready = STYLES.split("#workouts-panel .rest-pill.rest-ready span, #workouts-panel .rest-pill.rest-ready strong {", 1)[1].split("}", 1)[0]
    assert "color: var(--accent-ink)" in ready


def test_accent_ink_on_every_accent_fill_meets_aa_in_both_themes():
    for theme in ("light", "dark"):
        for fill in ("--accent", "--accent-pressed", "--heat-3"):
            ratio = ratio_for("--accent-ink", fill, theme)
            assert ratio >= AA_NORMAL_TEXT, f"--accent-ink on {fill} only {ratio:.2f}:1 in {theme}"
