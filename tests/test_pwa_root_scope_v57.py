from test_delivery_identity_v110 import assert_content_digest_identity

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")
client = TestClient(app)


def test_service_worker_is_served_from_root_with_root_scope_permission():
    response = client.get("/service-worker.js")

    assert response.status_code == 200
    assert response.headers["service-worker-allowed"] == "/"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.text == (STATIC / "service-worker.js").read_text()


def test_index_registers_root_worker_with_explicit_root_scope():
    assert "navigator.serviceWorker.register('/service-worker.js', { scope: '/' })" in INDEX
    assert "navigator.serviceWorker.register('/static/service-worker.js')" not in INDEX


def test_v57_shell_cache_is_coherent_and_keeps_private_api_out():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "'/'" in SERVICE_WORKER
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER
    assert "personal-health-os-v56" not in SERVICE_WORKER
    assert "styles.css?v=56" not in INDEX
