"""Enabled-worker v93 -> v94 browser acceptance on synthetic loopback only."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import socket
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

EVIDENCE_ROOT = Path("/tmp/health-os-beta-phase1-evidence")
EVIDENCE_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
os.chmod(EVIDENCE_ROOT, 0o700)
RUN_DIR = Path(tempfile.mkdtemp(prefix="pwa-v94-", dir=EVIDENCE_ROOT))
os.chmod(RUN_DIR, 0o700)
DB_PATH = RUN_DIR / "synthetic.db"
os.environ["HEALTH_OS_DB"] = str(DB_PATH)
os.environ["HEALTH_OS_ADMIN_USERNAME"] = "owner"
os.environ["HEALTH_OS_ADMIN_PASSWORD_HASH"] = "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7"
os.environ["HEALTH_OS_COOKIE_SECURE"] = "false"

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from app.db import connect, init_db  # noqa: E402
from app.main import app as candidate_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "app/static"
OLD_COMMIT = "b81f5d1817898bbdc08c0de93f699bb80f19568c"
OLD_TREE = "a4b75a1824183455a4095fb3a0903bd9e1f87aea"
OLD_WORKER_SHA256 = "78a3a3a04f167db0d7abd61433b842d1bf2fb296ebafa8fd4c47b5f337dce1d3"


def git_bytes(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT)


def repo_path(url: str) -> str:
    if url == "/":
        return "app/static/index.html"
    return "app/static/" + url.split("?", 1)[0].removeprefix("/static/")


def request_key(scope) -> str:
    query = scope.get("query_string", b"").decode()
    return scope["path"] + (f"?{query}" if query else "")


assert git_bytes("rev-parse", f"{OLD_COMMIT}^{{tree}}").decode().strip() == OLD_TREE
OLD_WORKER = git_bytes("show", f"{OLD_COMMIT}:app/static/service-worker.js")
assert hashlib.sha256(OLD_WORKER).hexdigest() == OLD_WORKER_SHA256
OLD_SHELL_PATHS = re.findall(rb"^  '([^']+)',?$", OLD_WORKER, re.MULTILINE)
OLD_SHELL_PATHS = [path.decode() for path in OLD_SHELL_PATHS]
OLD_SHELL_BYTES = {
    url: git_bytes("show", f"{OLD_COMMIT}:{repo_path(url)}") for url in OLD_SHELL_PATHS
}
OLD_SHELL_HASHES = {
    url: hashlib.sha256(body).hexdigest() for url, body in OLD_SHELL_BYTES.items()
}
CANDIDATE_WORKER = (STATIC / "service-worker.js").read_bytes()
CANDIDATE_INDEX = (STATIC / "index.html").read_bytes()
SHELL_PATHS = [
    "/", "/static/styles.css?v=94", "/static/label-capture.js?v=94",
    "/static/meal-photo.js?v=94", "/static/four-week-training-proposal.js?v=94",
    "/static/vision-review.js?v=94", "/static/shared-primitives.js?v=94",
    "/static/app.js?v=94", "/static/manifest.webmanifest", "/static/icon.svg",
    "/static/scanner.js", "/static/vendor/zxing/zxing-0.21.3.min.js",
]
CANDIDATE_SHELL_BYTES = {
    url: CANDIDATE_INDEX if url == "/" else (ROOT / repo_path(url)).read_bytes()
    for url in SHELL_PATHS
}
MODE = {"value": "old"}


def response(status: int, body: bytes, content_type: str, extra=None):
    headers = [(b"content-type", content_type.encode()), (b"cache-control", b"no-store")]
    headers.extend(extra or [])
    return status, headers, body


async def switching_app(scope, receive, send):
    if scope["type"] != "http":
        return await candidate_app(scope, receive, send)
    path = scope["path"]
    key = request_key(scope)
    mode = MODE["value"]
    selected = None
    if path == "/bootstrap":
        selected = response(200, b"""<!doctype html><meta charset=utf-8><title>PWA fixture bootstrap</title>
<script>navigator.serviceWorker.register('/service-worker.js', {scope: '/'});</script>""", "text/html; charset=utf-8")
    elif path == "/service-worker.js":
        worker = OLD_WORKER if mode == "old" else CANDIDATE_WORKER
        selected = response(200, worker, "application/javascript")
    elif mode == "old" and key in OLD_SHELL_BYTES:
        body = OLD_SHELL_BYTES[key]
        selected = response(200, body, mimetypes.guess_type(repo_path(key))[0] or "application/octet-stream")
    elif mode != "old" and key in CANDIDATE_SHELL_BYTES:
        if mode == "candidate-fail" and key == "/static/app.js?v=94":
            selected = response(503, b"interrupted candidate asset", "text/plain")
        else:
            body = CANDIDATE_SHELL_BYTES[key]
            selected = response(200, body, mimetypes.guess_type(repo_path(key))[0] or "application/octet-stream")
    if selected:
        status, headers, body = selected
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
        return
    await candidate_app(scope, receive, send)


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def cache_snapshot(page):
    return page.evaluate("""async () => {
      const out = {};
      for (const key of await caches.keys()) {
        const cache = await caches.open(key);
        out[key] = (await cache.keys()).map(request => new URL(request.url).pathname + new URL(request.url).search).sort();
      }
      return out;
    }""")


def wait_for_cache(page, version: str, expected: int, *, old_version: str | None = None, timeout: float = 15) -> dict:
    deadline = time.time() + timeout
    snapshot = {}
    while time.time() < deadline:
        snapshot = cache_snapshot(page)
        if len(snapshot.get(version, [])) == expected and (old_version is None or old_version not in snapshot):
            return snapshot
        page.wait_for_timeout(50)
    raise AssertionError(f"cache {version} did not become coherent: {snapshot}")


def shell_hashes(page, cache_name: str, paths: list[str]):
    return page.evaluate("""async ({cacheName, paths}) => {
      const bytesToHex = bytes => [...new Uint8Array(bytes)].map(value => value.toString(16).padStart(2, '0')).join('');
      const cache = await caches.open(cacheName);
      const out = {};
      for (const path of paths) {
        const response = await cache.match(path);
        out[path] = response ? bytesToHex(await crypto.subtle.digest('SHA-256', await response.arrayBuffer())) : null;
      }
      return out;
    }""", {"cacheName": cache_name, "paths": paths})


def expected_hashes():
    return {
        url: hashlib.sha256(body).hexdigest()
        for url, body in CANDIDATE_SHELL_BYTES.items()
    }


def row_count(table: str) -> int:
    with connect() as conn:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def main() -> None:
    candidate_head = git_bytes("rev-parse", "HEAD").decode().strip()
    initial_status = git_bytes("status", "--porcelain")
    allow_dirty = os.environ.get("PWA_ALLOW_DIRTY") == "1"
    if not allow_dirty:
        assert not initial_status, "exact-head PWA acceptance requires a clean worktree"
    init_db()
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(switching_app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started
    origin = f"http://127.0.0.1:{port}"
    report: dict[str, object] = {
        "origin": "synthetic-loopback",
        "run_dir_mode": oct(stat.S_IMODE(RUN_DIR.stat().st_mode)),
        "candidate_head": candidate_head,
        "candidate_started_clean": not initial_status,
        "old_commit": OLD_COMMIT,
        "old_tree": OLD_TREE,
        "old_worker_sha256": OLD_WORKER_SHA256,
        "old_shell_sha256": OLD_SHELL_HASHES,
        "candidate_shell_sha256": expected_hashes(),
    }
    try:
        with sync_playwright() as api:
            context = api.chromium.launch_persistent_context(str(RUN_DIR / "profile"), headless=True)
            page = context.pages[0]
            page.goto(origin + "/bootstrap", wait_until="load")
            page.wait_for_function("navigator.serviceWorker.controller && navigator.serviceWorker.controller.scriptURL.endsWith('/service-worker.js')")
            old_cache = cache_snapshot(page)
            assert set(old_cache) == {"personal-health-os-v93"}
            assert old_cache["personal-health-os-v93"] == sorted(OLD_SHELL_PATHS)
            old_cache_hashes = shell_hashes(page, "personal-health-os-v93", OLD_SHELL_PATHS)
            assert old_cache_hashes == OLD_SHELL_HASHES, (old_cache_hashes, OLD_SHELL_HASHES)

            MODE["value"] = "candidate"
            candidate_statuses = {
                path: context.request.get(origin + path).status for path in SHELL_PATHS
            }
            assert set(candidate_statuses.values()) == {200}, candidate_statuses
            page.evaluate("navigator.serviceWorker.getRegistration().then(registration => registration.update())")
            online_cache = wait_for_cache(
                page, "personal-health-os-v94", len(SHELL_PATHS),
                old_version="personal-health-os-v93",
            )
            assert set(online_cache) == {"personal-health-os-v94"}, online_cache
            assert online_cache["personal-health-os-v94"] == sorted(SHELL_PATHS)
            actual_hashes = shell_hashes(page, "personal-health-os-v94", SHELL_PATHS)
            assert actual_hashes == expected_hashes(), (actual_hashes, expected_hashes())

            context.set_offline(True)
            offline = context.new_page()
            offline.goto(origin + "/", wait_until="domcontentloaded")
            stylesheet = offline.locator("link[rel=stylesheet]").get_attribute("href")
            assert stylesheet and "?v=94" in stylesheet
            versions = offline.locator("script[src*='?v=']").evaluate_all("nodes => nodes.map(node => node.src)")
            assert versions and all("?v=94" in url for url in versions)
            assert cache_snapshot(offline) == online_cache
            assert not any(re.search(r"api|private|operation|credential|health", key, re.I) for key in online_cache["personal-health-os-v94"])

            before = row_count("body_metrics")
            offline.evaluate("fetch('/api/body-metrics', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'}).catch(() => null)")
            context.set_offline(False)
            page.wait_for_timeout(300)
            assert row_count("body_metrics") == before, "reconnect initiated a mutation"

            login = context.request.post(origin + "/api/auth/login", data={"username": "owner", "password": "correct horse battery staple"})
            assert login.status == 200
            csrf = login.json()["csrf_token"]
            headers = {"X-CSRF-Token": csrf, "Content-Type": "application/json"}
            unsafe = [
                ("/api/body-metrics", {"date": "2026-09-12", "weight_kg": 82}),
                ("/api/meal-templates/1/apply", {"target_meal": "Lunch", "target_date": "2026-09-12"}),
                ("/api/recipes/1/log", {"meal": "Lunch", "portions": 1, "target_date": "2026-09-12"}),
            ]
            unsafe_statuses = [context.request.post(origin + path, data=body, headers=headers).status for path, body in unsafe]
            assert unsafe_statuses == [428, 428, 428], unsafe_statuses
            assert row_count("body_metrics") == before

            expired = context.request.get(origin + "/api/auth/status")
            assert "no-store" in expired.headers.get("cache-control", "") and "private" in expired.headers.get("cache-control", "")
            explicit = context.request.post(origin + "/api/body-metrics", data={
                "date": "2026-09-12", "weight_kg": 82, "idempotency_key": "pwa-explicit-body-01"
            }, headers=headers)
            assert explicit.status == 200
            assert row_count("body_metrics") == before + 1

            safety = context.new_page()
            safety.goto(origin + "/", wait_until="domcontentloaded")
            safety.wait_for_function("document.body.classList.contains('signed-in')")
            safety.bring_to_front()
            blocker_result = safety.evaluate("""() => {
              document.body.classList.add('signed-in');
              document.querySelector('#food-review-modal').classList.remove('hidden');
              const focusTarget = document.createElement('button');
              focusTarget.id = 'pwa-focus-sentinel';
              focusTarget.textContent = 'Synthetic focus sentinel';
              document.body.append(focusTarget);
              focusTarget.focus();
              workoutActive = true; readinessDirty = true; coachingProfileDirty = true;
              bodyMetricOperation = {state: 'submitting'};
              savedMealOperation = {state: 'submitted'};
              recipeLogOperation = {state: 'uncertain'};
              dirtyForms.note('body-form');
              window.__pwaSafetyMarker = 'alive';
              const beforeFocus = document.activeElement.id;
              const blockers = collectUpdateBlockers();
              const decision = handleServiceWorkerUpdate();
              return {blockers, decision, beforeFocus, afterFocus: document.activeElement.id,
                bannerVisible: !document.querySelector('#update-ready').classList.contains('hidden')};
            }""")
            required = {"session:signed-in", "dialog:food-review", "workout:active", "form:readiness",
                        "form:coaching-profile", "operation:body-submitting", "operation:saved-meal-submitted",
                        "operation:recipe-log-uncertain", "form:body-form"}
            assert required.issubset(set(blocker_result["blockers"])), blocker_result
            assert (
                blocker_result["decision"] == "defer"
                and blocker_result["beforeFocus"] == blocker_result["afterFocus"] == "pwa-focus-sentinel"
            ), blocker_result
            assert blocker_result["bannerVisible"]
            safety.wait_for_timeout(150)
            assert safety.evaluate("window.__pwaSafetyMarker") == "alive"

            # A separately installed v93 context proves an interrupted v94 install
            # neither takes control nor evicts the usable old cache.
            context.close()
            MODE["value"] = "old"
            interrupted_ctx = api.chromium.launch_persistent_context(str(RUN_DIR / "interrupted-profile"), headless=True)
            interrupted_page = interrupted_ctx.pages[0]
            interrupted_page.goto(origin + "/bootstrap", wait_until="load")
            interrupted_page.wait_for_function("navigator.serviceWorker.controller")
            MODE["value"] = "candidate-fail"
            interrupted_page.evaluate("navigator.serviceWorker.getRegistration().then(registration => registration.update())")
            interrupted_page.wait_for_timeout(1000)
            interrupted_snapshot = cache_snapshot(interrupted_page)
            assert "personal-health-os-v93" in interrupted_snapshot
            interrupted_old_hashes = shell_hashes(
                interrupted_page, "personal-health-os-v93", OLD_SHELL_PATHS
            )
            assert interrupted_old_hashes == OLD_SHELL_HASHES
            assert interrupted_page.evaluate("navigator.serviceWorker.controller !== null")
            MODE["value"] = "candidate"
            # Restore the interrupted asset; retrying the unchanged candidate must
            # recover without weakening or renumbering the shipped worker bytes.
            interrupted_page.evaluate("navigator.serviceWorker.getRegistration().then(registration => registration.update())")
            recovered = wait_for_cache(
                interrupted_page, "personal-health-os-v94", len(SHELL_PATHS),
                old_version="personal-health-os-v93",
            )
            assert set(recovered) == {"personal-health-os-v94"}
            assert shell_hashes(interrupted_page, "personal-health-os-v94", SHELL_PATHS) == expected_hashes()
            interrupted_ctx.close()

            report.update({"old_cache": old_cache, "old_cache_sha256": old_cache_hashes,
                           "candidate_cache": online_cache,
                           "unsafe_statuses": unsafe_statuses, "blockers": blocker_result["blockers"],
                           "interrupted_cache": interrupted_snapshot,
                           "interrupted_old_cache_sha256": interrupted_old_hashes,
                           "recovered_cache": recovered})
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    final_head = git_bytes("rev-parse", "HEAD").decode().strip()
    final_status = git_bytes("status", "--porcelain")
    assert final_head == candidate_head, "candidate HEAD changed during PWA acceptance"
    if not allow_dirty:
        assert not final_status, "candidate worktree changed during exact-head PWA acceptance"
    report["candidate_finished_clean"] = not final_status
    artifact = RUN_DIR / "result.json"
    artifact.write_text(json.dumps(report, indent=2, sort_keys=True))
    os.chmod(artifact, 0o600)
    print(f"phase1 v94 PWA browser checks passed; evidence: {artifact}")


if __name__ == "__main__":
    main()
