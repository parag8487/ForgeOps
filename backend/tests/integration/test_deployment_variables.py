# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""The values a user stores in ForgeOps, from the form they were typed into to the command that is signed for the agent.

They are read when a command is signed and exist nowhere else on the way: not in the change set, not in the deployment,
not in any answer of the API.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text

from tests.support.consultation import as_answered

from .engineer_support import (
    Provider,
    frames,
)
from .test_engineer_plans import ACCOUNTS, BRIEF, CONSULTATION, _started, _step
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies and an agent
from .wiring import wires

THREE_WAYS = {
    "decisions": ACCOUNTS,
    "files": [
        {"path": "Dockerfile", "purpose": "Builds the image", "needed": True},
        {"path": "infra/main.tf", "purpose": "Creates the server"},
        {"path": "deploy/web.yaml", "purpose": "Runs it in the cluster"},
        {"path": "compose.yaml", "purpose": "Runs it with its database"},
        {"path": "compose.metrics.yaml", "purpose": "Watches it"},
    ],
    "delivery": [
        {
            "kind": "docker",
            "title": "Run it here",
            "files": ["Dockerfile"],
            "settings": {"context": ".", "container_port": 4100},
        },
        {
            "kind": "opentofu",
            "title": "Create the server",
            "files": ["infra/main.tf"],
            "settings": {"directory": "infra", "environment": ["TF_VAR_db_password"]},
        },
        {
            "kind": "kubernetes",
            "title": "Run it in the cluster",
            "files": ["deploy/web.yaml"],
            "settings": {"namespace": "shop", "environment": ["DATABASE_URL"], "secret": "shop-values"},
        },
        {
            "kind": "compose",
            "title": "Run it with its database",
            "files": ["compose.yaml", "compose.metrics.yaml", "Dockerfile"],
            "settings": {"container_port": 4100},
        },
    ],
}
#: The order they are delivered in: the user's own computer first, and what costs money last.
COMPOSE, OPENTOFU = 1, 3
VALUE, VAULTED = "postgres://shop:" + "a-real-looking-value" + "@db/shop", "kept-in-the-vault-1"


class Wire:
    """Stands for the connection to the agent, and keeps what was sent over it."""

    def __init__(self) -> None:
        self.commands: list[dict[str, Any]] = []

    async def send_command(self, *, device_id: uuid.UUID, command: Any) -> None:
        self.commands.append(command.as_wire())


@pytest_asyncio.fixture
async def wire(readiness_app: Any) -> Wire:
    played = Wire()
    readiness_app.state.governance_chokepoint._sink = played  # noqa: SLF001 - the transport, and nothing behind it
    return played


async def _planned(client: AsyncClient, project_id: str, provider: Provider) -> str:
    plan = await _started(client, project_id)
    provider.answers = [as_answered(CONSULTATION), json.dumps(THREE_WAYS), BRIEF]
    await _step(client, plan["id"], "consult")
    await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"decide_for_me": True})
    assert (await _step(client, plan["id"], "files"))[-1][0] == "complete"
    return str(plan["id"])


async def _environment(
    client: AsyncClient, project_id: str, *, name: str = "staging", confirm: bool = False, **values: tuple[str, bool]
) -> str:
    created = await client.post(
        f"/api/v1/projects/{project_id}/environments",
        json={"name": name, "kind": "staging", "requires_approval": confirm},
    )
    assert created.status_code == 201, created.text
    environment = str(created.json()["id"])
    for key, (value, secret) in values.items():
        stored = await client.put(
            f"/api/v1/projects/{project_id}/environments/{environment}/variables",
            json={"key": key, "value": value, "is_secret": secret},
        )
        assert stored.status_code == 200, stored.text
    return environment


async def _deploy(
    client: AsyncClient, project_id: str, plan: str, environment: str, step: int, **more: Any
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/projects/{project_id}/deployments",
        json={"environment_id": environment, "plan_id": plan, "step": step, **more},
    )
    assert response.status_code < 300, response.text
    return dict(response.json())


@wires("deployment_variables")
async def test_a_deployment_runs_with_what_was_stored_for_its_environment(
    client: AsyncClient, project_id: str, provider: Provider, wire: Wire, readiness_app: Any
) -> None:
    environment = await _environment(client, project_id, DATABASE_URL=(VALUE, True), LOG_LEVEL=("debug", False))
    for where, key, value in (
        ("staging", "SMTP_PASSWORD", VAULTED),
        ("staging", "DATABASE_URL", "the-environment-itself-wins"),
        ("staging", "FORGEOPS_REGISTRY_TOKEN", "for-the-registry-only"),
        ("prod", "PAYMENTS_KEY", "belongs-to-production"),
    ):
        stored = await client.post(
            "/api/v1/secrets", json={"project_id": project_id, "environment": where, "key": key, "value": value}
        )
        assert stored.status_code == 200, stored.text
    plan = await _planned(client, project_id, provider)
    started = await _deploy(client, project_id, plan, environment, 0)

    [command] = wire.commands
    assert command["args"]["variables"] == {"DATABASE_URL": VALUE, "LOG_LEVEL": "debug", "SMTP_PASSWORD": VAULTED}
    listed = await client.get(f"/api/v1/projects/{project_id}/deployments")
    async with readiness_app.state.sessionmaker() as session:
        written = (
            await session.execute(
                text(
                    "SELECT (SELECT operation_args::text FROM change_sets WHERE id = :c) || coalesce(delivery::text, '') "
                    "|| (SELECT string_agg(a::text, '') FROM audit_events a) FROM deployments WHERE id = :d"
                ),
                {"c": started["change_set_id"], "d": started["deployment"]["id"]},
            )
        ).scalar_one()
    for value in (VALUE, VAULTED):
        assert value not in written and value not in json.dumps(started) and value not in listed.text


async def test_infrastructure_and_clusters_get_theirs_too(
    client: AsyncClient, project_id: str, provider: Provider, wire: Wire, readiness_app: Any
) -> None:
    values = {"TF_VAR_db_password": (VAULTED, True), "DATABASE_URL": (VALUE, True)}
    environment = await _environment(client, project_id, **values)
    plan = await _planned(client, project_id, provider)

    infrastructure = (await _deploy(client, project_id, plan, environment, OPENTOFU))["deployment"]
    assert infrastructure["status"] == "planning"
    await readiness_app.state.agent_hub._deps.results.record_read(  # noqa: SLF001 - the composed one
        command_id=wire.commands[0]["command_id"],
        status="planned",
        output=json.dumps(
            {
                "plan_digest": "d" * 64,
                "plan_had_changes": True,
                "actions": [{"address": "hcloud_server.web", "type": "hcloud_server", "action": "create"}],
            }
        ),
    )
    assert len(wire.commands) == 1, "it costs money, so a person confirms it"
    agreed = await client.post(
        f"/api/v1/projects/{project_id}/deployments/{infrastructure['id']}/apply", json={"plan_digest": "d" * 64}
    )
    assert agreed.status_code < 300, agreed.text
    for command, operation in zip(wire.commands, ("iac.plan", "iac.apply"), strict=True):
        assert command["operation"] == operation and command["args"]["directory"] == "infra"
        assert command["args"]["environment"] == ["TF_VAR_db_password"] and "aws" not in command["args"]
        assert command["args"]["variables"]["TF_VAR_db_password"] == VAULTED

    await _deploy(client, project_id, plan, environment, 2)
    cluster = wire.commands[-1]["args"]
    assert cluster["delivery"]["secret"] == "shop-values" and cluster["variables"]["DATABASE_URL"] == VALUE


async def test_pressing_the_button_is_the_decision_unless_the_environment_asks_for_more(
    client: AsyncClient, project_id: str, provider: Provider, wire: Wire
) -> None:
    """Both modes say `auto_approve`. A step of several files used to be asked about twice in one of them, and an
    environment that wants a confirmation was not asked for one in the other."""
    here = await _environment(client, project_id, name="here")
    guarded = await _environment(client, project_id, name="customers", confirm=True)
    plan = await _planned(client, project_id, provider)

    by_a_script = await _deploy(client, project_id, plan, here, COMPOSE)
    assert by_a_script["requires_approval"] is True, "nobody said yes, and three files are more than a routine change"
    asked = await _deploy(client, project_id, plan, guarded, COMPOSE, auto_approve=True)
    assert asked["requires_approval"] is True and wire.commands == []
    pressed = await _deploy(client, project_id, plan, here, COMPOSE, auto_approve=True)
    assert pressed["requires_approval"] is False and len(wire.commands) == 1


async def test_the_user_has_the_last_word_on_what_it_needs(
    client: AsyncClient, project_id: str, provider: Provider, wire: Wire
) -> None:
    """An engineer that asks for a value the code has a default for must not be able to hold up a deployment."""
    plan = await _planned(client, project_id, provider)
    said = await client.put(f"/api/v1/plans/{plan}/values", json={"not_needed": ["DATABASE_URL"]})
    assert said.status_code == 200, said.text
    needed = [step["settings"]["environment"] for step in said.json()["delivery"]]
    assert needed == [[], [], [], ["TF_VAR_db_password"]] and said.json()["stage"] == "proposed", "nothing else changes"


async def test_the_live_log_ends_when_the_deployment_does(
    client: AsyncClient, project_id: str, provider: Provider, wire: Wire, readiness_app: Any
) -> None:
    environment = await _environment(client, project_id)
    plan = await _planned(client, project_id, provider)
    started = await _deploy(client, project_id, plan, environment, 0)
    deployment, command = started["deployment"]["id"], wire.commands[0]["command_id"]
    state = readiness_app.state

    async def the_agent() -> None:
        await asyncio.sleep(0.5)
        line = {"event": "progress", "data": {"percent": 40, "message": "building the image"}}
        await state.redis.publish(f"forgeops:sse:command:{command}", json.dumps(line))
        await asyncio.sleep(0.5)
        async with state.sessionmaker() as session:
            await state.governance_chokepoint.record_command_result(
                session,
                change_set_id=uuid.UUID(started["change_set_id"]),
                status="succeeded",
                output=json.dumps({"phase": "healthy", "healthy": True}),
            )
            await session.commit()

    path = f"/api/v1/projects/{project_id}/deployments/{deployment}/logs"
    async with asyncio.timeout(20):
        log, _ = await asyncio.gather(client.get(path), the_agent())
    events = frames(log.text)
    assert [event for event, _ in events] == ["status", "log", "complete"], events
    assert events[1][1]["message"] == "building the image" and events[2][1]["status"] == "applied"

    async with asyncio.timeout(10):
        again = frames((await client.get(path)).text)
    assert [event for event, _ in again] == ["status", "complete"], "one that has ended is not waited for"
