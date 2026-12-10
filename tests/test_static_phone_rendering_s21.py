"""S21 — the three phone rendering defects of the 2026-11-04 visual review.

Static source regressions for the parts of B2/B4/B12 that are decided in the
stylesheet, paired with the rendered proof in ``test_browser_phone_rendering_s21``
(chart geometry) and ``tests/assets/friendly_copy_s21_check.mjs`` (copy).

  B2  ``.explore-plot`` geometry was scoped inside ``@media (min-width: 64rem)``
      while ``#trends-panel #trends-exploration`` is displayed at every width,
      so on the phone the SVG fell back to the 300x150 replaced-element default
      and the r=22 hit circle kept its default black fill — a column of 44px
      discs where a chart belongs (visual review p70, p71, p72).
  B4  the generic ``select`` drew ``--border`` (review N17), ``.today-macro
      small`` drew 10px under the 11px floor (N18), and the scanner reticle was
      the last chromatic colour in the sheet (N19) — invisible to the
      hex-only token test because it was written as ``rgba()``.
  B12 the search clear control is painted by the UA in its own accent blue
      unless the page takes it over.

Every assertion reads the delivered ``app/static/styles.css``; none pins a
shell version.
"""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")

# The sheet below the token blocks: everything a component can declare.
COMPONENTS = STYLES.split("* { box-sizing: border-box; }", 1)[1]

# One top-level `@media (...) { ... }` block per match, with its condition.
_MEDIA = re.compile(r"^@media ([^{]+)\{\n(.*?)^\}", re.DOTALL | re.MULTILINE)


def _rule_conditions(selector: str) -> list[str]:
    """Every media condition a rule for ``selector`` is declared under.

    An empty string means the rule is unconditional. A selector that appears
    only inside media blocks has no unconditional entry.
    """
    pattern = re.compile(rf"(?:^|[,}}\n])\s*{re.escape(selector)}\s*(?:,[^{{}}]*)?\{{", re.MULTILINE)
    conditions: list[str] = []
    for media in _MEDIA.finditer(STYLES):
        if pattern.search(media.group(2)):
            conditions.append(media.group(1).strip())
    outside = _MEDIA.sub("", STYLES)
    if pattern.search(outside):
        conditions.append("")
    return conditions


# --------------------------------------------------------------------------
# B2 — exploration charts render at every width, not only >= 64rem.
# --------------------------------------------------------------------------

EXPLORATION_PLOT_RULES = (
    ".explore-plot svg { width: 100%; height: 230px; display: block; overflow: visible; }",
    ".explore-plot .explore-hit { fill: transparent; stroke: transparent; cursor: pointer; pointer-events: all; }",
    ".explore-plot .explore-marker { fill: currentColor; pointer-events: none; }",
    ".explore-grid { stroke: currentColor; opacity: .12; }",
    # Ledger: the .8rem axis label resolved to 12.8px, under the absolute 13px
    # readability floor. The geometry contract this test exists for is
    # unchanged; only the size token is.
    ".explore-plot text { font-size: var(--fs-caption); fill: currentColor; }",
)


def test_exploration_plot_geometry_is_declared_unconditionally():
    for rule in EXPLORATION_PLOT_RULES:
        assert rule in STYLES, f"S21/B2 must keep the exploration plot rule: {rule!r}"
    outside_media = _MEDIA.sub("", STYLES)
    for rule in EXPLORATION_PLOT_RULES:
        assert rule in outside_media, (
            f"S21/B2: {rule.split('{')[0].strip()!r} must apply at every width, not "
            "only inside a min-width media query — the phone is where it was broken"
        )


def test_the_exploration_card_itself_is_shown_on_the_phone():
    # The reason the scoping was a bug and not dead CSS: the section really is
    # on screen below 64rem, inside the Trends coaching disclosure.
    assert "#trends-panel #trends-exploration { display: block; }" in STYLES
    assert "" in _rule_conditions("#trends-panel #trends-exploration")


def test_the_hit_circle_fill_is_never_reintroduced_under_a_width_condition():
    # A later slice re-scoping the transparent fill would bring the discs back.
    conditions = _rule_conditions(".explore-plot .explore-hit")
    assert "" in conditions, conditions
    assert all(not condition.startswith("(min-width") for condition in conditions), conditions


def test_only_the_desktop_arrangement_stays_behind_the_desktop_breakpoint():
    blocks = [media.group(2) for media in _MEDIA.finditer(STYLES)
              if ".exploration-grid { display: grid; grid-template-columns: repeat(3" in media.group(2)]
    assert len(blocks) == 1, "the 3-column exploration grid is declared once, for desktop"
    desktop = blocks[0]
    assert ".explore-plot svg" not in desktop
    assert ".explore-hit" not in desktop


# --------------------------------------------------------------------------
# B4 — selects, the 11px floor, and the last chromatic colour.
# --------------------------------------------------------------------------


def test_no_rule_in_the_sheet_sets_text_below_the_eleven_pixel_floor():
    # N18: `.today-macro small { font-size: 10px }` inside the <=600px block.
    # S16 set the floor at 11px; this sweeps the whole sheet rather than the
    # five selectors test_information_architecture_v79 names, so the next 10px
    # rule fails here wherever it is written.
    undersized = [int(size) for size in re.findall(r"font-size:\s*(\d+)px", COMPONENTS) if int(size) < 11]
    assert not undersized, f"phone text under the 11px floor: {undersized}"
    assert ".today-macro small { font-size: 10px; }" not in STYLES


def test_the_today_macro_note_inherits_the_shared_small_size():
    # Deleting the override must leave the note styled, not unstyled: the base
    # `.today-macro small` rule outside the phone block still owns it.
    assert re.search(r"\.today-macro small\s*\{[^}]*font-size", STYLES), (
        "the macro note still needs a size once the 10px override is gone"
    )


def test_the_scanner_reticle_consumes_a_token_and_no_chromatic_colour():
    assert "rgba(56,165,255,.9)" not in COMPONENTS, "N19: the chromatic blue reticle"
    assert "border: 2px solid var(--media-reticle);" in STYLES
    assert "--media-reticle: #f5f5f7;" in STYLES


def test_no_component_rule_carries_a_chromatic_rgb_colour():
    # The companion to test_no_raw_hex_colour_outside_the_token_blocks, which
    # could not see N19 because it only looks for `#rrggbb`. Neutral greys and
    # black/white scrims and shadows are fine; a hue is not.
    offenders = []
    for value in re.findall(r"rgba?\(([^)]*)\)", COMPONENTS):
        channels = [int(part) for part in re.findall(r"\d+", value)[:3]]
        if len(channels) == 3 and max(channels) - min(channels) > 8:
            offenders.append(value)
    assert not offenders, f"components must consume tokens, not chromatic rgb(): {offenders}"


def test_the_native_search_clear_control_is_drawn_from_an_ink_token():
    rule = COMPONENTS.split('input[type="search"]::-webkit-search-cancel-button {', 1)
    assert len(rule) == 2, "the UA clear × must be taken over, or it paints in the UA accent"
    body = rule[1].split("}", 1)[0]
    assert "appearance: none" in body
    assert body.count("linear-gradient(var(--ink-3), var(--ink-3))") == 2, (
        "the glyph has to survive appearance:none, and it is drawn from a token"
    )
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", body), "no raw colour in the replacement"
    # The page's own CSP has no `img-src`, so `default-src 'self'` refuses a
    # data: URI: a masked SVG glyph is blocked at runtime and the × vanishes.
    assert "url(" not in body, "no external or inline image: default-src 'self' blocks it"
