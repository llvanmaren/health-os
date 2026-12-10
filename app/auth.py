from __future__ import annotations

from contextlib import closing

import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel

from .db import connect, connect_read_only, init_db  # noqa: F401 - monkeypatched by compatibility tests

SESSION_COOKIE = "health_os_session"
DEFAULT_SESSION_HOURS = 24 * 14
MAX_FAILED_LOGINS = 5
FAILED_LOGIN_WINDOW_SECONDS = 15 * 60
_failed_logins: dict[str, list[datetime]] = {}


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _session_hours() -> int:
    raw = os.environ.get("HEALTH_OS_SESSION_HOURS", str(DEFAULT_SESSION_HOURS))
    try:
        hours = int(raw)
    except ValueError:
        return DEFAULT_SESSION_HOURS
    return max(1, min(hours, 24 * 30))


def cookie_secure() -> bool:
    return os.environ.get("HEALTH_OS_COOKIE_SECURE", "true").lower() not in {"0", "false", "no"}


def admin_username() -> str:
    return os.environ.get("HEALTH_OS_ADMIN_USERNAME", "owner")


def configured_password_hash() -> str | None:
    try:
        with closing(connect()) as conn, conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = 'admin_password_hash'").fetchone()
        if row and row["value"]:
            return str(row["value"])
    except Exception:
        # During first boot/migrations the settings table may not exist yet.
        # Fall back to the environment bootstrap hash.
        pass
    value = os.environ.get("HEALTH_OS_ADMIN_PASSWORD_HASH")
    return value.strip() if value else None


def validate_production_config() -> None:
    if not configured_password_hash():
        raise RuntimeError("HEALTH_OS_ADMIN_PASSWORD_HASH must be set before starting Personal Health OS")


def set_configured_password_hash(password_hash: str) -> None:
    with closing(connect()) as conn, conn:
        conn.execute(
            """
            INSERT INTO app_settings(key, value, updated_at)
            VALUES ('admin_password_hash', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
            """,
            (password_hash,),
        )


def hash_password(password: str, *, salt: str | None = None, iterations: int = 260_000) -> str:
    selected_salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), selected_salt.encode("utf-8"), iterations)
    return f"pbkdf2_sha256${iterations}${selected_salt}${digest.hex()}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    try:
        algorithm, raw_iterations, salt, expected_hex = stored_hash.split("$", 3)
        iterations = int(raw_iterations)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256" or iterations < 100_000:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations).hex()
    return hmac.compare_digest(actual, expected_hex)


def create_session(username: str) -> tuple[str, str, datetime]:
    session_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    expires_at = _utc_now() + timedelta(hours=_session_hours())
    session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
    with closing(connect()) as conn, conn:
        conn.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (_iso(_utc_now()),))
        conn.execute(
            """
            INSERT INTO auth_sessions(session_hash, username, csrf_token, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (session_hash, username, csrf_token, _iso(expires_at)),
        )
    return session_token, csrf_token, expires_at


def _login_key(request: Request, username: str) -> str:
    client_host = request.client.host if request.client else "unknown"
    return f"{client_host}:{username.lower()}"


def _check_login_rate_limit(request: Request, username: str) -> None:
    now = _utc_now()
    cutoff = now - timedelta(seconds=FAILED_LOGIN_WINDOW_SECONDS)
    key = _login_key(request, username)
    attempts = [attempt for attempt in _failed_logins.get(key, []) if attempt > cutoff]
    _failed_logins[key] = attempts
    if len(attempts) >= MAX_FAILED_LOGINS:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many failed login attempts")


def _prune_failed_logins(now: datetime) -> None:
    """Drop entries whose attempts have all aged out of the window.

    The map is keyed by client IP and username, so an attacker rotating either
    one would otherwise grow it for the lifetime of the process.
    """
    cutoff = now - timedelta(seconds=FAILED_LOGIN_WINDOW_SECONDS)
    for key in [key for key, attempts in _failed_logins.items() if not any(a > cutoff for a in attempts)]:
        del _failed_logins[key]


def _record_failed_login(request: Request, username: str) -> None:
    now = _utc_now()
    _prune_failed_logins(now)
    key = _login_key(request, username)
    _failed_logins.setdefault(key, []).append(now)


def _clear_failed_logins(request: Request, username: str) -> None:
    _failed_logins.pop(_login_key(request, username), None)


def destroy_session(session_token: str | None) -> None:
    if not session_token:
        return
    session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
    with closing(connect()) as conn, conn:
        conn.execute("DELETE FROM auth_sessions WHERE session_hash = ?", (session_hash,))


def _load_session(session_token: str | None) -> dict:
    if not session_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
    with closing(connect()) as conn, conn:
        row = conn.execute(
            "SELECT username, csrf_token, expires_at FROM auth_sessions WHERE session_hash = ?",
            (session_hash,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    expires_at = datetime.fromisoformat(row["expires_at"])
    if expires_at <= _utc_now():
        destroy_session(session_token)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    return {"username": row["username"], "csrf_token": row["csrf_token"], "expires_at": row["expires_at"]}


def require_user(session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None) -> dict:
    return _load_session(session_token)


def require_user_read_only(session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None) -> dict:
    """Authenticate a GET without schema initialization or expired-session cleanup."""
    if not session_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
    try:
        with closing(connect_read_only()) as conn, conn:
            row = conn.execute(
                "SELECT username, csrf_token, expires_at FROM auth_sessions WHERE session_hash = ?",
                (session_hash,),
            ).fetchone()
        expires_at = datetime.fromisoformat(row["expires_at"]) if row is not None else None
    except (sqlite3.DatabaseError, KeyError, TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable",
            headers={"Cache-Control": "no-store, private"},
        ) from None
    if row is None or expires_at is None or expires_at <= _utc_now():
        # Cleanup is intentionally deferred to existing mutating/session paths.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    return {"username": row["username"], "csrf_token": row["csrf_token"], "expires_at": row["expires_at"]}


def require_csrf(
    request: Request,
    user: Annotated[dict, Depends(require_user)],
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> dict:
    if request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        if not csrf_header or not hmac.compare_digest(csrf_header, user["csrf_token"]):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF token required")
    return user


def login(payload: LoginRequest, response: Response, request: Request) -> dict:
    _check_login_rate_limit(request, payload.username)
    if payload.username != admin_username() or not verify_password(payload.password, configured_password_hash()):
        _record_failed_login(request, payload.username)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")
    _clear_failed_logins(request, payload.username)
    session_token, csrf_token, expires_at = create_session(payload.username)
    response.set_cookie(
        key=SESSION_COOKIE,
        value=session_token,
        httponly=True,
        secure=cookie_secure(),
        samesite="strict",
        expires=expires_at,
        max_age=_session_hours() * 60 * 60,
        path="/",
    )
    return {"ok": True, "user": {"username": payload.username}, "csrf_token": csrf_token}


def logout(response: Response, session_token: str | None) -> dict:
    destroy_session(session_token)
    response.delete_cookie(key=SESSION_COOKIE, path="/")
    return {"ok": True}


def change_password(payload: ChangePasswordRequest, user: dict, session_token: str | None) -> dict:
    if len(payload.new_password) < 12:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="New password must be at least 12 characters")
    if not verify_password(payload.current_password, configured_password_hash()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect")
    set_configured_password_hash(hash_password(payload.new_password))
    with closing(connect()) as conn, conn:
        conn.execute("DELETE FROM auth_sessions")
    response_user = {"username": user["username"]}
    return {"ok": True, "user": response_user}
