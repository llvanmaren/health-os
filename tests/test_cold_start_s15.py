"""S15 cold-start contracts: fewer serial reads, fewer bytes, same screens.

Today used to need three serial rounds of reads before it could be revealed —
the auth probe, then the status snapshot, then the plan and the diary — and the
shell parsed a 1.1 MB barcode decoder on every cold load. These tests pin what
changed, and in particular the parts a faster load must *not* change: what the
screens show, what is cacheable, and what is never cached.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import STATIC_DIR, app
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (STATIC_DIR / "app.js").read_text()
INDEX = (STATIC_DIR / "index.html").read_text()
WORKER = (STATIC_DIR / "service-worker.js").read_text()
STYLES = (STATIC_DIR / "styles.css").read_text()
LIGHTHOUSE = (ROOT / "quality" / "lighthouserc.json").read_text()

client = TestClient(app)


def _login() -> TestClient:
    signed_in = TestClient(app)
    response = signed_in.post(
        "/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"}
    )
    assert response.status_code == 200, response.text
    return signed_in


# --------------------------------------------------------------------------
# One round trip for the day: /api/status carries the write credential
# --------------------------------------------------------------------------

def test_status_carries_the_same_csrf_token_as_the_auth_probe_and_is_never_stored():
    signed_in = _login()
    probe = signed_in.get("/api/auth/status")
    status = signed_in.get("/api/status")
    assert probe.status_code == 200 and status.status_code == 200
    # The same per-session credential, so the two reads can run in parallel and
    # whichever answers first leaves exactly one source of truth.
    assert status.json()["csrf_token"] == probe.json()["csrf_token"]
    assert status.headers["cache-control"] == "no-store, private"
    # Carrying a credential changes nothing about what the snapshot reports.
    assert set(status.json()) - {"csrf_token"} == {
        "today", "nutrition", "latest_weight", "latest_workout", "goals", "trends",
    }


def test_status_is_still_private_and_unchanged_when_logged_out():
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/auth/status").status_code == 401


def test_the_cold_start_issues_the_day_snapshot_beside_the_auth_probe():
    block = APP_JS.split("async function loadStatus({", 1)[1].split("\n    function ", 1)[0]
    # Issued before the probe is awaited, consumed after it answers.
    # S42 re-point: the probe is started, then awaited either plainly or (a
    # phone mid-workout) through its 5-second limit; the order is unchanged.
    assert block.index("prefetchDaySnapshot(statusPath);") < block.index("fetch('/api/auth/status'")
    assert block.index("fetch('/api/auth/status'") < block.index("const data = await api(statusPath);")
    assert "await probeAuthWithin(authRequest) : await authRequest;" in block
    # A logged-out cold start never renders from it, and no later caller can.
    assert block.count("releaseDaySnapshot(statusPath);") == 6
    # It is only asked for at all on a browser that has completed a sign-in, so
    # a logged-out launch still sends one request and gets one 401.
    assert "if (typeof deviceMayHaveSession !== 'function' || deviceMayHaveSession()) prefetchDaySnapshot(statusPath);" in block
    hint = APP_JS.split("// >>> SIGNED_IN_DEVICE_HINT", 1)[1].split("// <<< SIGNED_IN_DEVICE_HINT", 1)[0]
    # One boolean, no health data and no credential, cleared on every teardown.
    assert "const signedInDeviceKey = 'health-os-signed-in-device';" in hint
    assert "localStorage.setItem(signedInDeviceKey, '1')" in hint
    assert "localStorage.removeItem(signedInDeviceKey)" in hint
    code = "\n".join(line for line in hint.splitlines() if not line.strip().startswith("//"))
    assert code.count("localStorage") == 3 and "sessionStorage" not in code
    show_app = APP_JS.split("function showApp(username) {", 1)[1].split("\n    }", 1)[0]
    assert "rememberSignedInDevice(true)" in show_app
    login_teardown = APP_JS.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    assert "rememberSignedInDevice(false)" in login_teardown
    # The snapshot's own credential is installed before anything is rendered.
    assert block.index("if (data?.csrf_token) csrfToken = data.csrf_token;") < block.index("renderStatus(data);")


def test_the_shared_read_seam_is_single_flight_scoped_and_never_a_cache():
    seam = APP_JS.split("// >>> API_CLIENT", 1)[1].split("// <<< API_CLIENT", 1)[0]
    assert "const inflightReads = new Map();" in seam
    # Exactly one read model is shareable. "Ask again right now and get the
    # server's answer again" stays literally true everywhere else, including the
    # reads whose owners re-request them to observe a change they did not make.
    assert "const SHARED_READ = '/api/status';" in seam
    assert "if (!shareableRead(path)) return fetch(path, init);" in seam
    # Dropped as soon as it settles: nothing is ever answered from a stale read.
    assert "flight.then(forget, forget);" in seam
    # A write moves the epoch, so no read issued after it can join an older one.
    assert "if (method !== 'GET') { readEpoch += 1; prefetchedRead = null; return fetch(path, init); }" in seam
    assert "function readKey(path) { return `${readEpoch} ${path}`; }" in seam
    # The shared response is handed out as a clone, so one owner reading the
    # body cannot starve another.
    assert "typeof response.clone === 'function' ? response.clone() : response" in seam
    # The one injected transport for every private request stays the seam's.
    assert "fetch: (path, init) => trackedFetch(path, init)," in seam


# --------------------------------------------------------------------------
# Nutrition fetch hygiene
# --------------------------------------------------------------------------

def test_one_add_refreshes_the_day_once_and_keeps_the_diary_on_screen():
    commit = APP_JS.split("renderNutritionDiary(result.diary);", 1)[1].split("} catch (error) {", 1)[0]
    # The commit response is already authoritative, so the add path renders it
    # and then asks for exactly one refresh: loadStatus owns the paired
    # Nutrition read for the visible panel.
    assert "loadNutritionDiary()" not in commit
    assert commit.count("loadStatus().catch(() => {});") == 1
    diary = APP_JS.split("async function loadNutritionDiary() {", 1)[1].split("\n    function ", 1)[0]
    # Only a different day blanks the diary; a same-day refresh replaces it in
    # one assignment instead of flashing an empty panel.
    assert "if (typeof renderedNutritionDiaryDate === 'undefined' || renderedNutritionDiaryDate !== date) {" in diary
    guarded = diary.split("renderedNutritionDiaryDate !== date) {", 1)[1].split("}", 1)[0]
    assert "$('#nutrition-dashboard').innerHTML = '';" in guarded
    assert "$('#nutrition-diary').innerHTML = '';" in guarded
    # An auth transition always re-blanks it, whatever day it showed.
    login_teardown = APP_JS.split("function showLogin(message = '') {", 1)[1].split("\n    }", 1)[0]
    assert "renderedNutritionDiaryDate = null;" in login_teardown


# --------------------------------------------------------------------------
# Fewer bytes before the reveal
# --------------------------------------------------------------------------

def test_the_shell_preloads_its_own_font_once():
    preload = re.findall(r'<link rel="preload"[^>]*>', INDEX)
    assert len(preload) == 1, preload
    assert 'href="/static/fonts/archivo-var-latin.woff2"' in preload[0]
    assert 'as="font"' in preload[0] and 'type="font/woff2"' in preload[0]
    # A font is always fetched anonymously, so the preload must match or it is
    # fetched twice.
    assert "crossorigin" in preload[0]
    assert "url('/static/fonts/archivo-var-latin.woff2')" in STYLES
    assert client.get("/static/fonts/archivo-var-latin.woff2").status_code == 200


def test_no_shell_script_blocks_the_first_paint():
    tags = re.findall(r"<script[^>]*>", INDEX)
    assert tags
    # S51 declares exactly one exception: theme.js must apply a forced Light or
    # Dark before the body paints (the CSP forbids an inline script), so it
    # runs synchronously from <head>, after both stylesheets. It stays tiny and
    # content-addressed (cache-first in the worker), so it costs no round trip.
    blocking = [tag for tag in tags if " defer" not in tag]
    assert len(blocking) == 1 and re.fullmatch(
        rf'<script src="/static/theme\.js\?v={SHELL_VERSION}&amp;sha256=[0-9a-f]{{64}}">', blocking[0]), blocking
    head = INDEX.split("</head>", 1)[0]
    assert head.index("theme.js") > head.rindex('rel="stylesheet"')
    assert (STATIC_DIR / "theme.js").stat().st_size < 4096
    for tag in tags:
        if tag in blocking:
            continue
        assert " defer>" in tag or " defer " in tag, tag
        assert "type=" not in tag, tag
    # The decoder is not one of them any more.
    assert not any("zxing" in tag for tag in tags)


# --------------------------------------------------------------------------
# Delivery: immutable only for the exact current content-addressed URL
# --------------------------------------------------------------------------

def test_hashed_assets_are_immutable_and_everything_else_revalidates():
    for name in ("app.js", "styles.css", "weight-explorer.js", "weight-explorer.css"):
        digest = hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()
        exact = client.get(f"/static/{name}?v={SHELL_VERSION}&sha256={digest}")
        assert exact.status_code == 200
        assert exact.headers["cache-control"] == "public, max-age=31536000, immutable"
        # The bare path serves the same bytes but must be revalidated, because
        # its meaning changes with the next deployment.
        bare = client.get(f"/static/{name}")
        assert bare.status_code == 200 and bare.content == exact.content
        assert bare.headers["cache-control"] == "no-cache"
        # A stale or malformed digest is still not a URL this app serves.
        for query in (f"v={SHELL_VERSION}&sha256={'0' * 64}", f"v={SHELL_VERSION}", f"sha256={digest}"):
            assert client.get(f"/static/{name}?{query}").status_code == 404, query


def test_retained_v110_generation_and_other_static_files_revalidate():
    for name in ("app.js", "styles.css"):
        historical = client.get(f"/static/{name}?v=110")
        assert historical.status_code == 200
        assert historical.headers["cache-control"] == "no-cache"
    for path in ("/static/scanner.js", "/static/icon.svg", "/static/manifest.webmanifest",
                 "/static/fonts/archivo-var-latin.woff2", "/static/vendor/zxing/zxing-0.21.3.min.js"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache", path


def test_an_immutable_response_still_revalidates_on_demand():
    digest = hashlib.sha256((STATIC_DIR / "app.js").read_bytes()).hexdigest()
    url = f"/static/app.js?v={SHELL_VERSION}&sha256={digest}"
    first = client.get(url)
    again = client.get(url, headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["cache-control"] == "public, max-age=31536000, immutable"


# --------------------------------------------------------------------------
# Worker strategy and the recorded performance floor
# --------------------------------------------------------------------------

def test_worker_is_cache_first_only_for_matching_content_addressed_urls():
    assert "const HASHED_KEYS = new Set(APP_SHELL.filter(key => /[?&]sha256=[0-9a-f]{64}$/.test(key)));" in WORKER
    assert "event.respondWith(caches.match(request).then(hit => hit || fetch(request)));" in WORKER
    assert "event.respondWith(fetch(request).catch(() => caches.match(request)));" in WORKER
    assert "if (url.pathname.startsWith('/api/')) return;" in WORKER
    node = shutil.which("node")
    assert node
    proc = subprocess.run([node, str(ROOT / "tests/assets/cold_start_s15_worker_check.mjs")],
                          cwd=ROOT, text=True, capture_output=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "S15 worker strategy:" in proc.stdout


def test_the_browser_gate_asserts_the_measured_performance_floor():
    # Recorded, not invented: 2.7 s first contentful paint on the measured
    # "after" cold load (3.8 s before), with the category score alongside it as
    # a warning until a runner-measured number can ratchet it.
    assert '"onlyCategories": ["performance", "accessibility", "best-practices"]' in LIGHTHOUSE
    assert '"first-contentful-paint": ["error", {"maxNumericValue": 3000}]' in LIGHTHOUSE
    assert '"categories:performance": ["warn", {"minScore": 0.78}]' in LIGHTHOUSE
    workflow = (ROOT / ".github/workflows/quality.yml").read_text()
    assert "lhci autorun --config=quality/lighthouserc.json" in workflow
