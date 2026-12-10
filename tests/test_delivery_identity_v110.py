"""Identity-only delivery; deliberately not native worker/transition evidence."""

from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl

from shell_version import asset_digest, assert_hashed_assets_match_disk, hashed_assets, shell_version

STATIC = Path(__file__).resolve().parents[1] / "app/static"

class References(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.refs = []
        self.feed(text)
    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if (tag, key) in (("link", "href"), ("script", "src")):
                self.refs.append(value)


def assert_content_digest_identity():
    """Every hashed asset URL names the current shell and the real bytes.

    The version and digests are derived, not written down, so this holds
    across a cache bump without a sweep through the test suite.
    """
    shell = shell_version()
    refs = References((STATIC / "index.html").read_text()).refs
    for name in ("app.js", "styles.css", "weight-explorer.js", "weight-explorer.css"):
        matches = [ref for ref in refs if urlsplit(ref).path == "/static/" + name]
        assert len(matches) == 1
        url = urlsplit(matches[0])
        assert not url.scheme and not url.netloc and not url.fragment
        digest = asset_digest(name)
        assert parse_qsl(url.query, strict_parsing=True) == [("v", str(shell)), ("sha256", digest)]
        assert matches[0] == f"/static/{name}?v={shell}&sha256={digest}"
        assert matches[0] != f"/static/{name}?v={shell}"
    # Wider than the byte ledger this replaces: nothing hashed may go stale.
    assert_hashed_assets_match_disk((STATIC / "index.html").read_text(), where="index.html")
    assert_hashed_assets_match_disk((STATIC / "service-worker.js").read_text(), where="service-worker.js")


def test_changed_assets_have_exact_content_digest_identity():
    assert_content_digest_identity()


def test_all_other_delivery_references_remain_exact():
    refs = References((STATIC / "index.html").read_text()).refs
    shell = shell_version()
    trends = asset_digest("trends-exploration.js")
    unchanged = [ref for ref in refs if urlsplit(ref).path not in ("/static/app.js", "/static/styles.css", "/static/weight-explorer.js", "/static/weight-explorer.css")]
    assert unchanged == [
        "/static/manifest.webmanifest", "/static/icon.svg", "/static/apple-touch-icon.png",
        # The shell preloads its one webfont and no longer references the barcode
        # decoder at all: scanner.js fetches that on the first scanner open.
        "/static/fonts/archivo-var-latin.woff2",
        # S51: the one blocking script (Light/Dark/System before first paint).
        f"/static/theme.js?v={shell}&sha256={asset_digest('theme.js')}",
        "/static/scanner.js",
        f"/static/label-capture.js?v={shell}", f"/static/meal-photo.js?v={shell}",
        f"/static/four-week-training-proposal.js?v={shell}", f"/static/vision-review.js?v={shell}",
        f"/static/trends-exploration.js?v={shell}&sha256={trends}",
        f"/static/shared-primitives.js?v={shell}",
    ]


def test_real_static_delivery_matches_exact_new_url_bytes():
    from fastapi.testclient import TestClient
    from app.main import app
    refs = References((STATIC / "index.html").read_text()).refs
    with TestClient(app) as client:
        for name in ("app.js", "styles.css", "weight-explorer.js", "weight-explorer.css"):
            url = next(ref for ref in refs if urlsplit(ref).path == "/static/" + name)
            expected = (STATIC / name).read_bytes()
            response = client.get(url)
            assert response.status_code == 200
            assert response.content == expected
            head = client.head(url)
            assert head.status_code == 200 and head.content == b""
            assert head.headers["content-length"] == str(len(expected))
            assert head.headers["content-type"] == response.headers["content-type"]
            etag = response.headers["etag"]
            assert client.get(url, headers={"If-None-Match": etag}).status_code == 304
            assert client.get(url, headers={"If-None-Match": '"not-current"'}).content == expected
            assert len(response.content) == len(expected)
            assert sha256(response.content).hexdigest() == dict(parse_qsl(urlsplit(url).query))["sha256"]


def test_current_worker_exact_identity_and_policy():
    """The worker we ship, not a historical one rebuilt from a byte ledger.

    Same two guarantees as before — the shell list pins exactly app.js and
    styles.css by content, and the fetch strategy falls back to the cache —
    now asserted against the current artifact, so they cannot go stale.
    """
    worker = (STATIC / "service-worker.js").read_text()
    shell = shell_version()
    for name in ("app.js", "styles.css"):
        assert f"'/static/{name}?v={shell}&sha256={asset_digest(name)}'" in worker
    assert "fetch(request).catch(() => caches.match(request))" in worker
    # Cache-first for a matching content-addressed URL, network-first for every
    # other shell URL, and exactly three assets pinned by content either way
    # (S51 adds theme.js, which blocks the first paint and so must not wait on
    # the network).
    assert "caches.match(request).then(hit => hit || fetch(request))" in worker
    assert len(hashed_assets(worker)) == 3
    assert f"'/static/theme.js?v={shell}&sha256={asset_digest('theme.js')}'" in worker
    assert f"personal-health-os-v{shell}" in worker


def test_trends_asset_separate_exact_digest_identity():
    refs = References((STATIC / "index.html").read_text()).refs
    url = f"/static/trends-exploration.js?v={shell_version()}&sha256={asset_digest('trends-exploration.js')}"
    assert refs.count(url) == 1
    assert sha256((STATIC / "trends-exploration.js").read_bytes()).hexdigest() == dict(parse_qsl(urlsplit(url).query))["sha256"]
