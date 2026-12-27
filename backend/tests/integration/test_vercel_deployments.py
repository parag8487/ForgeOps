# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""A website on Vercel is a deployment like every other: listed with its address, looked at, taken down, and forgotten."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.deployments import hosting
from src.integrations.github_link import derive_link_key, seal_token

from .engineer_support import ensure_user
from .readiness_app_support import USER
from .test_cloud_accounts import environment
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies and an agent

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]


class Vercel:
    """As much of api.vercel.com as is asked for."""

    def __init__(self) -> None:
        self.made = datetime.now(UTC)
        self.state = "READY"
        self.there = True
        self.calls: list[str] = []
        self.refuses = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        if self.refuses:
            return httpx.Response(self.refuses, json={"error": {"message": "no"}})
        if not self.there:
            return httpx.Response(404, json={})
        if request.method == "DELETE":
            self.there = "/projects/" not in request.url.path
            return httpx.Response(204)
        if "/v9/projects/" in request.url.path:
            return httpx.Response(200, json={"id": "prj_1", "createdAt": int(self.made.timestamp() * 1000)})
        return httpx.Response(200, json={"readyState": self.state})


@pytest_asyncio.fixture
async def vercel(readiness_app: Any) -> Vercel:
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    key = derive_link_key(readiness_app.state.settings.envelope_pepper.get_secret_value())
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO provider_credentials (key_ref, encrypted_value, value_length, value_hint) VALUES (:r, :v, 3, '') "
                "ON CONFLICT (key_ref) DO UPDATE SET encrypted_value = :v"
            ),
            {"r": f"vercel:{USER}", "v": seal_token("tok", user_id=USER, key=key)},
        )
        await session.commit()
    there = Vercel()
    readiness_app.state.vercel_transport = httpx.MockTransport(there)
    return there


async def _deliver(app: Any, project_id: str, environment_id: str, *, passed: bool = True) -> str:
    run = SimpleNamespace(
        project_id=uuid.UUID(project_id),
        created_by=USER,
        configuration={
            "environment_id": environment_id,
            "plan_steps": [{"kind": "vercel", "title": "Put the site online"}],
        },
    )
    async with app.state.sessionmaker() as session:
        row = await hosting.begun(session, run, site="shop")
        details = {"project_name": "shop", "deployment_id": "dpl_1", "alias": "shop.vercel.app", "ready_state": "READY"}
        await hosting.ended(session, row, passed=passed, details=details, message="the build broke")
    return str(row)


async def _place(client: AsyncClient, project_id: str) -> list[dict[str, Any]]:
    everything = (await client.get("/api/v1/deployments")).json()["places"]
    return [one for one in everything if one["project_id"] == project_id]


async def test_it_is_in_the_list_with_its_address(
    client: AsyncClient, project_id: str, provider: Any, readiness_app: Any, vercel: Vercel
) -> None:
    where = await environment(client, project_id, "production")
    row = await _deliver(readiness_app, project_id, where)
    [place] = await _place(client, project_id)
    assert place["running"]["id"] == row and place["running"]["kind"] == "vercel"
    assert (
        place["running"]["address"] == "https://shop.vercel.app" and place["running"]["title"] == "Put the site online"
    )

    at = f"/api/v1/projects/{project_id}/deployments/{row}"
    now = (await client.get(f"{at}/now")).json()
    assert now["parts"][0]["state"] == "is online" and now["parts"][0]["healthy"] is True
    vercel.state = "ERROR"
    assert (await client.get(f"{at}/now")).json()["parts"][0]["healthy"] is False


async def test_taking_it_down_removes_what_forgeops_made(
    client: AsyncClient, project_id: str, provider: Any, readiness_app: Any, vercel: Vercel
) -> None:
    row = await _deliver(readiness_app, project_id, await environment(client, project_id, "production"))
    at = f"/api/v1/projects/{project_id}/deployments/{row}"
    assert (await client.post(f"{at}/take-down", json={"confirm": "prod"})).status_code == 422 and vercel.calls == []

    # As long as it is online nobody can lose it by deleting the project.
    name = (await client.get(f"/api/v1/projects/{project_id}")).json()["name"]
    kept = await client.request("DELETE", f"/api/v1/projects/{project_id}", json={"confirm_name": name, "reason": "x"})
    assert kept.status_code == 422 and "shop is still online" in kept.json()["detail"], kept.text

    vercel.made = datetime.now(UTC)
    done = await client.post(f"{at}/take-down", json={"confirm": "production"})
    assert done.status_code == 202, done.text
    assert "removed from Vercel" in done.json()["told"][0] and vercel.calls[-1] == "DELETE /v9/projects/prj_1"
    [place] = await _place(client, project_id)
    assert place["running"] is None and place["newest"]["status"] == "applied"

    assert (await client.post(f"{at}/forget")).status_code == 204
    assert await _place(client, project_id) == []
    gone = await client.request("DELETE", f"/api/v1/projects/{project_id}", json={"confirm_name": name, "reason": "x"})
    assert gone.status_code == 200, gone.text


async def test_a_project_that_was_there_before_stays(
    client: AsyncClient, project_id: str, provider: Any, readiness_app: Any, vercel: Vercel
) -> None:
    vercel.made = datetime.now(UTC) - timedelta(days=90)
    row = await _deliver(readiness_app, project_id, await environment(client, project_id, "production"))
    done = await client.post(
        f"/api/v1/projects/{project_id}/deployments/{row}/take-down", json={"confirm": "production"}
    )
    assert done.status_code == 202, done.text
    assert vercel.calls == ["GET /v9/projects/shop", "DELETE /v13/deployments/dpl_1"]
    assert "was on Vercel before ForgeOps used it, so it stays" in done.json()["told"][1]


async def test_nothing_is_called_removed_when_vercel_refuses(
    client: AsyncClient, project_id: str, provider: Any, readiness_app: Any, vercel: Vercel
) -> None:
    row = await _deliver(readiness_app, project_id, await environment(client, project_id, "production"))
    vercel.refuses = 403
    done = await client.post(
        f"/api/v1/projects/{project_id}/deployments/{row}/take-down", json={"confirm": "production"}
    )
    assert done.status_code == 422 and "Connect the account again" in done.json()["detail"]
    [place] = await _place(client, project_id)
    assert place["running"]["id"] == row


async def test_one_that_failed_says_why_and_can_leave_the_list(
    client: AsyncClient, project_id: str, provider: Any, readiness_app: Any, vercel: Vercel
) -> None:
    row = await _deliver(readiness_app, project_id, await environment(client, project_id, "production"), passed=False)
    [place] = await _place(client, project_id)
    assert place["running"] is None and place["newest"]["error"] == "the build broke"
    assert (await client.post(f"/api/v1/projects/{project_id}/deployments/{row}/forget")).status_code == 204
    assert await _place(client, project_id) == []
    # The next one is shown again.
    await _deliver(readiness_app, project_id, place["environment_id"])
    assert len(await _place(client, project_id)) == 1
