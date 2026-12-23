# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""Watching a deployment, over the real app and database.

Somebody who leaves a page open must not cost the server anything it is short of. These streams used to keep the
request's database connection, inside an open transaction, for as long as the page stayed open, so fifteen open pages
stopped the whole product.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from tests.support.live_stream import live

from .engineer_support import ensure_user
from .readiness_app_support import USER
from .test_plan_runs import readiness_app  # noqa: F401 - the app with real policies

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.deployments.logs._LOOK_SECONDS", 0.2)
    monkeypatch.setattr("src.deployments.autonomous_routes._LOOK_SECONDS", 0.2)


async def _run(app: Any, sql: str, **values: Any) -> Any:
    async with app.state.sessionmaker() as session:
        result = await session.execute(text(sql), values)
        await session.commit()
        return result


async def _held(app: Any) -> int:
    """Connections that sit in an open transaction and do nothing."""
    found = await _run(
        app,
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() "
        "AND state = 'idle in transaction'",
    )
    return int(found.scalar_one())


@pytest.fixture
async def project_id(client: AsyncClient) -> str:
    made = await client.post("/api/v1/projects", json={"name": "Watched", "path": f"/srv/{uuid.uuid4().hex[:8]}"})
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


@pytest.fixture
async def run_id(readiness_app: Any, client: AsyncClient, project_id: str) -> str:
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    made = await client.post(
        f"/api/v1/projects/{project_id}/autonomous-deploy",
        json={"strategy": "docker_only"},
    )
    assert made.status_code < 300, made.text
    return str(made.json()["id"])


async def test_watching_a_run_holds_no_connection_and_ends_with_the_run(
    readiness_app: Any, project_id: str, run_id: str
) -> None:
    async with live(readiness_app, f"/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/events") as stream:
        frames = await stream.until(1)
        assert frames[0][1]["event_type"] == "run_created"
        await asyncio.sleep(0.3)
        assert not stream.ended.is_set()
        assert await _held(readiness_app) == 0
        # The page must hear that it is over even when the last event got lost on its way.
        await _run(readiness_app, "UPDATE autonomous_deployments SET status = 'failed' WHERE id = :r", r=run_id)
        await asyncio.wait_for(stream.ended.wait(), 10)


async def test_a_run_that_is_over_is_told_and_not_waited_for(readiness_app: Any, project_id: str, run_id: str) -> None:
    await _run(readiness_app, "UPDATE autonomous_deployments SET status = 'cancelled' WHERE id = :r", r=run_id)
    async with live(readiness_app, f"/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/events") as stream:
        await asyncio.wait_for(stream.ended.wait(), 5)
        assert stream.frames[0][1]["event_type"] == "run_created"


async def test_the_log_of_a_deployment_holds_no_connection_either(
    readiness_app: Any, client: AsyncClient, project_id: str
) -> None:
    environment = await client.post(
        f"/api/v1/projects/{project_id}/environments",
        json={"name": "staging", "kind": "staging", "requires_approval": False},
    )
    assert environment.status_code == 201, environment.text
    change_set, deployment = uuid.uuid4(), uuid.uuid4()
    await _run(
        readiness_app,
        "INSERT INTO change_sets (id, project_id, status, origin, blast_radius_score, blast_radius_verdict, "
        "policy_bundle_digest, command_id) VALUES (:id, :p, 'applying', 'manual', 0, 'allow', :digest, :command)",
        id=change_set,
        p=project_id,
        digest="sha256:" + "0" * 64,
        command=str(uuid.uuid4()),
    )
    await _run(
        readiness_app,
        "INSERT INTO deployments (id, project_id, environment_id, change_set_id, status, manifests, manifest_digest) "
        "VALUES (:id, :p, :e, :c, 'applying', '[]', :digest)",
        id=deployment,
        p=project_id,
        e=environment.json()["id"],
        c=change_set,
        digest="sha256:" + "0" * 64,
    )
    async with live(readiness_app, f"/api/v1/projects/{project_id}/deployments/{deployment}/logs") as stream:
        frames = await stream.until(1)
        assert frames[0] == ("status", {"deployment_id": str(deployment), "status": "applying"})
        await asyncio.sleep(0.3)
        assert await _held(readiness_app) == 0
        await _run(readiness_app, "UPDATE deployments SET status = 'applied' WHERE id = :d", d=deployment)
        await asyncio.wait_for(stream.ended.wait(), 10)
        assert stream.frames[-1] == ("complete", {"deployment_id": str(deployment), "status": "applied"})
