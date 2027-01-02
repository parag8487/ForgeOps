# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""A connected computer goes on with another project, and only for the person who connected it."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text

from .aws_support import Computer
from .engineer_support import ensure_user, pair_agent
from .readiness_app_support import USER
from .test_plan_runs import readiness_app  # noqa: F401 - the app with real policies and an agent

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]


@pytest_asyncio.fixture
async def theirs(readiness_app: Any, project_id: str) -> str:
    """The id of a computer this user connected, with an agent that can be handed over."""
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    async with readiness_app.state.sessionmaker() as session:
        if (
            await session.execute(text("SELECT 1 FROM agent_devices WHERE project_id = :p"), {"p": project_id})
        ).first() is None:
            await pair_agent(readiness_app, project_id)
        # The person is the same one in every test, and the computers of the tests before this are still "connected".
        await session.execute(text("UPDATE agent_devices SET paired_by = NULL"))
        device = await session.scalar(
            text(
                "UPDATE agent_devices SET paired_by = :u, agent_version = '0.3.0', last_seen = now(), status = 'active' "
                "WHERE project_id = :p RETURNING id"
            ),
            {"u": USER, "p": project_id},
        )
        await session.commit()
    return str(device)


@pytest_asyncio.fixture
async def played(readiness_app: Any) -> Computer:
    computer = Computer(readiness_app)
    readiness_app.state.governance_chokepoint._sink = computer  # noqa: SLF001 - the transport, and nothing behind it
    computer.says["project.serve"] = lambda args: {"project_id": args["project_id"], "folder": args["folder"]}
    return computer


async def another(client: AsyncClient, path: str = "/srv/other") -> str:
    made = await client.post("/api/v1/projects", json={"name": f"Other {uuid.uuid4().hex[:6]}", "path": path})
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def test_it_is_handed_over_with_one_click(
    client: AsyncClient, readiness_app: Any, theirs: str, played: Computer, project_id: str
) -> None:
    other = await another(client)
    shown = (await client.get(f"/api/v1/projects/{other}/computer")).json()["computer"]
    assert shown["device_id"] == theirs and shown["project_id"] == project_id and shown["busy"] is False

    done = await client.post(f"/api/v1/projects/{other}/computer", json={"device_id": theirs})
    assert done.status_code == 200, done.text
    [order] = played.sent("project.serve")
    assert order["project_id"] == other and order["folder"] == "/srv/other"
    async with readiness_app.state.sessionmaker() as session:
        status = await session.scalar(text("SELECT status FROM agent_devices WHERE id = :d"), {"d": theirs})
        waiting = (
            await session.execute(
                text("SELECT status, paired_by FROM agent_devices WHERE project_id = :p"), {"p": other}
            )
        ).one()
        kept = str((await session.execute(text("SELECT to_jsonb(a) FROM audit_events a"))).scalars().all())
    assert status == "revoked", "the certificate for the earlier project is of no use any more"
    assert waiting.status == "pending" and waiting.paired_by == USER
    assert order["pairing_code"] not in kept and "handed over to the project" in kept
    # It is this project's now, so there is nothing to offer.
    assert (await client.get(f"/api/v1/projects/{other}/computer")).json()["computer"] is None


async def test_a_refusal_of_the_computer_changes_nothing(
    client: AsyncClient, readiness_app: Any, theirs: str, played: Computer
) -> None:
    played.says["project.serve"] = "this computer is set to stay with its project"
    refused = await client.post(f"/api/v1/projects/{await another(client)}/computer", json={"device_id": theirs})
    assert refused.status_code >= 400 and "set to stay with its project" in refused.json()["detail"]
    async with readiness_app.state.sessionmaker() as session:
        assert await session.scalar(text("SELECT status FROM agent_devices WHERE id = :d"), {"d": theirs}) == "active"


@pytest.mark.parametrize(
    "change",
    [
        "paired_by = NULL",  # somebody else connected it, or nobody knows who
        "agent_version = '0.2.3'",  # it would not understand the order
        "last_seen = now() - interval '1 hour'",
        "status = 'revoked'",
    ],
)
async def test_a_computer_that_cannot_be_handed_over_is_not_offered(
    client: AsyncClient, readiness_app: Any, theirs: str, played: Computer, change: str
) -> None:
    other = await another(client)
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(text(f"UPDATE agent_devices SET {change} WHERE id = :d"), {"d": theirs})
        await session.commit()
    assert (await client.get(f"/api/v1/projects/{other}/computer")).json()["computer"] is None
    refused = await client.post(f"/api/v1/projects/{other}/computer", json={"device_id": theirs})
    assert refused.status_code >= 400 and not played.sent("project.serve")


async def test_it_is_not_taken_away_from_a_deployment(
    client: AsyncClient, readiness_app: Any, theirs: str, played: Computer, project_id: str
) -> None:
    other = await another(client)
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO autonomous_deployments (id, project_id, attempt_number, log_sequence_counter, outbox_sequence_counter, "
                "configuration, progress_pct, fence_token, status, strategy, dispatch_status, created_at, payload_hash, created_by) "
                "VALUES (gen_random_uuid(), :p, 1, 0, 0, '{}', 10, 1, 'running', 'plan', 'dispatched', now(), 'x', :u)"
            ),
            {"p": project_id, "u": USER},
        )
        await session.commit()
    try:
        assert (await client.get(f"/api/v1/projects/{other}/computer")).json()["computer"]["busy"] is True
        refused = await client.post(f"/api/v1/projects/{other}/computer", json={"device_id": theirs})
        assert refused.status_code == 409 and "Try again when it is done" in refused.json()["detail"]
        assert not played.sent("project.serve")
    finally:
        async with readiness_app.state.sessionmaker() as session:
            await session.execute(text("DELETE FROM autonomous_deployments WHERE project_id = :p"), {"p": project_id})
            await session.commit()
