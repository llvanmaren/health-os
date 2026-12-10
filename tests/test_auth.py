import os
import tempfile

TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEST_DB.close()
os.environ["HEALTH_OS_DB"] = TEST_DB.name
os.environ["HEALTH_OS_ADMIN_USERNAME"] = "owner"
os.environ["HEALTH_OS_ADMIN_PASSWORD_HASH"] = "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7"
os.environ["HEALTH_OS_COOKIE_SECURE"] = "false"

from fastapi.testclient import TestClient
from app.auth import set_configured_password_hash
from app.main import app


def make_client() -> TestClient:
    return TestClient(app)


def test_protected_status_requires_login():
    client = make_client()

    response = client.get("/api/status")

    assert response.status_code == 401
    assert response.json()["detail"] == "Authentication required"


def test_login_sets_session_and_allows_status():
    client = make_client()

    login = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})

    assert login.status_code == 200
    body = login.json()
    assert body["ok"] is True
    assert body["user"]["username"] == "owner"
    assert body["csrf_token"]
    assert "health_os_session" in client.cookies

    status = client.get("/api/status")
    assert status.status_code == 200
    assert status.json()["today"]


def test_login_cookie_uses_secure_defaults_when_configured():
    previous = os.environ["HEALTH_OS_COOKIE_SECURE"]
    os.environ["HEALTH_OS_COOKIE_SECURE"] = "true"
    try:
        client = make_client()
        login = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    finally:
        os.environ["HEALTH_OS_COOKIE_SECURE"] = previous

    cookie = login.headers["set-cookie"]
    assert "health_os_session=" in cookie
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=strict" in cookie
    assert "Max-Age=" in cookie


def test_invalid_login_does_not_set_session():
    client = make_client()

    response = client.post("/api/auth/login", json={"username": "owner", "password": "wrong"})

    assert response.status_code == 401
    assert "health_os_session" not in client.cookies


def test_unsafe_write_requires_csrf_token_after_login():
    client = make_client()
    login = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    csrf_token = login.json()["csrf_token"]
    payload = {
        "date": "2026-06-23",
        "calories": 2400,
        "protein_g": 180,
        "carbs_g": 250,
        "fat_g": 70,
        "fiber_g": 35,
    }

    missing_csrf = client.put("/api/nutrition/2026-06-23", json=payload)
    bad_csrf = client.put("/api/nutrition/2026-06-23", json=payload, headers={"X-CSRF-Token": "wrong"})
    with_csrf = client.put("/api/nutrition/2026-06-23", json=payload, headers={"X-CSRF-Token": csrf_token})

    assert missing_csrf.status_code == 403
    assert bad_csrf.status_code == 403
    assert with_csrf.status_code == 200
    assert with_csrf.json()["ok"] is True


def test_logout_clears_session():
    client = make_client()
    login = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    csrf_token = login.json()["csrf_token"]

    logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_token})
    status = client.get("/api/status")

    assert logout.status_code == 200
    assert status.status_code == 401


def test_change_password_requires_current_password_and_invalidates_sessions():
    client = make_client()
    original_hash = os.environ["HEALTH_OS_ADMIN_PASSWORD_HASH"]
    login = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    csrf_token = login.json()["csrf_token"]

    bad_current = client.post(
        "/api/auth/change-password",
        json={"current_password": "wrong", "new_password": "new correct horse battery staple"},
        headers={"X-CSRF-Token": csrf_token},
    )
    too_short = client.post(
        "/api/auth/change-password",
        json={"current_password": "correct horse battery staple", "new_password": "short"},
        headers={"X-CSRF-Token": csrf_token},
    )
    changed = client.post(
        "/api/auth/change-password",
        json={"current_password": "correct horse battery staple", "new_password": "new correct horse battery staple"},
        headers={"X-CSRF-Token": csrf_token},
    )

    assert bad_current.status_code == 401
    assert too_short.status_code == 400
    assert changed.status_code == 200
    assert client.get("/api/status").status_code == 401
    assert client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "owner", "password": "new correct horse battery staple"}).status_code == 200

    set_configured_password_hash(original_hash)
