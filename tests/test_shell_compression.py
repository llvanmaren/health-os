"""The shell is compressed on the wire; the private API is not.

The Lighthouse mobile gate measures the signed-out root, where the document
and two render-blocking stylesheets are the whole critical path. These tests
pin both halves of ``app/shell_compression.py``: that the bytes a browser
must have before it can paint anything are compressed, and that the JSON API
-- the one place a secret and an attacker-influenced string could share a
response -- is still sent exactly as it was.

The assertions read the *wire* bytes by driving the ASGI app directly.
httpx decodes transparently and drops Content-Length for a streamed body, so
a client-level check could not tell a compressed response from an
uncompressed one.
"""

import gzip
import re

import anyio
from fastapi.testclient import TestClient

from app.main import app, STATIC_DIR
from app.shell_compression import (
    COMPRESSED_PREFIX,
    MINIMUM_COMPRESSED_BYTES,
    SHELL_DOCUMENT,
    is_compressible,
)


def wire(path: str, *, accept_encoding: str = "gzip", extra_headers: tuple = ()) -> dict:
    """Drive the ASGI app and return the status, headers and raw body bytes."""
    url, _, query = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": url,
        "raw_path": url.encode("ascii"),
        "query_string": query.encode("ascii"),
        "root_path": "",
        "headers": [(b"host", b"testserver"), (b"accept-encoding", accept_encoding.encode("ascii"))]
        + [(key.lower().encode("ascii"), value.encode("ascii")) for key, value in extra_headers],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    captured: dict = {"body": b""}

    async def drive():
        delivered = False
        finished = anyio.Event()

        async def receive():
            # A real server hands over the body once and then leaves the call
            # pending until the client actually goes away. Reporting
            # `http.disconnect` straight after the body instead makes
            # BaseHTTPMiddleware's disconnect watcher tear the response down
            # ("No response returned."), and repeating `http.request` forever
            # makes Starlette raise "Unexpected message received".
            nonlocal delivered
            if delivered:
                await finished.wait()
                return {"type": "http.disconnect"}
            delivered = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                captured["status"] = message["status"]
                captured["headers"] = {
                    key.decode("latin-1").lower(): value.decode("latin-1")
                    for key, value in message["headers"]
                }
            elif message["type"] == "http.response.body":
                captured["body"] += message.get("body", b"")
                if not message.get("more_body", False):
                    finished.set()

        with anyio.fail_after(30):
            await app(scope, receive, send)

    anyio.run(drive, backend="asyncio")
    return captured


def shell_asset_paths() -> list[str]:
    document = TestClient(app).get("/").text
    paths = [
        ref.replace("&amp;", "&")
        for ref in re.findall(r'(?:href|src)="(/static/(?:styles\.css|app\.js|weight-explorer\.(?:css|js))[^"]*)"', document)
    ]
    assert any(path.startswith("/static/styles.css") for path in paths), paths
    return paths


def test_the_root_document_is_compressed_and_still_the_same_entity():
    """The document is the first leg of the critical path: 124 KB of HTML that
    everything else waits behind. Compressing it is safe because the root is
    the static shell -- identical with and without a session cookie, which
    test_root_is_static_with_or_without_an_auth_cookie pins -- so there is no
    secret in it for a BREACH-style oracle to extract."""
    entity = (STATIC_DIR / "index.html").read_bytes()
    plain = wire("/", accept_encoding="identity")
    compressed = wire("/", accept_encoding="gzip")
    assert plain["status"] == compressed["status"] == 200
    assert "content-encoding" not in plain["headers"]
    assert plain["body"] == entity
    assert plain["headers"]["content-length"] == str(len(entity))
    assert compressed["headers"]["content-encoding"] == "gzip"
    assert "accept-encoding" in compressed["headers"].get("vary", "").lower()
    assert gzip.decompress(compressed["body"]) == entity
    assert len(compressed["body"]) < len(entity) / 2
    # Only the entity declares a length: gzip streams the compressed body, so
    # the byte-exact delivery contract lives on the identity representation.
    assert "content-length" not in compressed["headers"]
    # The validators an installed shell revalidates with do not move.
    assert compressed["headers"]["etag"] == plain["headers"]["etag"]
    assert compressed["headers"]["cache-control"] == plain["headers"]["cache-control"] == "no-cache"
    assert "last-modified" not in compressed["headers"]


def test_every_render_blocking_shell_asset_is_compressed():
    for path in shell_asset_paths():
        plain = wire(path, accept_encoding="identity")
        compressed = wire(path, accept_encoding="gzip")
        assert plain["status"] == compressed["status"] == 200, path
        assert compressed["headers"]["content-encoding"] == "gzip", path
        assert "accept-encoding" in compressed["headers"].get("vary", "").lower(), path
        assert gzip.decompress(compressed["body"]) == plain["body"], path
        assert len(compressed["body"]) < len(plain["body"]) / 2, path
        # The year-long immutable cache the digest URL earns is unchanged.
        assert plain["headers"]["cache-control"] == compressed["headers"]["cache-control"], path


def test_the_private_api_is_never_compressed():
    """BREACH needs a secret and an attacker-influenced string in one
    compressed response. The API is where both live -- it echoes submitted
    values back in receipts and errors and it carries the CSRF token -- so it
    is excluded by path rather than by guessing at content types."""
    assert COMPRESSED_PREFIX == "/static/"
    assert SHELL_DOCUMENT == "/"
    for path in ("/api/health", "/api/auth/status", "/api/status?date=2026-11-10"):
        response = wire(path)
        assert response["status"] in (200, 401, 422), path
        assert "content-encoding" not in response["headers"], path
    # The allowlist is exactly the shell: a path that merely starts with "/"
    # or merely contains "/static/" is not on it.
    for path in ("/api/export", "/service-worker.js", "/staticky/x", "/x/static/y", ""):
        assert not is_compressible(path), path
    for path in ("/", "/static/styles.css", "/static/fonts/archivo-var-latin.woff2"):
        assert is_compressible(path), path


def test_compression_leaves_the_conditional_request_contract_alone():
    """A 304 has no body to compress and must stay a 304, so an installed
    shell still revalidates in one round trip."""
    first = wire("/")
    etag = first["headers"].get("etag")
    assert etag
    again = wire("/", extra_headers=(("if-none-match", etag),))
    assert again["status"] == 304
    assert not again["body"]
    assert "content-encoding" not in again["headers"]


def test_a_client_that_cannot_decode_gets_the_original_bytes():
    plain = wire("/static/styles.css", accept_encoding="identity")
    assert plain["status"] == 200
    assert "content-encoding" not in plain["headers"]
    assert plain["body"].startswith(b":root {")


def test_small_responses_are_left_alone():
    assert MINIMUM_COMPRESSED_BYTES >= 1024
    response = wire("/api/health")
    assert "content-encoding" not in response["headers"]
