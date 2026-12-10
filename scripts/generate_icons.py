#!/usr/bin/env python3
"""Regenerate PWA raster icons from the canonical ``app/static/icon.svg``.

iOS Safari does not use SVG for the home-screen icon, so the Health OS PWA
ships PNG icons alongside the SVG. This script is the single source of truth
for how those PNGs are produced, so re-running it after editing ``icon.svg``
keeps every size in sync.

Requires ``cairosvg`` (a dev-only tool, intentionally NOT a runtime or test
dependency)::

    pip install cairosvg   # pulls cairocffi + the system cairo library

Usage::

    python3 scripts/generate_icons.py

The generated PNGs are committed as assets; the tests validate them with only
the standard library, so ``pytest`` never needs cairosvg installed.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Opaque background so there are no transparent corners: iOS applies its own
# rounded-corner mask to the home-screen icon, and the SVG already draws a
# matching rounded rect, so a full-bleed same-color square looks seamless.
BACKGROUND = "#0d1321"

STATIC_DIR = Path(__file__).resolve().parent.parent / "app" / "static"
SOURCE_SVG = STATIC_DIR / "icon.svg"

# name -> square size in px
TARGETS = {
    "apple-touch-icon.png": 180,  # iOS "Add to Home Screen"
    "icon-192.png": 192,          # web app manifest (any)
    "icon-512.png": 512,          # web app manifest (any + maskable)
}


def main() -> int:
    try:
        import cairosvg
    except ImportError:
        sys.stderr.write(
            "cairosvg is required to regenerate icons: pip install cairosvg\n"
        )
        return 1

    if not SOURCE_SVG.exists():
        sys.stderr.write(f"missing source SVG: {SOURCE_SVG}\n")
        return 1

    svg_bytes = SOURCE_SVG.read_bytes()
    for name, size in TARGETS.items():
        out_path = STATIC_DIR / name
        cairosvg.svg2png(
            bytestring=svg_bytes,
            write_to=str(out_path),
            output_width=size,
            output_height=size,
            background_color=BACKGROUND,
        )
        print(f"wrote {out_path.relative_to(STATIC_DIR.parent.parent)} ({size}x{size})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
