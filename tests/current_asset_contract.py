"""Strict current-shell identity oracle, without importing the application."""
import hashlib
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

STATIC = Path(__file__).resolve().parents[1] / "app/static"


def current_asset_url(document, asset):
    assert asset in {"app.js", "styles.css", "weight-explorer.js", "weight-explorer.css", "trends-exploration.js", "theme.js"}
    path = "/static/" + asset
    matches = []

    class Inventory(HTMLParser):
        def handle_starttag(self, tag, attrs):
            key = "src" if asset.endswith(".js") else "href"
            expected_tag = "script" if asset.endswith(".js") else "link"
            if tag != expected_tag:
                return
            values = [v for k, v in attrs if k == key]
            if any(v and urlsplit(v).path == path for v in values):
                assert len({k for k, _ in attrs}) == len(attrs), "duplicate attributes"
                assert len(values) == 1
                matches.append(values[0])

    parser = Inventory()
    parser.feed(document)
    assert len(matches) == 1, "exactly one current asset tag required"
    url = matches[0]
    parsed = urlsplit(url)
    digest = hashlib.sha256((STATIC / asset).read_bytes()).hexdigest()
    assert not parsed.scheme and not parsed.netloc and not parsed.fragment
    assert parsed.path == path
    assert parsed.query == f"v={SHELL_VERSION}&sha256=" + digest
    assert parse_qsl(parsed.query, strict_parsing=True) == [("v", str(SHELL_VERSION)), ("sha256", digest)]
    assert url == path + f"?v={SHELL_VERSION}&sha256=" + digest
    return url
