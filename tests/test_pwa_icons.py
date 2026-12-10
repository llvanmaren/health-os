"""PWA icon wiring checks.

iOS Safari does not render the SVG icon for the home screen, so Health OS
ships PNG icons plus an ``apple-touch-icon`` link. These tests validate the
committed PNGs and their wiring using only the standard library, so ``pytest``
never needs the ``cairosvg`` build tool that produced them.
"""
from __future__ import annotations

import json
import re
import struct
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "app" / "static"

# name -> expected square size in px
EXPECTED_PNGS = {
    "apple-touch-icon.png": 180,
    "icon-192.png": 192,
    "icon-512.png": 512,
}

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _png_dimensions(data: bytes) -> tuple[int, int]:
    """Return (width, height) parsed from a PNG's IHDR chunk (stdlib only)."""
    assert data[:8] == PNG_SIGNATURE, "not a PNG (bad signature)"
    assert data[12:16] == b"IHDR", "first chunk is not IHDR"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def test_png_icons_exist_and_have_expected_dimensions():
    for name, size in EXPECTED_PNGS.items():
        path = STATIC_DIR / name
        assert path.exists(), f"missing icon: {name}"
        data = path.read_bytes()
        assert len(data) > 100, f"{name} looks truncated"
        width, height = _png_dimensions(data)
        assert (width, height) == (size, size), f"{name} is {width}x{height}, expected {size}x{size}"


def test_manifest_references_png_icons():
    manifest = json.loads((STATIC_DIR / "manifest.webmanifest").read_text())
    icons = manifest.get("icons", [])
    srcs = {icon["src"] for icon in icons}
    assert "/static/icon-192.png" in srcs
    assert "/static/icon-512.png" in srcs

    # A maskable PNG must be declared so Android/Chrome can crop it safely.
    purposes = {p for icon in icons for p in icon.get("purpose", "").split()}
    assert "maskable" in purposes, "manifest declares no maskable icon"

    # Every icon src must map to a file that actually exists on disk.
    for icon in icons:
        src = icon["src"]
        assert src.startswith("/static/"), f"unexpected icon src: {src}"
        asset = STATIC_DIR / src[len("/static/"):]
        assert asset.exists(), f"manifest references missing asset: {src}"


def test_index_head_wires_apple_touch_icon():
    html = (STATIC_DIR / "index.html").read_text()
    head = html[: html.index("</head>")]

    match = re.search(
        r'<link[^>]*rel="apple-touch-icon"[^>]*href="(?P<href>[^"]+)"', head
    )
    assert match, "index.html <head> is missing an apple-touch-icon link"
    href = match.group("href")
    asset = STATIC_DIR / href[len("/static/"):]
    assert href.startswith("/static/") and asset.exists(), f"apple-touch-icon href points at missing asset: {href}"

    # Standalone iOS launch (fullscreen, no Safari chrome) + custom label.
    assert 'name="apple-mobile-web-app-capable"' in head
    assert 'name="apple-mobile-web-app-title"' in head
