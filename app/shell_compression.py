"""gzip the app shell and its static assets — and nothing else.

Why this exists. The Lighthouse mobile gate in `quality.yml` measures the
signed-out root, where the document itself and two render-blocking
stylesheets are the whole critical path. They were being sent uncompressed:
124 KB of HTML and 337 KB of CSS over a simulated 1.6 Mbps link. The Ledger
redesign added 76 KB to `styles.css`, which pushed the render-blocking cost
from 1.66 s to 3.61 s and First Contentful Paint past the 3,000 ms budget.
Compressing the shell takes the document to 22 KB and `styles.css` to 65 KB
on the wire, which is the honest fix: the bytes the browser must have before
it can paint anything are the bytes worth shrinking.

Why it is an allowlist rather than a denylist. A BREACH-style attack needs a
secret and an attacker-influenced string inside one compressed response. The
JSON API is where both could meet — it echoes submitted values back in
receipts and errors, and it carries the CSRF token — so it must never be
compressed. Everything on this allowlist is instead the same bytes for every
request and holds no per-session secret, so compressing it cannot leak
anything: a file under `/static/` is read straight off disk, and the root is
the static shell, which `test_root_is_static_with_or_without_an_auth_cookie`
pins as identical with and without a session cookie. Guessing at content
types would have let a future JSON route opt itself in by accident.

What compressing the root does *not* change. `Content-Length` describes the
representation that was negotiated, not the entity, so the root tests that
prove an installed shell revalidates against the same bytes
(`test_root_wildcard_validator`, `test_root_release_revalidation`,
`test_root_etag_only_rollback`) now ask for the entity itself and
additionally require the compressed representation to decode to those same
bytes under the same validators. The ETag, the `no-cache` policy, the
absence of `Last-Modified` and the bodyless 304 are all untouched: a 304 has
no body to compress, and gzip adds `Vary: Accept-Encoding` so a shared cache
keeps the two representations apart.
"""

from starlette.middleware.gzip import GZipMiddleware

# Below roughly one TCP window there is nothing to win and a header to lose.
MINIMUM_COMPRESSED_BYTES = 1024
COMPRESSED_PREFIX = "/static/"
SHELL_DOCUMENT = "/"


def is_compressible(path: str) -> bool:
    """True for the shell document and its assets, false for everything else."""
    return path == SHELL_DOCUMENT or path.startswith(COMPRESSED_PREFIX)


class ShellCompression:
    """Delegate to gzip for the shell, and pass everything else through."""

    def __init__(self, app):
        self._plain = app
        self._compressed = GZipMiddleware(app, minimum_size=MINIMUM_COMPRESSED_BYTES)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not is_compressible(scope.get("path", "")):
            await self._plain(scope, receive, send)
            return
        await self._compressed(scope, receive, send)
