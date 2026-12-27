# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""A deployment that cannot work is refused before anything is built, and one that fails for good leaves nothing to pay for."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from src.deployments.plan_delivery import leave_nothing_behind

from .aws_support import MADE, SEEN, planned
from .readiness_app_support import USER
from .test_cloud_accounts import computer  # noqa: F401 - the computer with the agent on it
from .test_infrastructure_deployments import TO_AWS, Shop, shop  # noqa: F401
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies and an agent
from .wiring import wires

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]
CLOSED = [
    "ec2:CreateSecurityGroup",
    "ecs:CreateService",
    "elasticloadbalancing:CreateLoadBalancer",
    "rds:CreateDBInstance",
]
MODULE = 'resource "aws_ecs_service" "web" {}\nresource "aws_lb" "web" {}\nresource "aws_s3_bucket" "files" {}\n'
GONE = [{**one, "action": "delete"} for one in MADE]


async def _do(app: Any, sql: str, **values: Any) -> None:
    async with app.state.sessionmaker() as session:
        await session.execute(text(sql), values)
        await session.commit()


async def _module(app: Any, project_id: str, body: str) -> None:
    async with app.state.sessionmaker() as session:
        row = (
            await session.execute(
                text(
                    "INSERT INTO file_tree (id, project_id, path, content_hash, size_bytes, last_modified, created_at) "
                    "VALUES (gen_random_uuid(), :p, 'infra/main.tf', 'x', 1, now(), now()) RETURNING id"
                ),
                {"p": uuid.UUID(project_id)},
            )
        ).scalar_one()
        await session.execute(
            text("INSERT INTO file_contents (file_id, content, redaction_count) VALUES (:f, :c, 0)"),
            {"f": row, "c": body},
        )
        await session.commit()


async def test_what_aws_refuses_is_said_before_anything_is_built(
    shop: Shop, client: AsyncClient, project_id: str, readiness_app: Any
) -> None:
    await _module(readiness_app, project_id, MODULE)
    await shop.move_to_aws()
    # What was seen a minute ago is believed, so the refusal comes at once.
    await _do(
        readiness_app,
        "UPDATE cloud_accounts SET seen = jsonb_set(seen, '{may_not}', to_jsonb(CAST(:r AS text[]))), seen_at = now()",
        r=CLOSED,
    )
    refused = await shop.deploy()
    assert refused.status_code == 409 and refused.json()["type"].endswith("/deployment-impossible"), refused.text
    said = refused.json()["detail"]
    assert "containers (ECS and Fargate), load balancers yet, and this plan needs that" in said, said
    assert "databases" not in said, "the module has none"
    assert "a Lambda function with its own address" in said and "your own computer with Docker" in said
    assert (await client.get(shop.at)).json() == {"deployments": []} and shop.computer.sent("iac.plan") == []

    # The automatic run is refused in the same words, and the page can ask before anybody presses anything.
    run = await client.post(
        f"/api/v1/projects/{project_id}/autonomous-deploy",
        json={"strategy": "plan", "plan_id": shop.plan, "environment_id": shop.environment, "step": TO_AWS},
    )
    assert run.status_code == 409 and run.json()["detail"] == said
    asked = (await client.get(f"/api/v1/plans/{shop.plan}/check?environment_id={shop.environment}")).json()
    [closed] = [one for one in asked["obstacles"] if one["code"] == "closed-in-aws"]
    assert closed["open"]["label"] == "Choose another place"


@wires("look_at_account")
async def test_aws_is_asked_again_when_its_no_is_old(shop: Shop, project_id: str, readiness_app: Any) -> None:
    await _module(readiness_app, project_id, MODULE)
    await shop.move_to_aws()
    await _do(
        readiness_app,
        "UPDATE cloud_accounts SET seen = jsonb_set(seen, '{may_not}', to_jsonb(CAST(:r AS text[]))), "
        "seen_at = now() - interval '1 hour'",
        r=CLOSED,
    )
    before = len(shop.computer.sent("aws.look"))
    shop.computer.says["aws.look"] = SEEN | {"state_ready": True, "may_not": []}
    assert (await shop.deploy()).status_code == 202, "AWS has opened it in the meantime"
    assert len(shop.computer.sent("aws.look")) == before + 1


def _run(project_id: str) -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(), project_id=uuid.UUID(project_id), created_by=USER, configuration={}, fence_token=None, stages=[],
        created_at=datetime.now(UTC) - timedelta(minutes=5),
    )  # fmt: skip


async def _half_made(shop: Shop) -> str:
    deployment = await shop.start()
    await shop.computer.answers("planned", planned(*MADE))
    assert (await shop.agree(deployment)).status_code == 202
    await shop.computer.answers(
        "failed", {"kind": "opentofu", "phase": "infrastructure apply", "error": "not everything could be made"}
    )
    assert (await shop.read(deployment))["status"] == "failed"
    return deployment


async def _sent(shop: Shop, operation: str, count: int) -> None:
    async with asyncio.timeout(10):
        while len(shop.computer.sent(operation)) < count:
            await asyncio.sleep(0.02)


async def test_what_a_first_deployment_had_made_is_taken_down_by_itself(
    shop: Shop, client: AsyncClient, project_id: str, readiness_app: Any
) -> None:
    await shop.move_to_aws(confirm=True)
    await _half_made(shop)
    async with readiness_app.state.sessionmaker() as session:
        context = {"client": client, "app": readiness_app}
        cleaning = asyncio.create_task(
            leave_nothing_behind(session, _run(project_id), stage="deliver_1", context=context)
        )
        await _sent(shop, "iac.plan", 2)
        assert shop.computer.sent("iac.plan")[-1]["destroy"] is True
        await shop.computer.answers("planned", planned(*GONE, destroys=True))
        await _sent(shop, "iac.apply", 2)
        await shop.computer.answers("applied", {"kind": "opentofu", "applied": True, "healthy": True, "destroys": True})
        assert await cleaning == "What had already been made in AWS is taken down again, so it costs you nothing."
        # Asked once more, there is nothing left to do.
        assert await leave_nothing_behind(session, _run(project_id), stage="deliver_1", context=context) == ""
    places = (await client.get("/api/v1/deployments")).json()["places"]
    assert [one["running"] for one in places if one["project_id"] == project_id] == [None]


async def test_what_worked_once_is_never_taken_down_without_a_person(
    shop: Shop, client: AsyncClient, project_id: str, readiness_app: Any
) -> None:
    await shop.move_to_aws()
    await shop.runs()
    broken = await _half_made(shop)
    async with readiness_app.state.sessionmaker() as session:
        said = await leave_nothing_behind(
            session, _run(project_id), stage="deliver_1", context={"client": client, "app": readiness_app}
        )
    assert "may cost money" in said and "Something has worked in staging before" in said and "under Deployments" in said
    assert not any(asked.get("destroy") for asked in shop.computer.sent("iac.plan"))
    # Nor does the plan of an ordinary removal go on by itself.
    await client.post(f"{shop.at}/{broken}/take-down", json={"confirm": "staging"})
    await shop.computer.answers("planned", planned(*GONE, destroys=True))
    assert (await client.get(shop.at)).json()["deployments"][0]["status"] == "planned"


async def test_two_projects_of_one_name_have_nothing_in_common_in_the_account(
    shop: Shop, client: AsyncClient, project_id: str
) -> None:
    await shop.move_to_aws()
    await shop.runs()
    named = shop.computer.sent("iac.plan")[0]["project_name"]
    # Another one with the same name comes later. What runs keeps its name, or all of it would be made anew.
    twin = await client.post(
        "/api/v1/projects", json={"name": "Indexed Subject", "path": f"/srv/{uuid.uuid4().hex[:8]}"}
    )
    assert twin.status_code == 201
    await shop.start()
    assert shop.computer.sent("iac.plan")[-1]["project_name"] == named


async def test_the_second_of_one_name_gets_its_own(shop: Shop, client: AsyncClient, project_id: str) -> None:
    twin = await client.post(
        "/api/v1/projects", json={"name": "indexed-subject", "path": f"/srv/{uuid.uuid4().hex[:8]}"}
    )
    await shop.move_to_aws()
    await shop.start()
    named = shop.computer.sent("iac.plan")[0]["project_name"]
    assert named == f"indexed-subject-{project_id[:8]}"
    await client.request(
        "DELETE", f"/api/v1/projects/{twin.json()['id']}", json={"confirm_name": "indexed-subject", "reason": "x"}
    )
    await shop.computer.answers("planned", planned(*MADE))
    await shop.start()
    assert shop.computer.sent("iac.plan")[-1]["project_name"] == named, "also when the other one is gone"
