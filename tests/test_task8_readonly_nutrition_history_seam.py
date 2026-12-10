"""Task 8 contracts for the bounded read-only Nutrition/History seam."""
from __future__ import annotations

import inspect
import typing
from datetime import date

import pytest
from fastapi import APIRouter
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import auth, db, main
from app.routers import nutrition_history

# Positions dropped by exactly four when the public schema and doc UIs were
# disabled: FastAPI had been registering /openapi.json, /docs,
# /docs/oauth2-redirect and /redoc ahead of this app's own routes. The contract
# here is the order of the app's routes, which is unchanged.
TARGETS = {
    "get_nutrition_entries": (16, "/api/nutrition/{entry_date}/entries", ["GET"]),
    "history": (71, "/api/history", ["GET"]),
}


PERSONAL_PATHS = {'/api/foods/personal', '/api/foods/{food_id}', '/api/foods/usda/prepare', '/api/foods/usda/{fdc_id}/personal-version', '/api/foods/usda/{fdc_id}/personal-version/review'}

# S27 adds HEAD on the static root, directly behind the GET route whose handler
# it delegates to, so an uptime monitor reads the shell's status instead of a
# 405. Projected away here for the same reason as the additive personal-food
# routes above: the contract this module pins is the order of the historical
# routes, and that order did not change.
ROOT_HEAD_ROUTE = ('/', frozenset({'HEAD'}))


def _is_root_head(route) -> bool:
    path = getattr(route, 'path_format', getattr(route, 'path', None))
    return (path, frozenset(getattr(route, 'methods', None) or ())) == ROOT_HEAD_ROUTE


def _historical_routes():
    routes = [route for route in main.app.routes if not _is_root_head(route)]
    assert len(routes) == len(main.app.routes) - 1, 'exactly one root HEAD route is projected away'
    return [route for route in routes if getattr(route, 'path_format', getattr(route, 'path', None)) not in PERSONAL_PATHS or (getattr(route, 'path_format', getattr(route, 'path', None)) == '/api/foods/{food_id}' and getattr(route, 'methods', None) != {'GET'})]

def _route(name: str) -> tuple[int, APIRoute]:
    for index, route in enumerate(_historical_routes()):
        if isinstance(route, APIRoute) and route.name == name:
            return index, route
    raise AssertionError(f"missing route {name}")


def _dependency_calls(route: APIRoute) -> set[object]:
    calls: set[object] = set()
    pending = list(route.dependant.dependencies)
    while pending:
        dependency = pending.pop()
        calls.add(dependency.call)
        pending.extend(dependency.dependencies)
    return calls


def test_module_owns_exactly_two_independently_insertable_routers() -> None:
    assert isinstance(nutrition_history.diary_router, APIRouter)
    assert isinstance(nutrition_history.history_router, APIRouter)
    assert [(route.path, route.name) for route in nutrition_history.diary_router.routes] == [
        ("/api/nutrition/{entry_date}/entries", "get_nutrition_entries")
    ]
    assert [(route.path, route.name) for route in nutrition_history.history_router.routes] == [
        ("/api/history", "history")
    ]


@pytest.mark.parametrize("name", ["get_nutrition_entries", "history"])
def test_target_handlers_are_owned_by_the_new_module_and_reexported(name: str) -> None:
    handler = getattr(nutrition_history, name)
    assert handler.__module__ == "app.routers.nutrition_history"
    assert getattr(main, name) is handler


@pytest.mark.parametrize("name", ["nutrition_entry_totals", "nutrition_entries_payload"])
def test_diary_helpers_are_owned_by_the_new_module_and_reexported(name: str) -> None:
    helper = getattr(nutrition_history, name)
    assert helper.__module__ == "app.routers.nutrition_history"
    assert getattr(main, name) is helper


@pytest.mark.parametrize("name", ["get_nutrition_entries", "history"])
def test_target_route_indices_methods_and_dependencies_are_unchanged(name: str) -> None:
    index, route = _route(name)
    expected_index, expected_path, expected_methods = TARGETS[name]
    assert index == expected_index
    assert route.path == expected_path
    assert sorted(route.methods or []) == expected_methods
    assert route.endpoint is getattr(nutrition_history, name)
    calls = _dependency_calls(route)
    assert auth.require_user_read_only in calls
    assert auth.require_user not in calls
    assert auth.require_csrf not in calls


def test_neighboring_routes_remain_in_main_at_their_exact_positions() -> None:
    expected = {
        15: "update_workout_templates",
        17: "create_nutrition_entry",
        70: "duplicate_latest_workout",
        72: "activity_calendar_endpoint",
    }
    for index, name in expected.items():
        route = _historical_routes()[index]
        assert isinstance(route, APIRoute)
        assert route.name == name
        assert route.endpoint.__module__ == "app.main"


def test_module_exposes_only_the_read_only_connection_factory() -> None:
    assert nutrition_history.connect_read_only is db.connect_read_only
    assert not hasattr(nutrition_history, "connect")
    assert not hasattr(nutrition_history, "init_db")


def test_handler_signatures_preserve_date_and_limit_contracts() -> None:
    diary = inspect.signature(main.get_nutrition_entries)
    diary_hints = typing.get_type_hints(main.get_nutrition_entries, include_extras=True)
    assert list(diary.parameters) == ["entry_date", "user"]
    assert diary_hints["entry_date"] is date

    history = inspect.signature(main.history)
    assert list(history.parameters) == ["user", "limit"]
    assert history.parameters["limit"].default == 10


def test_both_routes_reject_unauthenticated_requests_as_private() -> None:
    with TestClient(main.app) as client:
        for path in ("/api/nutrition/2026-01-01/entries", "/api/history"):
            response = client.get(path)
            assert response.status_code == 401
            assert response.headers["cache-control"] == "no-store, private"


@pytest.mark.parametrize("limit", [0, 31])
def test_history_limit_validation_remains_private(limit: int, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()
    with TestClient(main.app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200
        response = client.get(f"/api/history?limit={limit}")
        assert response.status_code == 422
        assert response.headers["cache-control"] == "no-store, private"


def test_successful_reads_remain_query_only_and_private(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "health.db")
    db.init_db()
    with TestClient(main.app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200
        for path in ("/api/nutrition/2026-01-01/entries", "/api/history"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store, private"
