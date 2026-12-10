from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from current_asset_contract import current_asset_url

from fastapi.testclient import TestClient

from app.main import app
from shell_version import shell_version

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")
SHELL_VERSION = shell_version()


class _ScriptInventory(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.scripts.append(dict(attrs))


def _scripts() -> list[dict[str, str | None]]:
    parser = _ScriptInventory()
    parser.feed(INDEX)
    return parser.scripts


def test_application_script_remains_externalized_after_reviewed_changes() -> None:
    app_script = STATIC / "app.js"
    assert app_script.is_file(), "Task 6 must externalize the application script"
    source = app_script.read_text(encoding="utf-8")
    assert source.lstrip().startswith("let csrfToken = null;")
    assert "function switchTab(targetId)" in source
    assert len(source) > 300_000
    assert all(script.get("src") for script in _scripts()), "executable inline scripts must be removed"


def test_application_script_load_order_and_classic_defer_contract() -> None:
    scripts = _scripts()
    sources = [script.get("src") for script in scripts]
    trends_loader = _scripts()[-3]
    assert "defer" in trends_loader and trends_loader.get("type") != "module"
    # The decoder is no longer a shell script: scanner.js fetches it, SRI pin
    # and all, on the first scanner open.
    assert not any("zxing" in (source or "") for source in sources)
    assert sources == [
        # S51: theme.js runs from <head> before the body (see test_cold_start_s15).
        current_asset_url(INDEX, "theme.js"),
        "/static/scanner.js",
        f"/static/label-capture.js?v={SHELL_VERSION}",
        f"/static/meal-photo.js?v={SHELL_VERSION}",
        f"/static/four-week-training-proposal.js?v={SHELL_VERSION}",
        f"/static/vision-review.js?v={SHELL_VERSION}",
        current_asset_url(INDEX, "weight-explorer.js"),
        current_asset_url(INDEX, "trends-exploration.js"),
        f"/static/shared-primitives.js?v={SHELL_VERSION}",
        current_asset_url(INDEX, "app.js"),
    ]
    # Every shell script but S51's theme.js is a classic deferred script, so
    # document order is execution order and nothing else blocks the first paint.
    assert all(("defer" in script or script.get("src") == sources[0]) and script.get("type") != "module" for script in scripts)
    primitives_loader, app_loader = scripts[-2:]
    assert "defer" in primitives_loader
    assert primitives_loader.get("type") != "module"
    assert "defer" in app_loader
    assert app_loader.get("type") != "module"
    assert not re.search(r"\son[a-z]+\s*=", INDEX, flags=re.IGNORECASE)


def test_v78_shell_precaches_external_application_script() -> None:
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in WORKER
    assert f"'/static/app.js?v={SHELL_VERSION}&sha256=fdf9223d6e5432d53adf00ea200477fe02f5b8a4e1757842f61125c27cb40c59'" in WORKER
    assert current_asset_url(INDEX, "styles.css")
    versions = set(re.findall(r"personal-health-os-v(\d+)", WORKER))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", WORKER))
    versions |= set(re.findall(r"\.(?:css|js)\?v=(\d+)", INDEX))
    assert versions == {str(SHELL_VERSION)}, versions


def test_csp_allows_external_scripts_without_inline_execution() -> None:
    with TestClient(app) as client:
        csp = client.get("/").headers["content-security-policy"]
        app_response = client.get(current_asset_url(INDEX, "app.js"))
        historical = client.get("/static/app.js?v=110")

    script_policy = csp.split("script-src ", 1)[1].split(";", 1)[0]
    assert script_policy.split() == ["'self'"]
    assert app_response.status_code == 200
    assert app_response.headers["content-type"].startswith(("text/javascript", "application/javascript"))
    assert app_response.content == (STATIC / "app.js").read_bytes()
    assert historical.status_code == 200
    assert historical.content == (STATIC.parent / "legacy_static/v110/app.js").read_bytes()
