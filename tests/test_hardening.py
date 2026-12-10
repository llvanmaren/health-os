import os
import re
import tempfile
from datetime import timedelta
from pathlib import Path

TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEST_DB.close()
os.environ["HEALTH_OS_DB"] = TEST_DB.name
os.environ["HEALTH_OS_ADMIN_USERNAME"] = "owner"
os.environ["HEALTH_OS_ADMIN_PASSWORD_HASH"] = "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7"
os.environ["HEALTH_OS_COOKIE_SECURE"] = "false"

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from app.auth import create_session, validate_production_config
from app.db import connect, init_db
from app.main import app


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_security_headers_are_present():
    response = TestClient(app).get("/api/health")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'self'" in response.headers["content-security-policy"]


_ROUTE_PARAMS = {
    "entry_date": "2026-01-01",
    "entry_id": "1",
    "template_id": "1",
    "recipe_id": "1",
    "food_id": "1",
    "barcode": "invalid",
    "workout_id": "1",
    "metric_id": "1",
    "recommendation_revision_id": "1",
}


def _concrete_path(route: APIRoute) -> str:
    return re.sub(
        r"\{([^}:]+)(?::[^}]+)?\}",
        lambda match: _ROUTE_PARAMS.get(match.group(1), "1"),
        route.path,
    )


def _private_api_routes() -> list[APIRoute]:
    return [
        route
        for route in app.routes
        if isinstance(route, APIRoute)
        and route.path.startswith("/api/")
        and route.path != "/api/health"
    ]


def test_every_private_api_route_is_no_store_when_logged_out():
    with TestClient(app, raise_server_exceptions=False) as client:
        for route in _private_api_routes():
            path = _concrete_path(route)
            for method in route.methods:
                response = client.request(method, path)
                assert response.headers.get("cache-control") == "no-store, private", (
                    method,
                    route.path,
                    response.status_code,
                )


def test_every_private_get_is_no_store_when_logged_in():
    with TestClient(app, raise_server_exceptions=False) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200
        for route in _private_api_routes():
            if "GET" not in route.methods:
                continue
            path = _concrete_path(route)
            if route.path == "/api/workouts/targets":
                path += "?date=2026-01-01"
            elif route.path == "/api/meal-templates/{template_id}/preview":
                path += "?target_meal=Breakfast"
            response = client.get(path)
            assert response.status_code != 500, route.path
            assert response.headers.get("cache-control") == "no-store, private", (
                route.path,
                response.status_code,
            )


def test_private_api_validation_and_internal_errors_are_no_store():
    async def synthetic_failure() -> None:
        raise RuntimeError("synthetic private detail that must not be returned")

    app.add_api_route("/api/_test/internal-error", synthetic_failure, methods=["GET"])
    added_route = app.routes[-1]
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            validation = client.post("/api/auth/login", json={})
            internal = client.get("/api/_test/internal-error")
        assert validation.status_code == 422
        assert validation.headers.get("cache-control") == "no-store, private"
        assert internal.status_code == 500
        assert internal.headers.get("cache-control") == "no-store, private"
        assert "synthetic private detail" not in internal.text
    finally:
        app.routes.remove(added_route)


def test_public_health_is_the_only_api_cache_exception():
    with TestClient(app) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.headers.get("cache-control") != "no-store, private"


def test_login_rate_limit_blocks_repeated_bad_attempts():
    client = TestClient(app)

    statuses = [client.post("/api/auth/login", json={"username": "rate-limited-user", "password": "wrong"}).status_code for _ in range(6)]

    assert statuses[:5] == [401, 401, 401, 401, 401]
    assert statuses[5] == 429


def test_create_session_cleans_up_expired_sessions():
    init_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO auth_sessions(session_hash, username, csrf_token, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            ("expired", "owner", "csrf", "2000-01-01T00:00:00+00:00"),
        )

    create_session("owner")

    with connect() as conn:
        expired = conn.execute("SELECT * FROM auth_sessions WHERE session_hash = ?", ("expired",)).fetchone()
    assert expired is None


def test_production_config_requires_password_hash():
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = 'admin_password_hash'")
    previous = os.environ.pop("HEALTH_OS_ADMIN_PASSWORD_HASH")
    try:
        try:
            validate_production_config()
        except RuntimeError as exc:
            assert "HEALTH_OS_ADMIN_PASSWORD_HASH" in str(exc)
        else:
            raise AssertionError("Expected production config validation to fail")
    finally:
        os.environ["HEALTH_OS_ADMIN_PASSWORD_HASH"] = previous


# --------------------------------------------------------------------------
# Slice 1 hardening: schema exposure, body bounds, 422 echo, CSP, throttle
# --------------------------------------------------------------------------

def test_openapi_and_interactive_docs_are_not_served():
    """The route inventory is not public, and neither are the doc UIs built on it."""
    with TestClient(app, raise_server_exceptions=False) as client:
        statuses = {path: client.get(path).status_code for path in ("/openapi.json", "/docs", "/redoc")}

    assert statuses == {"/openapi.json": 404, "/docs": 404, "/redoc": 404}


def test_openapi_document_is_still_available_in_process():
    """Disabling the route must not disable the generated schema contract tests use."""
    assert "/api/health" in app.openapi()["paths"]


def test_oversized_api_mutation_is_refused_before_the_handler_runs():
    """FastAPI buffers the body before auth, so the bound has to precede routing."""
    oversized = {"note": "x" * (2 * 1024 * 1024)}

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/workouts", json=oversized)

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "request_too_large"
    assert response.headers.get("cache-control") == "no-store, private"


def test_api_mutation_under_the_bound_still_reaches_auth():
    """A normal-sized unauthenticated mutation must still get 401, not 413."""
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/workouts", json={"date": "2026-01-01", "notes": "ok"})

    assert response.status_code == 401


def test_api_body_bound_ignores_reads():
    """The bound applies to request bodies; GETs keep working untouched."""
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200


def test_vision_paths_keep_the_six_megabyte_cap():
    """A meal photo is larger than the generic 1 MB API bound and must still pass it."""
    from app.main import MAX_API_REQUEST_BODY_BYTES, MAX_VISION_REQUEST_BODY_BYTES

    assert MAX_API_REQUEST_BODY_BYTES == 1024 * 1024
    assert MAX_VISION_REQUEST_BODY_BYTES == 6 * 1024 * 1024

    body = b'{"image_base64":"' + b"A" * (3 * 1024 * 1024) + b'"}'
    assert len(body) > MAX_API_REQUEST_BODY_BYTES

    with TestClient(app, raise_server_exceptions=False) as client:
        accepted = client.post(
            "/api/nutrition/meal-photo/analyze",
            content=body,
            headers={"Content-Type": "application/json"},
        )
        refused = client.post(
            "/api/nutrition/meal-photo/analyze",
            content=b'{"image_base64":"' + b"A" * (7 * 1024 * 1024) + b'"}',
            headers={"Content-Type": "application/json"},
        )

    assert accepted.status_code != 413, accepted.text
    assert refused.status_code == 413


def test_auth_validation_errors_do_not_echo_the_submitted_input():
    """A 422 on the login form must not reflect a mistyped password back."""
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/login", json={"username": "owner", "password": 12345})

    assert response.status_code == 422
    assert "12345" not in response.text
    assert "input" not in response.text
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_request"
    assert "password" in detail["fields"]


def test_non_auth_validation_errors_keep_their_detailed_body():
    """Only /api/auth/ is stripped; other endpoints keep the developer-facing detail."""
    with TestClient(app, raise_server_exceptions=False) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200
        response = client.post(
            "/api/workouts",
            json={"date": "not-a-date"},
            headers={"X-CSRF-Token": login.json()["csrf_token"]},
        )

    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)


def test_csp_blocks_plugins_and_offsite_form_posts():
    with TestClient(app) as client:
        csp = client.get("/").headers["content-security-policy"]

    directives = {
        part.split(" ", 1)[0]: part.split(" ", 1)[1]
        for part in (chunk.strip() for chunk in csp.split(";"))
        if part and " " in part
    }
    assert directives["object-src"] == "'none'"
    assert directives["form-action"] == "'self'"


def test_login_throttle_state_does_not_grow_without_bound():
    """One dict entry per attacker IP/username pair would otherwise never be freed."""
    from app import auth

    saved = dict(auth._failed_logins)
    auth._failed_logins.clear()
    try:
        stale = auth._utc_now() - timedelta(seconds=auth.FAILED_LOGIN_WINDOW_SECONDS + 60)
        for index in range(50):
            auth._failed_logins[f"10.0.0.{index}:victim"] = [stale]

        client = TestClient(app)
        assert client.post("/api/auth/login", json={"username": "fresh-user", "password": "wrong"}).status_code == 401

        assert len(auth._failed_logins) == 1
        assert next(iter(auth._failed_logins)).endswith(":fresh-user")
    finally:
        auth._failed_logins.clear()
        auth._failed_logins.update(saved)


def test_gitignore_covers_sqlite_sidecars_and_env_variants():
    patterns = set(_repo_root().joinpath(".gitignore").read_text(encoding="utf-8").split())

    assert "*.db" in patterns
    assert "*.db-shm" in patterns
    assert "*.db-wal" in patterns
    assert ".env.*" in patterns
    assert "!.env.example" in patterns

