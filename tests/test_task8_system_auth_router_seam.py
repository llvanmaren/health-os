"""Characterization tests for the Task 8 system/auth router extraction (issue #189).

These pin the exact seam described in the issue: a dedicated
``app.routers.system_auth`` module owning the five contiguous routes that sit
immediately after ``/service-worker.js``, with ``app.main`` retaining
compatibility aliases for the handlers and request models. Written RED first:
``app.routers.system_auth`` does not exist on the base commit, so every test
in this module fails at collection with ``ModuleNotFoundError``.
"""

from __future__ import annotations

import inspect
import json
import typing
from pathlib import Path

import pytest
from fastapi import params
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import auth
from app import main
from app.routers import system_auth

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "tests/contracts/api_route_manifest_v78.json").read_text(encoding="utf-8"))

HANDLER_NAMES = ["health", "auth_status", "auth_login", "auth_logout", "auth_change_password"]
EXPECTED_BLOCK = [
    {k: v for k, v in row.items() if k != "index"}
    for row in MANIFEST["routes"]
    if row["name"] in HANDLER_NAMES
]


def make_client() -> TestClient:
    return TestClient(main.app)


def _find_dependency(dependant, target_call):
    for sub in dependant.dependencies:
        if sub.call is target_call:
            return sub
        found = _find_dependency(sub, target_call)
        if found is not None:
            return found
    return None


def _route_by_name(name: str) -> APIRoute:
    for route in main.app.routes:
        if isinstance(route, APIRoute) and route.name == name:
            return route
    raise AssertionError(f"no route named {name!r}")


# --- router module ownership -------------------------------------------------


def test_router_module_defines_an_api_router():
    from fastapi import APIRouter

    assert isinstance(system_auth.router, APIRouter)


@pytest.mark.parametrize("name", HANDLER_NAMES)
def test_handlers_are_owned_by_the_system_auth_module(name):
    handler = getattr(system_auth, name)
    assert handler.__module__ == "app.routers.system_auth"


def test_system_auth_module_reuses_exact_auth_dependency_objects():
    assert system_auth.require_user_read_only is auth.require_user_read_only
    assert system_auth.require_csrf is auth.require_csrf
    assert system_auth.SESSION_COOKIE == auth.SESSION_COOKIE


# --- app.main compatibility aliases ------------------------------------------


@pytest.mark.parametrize("name", HANDLER_NAMES)
def test_main_reexports_each_handler_by_identity(name):
    assert getattr(main, name) is getattr(system_auth, name)


def test_main_reexports_request_models_by_identity():
    assert main.LoginRequest is auth.LoginRequest
    assert main.ChangePasswordRequest is auth.ChangePasswordRequest


# --- exact contiguous placement ----------------------------------------------


def test_five_routes_remain_contiguous_immediately_after_service_worker():
    routes = [r for r in main.app.routes if isinstance(r, APIRoute)]
    sw_index = next(i for i, r in enumerate(routes) if r.name == "service_worker")
    block = routes[sw_index + 1 : sw_index + 1 + len(HANDLER_NAMES)]
    observed = [
        {"path": r.path, "methods": sorted(r.methods or []), "name": r.name, "status_code": r.status_code}
        for r in block
    ]
    assert observed == EXPECTED_BLOCK


def test_five_routes_are_owned_by_the_router_module():
    for name in HANDLER_NAMES:
        route = _route_by_name(name)
        assert route.endpoint.__module__ == "app.routers.system_auth"


@pytest.mark.parametrize("name,module", [("index", "app.main"), ("service_worker", "app.main"), ("get_goals", "app.main")])
def test_neighboring_non_target_routes_are_not_moved(name, module):
    route = _route_by_name(name)
    assert route.endpoint.__module__ == module


# --- dependency / signature identity -----------------------------------------


def test_auth_status_depends_on_exact_require_user_read_only():
    route = _route_by_name("auth_status")
    dep = _find_dependency(route.dependant, auth.require_user_read_only)
    assert dep is not None


@pytest.mark.parametrize("name", ["auth_logout", "auth_change_password"])
def test_mutating_routes_depend_on_exact_require_csrf_chain(name):
    route = _route_by_name(name)
    csrf_dep = _find_dependency(route.dependant, auth.require_csrf)
    assert csrf_dep is not None
    user_dep = _find_dependency(csrf_dep, auth.require_user)
    assert user_dep is not None


@pytest.mark.parametrize("name", ["auth_logout", "auth_change_password"])
def test_session_cookie_alias_and_default_are_preserved(name):
    handler = getattr(main, name)
    hints = typing.get_type_hints(handler, include_extras=True)
    metadata = typing.get_args(hints["session_token"])[1]
    assert isinstance(metadata, params.Cookie)
    assert metadata.alias == auth.SESSION_COOKIE
    assert inspect.signature(handler).parameters["session_token"].default is None


# --- public/private cache and error behavior ---------------------------------


def test_health_is_the_only_public_cache_exception():
    response = make_client().get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "personal-health-os"}
    assert "cache-control" not in {k.lower() for k in response.headers}


def test_auth_status_unauthenticated_is_private_and_401():
    response = make_client().get("/api/auth/status")
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store, private"


def test_login_rejects_bad_credentials_privately():
    response = make_client().post("/api/auth/login", json={"username": "owner", "password": "wrong"})
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store, private"
    assert "health_os_session" not in response.cookies


def test_login_success_sets_session_and_is_private():
    client = make_client()
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    assert "health_os_session" in client.cookies

    status_response = client.get("/api/auth/status")
    assert status_response.status_code == 200
    assert status_response.headers["cache-control"] == "no-store, private"
    assert status_response.json()["user"]["username"] == "owner"


def test_logout_requires_csrf_then_clears_session_privately():
    client = make_client()
    login = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    csrf_token = login.json()["csrf_token"]

    missing_csrf = client.post("/api/auth/logout")
    assert missing_csrf.status_code == 403
    assert missing_csrf.headers["cache-control"] == "no-store, private"

    logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_token})
    assert logout.status_code == 200
    assert logout.headers["cache-control"] == "no-store, private"

    status_response = client.get("/api/auth/status")
    assert status_response.status_code == 401


def test_change_password_validation_error_is_private_and_does_not_mutate_state():
    client = make_client()
    login = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    csrf_token = login.json()["csrf_token"]

    response = client.post(
        "/api/auth/change-password",
        json={"current_password": "correct horse battery staple", "new_password": "short"},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert response.status_code == 400
    assert response.headers["cache-control"] == "no-store, private"

    relogin = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert relogin.status_code == 200
