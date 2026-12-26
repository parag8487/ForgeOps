# SPDX-License-Identifier: Apache-2.0
"""What a role may do, for every route that changes something: a viewer looks, a developer works, an administrator decides.

Nothing here keeps a list of routes. They are read from the app, so one that is added without a word about it fails.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from src.auth.cerbos import CerbosClient, CerbosPrincipal, CerbosResource
from src.auth.dependencies import require_principal
from src.auth.permissions import ANYBODY, may_do_it, what_it_is_about
from src.auth.principal import Principal, UserRole
from src.main import create_app

from tests.support.roles import cerbos_from_the_policy_files

from .production_app import apply_committed_baseline_env, real_app_lifespan

pytestmark = pytest.mark.mandatory

SOMEBODY = uuid.UUID("12340000-1111-2222-3333-444455556666")
#: What an administrator decides, and nobody else.
FOR_ADMINISTRATORS = {
    ("DELETE", "/api/v1/agents/{device_id}"),
    ("POST", "/api/v1/agents/uninstall"),
    ("DELETE", "/api/v1/projects/{project_id}"),
    ("DELETE", "/api/v1/secrets/{secret_id}"),
    ("POST", "/api/v1/policies"),
    ("POST", "/api/v1/lessons/{lesson_id}/rule"),
    ("POST", "/api/v1/policies/publish"),
    ("PATCH", "/api/v1/policies/{policy_id}"),
    ("DELETE", "/api/v1/policies/{policy_id}"),
}


def _with_role(role: UserRole) -> Principal:
    return Principal.for_user(
        user_id=SOMEBODY, subject="somebody", email="somebody@example.invalid", role=role, tenant_id=uuid.uuid4()
    )


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> Any:
    apply_committed_baseline_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://nobody@127.0.0.1:1/nothing")
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    return create_app()


@pytest_asyncio.fixture
async def app(built: Any) -> AsyncIterator[Any]:
    """The app without a database. Whoever may not do something is told so before anything is looked up."""
    async with real_app_lifespan(built):
        yield built


@pytest_asyncio.fixture
async def cerbos() -> AsyncIterator[CerbosClient]:
    """The real one where there is one, and the policy files read by the tests themselves where there is not."""
    if not (url := os.environ.get("FORGEOPS_TEST_CERBOS_URL", "").strip()):
        yield cerbos_from_the_policy_files()
        return
    async with httpx.AsyncClient() as client:
        yield CerbosClient(url, http=client)


def _changes(app: Any) -> list[tuple[str, str, bool]]:
    """Every (method, path) a signed-in person can change something with, and whether their role is asked about."""

    def asks(dependant: Any, wanted: Any) -> bool:
        return dependant.call is wanted or any(asks(d, wanted) for d in dependant.dependencies)

    def every(routes: Any, prefix: str = "", asked: bool = False) -> Iterator[tuple[str, Any, bool]]:
        for route in routes:
            if (included := getattr(route, "original_router", None)) is not None:
                context = route.include_context
                here = asked or any(d.dependency is may_do_it for d in context.dependencies or [])
                yield from every(included.routes, prefix + (context.prefix or ""), here)
            elif isinstance(route, APIRoute):
                yield prefix + route.path, route, asked

    return [
        (method, path, asked or asks(route.dependant, may_do_it))
        for path, route, asked in every(app.routes)
        if asks(route.dependant, require_principal)
        for method in sorted(route.methods - {"GET", "HEAD", "OPTIONS"})
    ]


def _filled(path: str) -> str:
    return re.sub(r"{\w+(:\w+)?}", str(SOMEBODY), path)


def test_every_change_is_asked_about(built: Any) -> None:
    changes = _changes(built)
    assert len(changes) > 90
    forgotten = [f"{method} {path}" for method, path, asked in changes if not asked]
    assert not forgotten, f"nobody asks who may do this: {forgotten}"
    unknown = [
        f"{method} {path}"
        for method, path, _ in changes
        if what_it_is_about(method, _filled(path).removeprefix("/api/v1")) is None
    ]
    assert not unknown, f"`auth/permissions.py` does not say what this is about: {unknown}"


@pytest.mark.asyncio
async def test_a_viewer_changes_nothing(app: Any) -> None:
    app.dependency_overrides[require_principal] = lambda: _with_role(UserRole.VIEWER)
    done = []
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
        for method, path, _ in _changes(app):
            if what_it_is_about(method, _filled(path).removeprefix("/api/v1")) is ANYBODY:
                continue
            answer = await http.request(method, _filled(path), json={} if method != "DELETE" else None)
            if answer.status_code != 403:
                done.append(f"{method} {path}: {answer.status_code}")
    assert not done, f"a viewer got through to: {done}"


@pytest.mark.asyncio
async def test_a_developer_does_everything_but_what_administrators_decide(built: Any, cerbos: CerbosClient) -> None:
    async def may(role: str, method: str, path: str) -> bool:
        asked = what_it_is_about(method, _filled(path).removeprefix("/api/v1"))
        if asked is None or asked is ANYBODY:
            return asked is ANYBODY
        attributes = {"member_ids": [str(SOMEBODY)], "self_approval_allowed": True}
        return await cerbos.is_allowed(
            principal=CerbosPrincipal(id=str(SOMEBODY), roles=(role,)),
            resource=CerbosResource(asked.kind, "x", attributes),
            action=asked.action,
        )

    changes = [(method, path) for method, path, _ in _changes(built)]
    assert [one for one in changes if not await may("admin", *one)] == [], "an administrator can do everything"
    assert {one for one in changes if not await may("developer", *one)} == FOR_ADMINISTRATORS


@pytest.mark.asyncio
async def test_without_cerbos_nothing_is_changed_and_reading_goes_on(app: Any) -> None:
    app.dependency_overrides[require_principal] = lambda: _with_role(UserRole.ADMIN)
    async with httpx.AsyncClient() as nobody, AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
        app.state.cerbos = CerbosClient("http://127.0.0.1:9", http=nobody)
        refused = await http.post("/api/v1/projects", json={"name": "x", "path": "/x"})
        assert refused.status_code == 503 and refused.json()["type"].endswith("/authorization-unavailable")
        assert (await http.get("/api/v1/policies/changes")).status_code == 200


@pytest.mark.parametrize(
    ("method", "path", "about"),
    [
        ("POST", "/projects", ("project", "create")),
        ("DELETE", "/projects/1", ("project", "delete")),
        ("DELETE", "/projects/1/tags/a", ("project", "update")),
        ("POST", "/projects/1/deployments/2/apply", ("change_set", "approve")),
        ("POST", "/projects/1/deployments/2/take-down", ("change_set", "create")),
        ("PUT", "/projects/1/environments/2/variables", ("project", "update")),
        ("DELETE", "/secrets/1", ("secret", "delete")),
        ("POST", "/policies/try", ("", "")),
        ("POST", "/policies/publish", ("policy", "update")),
        ("POST", "/something/new", None),
    ],
)
def test_what_a_request_is_about(method: str, path: str, about: tuple[str, str] | None) -> None:
    assert what_it_is_about(method, path) == about
