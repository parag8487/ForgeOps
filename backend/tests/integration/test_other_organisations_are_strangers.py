# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""A signed-in user of another organisation sees nothing, changes nothing, and does not even learn what exists.

Every route is asked, not a list somebody has to keep: a route added later without the check fails here. The answer to
a stranger has to be the one an invented id gets, because a different one would tell which ids are real.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
import pytest_asyncio
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from src.auth.dependencies import require_principal
from src.auth.device_dependencies import require_device
from src.auth.principal import Principal, UserRole

from .engineer_support import ensure_user, pair_agent
from .readiness_app_support import TENANT, USER
from .test_plan_runs import readiness_app  # noqa: F401 - the app with real policies

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

#: Any id in an address that is not one of the project's own.
OTHER = "88880000-1111-2222-3333-444455556666"

STRANGER = Principal.for_user(
    user_id=uuid.UUID("77770000-1111-2222-3333-444455556666"),
    subject="stranger",
    email="stranger@example.invalid",
    role=UserRole.ADMIN,
    tenant_id=uuid.UUID("22223333-4444-5555-6666-777788889999"),
)


@pytest_asyncio.fixture
async def owned(readiness_app: Any, client: AsyncClient) -> dict[str, str]:
    """A project with one of everything that has an id of its own."""
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    made = await client.post("/api/v1/projects", json={"name": "Private", "path": f"/srv/{uuid.uuid4().hex[:8]}"})
    assert made.status_code == 201, made.text
    ids = {"project_id": str(made.json()["id"])}
    await pair_agent(readiness_app, ids["project_id"])
    for name in ("change_set_id", "incident_id", "preference_id", "run_id", "lesson_id"):
        ids[name] = str(uuid.uuid4())
    async with readiness_app.state.sessionmaker() as session:
        await _fill(session, ids)
        ids["device_id"] = str(
            await session.scalar(text("SELECT id FROM agent_devices WHERE project_id = :p"), {"p": ids["project_id"]})
        )
        await session.commit()
    return ids


async def _fill(session: Any, ids: dict[str, str]) -> None:
    values = {**ids, "tenant": TENANT, "digest": "sha256:" + "0" * 64}
    for statement in (
        "INSERT INTO change_sets (id, project_id, tenant_id, status, origin, blast_radius_score, blast_radius_verdict, "
        "policy_bundle_digest) VALUES (:change_set_id, :project_id, :tenant, 'pending_approval', 'manual', 0, 'allow', :digest)",
        "INSERT INTO incidents (id, project_id, source, severity, title, fingerprint, detail) "
        "VALUES (:incident_id, :project_id, 'container_exit', 'critical', 'secret title', md5(random()::text), '{}')",
        "INSERT INTO learning_preferences (id, project_id, scope, statement, statement_digest, source, evidence_count) "
        "VALUES (:preference_id, :project_id, 'dockerfile', 'secret wish', 'd', 'stated', 1)",
        "INSERT INTO lessons (id, tenant_id, rule, rule_digest, terms, file_kind) "
        "VALUES (:lesson_id, :tenant, 'secret lesson', md5(random()::text), '[\"django\"]', 'dockerfile')",
    ):
        await session.execute(text(statement), values)


@pytest_asyncio.fixture
async def stranger(readiness_app: Any, owned: dict[str, str]) -> AsyncIterator[AsyncClient]:
    await ensure_user(readiness_app, user_id=STRANGER.user_id, email="stranger@example.invalid", subject="stranger")
    before = readiness_app.dependency_overrides[require_principal]
    readiness_app.dependency_overrides[require_principal] = lambda: STRANGER
    async with AsyncClient(transport=ASGITransport(readiness_app), base_url="http://test") as http:
        yield http
    readiness_app.dependency_overrides[require_principal] = before


def _routes(app: Any) -> list[tuple[str, str]]:
    """Every (method, path) a signed-in user can call. What only an agent can call is not the subject here."""

    def asks(dependant: Any, wanted: Any) -> bool:
        return dependant.call is wanted or any(asks(d, wanted) for d in dependant.dependencies)

    def every(routes: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
        """This FastAPI keeps an included router as one entry of its own."""
        for route in routes:
            if (included := getattr(route, "original_router", None)) is not None:
                yield from every(included.routes, prefix + (getattr(route.include_context, "prefix", "") or ""))
            elif isinstance(route, APIRoute):
                yield prefix + route.path, route

    return [
        (method, path)
        for path, route in every(app.routes)
        if not asks(route.dependant, require_device)
        for method in sorted(route.methods - {"HEAD", "OPTIONS"})
    ]


async def _answer(http: AsyncClient, method: str, path: str, ids: dict[str, str], **sent: Any) -> tuple[int, str]:
    url = re.sub(r"{(\w+)(:\w+)?}", lambda m: ids.get(m[1], OTHER), path)
    response = await http.request(method, url, **({"json": {}} | sent if method not in ("GET", "DELETE") else sent))
    assert response.status_code != 422, f"{method} {path} needs a body it accepts: {response.text}"
    said = response.text
    for value in ids.values():
        said = said.replace(value, "ID")
    try:
        body = json.loads(said)
        said = json.dumps({k: v for k, v in body.items() if k not in ("instance", "trace_id")}, sort_keys=True)
    except (ValueError, AttributeError):
        pass
    return response.status_code, said


def _listed(told: dict[str, tuple[int, str]]) -> str:
    return "a stranger was told something by:\n" + "\n".join(f"  {k}: {s} {b[:160]}" for k, (s, b) in told.items())


def _invented(ids: dict[str, str]) -> dict[str, str]:
    return {name: str(uuid.uuid4()) for name in ids}


async def test_every_route_of_a_project_refuses_a_stranger(
    readiness_app: Any, stranger: AsyncClient, owned: dict[str, str]
) -> None:
    # These look at what was sent before they look at the project, so they are sent something they accept.
    accepted = {
        "/archive": {"reason": "x"},
        "/unarchive": {"reason": "x"},
        "/tags": {"tag": "x"},
        "/repository": {"repo_full_name": "me/shop"},
        "/improve": {"deployment_id": str(uuid.uuid4()), "wish": "cheaper"},
        "/computer": {"device_id": owned["device_id"]},
        "/api/v1/projects/{project_id}": {"confirm_name": "Private", "reason": "x"},
    }
    routes = [r for r in _routes(readiness_app) if "{project_id}" in r[1]]
    assert len(routes) > 60
    told = {}
    for method, path in routes:
        body = next((b for end, b in accepted.items() if path.endswith(end) and method != "GET"), None)
        sent = {"json": body} if body is not None else {}
        real = await _answer(stranger, method, path, owned, **sent)
        if real[0] != 403 or real != await _answer(stranger, method, path, _invented(owned), **sent):
            told[f"{method} {path}"] = real
    assert not told, _listed(told)


async def test_what_has_an_id_of_its_own_is_no_way_around_it(
    readiness_app: Any, stranger: AsyncClient, owned: dict[str, str]
) -> None:
    bodies = {
        "/heal": {"environment": "staging"},
        "/heal/propose": {"environment": "staging"},
        "/learning/preferences/{preference_id}": {"active": False},
        "/lessons/{lesson_id}": {"active": False},
        "/lessons/{lesson_id}/rule": {"decision": "agreed"},
        "/agents/{device_id}": {"reason": "x"},
    }
    told = {}
    routes = [
        (method, path)
        for method, path in _routes(readiness_app)
        if "{project_id}" not in path and any(f"{{{name}}}" in path for name in owned if name != "run_id")
    ]
    assert len(routes) > 12
    for method, path in routes:
        body = next((b for end, b in bodies.items() if path.endswith(end)), {})
        sent = {"json": body} if body or method not in ("GET", "DELETE") else {}
        real = await _answer(stranger, method, path, owned, **sent)
        if real[0] not in (403, 404) or real != await _answer(stranger, method, path, _invented(owned), **sent):
            told[f"{method} {path}"] = real
    assert not told, _listed(told)


async def test_no_list_holds_anything_of_theirs(
    readiness_app: Any, stranger: AsyncClient, owned: dict[str, str]
) -> None:
    """The routes without an id in their address. There is nothing to refuse, so what they leave out is what counts."""
    # The live stream has no end to wait for. That it says nothing to strangers is in `test_what_changes_live.py`.
    endless = "/api/v1/live"
    lists = [p for method, p in _routes(readiness_app) if method == "GET" and "{" not in p and p != endless]
    assert len(lists) > 15
    told = {}
    for path in lists:
        answer = await stranger.get(path)
        found = [name for name, value in owned.items() if value in answer.text]
        if found or "Private" in answer.text or "secret" in answer.text.replace("secrets", ""):
            told[f"GET {path}"] = (answer.status_code, ", ".join(found) or answer.text)
    assert not told, _listed(told)


async def test_removing_every_agent_means_ones_own(
    readiness_app: Any, stranger: AsyncClient, owned: dict[str, str]
) -> None:
    for body in ({}, {"device_id": owned["device_id"]}, {"project_id": owned["project_id"]}):
        answer = await stranger.post("/api/v1/agents/uninstall", json=body)
        assert answer.status_code == 200 and answer.json()["removed_devices"] == [], answer.text
        assert answer.json()["remaining_count"] == 0, "how many others there are is not theirs to know"
    async with readiness_app.state.sessionmaker() as session:
        status = await session.scalar(text("SELECT status FROM agent_devices WHERE id = :d"), {"d": owned["device_id"]})
    assert status == "active"


async def test_a_project_named_in_a_body_is_refused_too(
    readiness_app: Any, stranger: AsyncClient, owned: dict[str, str]
) -> None:
    project = owned["project_id"]
    asked = {
        "/api/v1/agents/pairing-codes": {"project_id": project},
        "/api/v1/secrets": {"project_id": project, "environment": "dev", "key": "A", "value": "b"},
        "/api/v1/engineer/ask": {"project_id": project, "question": "what is this?"},
        "/api/v1/engineer/observe": {"project_id": project, "page": "/", "did": []},
    }
    rule = {"name": "x", "rego_rules": 'default decision := "allow"'}
    assert (await stranger.post(f"/api/v1/policies?project_id={project}", json=rule)).status_code == 403
    assert (await stranger.get(f"/api/v1/policies/active-bundle?project_id={project}")).status_code == 403
    told = {}
    for path, body in asked.items():
        real = await _answer(stranger, "POST", path, owned, json=body)
        other = await _answer(stranger, "POST", path, owned, json={**body, "project_id": str(uuid.uuid4())})
        if real[0] != 403 or real != other:
            told[path] = real
    assert not told, _listed(told)
