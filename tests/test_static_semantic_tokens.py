"""Static regression tests for the one monochrome token set (S16),
descended from the S2 light-first theme + dark parity slice (issue #41).

History, because the expected values here changed deliberately: S1 introduced
the semantic token *names*; S2 gave them owner-approved deep-blue light-first
values and a dark remap; the later monochrome shell then redeclared every one
of those names, value for value, in a *second* `:root` 1,800 lines further
down styles.css, and introduced a third family (`--type-*`, `--text-*`)
alongside it. The deep-blue values this file used to assert had not rendered
anywhere for months — they were dead declarations the cascade threw away, and
asserting them meant the computed-contrast tests were scoring a theme nobody
could see. S16 collapses the three layers into one `:root` plus one dark
block, aliases the second family instead of redeclaring it, and this file now
pins the values that actually ship.

Deterministic verification approach and its limitation: Playwright is not
installed in this execution environment (``import playwright`` fails), so a
rendered before/after browser diff cannot be executed here. As a documented
substitute, this file proves the token contract purely from source text: the
exact literal values in the one `:root` and in the dark media query, that no
component below the token blocks carries a raw hex, that every `var()` in the
sheet resolves to a declared token, and the absence of the retired `--w-*`
system and the heavy dark-first values it replaced. Rendered contrast, dual
`prefers-color-scheme` smoke, and the four contrast-failure fixes are
verified separately in tests/test_static_theme_contrast.py and the
Playwright dual-scheme smoke documented there.
"""


from test_delivery_identity_v110 import assert_content_digest_identity
import re
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC_DIR = Path(__file__).resolve().parent.parent / "app" / "static"
STYLES = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
INDEX_DOCUMENT = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
SERVICE_WORKER = (STATIC_DIR / "service-worker.js").read_text(encoding="utf-8")

ROOT_BLOCK = STYLES.split(":root {", 1)[1].split("\n}\n", 1)[0]
DARK_BLOCK = STYLES.split("@media (prefers-color-scheme: dark) {", 1)[1].split(
    "\n}\n", 1
)[0]

# --------------------------------------------------------------------------- #
# 1. The shipped monochrome light values are the literal :root values for
#    every semantic token — not aliases, not placeholders, and not a set some
#    later block overrides.
# --------------------------------------------------------------------------- #

LIGHT_VALUES = {
    "--bg": "#f5f5f7",
    "--surface": "#ffffff",
    "--surface-2": "#F1F1F3",
    "--surface-3": "#E5E5E9",
    "--ink": "#111113",
    "--ink-2": "#4A4A51",
    "--ink-3": "#6D6D75",
    "--ink-4": "#8A8A92",
    # Ink (design sprint slice 1, 2026-11-12): the accent is the ink, the
    # domain hues are names that resolve to ink-2 / surface-2, and the glow
    # and sheen are transparent.
    "--accent": "#111113",
    "--accent-pressed": "#2C2C30",
    "--accent-ink": "#FFFFFF",
    "--accent-soft-bg": "#F1F1F3",
    "--accent-soft-border": "#CBCBD1",
    "--accent-glow": "rgba(0,0,0,0)",
    "--sheen": "rgba(0,0,0,0)",
    "--focus-ring": "#E5E5E9",
    "--success": "#1F7A4A",
    "--success-ink": "#FFFFFF",
    "--success-bg": "#E8F4EC",
    "--signal-hold-fg": "#8A5A00",
    "--signal-hold-bg": "#FAF3E3",
    "--danger": "#B42318",
    "--danger-bg": "#FDECEA",
    "--c-nutrition": "var(--ink-2)",
    "--c-nutrition-soft": "var(--surface-2)",
    "--c-body": "var(--ink-2)",
    "--c-body-soft": "var(--surface-2)",
    "--c-recovery": "var(--ink-2)",
    "--c-recovery-soft": "var(--surface-2)",
    "--scrim": "rgba(17,17,19,.36)",
    "--shadow-lift": "0 2px 10px -4px rgba(17,17,19,.18)",
    "--shadow-menu": "0 12px 32px rgba(17,17,19,.14)",
    "--border": "#E4E4E8",
    "--border-strong": "#CBCBD1",
    "--border-input": "#7d7d85",
}


def test_root_declares_the_exact_shipped_light_values():
    for name, value in LIGHT_VALUES.items():
        pattern = rf"{re.escape(name)}\s*:\s*{re.escape(value)}\s*;"
        assert re.search(pattern, ROOT_BLOCK), (
            f":root must declare {name}: {value} (the shipped monochrome theme)"
        )


def test_exactly_one_root_declaration_site_per_theme():
    # The whole point of S16: a token's value is where its name is. Two :root
    # blocks (plus the dark remap) is how the deep-blue values stayed in the
    # sheet unseen for months.
    #
    # The Ledger slice adds a third and last site: the >=64rem desktop type
    # scale. It is allowed only because test_the_third_root_site_is_type_and_gutter_only
    # below proves it declares nothing but type sizes and the page gutter, so no colour token has a
    # second declaration site and the rule this test exists to protect holds.
    assert STYLES.count(":root {") == 3, (
        "styles.css must declare tokens in exactly one :root, one dark remap "
        "and one type-only desktop remap"
    )
    assert STYLES.count("@media (prefers-color-scheme: dark) {") == 1


def test_the_third_root_site_is_type_and_gutter_only():
    # S34 (design sprint slice 2, DESIGN-SPEC §1.4) adds exactly one non-type
    # name: the page gutter, 16px on a phone and 40px on a desktop. Nothing
    # else may join it -- no colour, no radius, no other spacing.
    desktop = STYLES.split("@media (min-width: 64rem) {\n  :root {", 1)[1].split("\n  }", 1)[0]
    declared = set(re.findall(r"(--[\w-]+)\s*:", desktop))
    assert declared, "the desktop remap must declare at least one type token"
    extra = sorted(n for n in declared if not n.startswith("--fs-") and n != "--page-gutter")
    assert not extra, f"the desktop :root remap may only retune type sizes and the page gutter, not {extra}"
    assert re.search(r"--page-gutter:\s*40px\s*;", desktop)
    assert re.search(r"--page-gutter:\s*16px\s*;", ROOT_BLOCK)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", desktop)
    assert "rgb" not in desktop


def test_second_naming_family_is_aliased_not_redeclared():
    for name, target in (
        ("--type-meta", "--fs-label"),
        ("--type-primary", "--fs-body"),
        ("--type-section", "--fs-h2"),
        ("--type-page", "--fs-h1"),
        ("--fill", "--surface-2"),
        ("--text-primary", "--ink"),
        ("--text-secondary", "--ink-2"),
    ):
        pattern = rf"{re.escape(name)}\s*:\s*var\({re.escape(target)}\)\s*;"
        assert re.search(pattern, ROOT_BLOCK), f"{name} must alias {target}"


def test_no_raw_hex_colour_outside_the_token_blocks():
    # `grep -c '#[0-9a-fA-F]' styles.css` outside the token blocks must be 0.
    body = STYLES.split("* { box-sizing: border-box; }", 1)[1]
    leaked = re.findall(r"#[0-9a-fA-F]{3,8}\b", body)
    assert not leaked, f"components must consume tokens, not raw hex: {leaked}"


def test_every_var_reference_resolves_to_a_declared_token():
    declared = set(re.findall(r"(--[\w-]+)\s*:", STYLES))
    used = set(re.findall(r"var\((--[\w-]+)", STYLES))
    assert not used - declared, f"styles.css references undeclared tokens: {sorted(used - declared)}"


def test_the_only_chromatic_tokens_are_the_status_pairs():
    # Ink (owner decision 2026-11-12) drops the Ledger's indigo accent and its
    # four domain hues. What stays chromatic is a closed list of status pairs:
    # green for done, amber for hold, red for destructive. The accent, the
    # focus halo and every domain-hue name are now held to the same neutral
    # grey rule as the surfaces -- a narrower guard than the Ledger list it
    # replaces, not a looser one.
    chromatic_prefixes = (
        "--success", "--danger", "--signal-", "--shadow-",
    )
    for block in (ROOT_BLOCK, DARK_BLOCK):
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{3,8}|rgba?\([^)]*\))\s*;", block):
            if name.startswith(chromatic_prefixes):
                continue
            if value.startswith("#"):
                raw = value.lstrip("#")
                if len(raw) == 3:
                    raw = "".join(ch * 2 for ch in raw)
                channels = [int(raw[i:i + 2], 16) for i in (0, 2, 4)]
            else:
                channels = [int(part) for part in re.findall(r"\d+", value)[:3]]
            # Neutral greys only: the shell's own palette carries at most a
            # two-step blue cast (e.g. #111113), never a hue.
            assert max(channels) - min(channels) <= 10, (
                f"{name}: {value} is chromatic; only the success, hold and danger pairs may be"
            )


def test_the_domain_hue_names_survive_as_ink_aliases_in_one_place():
    # The names stay so a later slice can give a hue a defined purpose without
    # renaming consumers; until then they are ink, declared once in :root and
    # never remapped by the dark block (they follow --ink-2 / --surface-2).
    for hue in ("--c-nutrition", "--c-body", "--c-recovery"):
        assert re.search(rf"{hue}\s*:\s*var\(--ink-2\)\s*;", ROOT_BLOCK), hue
        assert re.search(rf"{hue}-soft\s*:\s*var\(--surface-2\)\s*;", ROOT_BLOCK), hue
        assert not re.search(rf"{hue}(-soft)?\s*:", DARK_BLOCK), f"dark block must not remap {hue}"


def test_the_accent_is_the_ink_in_both_themes():
    light = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", ROOT_BLOCK))
    dark = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", DARK_BLOCK))
    assert light["--accent"] == light["--ink"]
    assert dark["--accent"] == dark["--ink"]
    assert dark["--accent-ink"] == dark["--bg"]


def test_root_uses_color_scheme_light_dark():
    assert "color-scheme: light dark;" in ROOT_BLOCK


def test_focus_token_resolves_through_accent():
    assert re.search(r"--focus\s*:\s*var\(--accent\)\s*;", ROOT_BLOCK)


# --------------------------------------------------------------------------- #
# 2. The dark parity block remaps the same names to the exact §9 dark values.
# --------------------------------------------------------------------------- #

DARK_VALUES = {
    "--bg": "#08080a",
    "--surface": "#141416",
    "--surface-2": "#1F1F23",
    "--surface-3": "#2A2A2F",
    "--ink": "#f5f5f7",
    "--ink-2": "#C3C3C9",
    "--ink-3": "#9A9AA2",
    "--ink-4": "#6E6E76",
    "--accent": "#f5f5f7",
    "--accent-pressed": "#D4D4D9",
    "--accent-ink": "#08080a",
    "--accent-soft-bg": "#1F1F23",
    "--accent-soft-border": "#4A4A52",
    "--focus-ring": "#2A2A2F",
    "--success": "#6CC492",
    "--success-ink": "#08080a",
    "--success-bg": "#13271B",
    "--signal-hold-fg": "#E2B45F",
    "--signal-hold-bg": "#2B2211",
    "--danger": "#F0857B",
    "--danger-bg": "#341A17",
    "--scrim": "rgba(0,0,0,.56)",
    "--shadow-lift": "0 2px 10px -4px rgba(0,0,0,.6)",
    "--shadow-menu": "0 12px 32px rgba(0,0,0,.6)",
    "--border": "#26262B",
    "--border-strong": "#4A4A52",
    "--border-input": "#8f8f98",
}


def test_dark_media_query_remaps_every_light_token_name_to_the_exact_dark_value():
    for name, value in DARK_VALUES.items():
        pattern = rf"{re.escape(name)}\s*:\s*{re.escape(value)}\s*;"
        assert re.search(pattern, DARK_BLOCK), (
            f"dark @media block must remap {name} to {value}"
        )


def test_dark_block_is_scoped_to_prefers_color_scheme_dark_on_root():
    assert "@media (prefers-color-scheme: dark) {\n  :root {" in STYLES


def test_dark_block_only_redeclares_names_whose_value_differs():
    # The dark block is a remap, not a copy: a name it restates to the same
    # value is exactly the dead declaration S16 set out to delete.
    light = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", ROOT_BLOCK))
    dark = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", DARK_BLOCK))
    same = {name for name, value in dark.items()
            if name in light and light[name].split("/*")[0].strip() == value.split("/*")[0].strip()}
    # --sheen and --accent-glow are transparent in both themes, so neither is
    # restated in the dark block; --heat-3 is the one deliberate restatement.
    assert same == {"--heat-3"}, (
        f"dark block restates unchanged tokens: {sorted(same - {'--heat-3'})}"
    )
    assert not re.search(r"--sheen\s*:", DARK_BLOCK)
    assert not re.search(r"--accent-glow\s*:", DARK_BLOCK)


# --------------------------------------------------------------------------- #
# 3. The monochrome shell is flat: the shadow tokens are retired once, in the
#    one token set, rather than declared light and overridden to none twice.
# --------------------------------------------------------------------------- #

def test_shadow_tokens_are_retired_once_in_the_one_token_set():
    # The three flat-shell names stay retired to `none`. --shadow-lift and
    # --shadow-menu are different tokens: a hover lift and a menu drop, both
    # introduced by the Ledger slice and both asserted in LIGHT/DARK_VALUES.
    for token in ("--shadow-sm", "--shadow-md", "--shadow"):
        assert re.search(rf"{re.escape(token)}\s*:\s*none\s*;", ROOT_BLOCK), (
            f"{token} must be retired to a flat surface-step elevation"
        )
        assert not re.search(rf"{re.escape(token)}\s*:", DARK_BLOCK), (
            f"{token} is already none; the dark block must not restate it"
        )
    assert "0 1px 2px rgba(16,24,40,.06)" not in STYLES
    assert "0 8px 24px rgba(16,24,40,.08)" not in STYLES


def test_old_heavy_dark_first_shadow_and_bg_values_are_gone():
    assert "0 18px 50px rgba(0,0,0,.34)" not in STYLES
    assert "0 18px 50px rgba(0,0,0,.3)" not in STYLES
    assert "#0b0f1a" not in ROOT_BLOCK and "#0b0f1a" not in DARK_BLOCK


# --------------------------------------------------------------------------- #
# 4. The `--w-*` parallel light-surface-island palette is fully dissolved —
#    no declaration and no consumer survives anywhere in the stylesheet.
# --------------------------------------------------------------------------- #

def test_no_w_star_custom_properties_remain():
    assert not re.search(r"--w-[a-z-]+\s*:", STYLES), (
        "the --w-* workout/sheet island palette must be fully dissolved in S2"
    )


def test_no_w_star_consumers_remain():
    assert "var(--w-" not in STYLES


# --------------------------------------------------------------------------- #
# 5. Old dark-first literal values that used to back the legacy S1 alias
#    chain must not survive as orphaned declarations or consumers.
# --------------------------------------------------------------------------- #

RETIRED_LEGACY_TOKENS = (
    "--card",
    "--card-soft",
    "--inset",
    "--text",
    "--muted",
    "--muted-strong",
    "--ok",
)


def test_retired_s1_legacy_alias_tokens_are_gone():
    for name in RETIRED_LEGACY_TOKENS:
        assert not re.search(rf"(?<!-){re.escape(name)}\s*:", STYLES), (
            f"legacy alias target {name} should be fully retired, not left declared"
        )
        assert f"var({name})" not in STYLES


# --------------------------------------------------------------------------- #
# 6. `data-theme` manual override: out of scope for S2, added by S51 without a
#    second colour site. theme.js sets the attribute at runtime and retargets
#    the one dark block's media query; the attribute itself may only pick the
#    native `color-scheme`, never redeclare a token.
# --------------------------------------------------------------------------- #

def test_data_theme_override_declares_no_colour():
    assert "data-theme" not in INDEX.replace('data-theme-choice', '')
    rules = re.findall(r"([^{}]*data-theme[^{}]*)\{([^}]*)\}", STYLES)
    assert [selector.split("*/")[-1].strip() for selector, _ in rules] == ['html[data-theme="dark"]', 'html[data-theme="light"]']
    for _, body in rules:
        assert re.fullmatch(r"\s*color-scheme:\s*(dark|light);\s*", body), body
    theme_js = (STATIC_DIR / "theme.js").read_text()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", theme_js), "theme.js must not carry a colour"


# --------------------------------------------------------------------------- #
# 7. Coherent PWA shell version, bumped for this theme slice.
# --------------------------------------------------------------------------- #

def test_shell_cache_is_coherent_at_v51_after_navigation_slice():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "personal-health-os-v46" not in SERVICE_WORKER
    assert "v=46" not in SERVICE_WORKER and "v=46" not in INDEX


# --------------------------------------------------------------------------- #
# 8. Ink (design sprint slice 1): no glow, green done, ink bars, calm motion.
# --------------------------------------------------------------------------- #

def _rule(selector: str) -> str:
    return STYLES.split(selector + " {", 1)[1].split("}", 1)[0]


def test_the_base_button_carries_no_glow_and_no_sheen():
    base = STYLES.split("\nbutton {\n", 1)[1].split("}", 1)[0]
    assert "box-shadow: none;" in base
    assert "accent-glow" not in base and "sheen" not in base
    assert "sheen" not in _rule("button:active")


def test_a_done_set_and_its_index_are_green():
    done = _rule("#workouts-panel .set-done .done-set")
    assert "background: var(--success)" in done and "color: var(--success-ink)" in done
    assert "var(--accent" not in done
    # Design slice 3 (S35, spec §3.3): the set number is plain text with no
    # circle, and a done set's number turns --ink; the green lives on the tick
    # alone. The S35 set-table rules are the ones that win (`#sets` outranks
    # every older layer), so they are the ones pinned.
    s35_done = _rule("#workouts-panel #sets .set-done .done-set")
    assert "background: var(--success)" in s35_done and "color: var(--success-ink)" in s35_done
    s35_index = _rule("#workouts-panel #sets .set-done .set-index-pill")
    assert "background: none" in s35_index and "color: var(--ink)" in s35_index
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", STYLES):
        if ".set-done" in selector and (".done-set" in selector or ".set-index-pill" in selector):
            assert "var(--accent)" not in body, f"a done set is green, not the accent: {selector.strip()}"


def test_today_macro_bars_and_the_nutrition_calories_label_are_ink():
    assert "--fill: var(--ink);" in _rule("#overview-panel .today-macro-bars")
    # The Nutrition "Calories" label is coloured by several layered rules; the
    # one that wins is the last #nutrition-panel rule, and it is ink.
    label_colours = [
        body for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", STYLES)
        if "#nutrition-panel .nutrition-calories-label" in selector
        and re.search(r"(?<![\w-])color:", body)
    ]
    assert label_colours, "the Calories label must declare its colour"
    assert re.search(r"(?<![\w-])color: var\(--ink\);", label_colours[-1]), label_colours[-1]
    assert "c-nutrition" not in "".join(label_colours)


def test_motion_tokens_settle_and_nothing_springs():
    for name, value in (
        ("--dur-fast", "120ms"),
        ("--dur", "200ms"),
        ("--dur-sheet", "320ms"),
        ("--dur-fill", "600ms"),
        ("--ease", "cubic-bezier(.22,1,.36,1)"),
        ("--ease-in-out", "cubic-bezier(.65,0,.35,1)"),
    ):
        assert re.search(rf"{re.escape(name)}\s*:\s*{re.escape(value)}\s*;", ROOT_BLOCK), name
    assert "--spring" not in STYLES, "--spring is retired: nothing overshoots"
    for curve in re.findall(r"cubic-bezier\(([^)]*)\)", STYLES):
        y1, y2 = (float(v) for v in curve.split(",")[1::2])
        assert 0 <= y1 <= 1 and 0 <= y2 <= 1, f"cubic-bezier({curve}) overshoots"


def test_numbers_do_not_count_up():
    assert "@keyframes count" not in STYLES
    assert "animation: count" not in STYLES
    assert ".is-entering .count::after" not in STYLES
    assert ".is-entering .count > b { color: transparent; }" not in STYLES
