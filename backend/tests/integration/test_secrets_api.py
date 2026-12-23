# SPDX-License-Identifier: Apache-2.0
"""The vault over its real routes and the real database. CI runs the same tests against a real Infisical too."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from src.auth.dependencies import require_principal
from src.auth.models import UserRole
from src.auth.principal import Principal
from src.main import create_app
from src.secrets.models import Secret

from tests.integration.engineer_support import ensure_user
from tests.integration.production_app import apply_committed_baseline_env, real_app_lifespan
from tests.integration.wiring import wires

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory, pytest.mark.infisical]

USER, TENANT = uuid.uuid4(), uuid.uuid4()
INFISICAL = {k: os.environ[k] for k in os.environ if k.startswith("INFISICAL_")}


def _caller(tenant: uuid.UUID) -> Principal:
    return Principal.for_user(
        user_id=USER, subject="vault-test", email="vault@example.invalid", role=UserRole.DEVELOPER, tenant_id=tenant
    )


@pytest_asyncio.fixture
async def secrets_app(monkeypatch: pytest.MonkeyPatch, schema_at_head: str) -> AsyncIterator[Any]:
    backend = os.environ.get("SECRET_BACKEND", "local")
    apply_committed_baseline_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", schema_at_head)
    monkeypatch.setenv("SECRET_BACKEND", backend)
    if backend == "infisical":
        for name, value in INFISICAL.items():
            monkeypatch.setenv(name, value)
    app = create_app()
    app.dependency_overrides[require_principal] = lambda: _caller(TENANT)
    async with real_app_lifespan(app):
        await ensure_user(app, user_id=USER, email="vault@example.invalid", subject="vault-test")
        yield app


@pytest_asyncio.fixture
async def client(secrets_app: Any) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=secrets_app), base_url="http://testserver") as http:
        yield http


@pytest_asyncio.fixture
async def project(client: AsyncClient) -> str:
    created = await client.post(
        "/api/v1/projects", json={"name": f"vault-{uuid.uuid4().hex[:6]}", "path": "/srv/vault", "settings": {}}
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _value(app: Any, secret_id: str) -> str:
    async with app.state.sessionmaker() as session:
        secret = await session.get(Secret, uuid.UUID(secret_id))
        return str(await app.state.secret_store.get_value(secret))


@wires("secret_store")
async def test_a_value_is_stored_replaced_and_deleted_and_never_shown(
    secrets_app: Any, client: AsyncClient, project: str
) -> None:
    body = {"project_id": project, "environment": "dev", "key": "DATABASE_URL", "value": "first-value"}
    stored = await client.post("/api/v1/secrets", json=body)
    assert stored.status_code == 200, stored.text
    secret = stored.json()["id"]
    assert await _value(secrets_app, secret) == "first-value"

    again = await client.post("/api/v1/secrets", json=body | {"value": "second-value"})
    assert again.status_code == 200 and again.json()["id"] == secret, "the same name is the same secret"
    assert await _value(secrets_app, secret) == "second-value"
    rotated = await client.patch(f"/api/v1/secrets/{secret}", json={"value": "third-value"})
    assert rotated.status_code == 200 and await _value(secrets_app, secret) == "third-value"

    listed = await client.get("/api/v1/secrets", params={"project_id": project})
    assert [s["key"] for s in listed.json()] == ["DATABASE_URL"]
    for shown in (stored, again, rotated, listed):
        assert "-value" not in shown.text
    async with secrets_app.state.sessionmaker() as session:
        trail = (
            (
                await session.execute(
                    text("SELECT action, reason, after_state::text AS state FROM audit_events WHERE resource_id = :s"),
                    {"s": secret},
                )
            )
            .mappings()
            .all()
        )
    assert [row["action"] for row in trail] == ["secret.stored", "secret.replaced", "secret.replaced"]
    assert not any("-value" in row["reason"] + row["state"] for row in trail)

    assert (await client.delete(f"/api/v1/secrets/{secret}")).status_code == 204
    assert (await client.get("/api/v1/secrets", params={"project_id": project})).json() == []


async def test_another_tenants_secrets_cannot_be_seen_or_touched(
    secrets_app: Any, client: AsyncClient, project: str
) -> None:
    body = {"project_id": project, "environment": "prod", "key": "TOKEN", "value": "ours"}
    secret = (await client.post("/api/v1/secrets", json=body)).json()["id"]
    secrets_app.dependency_overrides[require_principal] = lambda: _caller(uuid.uuid4())
    answers = [
        await client.get("/api/v1/secrets", params={"project_id": project}),
        await client.post("/api/v1/secrets", json=body | {"value": "theirs"}),
        await client.patch(f"/api/v1/secrets/{secret}", json={"value": "theirs"}),
        await client.delete(f"/api/v1/secrets/{secret}"),
    ]
    assert [a.status_code for a in answers] == [403] * 4
    assert await _value(secrets_app, secret) == "ours"


@pytest.mark.parametrize("wrong", [{"environment": "production"}, {"key": "HAS SPACE"}, {"key": "A=B"}, {"value": ""}])
async def test_what_cannot_be_a_variable_is_refused(client: AsyncClient, project: str, wrong: dict[str, str]) -> None:
    body = {"project_id": project, "environment": "dev", "key": "NAME", "value": "x"} | wrong
    assert (await client.post("/api/v1/secrets", json=body)).status_code == 422
