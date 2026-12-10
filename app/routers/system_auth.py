from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Request, Response

from .. import db
from ..auth import (
    SESSION_COOKIE,
    ChangePasswordRequest,
    LoginRequest,
    change_password as perform_change_password,
    login as perform_login,
    logout as perform_logout,
    require_csrf,
    require_user_read_only,
)
from ..error_log import logger as error_logger

router = APIRouter()
#: A health probe must answer quickly; a database that cannot be read inside
#: this is reported unhealthy rather than holding the probe open.
HEALTH_DB_TIMEOUT_SECONDS = 1.0


@router.get("/api/health")
def health(response: Response) -> dict:
    # Unauthenticated and data-free either way: the body never says why.
    try:
        db.ping(timeout=HEALTH_DB_TIMEOUT_SECONDS)
    except Exception as exc:
        error_logger.warning('{"event":"health_check_failed","exception":"%s"}', type(exc).__name__)
        response.status_code = 503
        response.headers["Cache-Control"] = "no-store"
        return {"ok": False, "service": "personal-health-os"}
    return {"ok": True, "service": "personal-health-os"}


@router.get("/api/auth/status")
def auth_status(user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    return {"authenticated": True, "user": {"username": user["username"]}, "csrf_token": user["csrf_token"]}


@router.post("/api/auth/login")
def auth_login(payload: LoginRequest, response: Response, request: Request) -> dict:
    return perform_login(payload, response, request)


@router.post("/api/auth/logout")
def auth_logout(
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    return perform_logout(response, session_token)


@router.post("/api/auth/change-password")
def auth_change_password(
    payload: ChangePasswordRequest,
    user: Annotated[dict, Depends(require_csrf)],
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    return perform_change_password(payload, user, session_token)
