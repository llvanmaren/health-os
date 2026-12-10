"""Regression tests for the locally vendored, CSP-safe barcode scanner.

These lock in the security-sensitive invariants of the live camera scanner:

* the ZXing-JS decoder is vendored, pinned, and byte-identical (no CDN, no
  runtime third-party fetch),
* the vendored bundle is Content-Security-Policy compatible (pure JS: no
  ``eval``/``Function``/``Worker``/``WebAssembly``/``blob:``) and the app CSP is
  not relaxed to accommodate it,
* the camera lifecycle is wired for guaranteed ``MediaStream`` cleanup and
  graceful degradation, with manual barcode entry always available,
* the service-worker shell caches the local scanner assets but never ``/api/``,
* the shipped bundle actually decodes the EAN/UPC formats we depend on.
"""

from test_delivery_identity_v110 import assert_content_digest_identity
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEST_DB.close()
os.environ.setdefault("HEALTH_OS_DB", TEST_DB.name)
os.environ.setdefault("HEALTH_OS_ADMIN_USERNAME", "owner")
os.environ.setdefault(
    "HEALTH_OS_ADMIN_PASSWORD_HASH",
    "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7",
)
os.environ.setdefault("HEALTH_OS_COOKIE_SECURE", "false")

from fastapi.testclient import TestClient

from app.main import app
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

client = TestClient(app)

STATIC_DIR = Path(__file__).resolve().parent.parent / "app" / "static"
VENDOR_DIR = STATIC_DIR / "vendor" / "zxing"
VENDOR_JS = VENDOR_DIR / "zxing-0.21.3.min.js"
VENDOR_URL = "/static/vendor/zxing/zxing-0.21.3.min.js"
SCANNER_JS = STATIC_DIR / "scanner.js"
SERVICE_WORKER = STATIC_DIR / "service-worker.js"
INDEX_HTML = STATIC_DIR / "index.html"

# Pinned artifact identity (see app/static/vendor/zxing/README.md).
PINNED_SHA256_HEX = "d7cc8f69dd70bdcf3ac00c9ae572bf2acb9f4132ba379c72df842e4db918652d"
PINNED_SRI_SHA256 = "sha256-18yPad1wvc86wAya5XK/KsufQTK6N5xy34QuTbkYZS0="

# Runtime-served assets that must never reference a third-party host.
CDN_HOSTS = ("unpkg.com", "jsdelivr.net", "cdnjs", "cloudflare", "googleapis", "://cdn")

DECODE_HARNESS = Path(__file__).resolve().parent / "assets" / "zxing_decode_check.mjs"


def read(path: Path) -> str:
    raw = path.read_bytes()
    return raw.decode("utf-8")


# --------------------------------------------------------------------------
# Vendored, pinned, no-CDN decoder asset
# --------------------------------------------------------------------------

def test_vendored_bundle_present_and_pinned():
    assert VENDOR_JS.exists(), "vendored ZXing bundle is missing"
    digest = hashlib.sha256(VENDOR_JS.read_bytes()).hexdigest()
    assert digest == PINNED_SHA256_HEX, "vendored ZXing bundle drifted from the pinned artifact"


def test_vendored_bundle_documented():
    assert (VENDOR_DIR / "LICENSE").exists(), "upstream LICENSE must be retained"
    readme = read(VENDOR_DIR / "README.md")
    assert "0.21.3" in readme
    assert PINNED_SHA256_HEX in readme
    assert "@zxing/library" in readme


def test_vendored_bundle_served_as_javascript():
    resp = client.get(VENDOR_URL)
    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"].lower()


def test_vendored_bundle_is_csp_safe():
    """Pure JS only: nothing that needs unsafe-eval / wasm-unsafe-eval / worker blob."""
    src = read(VENDOR_JS)
    for forbidden in ("eval(", "new Function", "Function(", "Worker(", "importScripts", "WebAssembly", "blob:"):
        assert forbidden not in src, f"vendored bundle contains CSP-hostile construct: {forbidden}"


# --------------------------------------------------------------------------
# scanner.js — camera lifecycle wiring, formats, no CDN
# --------------------------------------------------------------------------

def test_scanner_module_served():
    resp = client.get("/static/scanner.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"].lower()


def test_scanner_uses_vendored_zxing_engine_not_experimental_only():
    src = read(SCANNER_JS)
    # Live decoding runs through the vendored ZXing engine, so iPhone Safari
    # (which lacks BarcodeDetector) is a first-class supported path.
    assert "MultiFormatReader" in src
    assert "HybridBinarizer" in src


def test_scanner_camera_lifecycle_wiring():
    src = read(SCANNER_JS)
    # Environment-facing camera via getUserMedia.
    assert "getUserMedia" in src
    assert "facingMode" in src and "environment" in src
    # Guaranteed MediaStream track cleanup.
    assert "getTracks" in src and ".stop()" in src
    # Cleanup on tab/background changes.
    assert "visibilitychange" in src
    assert "pagehide" in src


def test_scanner_supports_target_formats():
    src = read(SCANNER_JS)
    for fmt in ("EAN_13", "EAN_8", "UPC_A", "UPC_E"):
        assert fmt in src, f"scanner does not enable format {fmt}"


def test_scanner_throttles_and_dedupes():
    src = read(SCANNER_JS)
    lowered = src.lower()
    # Throttled decoding (a decode interval / scheduling delay).
    assert "settimeout" in lowered or "interval" in lowered
    # Duplicate-scan suppression (require a repeated read before accepting).
    assert "duplicate" in lowered or "lastcode" in lowered or "consecutive" in lowered


def test_scanner_has_no_cdn_reference():
    src = read(SCANNER_JS).lower()
    for host in CDN_HOSTS:
        assert host not in src, f"scanner.js references a CDN host: {host}"


# --------------------------------------------------------------------------
# index.html wiring — pinned local scripts, SRI, manual fallback preserved
# --------------------------------------------------------------------------

def test_shell_defers_the_decoder_to_the_first_scanner_open():
    """The shell loads scanner.js; scanner.js loads the pinned decoder, once."""
    html = read(INDEX_HTML)
    src = read(SCANNER_JS)
    assert "/static/scanner.js" in html, "index.html must load the local scanner module"
    # The decoder is ~1.1 MB that only a scanning session needs, so no cold load
    # pays for it. Nothing in the shell may reference it any more.
    assert VENDOR_URL not in html, "index.html must not load the ZXing bundle eagerly"
    assert PINNED_SRI_SHA256 not in html
    # The same pinned file and the same Subresource Integrity digest, now applied
    # by the one lazy loader in scanner.js.
    assert VENDOR_URL in src, "scanner.js must load the vendored ZXing bundle"
    assert PINNED_SRI_SHA256 in src, "scanner.js must pin the ZXing bundle with SRI"
    assert src.count("DECODER_SRC") >= 2 and src.count("script.integrity = DECODER_INTEGRITY") == 1
    assert "document.head.appendChild(script)" in src
    # One load per session at most, and a failed load degrades to manual entry
    # rather than leaving a Start camera control that cannot work.
    assert "if (decoderLoad) return decoderLoad;" in src
    assert "decoderUnavailable = true" in src
    assert "hasCamera() && (hasDecoder() || !decoderUnavailable)" in src
    # The camera is never opened before the decoder is actually present.
    assert src.index("return loadDecoder().then") < src.index("getUserMedia(constraints)")


def test_index_delegates_to_scanner_module():
    app_script = read(STATIC_DIR / "app.js")
    assert "HealthOSScanner" in app_script


def test_index_manual_barcode_fallback_always_present():
    html = read(INDEX_HTML)
    # Manual entry form + input must remain regardless of camera support.
    assert 'id="barcode-manual-form"' in html
    assert 'id="barcode-input"' in html


def test_runtime_assets_have_no_cdn_reference():
    for path in (INDEX_HTML, SCANNER_JS, SERVICE_WORKER):
        text = read(path).lower()
        for host in CDN_HOSTS:
            assert host not in text, f"{path.name} references a CDN host: {host}"


# --------------------------------------------------------------------------
# Service worker — caches local scanner assets, never /api/
# --------------------------------------------------------------------------

def test_service_worker_cache_bumped_and_includes_scanner_assets():
    sw = read(SERVICE_WORKER)
    assert f"personal-health-os-v{SHELL_VERSION}" in sw, "service-worker cache version must match v71"
    assert "/static/scanner.js" in sw
    assert VENDOR_URL in sw


def test_stylesheet_uses_cache_busted_url_matching_service_worker():
    html = read(INDEX_HTML)
    sw = read(SERVICE_WORKER)
    assert_content_digest_identity()
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in sw


def test_service_worker_never_caches_api():
    sw = read(SERVICE_WORKER)
    assert "/api/" in sw and "startsWith('/api/')" in sw, "service-worker must bypass /api/ responses"


# --------------------------------------------------------------------------
# CSP is compatible AND not relaxed to accommodate the scanner
# --------------------------------------------------------------------------

def test_csp_not_relaxed_for_scanner():
    csp = client.get("/").headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src ", 1)[1].split(";", 1)[0]
    assert "unsafe-eval" not in csp, "CSP must not add unsafe-eval for the scanner"
    assert "wasm-unsafe-eval" not in csp, "CSP must not add wasm-unsafe-eval for the scanner"


# --------------------------------------------------------------------------
# Auth is preserved on the lookup path the scanner drives
# --------------------------------------------------------------------------

def test_barcode_lookup_requires_auth():
    fresh = TestClient(app)
    resp = fresh.get("/api/foods/barcode/3017620422003")
    assert resp.status_code == 401


# --------------------------------------------------------------------------
# The shipped bundle actually decodes the formats we depend on
# --------------------------------------------------------------------------

def test_vendored_bundle_decodes_target_formats():
    node = shutil.which("node")
    if not node:  # pragma: no cover - environment without node
        import pytest

        pytest.skip("node runtime not available for decode assertion")
    proc = subprocess.run(
        [node, str(DECODE_HARNESS), str(VENDOR_JS)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"decode harness failed to load bundle: {proc.stderr}"
    results = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert results, f"no decode results produced: {proc.stdout!r} {proc.stderr!r}"
    by_input = {r["input"]: r for r in results}
    # EAN-13 round-trips (BarcodeFormat.EAN_13 == 7).
    for code in ("3017620422003", "5449000000996", "4006381333931"):
        assert by_input[code]["ok"], f"EAN-13 {code} failed: {by_input[code]}"
        assert by_input[code]["format"] == 7
    # EAN-8 round-trip (BarcodeFormat.EAN_8 == 6).
    assert by_input["96385074"]["ok"], f"EAN-8 failed: {by_input['96385074']}"
    assert by_input["96385074"]["format"] == 6
