# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""A deployment to AWS from the button to its end: worked out, priced, agreed to, watched, changed, gone back, taken down."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.auth.dependencies import require_principal
from src.deployments.infrastructure import in_words, only_a_new_version
from src.deployments.watchman import Watchman
from src.governance.chokepoint import load_policy_parameters, load_rules

from tests.support.consultation import as_answered

from .aws_support import DIGEST, MADE, NEW_VERSION, SEEN, Computer, applied, planned
from .engineer_support import FILES, Provider, ensure_user, frames, index_project
from .test_cloud_accounts import computer, connect, environment  # noqa: F401 - the computer with the agent on it
from .test_engineer_plans import ACCOUNTS, BRIEF, CONSULTATION, _started, _step
from .test_plan_runs import DOCKERFILE, provider, readiness_app  # noqa: F401 - the app with real policies and an agent
from .wiring import wires

#: The module that `agent/internal/executor/pretend_aws_test.go` carries out against a simulated AWS.
SHOP = (Path(__file__).resolve().parents[3] / "agent/internal/executor/testdata/shop/infra/main.tf").read_text("utf-8")
IN_AWS = {
    "decisions": ACCOUNTS,
    "files": [
        {"path": "Dockerfile", "purpose": "Builds the image", "needed": True},
        {"path": "infra/main.tf", "purpose": "Everything it needs in AWS"},
    ],
    "delivery": [
        {
            "kind": "opentofu",
            "title": "Run it on AWS",
            "files": ["infra/main.tf"],
            "settings": {
                "directory": "infra",
                "cloud": "aws",
                "environment": ["SESSION_SECRET"],
                "images": [{"name": "web", "dockerfile": "Dockerfile", "context": "."}],
            },
        },
        {
            "kind": "docker",
            "title": "Run it here",
            "files": ["Dockerfile"],
            "settings": {"context": ".", "container_port": 4100},
        },
    ],
}
#: Whatever order a plan was made in, the user's own computer comes first, and what costs money after it.
TO_AWS = 1


class Shop:
    """One project with a plan for AWS, and the addresses of what is done with it."""

    def __init__(self, client: AsyncClient, project_id: str, plan: str, computer: Computer) -> None:
        self.client, self.project_id, self.plan, self.computer = client, project_id, plan, computer
        self.at = f"/api/v1/projects/{project_id}/deployments"
        self.environment = ""
        self.account = ""

    async def move_to_aws(self, *, name: str = "staging", confirm: bool = False) -> None:
        self.computer.says["aws.look"] = SEEN | {"state_ready": True}
        self.account = (await connect(self.client, self.project_id, kind="profile", profile="work"))["id"]
        self.environment = await environment(self.client, self.project_id, name, requires_approval=confirm)
        placed = await self.client.put(
            f"/api/v1/projects/{self.project_id}/cloud/places/{self.environment}",
            json={"account_id": self.account, "region": "us-east-1"},
        )
        assert placed.status_code == 200, placed.text

    async def deploy(self, **more: Any) -> Any:
        return await self.client.post(
            self.at, json={"environment_id": self.environment, "plan_id": self.plan, "step": TO_AWS, **more}
        )

    async def start(self) -> str:
        started = await self.deploy()
        assert started.status_code == 202, started.text
        return str(started.json()["deployment"]["id"])

    async def read(self, deployment: str) -> dict[str, Any]:
        return dict((await self.client.get(f"{self.at}/{deployment}")).json())

    async def agree(self, deployment: str, digest: str = DIGEST) -> Any:
        return await self.client.post(f"{self.at}/{deployment}/apply", json={"plan_digest": digest})

    async def runs(self) -> str:
        """A deployment that was made and works."""
        deployment = await self.start()
        await self.computer.answers("planned", planned(*MADE))
        assert (await self.agree(deployment)).status_code == 202
        await self.computer.answers("applied", applied())
        assert (await self.read(deployment))["status"] == "applied"
        return deployment


@pytest_asyncio.fixture
async def shop(client: AsyncClient, project_id: str, provider: Provider, computer: Computer) -> Shop:
    plan = await _started(client, project_id)
    provider.answers = [as_answered(CONSULTATION), json.dumps(IN_AWS), BRIEF]
    await _step(client, plan["id"], "consult")
    await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"decide_for_me": True})
    assert (await _step(client, plan["id"], "files"))[-1][0] == "complete"
    return Shop(client, project_id, str(plan["id"]), computer)


async def _places(shop: Shop) -> list[dict[str, Any]]:
    everywhere = (await shop.client.get("/api/v1/deployments")).json()["places"]
    return [place for place in everywhere if place["project_id"] == shop.project_id]


async def _told(client: AsyncClient, project_id: str) -> list[tuple[str, str]]:
    listed = (await client.get(f"/api/v1/projects/{project_id}/notifications")).json()
    return [(n["kind"], n["body"]) for n in listed["notifications"]]


# ── the plan and its yes ──────────────────────────────────────────────────────


async def test_it_has_to_be_said_where_it_goes(client: AsyncClient, project_id: str, shop: Shop) -> None:
    shop.environment = await environment(client, project_id)
    refused = await shop.deploy()
    assert refused.status_code == 409 and refused.json()["type"].endswith("/cloud-needed")
    assert "Choose the account and the region for staging first" in refused.json()["detail"]
    assert (await client.get(shop.at)).json() == {"deployments": []} and shop.computer.commands == []


@wires("infrastructure_plans")
async def test_nothing_is_made_before_somebody_has_seen_what_it_costs(
    client: AsyncClient, project_id: str, shop: Shop, readiness_app: Any
) -> None:
    await shop.move_to_aws(name="live", confirm=True)
    stored = await client.put(
        f"/api/v1/projects/{project_id}/environments/{shop.environment}/variables",
        json={"key": "SESSION_SECRET", "value": "a-real-looking-secret", "is_secret": True},
    )
    assert stored.status_code == 200, stored.text
    deployment = await shop.start()
    [asked] = shop.computer.sent("iac.plan")
    assert asked["aws"]["profile"] == "work" and asked["aws"]["region"] == "us-east-1"
    assert asked["aws"]["state_bucket"] == SEEN["state_bucket"]
    assert asked["variables"] == {"SESSION_SECRET": "a-real-looking-secret"}
    assert (asked["directory"], asked["environment_name"]) == ("infra", "live")
    # Other tests leave projects of the same name behind, and then this one has its id in its name. See `naming`.
    assert asked["project_name"] in {"indexed-subject", f"indexed-subject-{project_id[:8]}"}
    assert asked["images"] == [{"name": "web", "dockerfile": "Dockerfile"}]
    waiting = await shop.read(deployment)
    assert (waiting["status"], waiting["change_set_id"], waiting["healthy"]) == ("planning", None, None)

    await shop.computer.answers("planned", planned(*MADE))
    seen = await shop.read(deployment)
    assert seen["status"] == "planned" and seen["report"]["estimate"]["monthly"] == 41.51
    [(kind, body)] = await _told(client, project_id)
    assert kind == "approval_required" and "live is worked out: 2 to create, about $41.51 a month" in body

    other = await shop.agree(deployment, "e" * 64)
    assert other.status_code == 409 and shop.computer.sent("iac.apply") == []
    agreed = await shop.agree(deployment)
    assert agreed.status_code == 202 and agreed.json()["status"] == "applying", agreed.text
    [doing] = shop.computer.sent("iac.apply")
    assert doing["plan_digest"] == DIGEST and doing["aws"] == asked["aws"] and doing["variables"] == asked["variables"]
    assert (await shop.agree(deployment)).status_code == 409, "it is being done already"

    await shop.computer.answers("applied", applied())
    done = await shop.read(deployment)
    assert (done["status"], done["healthy"], done["stable"]) == ("applied", True, True)
    assert done["report"]["actions"] == MADE and done["report"]["estimate"]["monthly"] == 41.51, (
        "it stays in the history"
    )
    assert "It answers at https://shop.example." in (await _told(client, project_id))[0][1]
    [event] = (await client.get(f"{shop.at}/{deployment}/events")).json()["events"]
    assert (event["what"], event["status"], event["by"]) == ("deployed", "applied", "Tester")
    assert event["said"] == "Saw the plan: 2 to create, about $41.51 a month."
    async with readiness_app.state.sessionmaker() as session:
        written = (
            await session.execute(
                text(
                    "SELECT (SELECT string_agg(c::text, '') FROM change_sets c) || (SELECT string_agg(d::text, '') FROM deployments d) "
                    "|| (SELECT string_agg(a::text, '') FROM audit_events a)"
                )
            )
        ).scalar_one()
    assert "a-real-looking-secret" not in written


async def test_a_plan_can_be_answered_with_no(
    client: AsyncClient, project_id: str, shop: Shop, readiness_app: Any
) -> None:
    await shop.move_to_aws()
    deployment = await shop.start()
    no = f"{shop.at}/{deployment}/turn-down"
    assert (await client.post(no)).status_code == 409, "it is still being worked out"
    await shop.computer.answers("planned", planned(*MADE))
    refused = await client.post(no)
    assert refused.status_code == 200 and refused.json()["status"] == "discarded", refused.text
    assert (await client.post(no)).status_code == 409
    assert (await shop.agree(deployment)).status_code == 409 and shop.computer.sent("iac.apply") == []
    async with readiness_app.state.sessionmaker() as session:
        said = (
            await session.execute(
                text("SELECT reason FROM audit_events WHERE action = 'deployment_turned_down' AND project_id = :p"),
                {"p": project_id},
            )
        ).scalar_one()
    assert said == "Said no to a plan for staging: 2 to create, about $41.51 a month."
    assert await shop.start() != deployment, "it can be worked out again at once"


async def test_a_new_version_of_what_runs_goes_on_by_itself(shop: Shop, client: AsyncClient, project_id: str) -> None:
    await shop.move_to_aws()
    first = await shop.runs()
    second = await shop.start()
    await shop.computer.answers("planned", planned(*NEW_VERSION, now=41.51))
    going = await shop.read(second)
    assert going["status"] == "applying" and len(shop.computer.sent("iac.apply")) == 2
    await shop.computer.answers("applied", applied())
    [event] = (await client.get(f"{shop.at}/{second}/events")).json()["events"]
    assert event["by"] == "Tester" and event["said"] is None

    # The same plan where somebody wants to be asked, and one that costs more where nobody does, both wait.
    third = await shop.start()
    await shop.computer.answers("planned", planned(*NEW_VERSION, monthly=60, now=41.51))
    assert (await shop.read(third))["status"] == "planned"
    await client.patch(
        f"/api/v1/projects/{project_id}/environments/{shop.environment}", json={"requires_approval": True}
    )
    fourth = await shop.start()
    await shop.computer.answers("planned", planned(*NEW_VERSION, now=41.51))
    assert (await shop.read(fourth))["status"] == "planned"
    assert (await shop.read(third))["status"] == "discarded", "the agent keeps one plan for a place, the newest"
    assert (await shop.agree(third)).status_code == 409
    history = [d["status"] for d in (await client.get(shop.at)).json()["deployments"]]
    assert history == ["planned", "discarded", "applied", "applied"] and first != second


async def test_a_plan_without_a_change_only_looks_whether_it_runs(shop: Shop) -> None:
    await shop.move_to_aws(confirm=True)
    await shop.runs()
    again = await shop.start()
    await shop.computer.answers("planned", planned(now=41.51))
    assert (await shop.read(again))["status"] == "applying", "nobody has to agree to nothing"
    await shop.computer.answers("degraded", applied(healthy=False, phase="start", error="web: it keeps stopping"))
    ended = await shop.read(again)
    assert (ended["status"], ended["stable"]) == ("degraded", False)


@pytest.mark.parametrize(
    "told", ["by the agent", "by an error of the agent", "by nobody", "by one that was started again"]
)
async def test_a_plan_that_could_not_be_worked_out_ends(
    shop: Shop, client: AsyncClient, project_id: str, readiness_app: Any, told: str
) -> None:
    await shop.move_to_aws()
    deployment, hub = await shop.start(), readiness_app.state.agent_hub
    command_id = shop.computer.commands[-1]["command_id"]
    if told == "by the agent":
        why, report = "infra/main.tf line 3: no such argument", {"phase": "infrastructure plan"}
        await shop.computer.answers("failed", report | {"error": why, "kind": "opentofu"})
    elif told == "by an error of the agent":
        why = "the module directory is outside the workspace root"
        await hub._on_failure({"command_id": command_id, "message": why})  # noqa: SLF001 - what its socket calls
    elif told == "by one that was started again":
        why, agent, redis = "disconnected before reporting a result", uuid.uuid4(), readiness_app.state.redis
        async with readiness_app.state.sessionmaker() as session:
            await session.execute(
                text("UPDATE deployments SET created_at = now() - interval '50 seconds' WHERE id = :d"),
                {"d": deployment},
            )
            await session.commit()
        await redis.set(f"forgeops:agentsession:{agent}", "connected", ex=60)
        await redis.set(f"forgeops:cmddevice:{command_id}", f"{agent} {time.time() - 50}", ex=60)
        await redis.set(f"forgeops:agentstarted:{agent}", str(time.time() - 300), ex=60)
        assert await hub.settle_unanswered_commands() == 0, "the same agent is still at it"
        await redis.set(f"forgeops:agentstarted:{agent}", str(time.time() - 20), ex=60)
        assert await hub.settle_unanswered_commands() == 1
    else:
        why = "disconnected before reporting a result"
        async with readiness_app.state.sessionmaker() as session:
            await session.execute(
                text("UPDATE deployments SET created_at = now() - interval '5 minutes' WHERE id = :d"),
                {"d": deployment},
            )
            await session.commit()
        await readiness_app.state.redis.set(f"forgeops:cmddevice:{command_id}", str(uuid.uuid4()), ex=60)
        assert await hub.settle_unanswered_commands() == 1
    ended = await shop.read(deployment)
    assert ended["status"] == "failed" and why in ended["report"]["error"]
    assert (await _told(client, project_id))[0][0] == "deploy_failed"
    assert (await shop.start()) != deployment


async def test_an_agent_that_is_not_there_leaves_no_half_deployment(
    shop: Shop, client: AsyncClient, readiness_app: Any
) -> None:
    await shop.move_to_aws()
    readiness_app.state.governance_chokepoint._sink = readiness_app.state.agent_hub  # noqa: SLF001 - nobody is connected
    assert (await shop.deploy()).status_code == 409
    assert (await client.get(shop.at)).json() == {"deployments": []}


# ── what can be done with it ──────────────────────────────────────────────────


async def test_going_back_runs_the_images_of_that_deployment(shop: Shop, client: AsyncClient) -> None:
    await shop.move_to_aws()
    first = await shop.runs()
    second = await shop.start()
    await shop.computer.answers("planned", planned(*NEW_VERSION, now=41.51))
    await shop.computer.answers("degraded", applied(healthy=False, phase="start", error="web: exit code 7"))
    refused = await client.post(f"{shop.at}/{second}/go-back")
    assert refused.status_code == 422 and "did not work" in refused.json()["detail"]
    target = (await client.get(f"{shop.at}/rollback-target?environment_id={shop.environment}")).json()["target"]
    assert target["id"] == first
    back = await client.post(f"{shop.at}/{first}/go-back")
    assert back.status_code == 202, back.text
    asked = shop.computer.sent("iac.plan")[-1]
    assert asked["versions"] == planned()["images"] and back.json()["deployment"]["delivery"]["went_back_to"] == first


async def test_taking_it_down_is_shown_first_and_asked_twice(shop: Shop, client: AsyncClient) -> None:
    await shop.move_to_aws(name="demo")
    deployment = await shop.runs()
    assert (await client.post(f"{shop.at}/{deployment}/take-down", json={"confirm": "yes"})).status_code == 422
    started = await client.post(f"{shop.at}/{deployment}/take-down", json={"confirm": "demo"})
    assert started.status_code == 202, started.text
    assert shop.computer.sent("iac.plan")[-1]["destroy"] is True
    end = started.json()["deployment"]["id"]
    gone = [a | {"action": "delete"} for a in MADE]
    await shop.computer.answers("planned", planned(*gone, monthly=0, now=41.51, destroys=True))
    assert (await shop.read(end))["status"] == "planned", "even where nobody else is asked"
    moved = {"account_id": shop.account, "region": "eu-central-1"}
    place = f"/api/v1/projects/{shop.project_id}/cloud/places/{shop.environment}"
    refused = await client.put(place, json=moved)
    assert refused.status_code == 422 and "already runs in us-east-1" in refused.json()["detail"]
    assert (await shop.agree(end)).status_code == 202
    await shop.computer.answers("destroyed", planned(*gone, destroys=True, applied=True, healthy=True))
    [event] = (await client.get(f"{shop.at}/{end}/events")).json()["events"]
    assert (event["what"], event["said"]) == ("taken down", "Saw the plan: 2 to delete, about $0.00 a month.")
    [shown] = await _places(shop)
    assert shown["running"] is None and shown["newest"]["id"] == end and shown["deployments"] == 2
    assert (await client.put(place, json=moved)).status_code == 200, "nothing is left behind any more"


async def test_nothing_that_costs_money_is_forgotten(shop: Shop, client: AsyncClient) -> None:
    """Without its environment or its project nobody could find it any more, and AWS would go on charging for it."""
    await shop.move_to_aws(name="demo")
    deployment = await shop.runs()
    environment = f"/api/v1/projects/{shop.project_id}/environments/{shop.environment}"
    project = f"/api/v1/projects/{shop.project_id}"
    gone = {"confirm_name": "indexed-subject", "reason": "it is not needed any more"}
    for answer in (await client.delete(environment), await client.request("DELETE", project, json=gone)):
        assert answer.status_code == 422 and "Take it down first" in answer.json()["detail"], answer.text
    end = (await client.post(f"{shop.at}/{deployment}/take-down", json={"confirm": "demo"})).json()["deployment"]["id"]
    await shop.computer.answers("planned", planned({**MADE[0], "action": "delete"}, monthly=0, destroys=True))
    await shop.agree(end)
    await shop.computer.answers("destroyed", applied(destroys=True))
    # What was deployed to it is history now, and does not keep it.
    assert (await client.delete(environment)).status_code == 200
    assert (await client.get(shop.at)).json() == {"deployments": []}
    assert (await client.request("DELETE", project, json=gone)).status_code == 200


async def test_what_was_tested_is_what_is_promoted(shop: Shop, client: AsyncClient) -> None:
    """The same images go on, as long as both environments share a registry. Elsewhere they are built once more."""
    await shop.move_to_aws()
    await shop.runs()
    live = await environment(client, shop.project_id, "live")
    promote = f"/api/v1/projects/{shop.project_id}/releases/promote"
    body = {"source_environment_id": shop.environment}
    refused = await client.post(promote, json=body)
    assert refused.status_code == 409 and "Choose the account and the region for live first" in refused.json()["detail"]
    place = f"/api/v1/projects/{shop.project_id}/cloud/places/{live}"
    for region, versions in (("us-east-1", planned()["images"]), ("eu-west-1", None)):
        await client.put(place, json={"account_id": shop.account, "region": region})
        started = await client.post(promote, json=body)
        assert started.status_code == 202 and started.json()["deployment"]["status"] == "planning", started.text
        asked = shop.computer.sent("iac.plan")[-1]
        assert (asked["environment_name"], asked["aws"]["region"]) == ("live", region)
        assert asked.get("versions") == versions and asked["images"][0]["dockerfile"] == "Dockerfile"


async def test_it_can_be_looked_at_and_looked_after(shop: Shop, client: AsyncClient) -> None:
    await shop.move_to_aws(name="demo", confirm=True)
    deployment = await shop.runs()
    parts = [{"address": "aws_ecs_service.web", "name": "web", "state": "running 1 of 1", "healthy": True}]

    def observe(args: dict[str, Any]) -> dict[str, Any]:
        if args.get("logs_of"):
            return {"log": f"lines of {args['logs_of']}"}
        return {"parts": parts, "address": "https://shop.example", "asked": [args["load"], args["costs"]]}

    shop.computer.says["aws.observe"] = observe
    at = f"{shop.at}/{deployment}"
    now = (await client.get(f"{at}/now?busy=true&costs=true")).json()
    assert now["kind"] == "aws" and now["parts"] == parts and now["asked"] == [True, True]
    log = (await client.get(f"{at}/log?part=aws_ecs_service.web")).json()
    assert log == {"part": "aws_ecs_service.web", "log": "lines of aws_ecs_service.web"}
    shop.computer.says["aws.observe"] = "Your AWS sign-in on this computer has expired."
    refused = await client.get(f"{at}/now")
    assert refused.status_code == 502 and refused.json()["detail"] == "Your AWS sign-in on this computer has expired."

    [asked] = (await client.post(f"{at}/actions", json={"action": "pause"})).json()["asked"]
    # The environment asks for a confirmation, and a pause stops what is live.
    assert asked["status"] == "pending_approval" and shop.computer.sent("aws.action") == []
    await client.patch(
        f"/api/v1/projects/{shop.project_id}/environments/{shop.environment}", json={"requires_approval": False}
    )
    [asked] = (await client.post(f"{at}/actions", json={"action": "restart"})).json()["asked"]
    assert asked["status"] == "applying" and shop.computer.sent("aws.action")[-1]["action"] == "restart"
    assert shop.computer.sent("aws.action")[-1]["directory"] == "infra"
    await shop.computer.answers("nothing", {"error": "There is nothing here that could be started again."})
    events = (await client.get(f"{at}/events")).json()["events"]
    assert [(e["what"], e["status"]) for e in events] == [
        ("deployed", "applied"),
        ("pause", "pending_approval"),
        ("restart", "rolled_back"),
    ]
    assert events[-1]["error"] == "There is nothing here that could be started again."


async def test_a_container_of_this_computer_has_the_same_page(shop: Shop, client: AsyncClient, project_id: str) -> None:
    shop.environment = await environment(client, project_id, requires_approval=False)
    started = await shop.deploy(step=0, auto_approve=True)
    deployment = started.json()["deployment"]["id"]
    await shop.computer.answers(
        "succeeded",
        {
            "kind": "docker",
            "healthy": True,
            "address": "http://localhost:4100",
            "workloads": [{"kind": "container", "name": "shop-web", "ready": True}],
            "images": {"shop-web": "forgeops/shop-web:kept-1"},
        },
    )
    shop.computer.says["docker.inventory"] = {
        "containers": [
            {"name": "shop-web", "state": "running", "status": "Up 3 minutes", "health": "healthy", "cpu_percent": 0.4},
            {"name": "somebody-elses", "state": "running", "status": "Up 2 days"},
        ],
        "observed_at": "2026-12-23T10:00:00Z",
    }
    shop.computer.says["docker.container_logs"] = {"lines": ["listening on 4100"]}
    at = f"{shop.at}/{deployment}"
    [part] = (await client.get(f"{at}/now")).json()["parts"]
    assert (part["name"], part["healthy"], part["figures"]) == ("shop-web", True, {"cpu_percent": 0.4})
    assert (await client.get(f"{at}/log?part=shop-web")).json()["log"] == "listening on 4100"
    [asked] = (await client.post(f"{at}/actions", json={"action": "pause"})).json()["asked"]
    assert asked["target"] == "shop-web"
    assert shop.computer.sent("docker.container_action")[-1]["action"] == "stop"
    back = await client.post(f"{at}/go-back")
    assert back.status_code == 202 and shop.computer.commands[-1]["args"]["delivery"]["versions"] == {
        "shop-web": "forgeops/shop-web:kept-1"
    }
    down = await client.post(f"{at}/take-down", json={"confirm": "staging"})
    assert down.status_code == 202 and shop.computer.commands[-1]["args"]["delivery"]["destroy"] is True


async def test_a_deployment_is_only_found_in_its_own_project(shop: Shop, client: AsyncClient) -> None:
    await shop.move_to_aws()
    deployment = await shop.runs()
    other = (
        await client.post("/api/v1/projects", json={"name": "other", "path": "/srv/other", "settings": {}})
    ).json()["id"]
    at, commands = f"/api/v1/projects/{other}/deployments/{deployment}", len(shop.computer.commands)
    for answer in (
        await client.get(at),
        await client.get(f"{at}/now"),
        await client.get(f"{at}/log?part=web"),
        await client.get(f"{at}/events"),
        await client.post(f"{at}/apply", json={"plan_digest": DIGEST}),
        await client.post(f"{at}/actions", json={"action": "pause"}),
        await client.post(f"{at}/go-back"),
        await client.post(f"{at}/take-down", json={"confirm": "staging"}),
    ):
        assert answer.status_code == 404, answer.text
    assert len(shop.computer.commands) == commands


async def test_what_was_only_half_made_is_still_there(shop: Shop, client: AsyncClient) -> None:
    """It may cost money, so it can be seen and taken down, and the environment does not move away from it."""
    await shop.move_to_aws(name="demo")
    deployment = await shop.start()
    await shop.computer.answers("planned", planned(*MADE))
    await shop.agree(deployment)
    await shop.computer.answers("failed", {"phase": "infrastructure apply", "error": "not everything could be made"})
    [place] = await _places(shop)
    assert place["running"]["id"] == deployment and place["running"]["status"] == "failed"
    moved = await client.put(
        f"/api/v1/projects/{shop.project_id}/cloud/places/{shop.environment}",
        json={"account_id": shop.account, "region": "eu-central-1"},
    )
    assert moved.status_code == 422
    assert (await client.post(f"{shop.at}/{deployment}/take-down", json={"confirm": "demo"})).status_code == 202


async def test_what_aws_refused_an_account_is_remembered(shop: Shop, client: AsyncClient) -> None:
    """AWS tells nobody beforehand that CloudFront wants an account verified. The next website would run into it again."""
    await shop.move_to_aws(name="demo")
    refusal = (
        "AccessDenied: Your account must be verified before you can add new CloudFront resources. Contact Support."
    )
    for _ in range(2):
        await shop.agree(await _planned_again(shop))
        await shop.computer.answers("failed", {"phase": "infrastructure apply", "error": refusal})
    [account] = (await client.get("/api/v1/cloud/accounts")).json()["accounts"]
    assert account["may_not"].count("cloudfront:CreateDistribution") == 1


async def _planned_again(shop: Shop) -> str:
    deployment = await shop.start()
    await shop.computer.answers("planned", planned(*MADE))
    return deployment


async def test_every_environment_shows_what_runs_there_and_what_came_after(shop: Shop) -> None:
    await shop.move_to_aws()
    first = await shop.runs()
    second = await shop.start()
    await shop.computer.answers("failed", {"phase": "infrastructure plan", "error": "no such argument"})
    [place] = await _places(shop)
    assert (place["environment"], place["region"], place["deployments"]) == ("staging", "us-east-1", 2)
    assert place["running"] | {"created_at": None, "completed_at": None} == {
        "id": first,
        "status": "applied",
        "healthy": True,
        "kind": "aws",
        "title": "Run it on AWS",
        "address": "https://shop.example",
        "monthly": 41.51,
        "error": None,
        "created_at": None,
        "completed_at": None,
    }
    assert (place["newest"]["id"], place["newest"]["error"]) == (second, "no such argument")


# ── rules the organisation wrote itself ───────────────────────────────────────


@pytest_asyncio.fixture
async def rule(client: AsyncClient) -> AsyncIterator[Any]:
    """Keeps a rule for one test. Left behind, it would decide about every other one."""
    kept: list[str] = []

    async def keep(rego: str, **more: Any) -> str:
        asked = {"name": f"House rule {len(kept) + 1}", "rego_rules": rego, **more}
        answer = await client.post("/api/v1/policies", json=asked)
        assert answer.status_code == 201, answer.text
        kept.append(answer.json()["id"])
        return kept[-1]

    yield keep
    for one in kept:
        await client.delete(f"/api/v1/policies/{one}")


NOT_IN_DEMO = """default decision := "allow"

decision := "deny" if {
	input.environment == "demo"
	input.operation == "iac.apply"
}

reason := "The demo is on Tuesday."
"""


async def test_a_rule_counts_from_the_moment_it_is_saved(shop: Shop, rule: Any) -> None:
    await shop.move_to_aws(name="demo", confirm=True)
    kept = await rule(NOT_IN_DEMO)
    deployment = await shop.start()
    await shop.computer.answers("planned", planned(*MADE))
    refused = await shop.agree(deployment)
    assert refused.status_code == 403 and refused.json()["type"].endswith("/policy-denied")
    assert "House rule 1: The demo is on Tuesday." in refused.json()["detail"]
    assert (await shop.read(deployment))["status"] == "planned" and shop.computer.sent("iac.apply") == []
    await shop.client.patch(f"/api/v1/policies/{kept}", json={"enabled": False})
    assert (await shop.agree(deployment)).status_code == 202


async def test_a_rule_can_ask_for_a_second_person(shop: Shop, rule: Any, readiness_app: Any) -> None:
    """Whoever wants the change has seen the plan. That is one person."""
    await shop.move_to_aws(name="demo", confirm=True)
    await rule('default decision := "allow"\n\ndecision := "require_second_person" if input.operation == "iac.apply"\n')
    deployment = await shop.start()
    await shop.computer.answers("planned", planned(*MADE))
    alone = await shop.agree(deployment)
    assert alone.status_code == 403 and alone.json()["type"].endswith("/approval-forbidden")
    assert "somebody else than the one who asked for it has to say yes: House rule 1" in alone.json()["detail"]
    waiting = await shop.read(deployment)
    assert waiting["status"] == "pending_approval" and shop.computer.sent("iac.apply") == []

    seen = (await shop.client.get(f"/api/v1/approvals/{waiting['change_set_id']}")).json()
    assert (seen["environment"], seen["because"], seen["deployment_id"]) == ("demo", "House rule 1", deployment)

    async def once_more() -> tuple[str, str]:
        again = await shop.start()
        await shop.computer.answers("planned", planned(*MADE))
        assert (await shop.agree(again)).status_code == 403
        return again, (await shop.read(again))["change_set_id"]

    refused = await shop.client.post(
        f"/api/v1/approvals/{waiting['change_set_id']}/reject", json={"comment": "not now"}
    )
    assert refused.status_code == 200, refused.text
    assert (await shop.read(deployment))["status"] == "discarded", "nobody goes on waiting for it"
    replaced, unanswered = await once_more()
    deployment, change_set = await once_more()
    assert (await shop.read(replaced))["status"] == "discarded", "the agent keeps the newest plan only"
    late = await shop.client.post(f"/api/v1/approvals/{unanswered}/approve", json={})
    assert late.status_code == 409 and shop.computer.sent("iac.apply") == []

    other = uuid.uuid4()
    await ensure_user(readiness_app, user_id=other, email=f"{other}@example.invalid", subject=f"other-{other}")
    before = readiness_app.dependency_overrides[require_principal]
    readiness_app.dependency_overrides[require_principal] = lambda: replace(before(), user_id=other)
    agreed = await shop.client.post(f"/api/v1/approvals/{change_set}/approve", json={})
    readiness_app.dependency_overrides[require_principal] = before
    assert agreed.status_code == 200, agreed.text
    assert len(shop.computer.sent("iac.apply")) == 1
    await shop.computer.answers("applied", applied())
    assert (await shop.read(deployment))["status"] == "applied"


async def test_a_new_version_waits_when_a_rule_wants_somebody_to_look(shop: Shop, rule: Any) -> None:
    """In an environment without confirmation it would go on by itself."""
    await shop.move_to_aws()
    await shop.runs()
    await rule('default decision := "allow"\n\ndecision := "require_approval" if input.operation == "iac.apply"\n')
    newer = await shop.start()
    await shop.computer.answers("planned", planned(*NEW_VERSION, now=41.51))
    waiting = await shop.read(newer)
    assert waiting["status"] == "pending_approval" and len(shop.computer.sent("iac.apply")) == 1
    agreed = await shop.client.post(f"/api/v1/approvals/{waiting['change_set_id']}/approve", json={})
    assert agreed.status_code == 200 and len(shop.computer.sent("iac.apply")) == 2


async def test_rules_are_about_changes_and_about_ones_own(shop: Shop, rule: Any, readiness_app: Any) -> None:
    await shop.move_to_aws(name="demo", confirm=True)
    deployment = await shop.runs()
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO policies (id, tenant_id, name, engine, rego_rules, enabled, parameters) VALUES (:id, :tenant, "
                "'Theirs', 'rego', 'decision := \"deny\"', true, '{\"blocked_weekdays\": [\"Monday\"]}'::jsonb)"
            ),
            {"id": uuid.uuid4(), "tenant": uuid.uuid4()},
        )
        await session.commit()
        assert await load_policy_parameters(session, uuid.UUID(shop.project_id)) == {}
        assert await load_rules(session, uuid.UUID(shop.project_id)) == []
    try:
        await shop.runs()  # nobody else's rule is asked
        await rule('decision := "deny"\n')
        shop.computer.says["aws.observe"] = {"parts": [_part(True, "1 of 1 running")]}
        now = await shop.client.get(f"{shop.at}/{deployment}/now")
        assert now.status_code == 200 and now.json()["parts"], "looking changes nothing, so no rule can forbid it"
        stopped = await shop.client.post(f"{shop.at}/{deployment}/actions", json={"action": "restart"})
        assert stopped.status_code == 403 and "House rule 1" in stopped.json()["detail"]
    finally:
        async with readiness_app.state.sessionmaker() as session:
            await session.execute(text("DELETE FROM policies WHERE name = 'Theirs'"))
            await session.commit()


# ── when nobody is looking ────────────────────────────────────────────────────


def _part(healthy: bool | None, state: str, **more: Any) -> dict[str, Any]:
    return {
        "address": "aws_ecs_service.web",
        "type": "aws_ecs_service",
        "name": "web",
        "state": state,
        "healthy": healthy,
    } | more


@pytest_asyncio.fixture
async def watchman(readiness_app: Any, shop: Shop) -> Watchman:
    state = readiness_app.state
    async for key in state.redis.scan_iter("forgeops:watch:*"):
        await state.redis.delete(key)
    async with state.sessionmaker() as session:  # what other tests left is not this one's to look after
        await session.execute(
            text("UPDATE agent_devices SET last_seen = now() - interval '1 day' WHERE project_id <> :p"),
            {"p": shop.project_id},
        )
        await session.commit()
    return Watchman(
        sessionmaker=state.sessionmaker,
        redis=state.redis,
        settler=state.infrastructure_plans._settler,  # noqa: SLF001 - the composed one
        environments=state.environment_service,
        chokepoint=lambda: state.governance_chokepoint,
        healer=state.incident_healer,
    )


async def _runs_here(shop: Shop, app: Any, kind: str, workloads: list[dict[str, Any]], **more: Any) -> str:
    """A deployment that worked, on the computer or in a cluster."""
    shop.environment = await environment(shop.client, shop.project_id, "demo", requires_approval=False)
    deployment = uuid.uuid4()
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO deployments (id, project_id, environment_id, tenant_id, status, healthy, stable, manifests, "
                "manifest_digest, namespace, cluster_context, report, delivery, requested_by, completed_at) "
                "SELECT :i, p.id, :e, p.tenant_id, 'applied', true, true, CAST(:m AS jsonb), 'sha256:x', 'shop', :context, "
                "CAST(:r AS jsonb), CAST(:d AS jsonb), :u, now() FROM projects p WHERE p.id = :p"
            ),
            {
                "i": deployment,
                "p": shop.project_id,
                "e": shop.environment,
                "m": json.dumps([f"{kind}.yaml"]),
                "context": "kind-shop" if kind == "kubernetes" else None,
                "r": json.dumps({"kind": kind, "workloads": workloads, **more}),
                "d": json.dumps({"kind": kind, "title": "Run it"}),
                "u": app.dependency_overrides[require_principal]().user_id,
            },
        )
        await session.commit()
    return str(deployment)


def _asked(shop: Shop, operation: str) -> list[dict[str, Any]]:
    return [{k: v for k, v in args.items() if k != "change_set_id"} for args in shop.computer.sent(operation)]


@wires("incident_healer")
async def test_a_container_that_does_not_answer_is_started_again(
    shop: Shop, client: AsyncClient, watchman: Watchman, readiness_app: Any
) -> None:
    """Docker starts one again that has ended. One that runs and does not answer, it only calls unhealthy."""
    deployment = await _runs_here(shop, readiness_app, "docker", [{"kind": "container", "name": "web"}])
    says, one = (
        shop.computer.says,
        {"name": "web", "state": "running", "status": "Up 2 days (healthy)", "health": "healthy"},
    )
    says["docker.inventory"] = {"containers": [one]}
    assert await watchman.round() == 0
    says["docker.inventory"] = {"containers": [one | {"status": "Up 2 days (unhealthy)", "health": "unhealthy"}]}
    assert (await watchman.round(), await watchman.round()) == (0, 1)
    assert (await shop.read(deployment))["status"] == "degraded"
    assert _asked(shop, "docker.container_action") == [{"action": "restart", "container": "web"}]

    [incident] = (await client.get(f"/api/v1/projects/{shop.project_id}/incidents")).json()["incidents"]
    assert incident["source"] == "container_exit" and "web" in incident["title"]
    log = f"/api/v1/incidents/{incident['id']}/healing"
    assert [a["state"] for a in (await client.get(log)).json()["actions"]] == ["executing"]
    await shop.computer.answers("applied", {"action": "restart"}, command=shop.computer.last("docker.container_action"))
    assert [a["state"] for a in (await client.get(log)).json()["actions"]] == ["succeeded"]
    await watchman.round()
    assert len(shop.computer.sent("docker.container_action")) == 1, "not again so soon"

    says["docker.inventory"] = {"containers": [one]}
    assert await watchman.round() == 1
    assert (await client.get(f"/api/v1/projects/{shop.project_id}/incidents")).json()["incidents"] == []


@pytest.mark.parametrize("status", ["Exited (0) 2 hours ago", "Exited (137) 2 hours ago", "Exited (143) 2 hours ago"])
async def test_what_somebody_stopped_stays_stopped(
    shop: Shop, watchman: Watchman, readiness_app: Any, status: str
) -> None:
    deployment = await _runs_here(shop, readiness_app, "docker", [{"kind": "container", "name": "web"}])
    shop.computer.says["docker.inventory"] = {"containers": [{"name": "web", "state": "exited", "status": status}]}
    assert (await watchman.round(), await watchman.round()) == (0, 0)
    assert (await shop.read(deployment))["status"] == "applied" and not shop.computer.sent("docker.container_action")


async def test_a_job_that_is_done_is_nothing_that_broke(shop: Shop, watchman: Watchman, readiness_app: Any) -> None:
    parts = [{"kind": "container", "name": "prepare"}, {"kind": "container", "name": "web"}]
    deployment = await _runs_here(shop, readiness_app, "compose", parts, stack="shop")
    known = {"compose_project": "shop", "state": "running", "status": "Up 2 days"}
    job = known | {
        "name": "shop-prepare-1",
        "compose_service": "prepare",
        "state": "exited",
        "status": "Exited (0) 2 days ago",
    }
    web = known | {"name": "shop-web-1", "compose_service": "web"}
    shop.computer.says["docker.inventory"] = {"containers": [job, web]}
    assert (await watchman.round(), await watchman.round()) == (0, 0)
    crashed = web | {"state": "exited", "status": "Exited (1) 1 minute ago"}
    shop.computer.says["docker.inventory"] = {"containers": [job, crashed]}
    assert (await watchman.round(), await watchman.round()) == (0, 1)
    assert (await shop.read(deployment))["report"]["error"] == "web: Exited (1) 1 minute ago"
    assert _asked(shop, "docker.container_action") == [{"action": "restart", "container": "shop-web-1"}]


async def test_a_workload_in_a_cluster_is_seen_as_it_is_now(shop: Shop, watchman: Watchman, readiness_app: Any) -> None:
    deployment = await _runs_here(
        shop, readiness_app, "kubernetes", [{"kind": "deployment", "name": "web", "ready": True}]
    )

    def cluster(ready: int, desired: int = 3, *pods: dict[str, Any]) -> dict[str, Any]:
        workload = {"namespace": "shop", "kind": "Deployment", "name": "web"}
        return {"workloads": [workload | {"desired_replicas": desired, "ready_replicas": ready}], "pods": list(pods)}

    says = shop.computer.says
    says["kubernetes.inventory"] = cluster(3)
    now = (await shop.client.get(f"{shop.at}/{deployment}/now")).json()
    assert now["parts"] == [
        {"name": "web", "type": "deployment", "state": "3 of 3 ready", "healthy": True, "detail": ""}
    ]
    assert shop.computer.sent("kubernetes.inventory")[0] == {"namespace": "shop", "context": "kind-shop"}
    assert await watchman.round() == 0

    says["kubernetes.inventory"] = cluster(0, 0)
    assert (await shop.client.get(f"{shop.at}/{deployment}/now")).json()["paused"] is True
    assert (await watchman.round(), await watchman.round()) == (0, 0), "scaled to nothing on purpose"

    says["kubernetes.inventory"] = cluster(
        1, 3, {"namespace": "shop", "name": "web-6b-x2", "reason": "CrashLoopBackOff"}
    )
    assert (await watchman.round(), await watchman.round()) == (0, 1)
    assert (await shop.read(deployment))["report"]["error"] == "web: 1 of 3 ready, CrashLoopBackOff"
    [restart] = _asked(shop, "kubernetes.workload_action")
    assert restart == {
        "action": "restart",
        "kind": "deployment",
        "name": "web",
        "namespace": "shop",
        "context": "kind-shop",
    }


async def test_a_paused_workload_comes_back_with_as_many_copies(
    shop: Shop, readiness_app: Any, watchman: Watchman
) -> None:
    deployment = await _runs_here(
        shop, readiness_app, "kubernetes", [{"kind": "deployment", "name": "web", "ready": True}]
    )
    there = {"namespace": "shop", "kind": "Deployment", "name": "web", "desired_replicas": 3, "ready_replicas": 3}
    shop.computer.says["kubernetes.inventory"] = lambda _args: {"workloads": [there]}

    async def act(action: str) -> dict[str, Any]:
        asked = await shop.client.post(f"{shop.at}/{deployment}/actions", json={"action": action})
        assert asked.status_code == 202, asked.text
        await shop.computer.answers(
            "applied", {"healthy": True}, command=shop.computer.last("kubernetes.workload_action")
        )
        return _asked(shop, "kubernetes.workload_action")[-1]

    assert (await act("pause"))["replicas"] == 0
    there |= {"desired_replicas": 0, "ready_replicas": 0}
    assert (await act("pause"))["replicas"] == 0, "a second pause must not forget how many there were"
    assert (await act("resume"))["replicas"] == 3


async def test_something_that_breaks_later_is_noticed_and_told(
    shop: Shop, client: AsyncClient, watchman: Watchman
) -> None:
    await shop.move_to_aws(name="demo", confirm=True)
    deployment, says = await shop.runs(), shop.computer.says
    says["aws.observe"] = {"parts": [_part(True, "1 of 1 running")]}
    assert await watchman.round() == 0
    broken = _part(False, "0 of 1 running", detail="exit code 7", evidence="cannot find the orders table")
    says["aws.observe"] = {"parts": [broken]}
    assert await watchman.round() == 0, "once can be a container that is being replaced"
    assert (await shop.read(deployment))["status"] == "applied"
    assert await watchman.round() == 1
    seen = await shop.read(deployment)
    assert (seen["status"], seen["healthy"], seen["stable"]) == ("degraded", False, False)
    assert seen["report"]["error"] == "web: exit code 7" and seen["report"]["estimate"]["monthly"] == 41.51
    assert seen["report"]["logs"] == {"web": "cannot find the orders table"}
    assert (await _told(client, shop.project_id))[0] == ("deploy_failed", "It worked, and stopped. web: exit code 7")
    incidents = f"/api/v1/projects/{shop.project_id}/incidents"
    assert [i["resolved_at"] is None for i in (await client.get(incidents)).json()["incidents"]] == [True]
    assert await watchman.round() == 0, "it is said once"

    says["aws.observe"] = {"parts": [_part(True, "1 of 1 running")]}
    assert await watchman.round() == 1
    healed = await shop.read(deployment)
    assert healed["status"] == "applied" and healed["stable"] and "error" not in healed["report"]
    assert (await _told(client, shop.project_id))[0] == ("deploy_completed", "It works again.")
    assert (await client.get(incidents)).json()["incidents"] == [], "and closed by itself"


async def test_nobody_is_woken_for_nothing(shop: Shop, watchman: Watchman, readiness_app: Any) -> None:
    """A pause, a login that has run out, a deployment on its way, an agent that is away, and what was taken down."""
    await shop.move_to_aws(name="demo")
    deployment, says = await shop.runs(), shop.computer.says

    async def looked() -> bool:
        before = len(shop.computer.sent("aws.observe"))
        assert (await watchman.round(), await watchman.round()) == (0, 0)
        assert (await shop.read(deployment))["status"] == "applied"
        return len(shop.computer.sent("aws.observe")) > before

    says["aws.observe"] = {"parts": [_part(None, "paused")], "paused": True, "silent": "503"}
    assert await looked()
    says["aws.observe"] = "Your AWS sign-in on this computer has expired."
    assert await looked()
    says["aws.observe"] = {"parts": [_part(False, "0 of 1 running")]}
    newer = await shop.start()
    assert not await looked(), "while a deployment is on its way, everything may be"
    await shop.computer.answers("failed", {"phase": "infrastructure plan", "error": "no such argument"})
    assert (await shop.read(newer))["status"] == "failed"
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(text("UPDATE agent_devices SET last_seen = now() - interval '1 hour'"))
        await session.commit()
    assert not await looked(), "there is nobody to look through"
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE agent_devices SET last_seen = now() WHERE project_id = :p"), {"p": shop.project_id}
        )
        await session.commit()
    end = await client_take_down(shop, deployment)
    await shop.computer.answers("planned", planned({**MADE[0], "action": "delete"}, monthly=0, destroys=True))
    await shop.agree(end)
    await shop.computer.answers("destroyed", applied(destroys=True))
    assert not await looked()


async def client_take_down(shop: Shop, deployment: str) -> str:
    answer = await shop.client.post(f"{shop.at}/{deployment}/take-down", json={"confirm": "demo"})
    return str(answer.json()["deployment"]["id"])


# ── changing what runs ────────────────────────────────────────────────────────

IDEAS = {
    "summary": "It is bigger than it has to be.",
    "ideas": [
        {
            "id": "smaller",
            "title": "Half the memory",
            "why": "It never used more than a third of it.",
            "saves_monthly": 1.6,
            "recommended": True,
            "changes": [{"path": "infra/main.tf", "why": "Keep the logs for 7 days instead of 14."}],
        },
        {"id": "elsewhere", "title": "Move it to EKS", "why": "You asked.", "recommended": False, "new_plan": True},
    ],
}


@wires("running_deployments")
async def test_what_runs_is_changed_the_way_its_owner_wants(
    shop: Shop, client: AsyncClient, provider: Provider, readiness_app: Any
) -> None:
    module = SHOP.replace("retention_in_days = 14", "retention_in_days = 7")
    async with readiness_app.state.sessionmaker() as session:  # its files were written, or it would not run
        await session.execute(
            text("UPDATE deployment_plans SET stage = 'generated', brief = :b WHERE id = :p"),
            {"b": BRIEF, "p": shop.plan},
        )
        await session.commit()
    await index_project(client, shop.project_id, {**FILES, "Dockerfile": DOCKERFILE, "infra/main.tf": SHOP})
    await shop.move_to_aws()
    deployment = await shop.runs()
    figures = {"cpu_average": 3.0, "memory_most": 31.0}
    shop.computer.says["aws.observe"] = {
        "parts": [{"address": "aws_ecs_service.web", "type": "aws_ecs_service", "state": "running", "figures": figures}]
    }
    provider.answers = [json.dumps(IDEAS)]
    asked = await client.post(
        f"/api/v1/projects/{shop.project_id}/improve",
        json={"deployment_id": deployment, "wish": "It should cost less.", "bill": True},
    )
    event, done = frames(asked.text)[-1]
    assert event == "complete", done
    assert shop.computer.sent("aws.observe")[-1]["costs"] is True
    prompt = provider.prompts[-1]
    for part in (
        '"It should cost less."',
        "31 % at most",
        "$41.51 a month",
        "a load balancer $19.71 a month",
        "Frankfurt",
    ):
        assert part in prompt, part
    entry = done["plan"]["history"][-1]
    assert (entry["kind"], entry["chosen"], entry["source"]) == ("improvement", [], {"deployment_id": deployment})

    ideas = f"/api/v1/plans/{shop.plan}/ideas"
    refused = await client.put(ideas, json={"ideas": ["elsewhere"]})
    assert refused.status_code == 422 and "can be carried out here" in refused.json()["detail"]
    chosen = (await client.put(ideas, json={"ideas": ["smaller"]})).json()
    assert [c["path"] for c in chosen["history"][-1]["changes"]] == ["infra/main.tf"]

    provider.answers = [f"<<<FILE infra/main.tf>>>\n{module}<<<END>>>", json.dumps({"findings": []})]
    written = await client.post("/api/v1/generation/runs", json={"plan_id": shop.plan, "repair": True})
    event, done = frames(written.text)[-1]
    assert event == "complete" and done["files"] == ["infra/main.tf"], done
    assert "This deployment works. The owner chose:" in provider.prompts[-2]
    assert "HOW FORGEOPS CARRIES OUT A MODULE FOR AWS" in provider.prompts[-2]
    async with readiness_app.state.sessionmaker() as session:
        reason = await session.execute(
            text(
                "SELECT delivery -> 1 -> 'settings' -> 'images' -> 0 ->> 'platform' FROM deployment_plans WHERE id = :p"
            ),
            {"p": shop.plan},
        )
        assert reason.scalar_one() == "linux/amd64", "built for what it runs on, whatever this computer is"
    other = await client.post(
        f"/api/v1/projects/{shop.project_id}/improve", json={"deployment_id": str(uuid.uuid4()), "wish": "x"}
    )
    assert other.status_code == 404


# ── which plans need nobody ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("report", "alone"),
    [
        (planned(*NEW_VERSION, now=41.51), True),
        (planned(*NEW_VERSION, monthly=30, now=41.51), True),
        (planned(*NEW_VERSION, monthly=41.6, now=41.51), False),
        (planned(*NEW_VERSION), False),  # nobody knows what it cost until now
        (planned(*MADE, now=41.51), False),
        (planned(*NEW_VERSION, {"address": "x", "type": "aws_ecs_service", "action": "delete"}, now=50), False),
        (planned(*NEW_VERSION, {"address": "x", "type": "aws_db_instance", "action": "update"}, now=50), False),
        (planned(*NEW_VERSION, {"address": "x", "type": "aws_ecs_service", "action": "replace"}, now=50), False),
        (planned(now=41.51), True),
        (planned(now=41.51, destroys=True), False),
    ],
)
def test_only_a_new_version_for_the_same_money_needs_nobody(report: dict[str, Any], alone: bool) -> None:
    assert only_a_new_version(report) is alone


def test_a_plan_is_said_in_words() -> None:
    assert in_words(planned(*MADE, NEW_VERSION[1])) == "2 to create, 1 to update, about $41.51 a month"
    assert in_words(planned()) == "nothing to create or change, about $41.51 a month"
    assert in_words(planned(), {"sites": [{}]}) == "a new version of the website, about $41.51 a month"
