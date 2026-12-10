"""Root wildcard is an existence validator, not a literal entity tag."""
import hashlib

from datetime import timedelta
from email.utils import format_datetime, formatdate, parsedate_to_datetime

import pytest
from fastapi.testclient import TestClient

from app.main import STATIC_DIR, app

QUERIES = ["", "?release=arbitrary", "?release=" + hashlib.sha256((STATIC_DIR / "index.html").read_bytes()).hexdigest()]

# The root is gzip-encoded when the client offers it (app/shell_compression.py),
# so a response's Content-Length is the length of whichever representation was
# negotiated. This matrix is about validators, statuses and body size, so it
# asks for the entity itself; every row then checks that the compressed
# representation answers with the same status, the same validators and the
# same bytes once decoded, which is a stronger contract than the single
# representation this matrix used to see.
IDENTITY = {"Accept-Encoding": "identity"}
GZIP = {"Accept-Encoding": "gzip"}


@pytest.mark.parametrize("query", QUERIES)
@pytest.mark.parametrize("wildcard", ["*", " \t*\t "])
def test_existing_root_wildcard_returns_bodyless_304(query, wildcard):
    client = TestClient(app)
    original = client.get("/" + query)
    response = client.get("/" + query, headers={"If-None-Match": wildcard})
    assert response.status_code == 304
    assert response.content == b""
    for name in ("etag", "cache-control"):
        assert response.headers[name] == original.headers[name]
    assert response.headers["cache-control"] == "no-cache"
    assert "content-length" not in response.headers


# Statuses explicitly preserve this release's supported-method contract.
CASES = {
    "none": ({}, 200),
    "strong": ({"If-None-Match": "{etag}"}, 304),
    "weak": ({"If-None-Match": "W/{etag}"}, 304),
    "list-first": ({"If-None-Match": '{etag}, "other"'}, 304),
    "list-last-weak": ({"If-None-Match": '"other", W/{etag}'}, 304),
    "list-ows": ({"If-None-Match": ' \t"other" , \t{etag}\t '}, 304),
    "mismatch": ({"If-None-Match": '"other"'}, 200),
    "mismatch-list": ({"If-None-Match": '"other", W/"different"'}, 200),
    "quoted-star-is-tag": ({"If-None-Match": '"*"'}, 200),
    "wildcard": ({"If-None-Match": "*"}, 304),
    "wildcard-ows": ({"If-None-Match": " \t*\t "}, 304),
    "date-exact": ({"If-Modified-Since": "{date}"}, 200),
    "date-future": ({"If-Modified-Since": "{future}"}, 200),
    "date-past": ({"If-Modified-Since": "{past}"}, 200),
    "date-invalid": ({"If-Modified-Since": "not a date"}, 200),
    "etag-mismatch-over-date": ({"If-None-Match": '"other"', "If-Modified-Since": "{date}"}, 200),
    "etag-match-over-past": ({"If-None-Match": "{etag}", "If-Modified-Since": "{past}"}, 304),
    "etag-match-over-invalid": ({"If-None-Match": "W/{etag}", "If-Modified-Since": "invalid"}, 304),
    "wildcard-over-past": ({"If-None-Match": "*", "If-Modified-Since": "{past}"}, 304),
    "wildcard-over-invalid": ({"If-None-Match": "*", "If-Modified-Since": "invalid"}, 304),
    "mismatch-over-future": ({"If-None-Match": '"other"', "If-Modified-Since": "{future}"}, 200),
    # Malformed input compatibility, not a claim of valid HTTP semantics.
    "malformed-star-list": ({"If-None-Match": '*, "other"'}, 200),
    "malformed-weak-star": ({"If-None-Match": "W/*"}, 200),
    "malformed-empty-with-date": ({"If-None-Match": "", "If-Modified-Since": "{date}"}, 200),
}


@pytest.mark.parametrize("query", QUERIES)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("case", CASES)
def test_root_conditional_matrix(query, method, case):
    client = TestClient(app)
    original = client.get("/" + query, headers=IDENTITY)
    # Intentionally no root Last-Modified: exercise dates from the file stat.
    date = parsedate_to_datetime(formatdate((STATIC_DIR / "index.html").stat().st_mtime, usegmt=True))
    values = {
        "etag": original.headers["etag"],
        "date": format_datetime(date, usegmt=True),
        "past": format_datetime(date - timedelta(seconds=1), usegmt=True),
        "future": format_datetime(date + timedelta(days=1), usegmt=True),
    }
    template, expected = CASES[case]
    headers = {key: value.format(**values) for key, value in template.items()}
    response = client.request(method, "/" + query, headers={**IDENTITY, **headers})
    # S27: HEAD is answered by the same handler as GET, so every row of this
    # matrix holds for both methods. A HEAD differs only in carrying no body
    # (code review #10 residue; it used to be 405 with an Allow: GET).
    assert response.status_code == expected
    assert "last-modified" not in response.headers
    for name in ("etag", "cache-control"):
        assert response.headers[name] == original.headers[name]
    assert response.headers["cache-control"] == "no-cache"
    assert "allow" not in response.headers
    if expected == 304:
        assert response.content == b""
        assert "content-length" not in response.headers
    elif method == "HEAD":
        assert response.content == b""
        assert response.headers["content-length"] == str(len(original.content))
    else:
        assert response.content == original.content == (STATIC_DIR / "index.html").read_bytes()
        assert response.headers["content-length"] == str(len(response.content))
    negotiated = client.request(method, "/" + query, headers={**GZIP, **headers})
    assert negotiated.status_code == expected
    assert negotiated.content == response.content
    assert "last-modified" not in negotiated.headers
    for name in ("etag", "cache-control"):
        assert negotiated.headers[name] == original.headers[name]
    if expected == 200 and method == "GET":
        # A compressed entity still has to decode to the entity. gzip streams
        # it, so this representation declares no length at all -- which is
        # exactly why the byte-exact assertions above ask for the entity.
        assert negotiated.headers["content-encoding"] == "gzip"
        assert "accept-encoding" in negotiated.headers["vary"].lower()
        assert "content-length" not in negotiated.headers
    else:
        # Neither a 304 nor a HEAD has a body to encode.
        assert "content-encoding" not in negotiated.headers


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("path", ["/missing-root", "/missing-root?release=arbitrary", "/static/nonexistent.html"])
@pytest.mark.parametrize("headers", [{}, {"If-None-Match": "*"}, {"If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}])
def test_missing_routes_do_not_become_not_modified(method, path, headers):
    response = TestClient(app).request(method, path, headers=headers)
    assert response.status_code == 404
    if method == "HEAD":
        assert response.content == b""


def test_current_worker_exact_bytes_and_root_policy():
    response = TestClient(app).get("/service-worker.js", headers={"If-None-Match": "*"})
    assert response.status_code == 200
    assert response.content == (STATIC_DIR / "service-worker.js").read_bytes()
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["service-worker-allowed"] == "/"
