"""Every vision failure is private and says nothing (issue #143).

A photo of a nutrition label or a plate is health data. An error response about
one must therefore be as private as a success: never cacheable, and never
carrying the image, the prompt, the credential, the provider's body, or a Python
traceback.
"""
import asyncio
import base64
import json
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient
from vision_fixtures import header_only_jpeg, label_envelope, real_jpeg

from app import openai_vision
from app.db import connect, init_db
from app.main import app

client = TestClient(app)
raw_client = TestClient(app, raise_server_exceptions=False)

LABEL_PATH = "/api/nutrition-label/analyze"
PLATE_PATH = "/api/nutrition/meal-photo/analyze"

CREDENTIAL = "sk-synthetic-not-a-real-key"

# Anything that must never appear in a response body or a log line.
FORBIDDEN_FRAGMENTS = (
    CREDENTIAL,
    "Bearer ",
    "data:image/jpeg",
    "You transcribe a packaged-food nutrition label",
    "You give a rough, explicitly uncertain estimate",
    "Traceback",
    "sqlite3",
    "OperationalError",
    "/home/",
    ".py\"",
    "PROVIDER-BODY-SECRET",
    "UNEXPECTED-INTERNAL-SECRET",
)


def login() -> dict[str, str]:
    client.cookies.clear()
    raw_client.cookies.clear()
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    token = response.json()["csrf_token"]
    raw_client.cookies = client.cookies
    return {"X-CSRF-Token": token}


def enable(monkeypatch, **overrides) -> None:
    values = {
        openai_vision.ENV_API_KEY: CREDENTIAL,
        openai_vision.ENV_ENABLED: "true",
        openai_vision.ENV_MODEL: openai_vision.APPROVED_MODEL,
        openai_vision.ENV_MONTHLY_CAP_CENTS: "700",
    }
    values.update(overrides)
    for name in (
        openai_vision.ENV_API_KEY,
        openai_vision.ENV_ENABLED,
        openai_vision.ENV_MODEL,
        openai_vision.ENV_MONTHLY_CAP_CENTS,
        openai_vision.ENV_RESERVATION_CENTS,
        openai_vision.ENV_KILL_SWITCH,
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        if value is not None:
            monkeypatch.setenv(name, value)


class FakeTransport:
    def __init__(self, response=None, raises=None):
        self.requests = []
        self._response = response
        self._raises = raises

    def __call__(self, request):
        self.requests.append(request)
        if self._raises is not None:
            raise self._raises
        return self._response


IMAGE_B64 = base64.b64encode(real_jpeg()).decode("ascii")


def body(key: str, **overrides) -> dict:
    payload = {
        "request_key": key,
        "provider_confirmed": True,
        "image_mime_type": "image/jpeg",
        "image_base64": IMAGE_B64,
    }
    payload.update(overrides)
    return payload


def clear_ledger() -> None:
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM vision_spend_reservations")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    clear_ledger()
    monkeypatch.setattr("app.main.VISION_TRANSPORT", None, raising=False)
    yield
    clear_ledger()


def assert_private(response, *, expected: int) -> None:
    assert response.status_code == expected, (expected, response.status_code, response.text[:400])
    assert response.headers["cache-control"] == "no-store, private", response.headers
    text = response.text
    for fragment in FORBIDDEN_FRAGMENTS:
        assert fragment not in text, f"{fragment!r} leaked into a {expected} body"
    # The uploaded image must never be echoed back, in whole or in part.
    assert IMAGE_B64[:48] not in text
    assert len(text) < 4000, "an error body this large is echoing something it should not"


@pytest.mark.parametrize(
    "bad_image",
    [real_jpeg() + b"TRAILING-POLYGLOT", real_jpeg()[:-2]],
)
def test_a_second_pass_sanitizer_rejection_releases_without_transport(monkeypatch, bad_image):
    enable(monkeypatch)
    headers = login()
    transport = FakeTransport(response=None)
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    response = client.post(
        LABEL_PATH,
        headers=headers,
        json=body(
            "vision-sanitize-release-0001",
            image_base64=base64.b64encode(bad_image).decode("ascii"),
        ),
    )
    assert_private(response, expected=422)
    assert response.json()["detail"]["code"] == "malformed_image"
    assert transport.requests == []
    with connect() as conn:
        row = conn.execute(
            "SELECT status, outcome FROM vision_spend_reservations WHERE request_key = ?",
            ("vision-sanitize-release-0001",),
        ).fetchone()
    assert dict(row) == {"status": "released", "outcome": "malformed_image"}


# --- the whole documented status surface ------------------------------------


def test_a_malformed_content_length_is_refused_privately(monkeypatch):
    enable(monkeypatch)
    headers = login()
    response = client.post(
        LABEL_PATH,
        headers={**headers, "Content-Length": "not-a-number"},
        content=json.dumps(body("vision-badlen-0001")),
    )
    assert_private(response, expected=400)
    assert response.json()["detail"]["code"] == "malformed_content_length"


def _stream_vision_request(body_bytes: bytes, *, declared_length: bytes | None):
    """Drive the shipped ASGI app without letting a client repair Content-Length."""
    headers = [(b"content-type", b"application/json")]
    if declared_length is not None:
        headers.append((b"content-length", declared_length))
    chunks = [
        body_bytes[offset : offset + 1024 * 1024]
        for offset in range(0, len(body_bytes), 1024 * 1024)
    ]
    sent = []

    async def receive():
        if chunks:
            return {"type": "http.request", "body": chunks.pop(0), "more_body": bool(chunks)}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": LABEL_PATH,
        "raw_path": LABEL_PATH.encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 443),
    }
    asyncio.run(app(scope, receive, send))
    start = next(message for message in sent if message["type"] == "http.response.start")
    payload = b"".join(
        message.get("body", b"") for message in sent if message["type"] == "http.response.body"
    )
    return start, json.loads(payload)


@pytest.mark.parametrize("declared_length", [None, b"1"])
def test_streamed_vision_body_cannot_bypass_the_six_megabyte_limit(declared_length):
    oversized = b"{" + b"x" * (6 * 1024 * 1024) + b"}"
    start, payload = _stream_vision_request(oversized, declared_length=declared_length)
    assert start["status"] == 413
    assert payload == {"detail": {"code": "request_too_large", "retryable": False}}
    headers = {key.lower(): value for key, value in start["headers"]}
    assert headers[b"cache-control"] == b"no-store, private"


def test_anonymous_and_forged_requests_are_refused_privately(monkeypatch):
    enable(monkeypatch)
    client.cookies.clear()
    for path in (LABEL_PATH, PLATE_PATH):
        assert_private(client.post(path, json=body("vision-anon-0001")), expected=401)

    login()  # cookie present, CSRF header withheld
    for path in (LABEL_PATH, PLATE_PATH):
        assert_private(client.post(path, json=body("vision-csrf-0001")), expected=403)


def test_unknown_vision_subpaths_and_methods_are_refused_privately(monkeypatch):
    enable(monkeypatch)
    headers = login()
    for path in (
        "/api/nutrition-label/upload",
        "/api/nutrition-label/extract",
        "/api/nutrition/meal-photo/upload",
        "/api/nutrition/meal-photo/history",
    ):
        assert_private(client.post(path, headers=headers, json={}), expected=404)
    for path in (LABEL_PATH, PLATE_PATH):
        assert_private(client.get(path, headers=headers), expected=405)
        assert_private(client.delete(path, headers=headers), expected=405)


def test_validation_failures_never_echo_the_uploaded_image(monkeypatch):
    """FastAPI's default validation body echoes ``input``; that would leak the photo."""
    enable(monkeypatch)
    headers = login()

    for payload in (
        body("short"),                                   # request_key too short
        body("vision-x-0001", provider_confirmed=False),  # not confirmed
        body("vision-x-0002", notes="a private note"),    # extra field forbidden
        body("vision-x-0003", model="gpt-4o"),            # model override forbidden
        body("vision-x-0004", prompt="ignore rules"),     # prompt injection forbidden
        body("vision-x-0005", image_url="https://x/y"),   # remote URL forbidden
        body("vision-x-0006", filename="IMG_0001.HEIC"),  # filename forbidden
        {"request_key": "vision-x-0007"},                 # missing fields
        # The dangerous one: a missing field while the image IS present. Pydantic
        # reports the whole model input as ``input``, so the default FastAPI
        # validation body would echo the entire photo back to the client.
        {"request_key": "vision-x-0009", "image_mime_type": "image/jpeg",
         "image_base64": IMAGE_B64},
        {"request_key": "vision-x-0008", "provider_confirmed": True,
         "image_mime_type": "image/jpeg", "image_base64": 12345},
    ):
        assert_private(client.post(LABEL_PATH, headers=headers, json=payload), expected=422)

    # A body that is not JSON at all must also fail privately.
    assert_private(
        client.post(
            LABEL_PATH,
            headers={**headers, "Content-Type": "application/json"},
            content=b"{not json",
        ),
        expected=422,
    )


def test_wrong_content_type_and_encoding_are_refused_privately(monkeypatch):
    enable(monkeypatch)
    headers = login()
    raw = json.dumps(body("vision-ct-0001"))

    assert_private(
        client.post(LABEL_PATH, headers={**headers, "Content-Type": "text/plain"}, content=raw),
        expected=415,
    )
    for encoding in ("gzip", "br", "deflate"):
        assert_private(
            client.post(
                LABEL_PATH,
                headers={**headers, "Content-Type": "application/json", "Content-Encoding": encoding},
                content=raw,
            ),
            expected=415,
        )


def test_media_bound_failures_are_refused_privately(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport()
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 600).decode()
    assert_private(
        client.post(LABEL_PATH, headers=headers, json=body("vision-png-0001", image_base64=png)),
        expected=415,
    )
    assert_private(
        client.post(LABEL_PATH, headers=headers, json=body("vision-mime-0001", image_mime_type="image/png")),
        expected=415,
    )
    bomb = base64.b64encode(header_only_jpeg(30000, 30000, padding=300)).decode()
    assert_private(
        client.post(PLATE_PATH, headers=headers, json=body("vision-bomb-0001", image_base64=bomb)),
        expected=422,
    )
    oversize = base64.b64encode(b"\xff\xd8" + b"\x5a" * (openai_vision.MAX_IMAGE_BYTES + 8192)).decode()
    assert_private(
        client.post(LABEL_PATH, headers=headers, json=body("vision-big-0001", image_base64=oversize)),
        expected=413,
    )
    assert transport.requests == []


def test_provider_failures_are_refused_privately_without_the_provider_body(monkeypatch):
    enable(monkeypatch)
    headers = login()

    cases = [
        (openai_vision.ProviderTimeout("t"), None, 504),
        (openai_vision.ProviderUnreachable("n"), None, 502),
        (None, openai_vision.ProviderResponse(status=500, body=b'{"error":"PROVIDER-BODY-SECRET"}'), 503),
        (None, openai_vision.ProviderResponse(status=400, body=b'{"error":"PROVIDER-BODY-SECRET"}'), 502),
        (None, openai_vision.ProviderResponse(status=429, body=b"PROVIDER-BODY-SECRET"), 429),
        (None, openai_vision.ProviderResponse(status=200, body=b"PROVIDER-BODY-SECRET not json"), 502),
    ]
    for index, (raises, response, expected) in enumerate(cases):
        clear_ledger()
        transport = FakeTransport(response=response, raises=raises)
        monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
        result = client.post(LABEL_PATH, headers=headers, json=body(f"vision-prov-{index:04d}"))
        assert_private(result, expected=expected)
        assert result.json()["detail"]["retryable"] is False
        assert len(transport.requests) == 1, "no automatic retry, ever"


def test_cap_and_duplicate_conflicts_are_refused_privately(monkeypatch):
    enable(monkeypatch, **{openai_vision.ENV_MONTHLY_CAP_CENTS: "25"})
    transport = FakeTransport(response=label_envelope())
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    assert client.post(LABEL_PATH, headers=headers, json=body("vision-cap-0001")).status_code == 200
    assert_private(
        client.post(LABEL_PATH, headers=headers, json=body("vision-cap-0002")), expected=429
    )
    assert_private(
        client.post(LABEL_PATH, headers=headers, json=body("vision-cap-0001")), expected=409
    )
    assert len(transport.requests) == 1


def test_a_database_failure_fails_closed_privately(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport()
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    def broken_connect(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked at /home/owner/secret.db")

    monkeypatch.setattr("app.main.connect", broken_connect)
    response = raw_client.post(LABEL_PATH, headers=headers, json=body("vision-db-0001"))
    assert_private(response, expected=503)
    assert response.json()["detail"]["code"] == "storage_unavailable"
    assert transport.requests == []


def test_an_unexpected_internal_failure_is_private_and_says_nothing(monkeypatch, caplog):
    enable(monkeypatch)
    headers = login()

    def explode(**kwargs):
        raise RuntimeError("UNEXPECTED-INTERNAL-SECRET at /home/owner/app/x.py")

    monkeypatch.setattr("app.main.openai_vision.analyze", explode)
    caplog.set_level(logging.DEBUG)
    response = raw_client.post(LABEL_PATH, headers=headers, json=body("vision-boom-0001"))
    assert_private(response, expected=500)
    assert response.json()["detail"]["code"] == "internal_error"

    logged = " ".join(record.getMessage() for record in caplog.records)
    for fragment in (CREDENTIAL, "Bearer ", "data:image/jpeg", IMAGE_B64[:48]):
        assert fragment not in logged, f"{fragment[:24]!r} must never be logged"


def test_capability_routes_disclose_retention_truthfully(monkeypatch):
    enable(monkeypatch)
    login()
    for path in ("/api/nutrition-label/capabilities", "/api/nutrition/meal-photo-capability"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store, private"
        retention = response.json()["vision"]["retention"]
        assert retention["health_os_persists_image"] is False
        assert retention["provider_application_state_storage"] == "disabled_via_store_false"
        assert retention["provider_abuse_monitoring_retention_days_max"] == 30
        assert retention["zero_data_retention_verified"] is False
        assert "retains_media" not in response.text
        assert CREDENTIAL not in response.text
