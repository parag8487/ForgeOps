# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""A whole automatic run: the worker, the engineer's routes, governance and the database are real.

Two things are played. The AI provider is a scripted transport, and `Agent` stands for the paired agent: it does what
the agent does with a command, which is to change the workspace and to report back through governance.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.deployments import plan_delivery
from src.deployments.autonomous_models import AutonomousDeployment
from src.deployments.autonomous_outbox import AutonomousOutboxPublisher
from src.deployments.autonomous_worker import AutonomousWorker, PipelineHeartbeat, run_pipeline
from src.deployments.worker_app import create_worker_asgi_client
from src.governance.chokepoint import DEPLOY_OPERATION, IAC_OPERATION, IAC_PLAN_OPERATION, SCAN_OPERATION

from tests.support.consultation import as_answered
from tests.support.fake_github import FakeGitHub

from .aws_support import DIGEST, MADE, NEW_VERSION, SEEN, applied, planned
from .engineer_support import (
    FILES,
    Provider,
    ensure_user,
    index_project,
    install_provider,
    link_github,
    pair_agent,
)
from .readiness_app_support import TENANT, USER, _principal
from .test_engineer_plans import ACCOUNTS, BRIEF, CONSULTATION, PROPOSAL, _started, _step
from .test_plan_runs import CLEAN, DOCKERFILE, _files, readiness_app  # noqa: F401 - the app with real policies

#: The engineer's proposal for a run nobody planned: one image, run by the agent.
ONE_IMAGE = {
    "decisions": ACCOUNTS,
    "files": [{"path": "Dockerfile", "purpose": "Builds the image", "needed": True}],
    "delivery": [
        {
            "kind": "docker",
            "title": "Run it with Docker",
            "files": ["Dockerfile"],
            "settings": {"context": ".", "container_port": 4100},
        }
    ],
}
PLANNED = [as_answered(CONSULTATION), json.dumps(ONE_IMAGE), BRIEF]
RUNNING = {"phase": "healthy", "healthy": True, "address": "http://localhost:4100"}
BUILD_FAILED = {
    "phase": "image build",
    "healthy": False,
    "error": "docker build failed",
    "output": 'ERROR: failed to compute cache key: "/package-lock.json": not found',
}


def _diagnosis(**changes: Any) -> str:
    return json.dumps(
        {
            "what_happened": "The image could not be built.",
            "cause": "The lockfile is excluded from the build.",
            "log_quote": '"/package-lock.json": not found',
            "sure": "certain",
            "changes": [{"path": "Dockerfile", "why": "Copy the lockfile"}],
            "user_must": [],
        }
        | changes
    )


class _Scanned:
    async def result(self, timeout: float | None = None) -> dict[str, Any]:
        return {"status": "succeeded", "output": "{}"}


class Agent:
    """Carries out the commands of one project, the way the agent on the user's computer does."""

    def __init__(self, app: Any, http: AsyncClient, project_id: str, workspace: Path) -> None:
        self.app, self.http, self.project_id, self.workspace = app, http, uuid.UUID(project_id), workspace
        self.scans = 0
        #: What each delivery reports, in order. The last one is repeated.
        self.reports: list[dict[str, Any]] = [RUNNING]
        self.wrote: list[str] = []
        self.delivered: list[dict[str, Any]] = []
        #: What working out a deployment to AWS comes to, in order.
        self.plans: list[dict[str, Any]] = []
        #: It answers before the server has done anything else, the way an agent does that has to refuse.
        self.at_once = False
        self._done: set[uuid.UUID] = set()
        self._answers: list[asyncio.Task[Any]] = []

    async def send_command(self, *, device_id: uuid.UUID, command: Any) -> Any:
        """What a connected agent does with a signed envelope: it scans at once, and answers anything else later."""
        wire = command.as_wire()
        if wire["operation"] == IAC_PLAN_OPERATION:
            self._answers += [asyncio.create_task(self._works_out(wire["command_id"], self.plans.pop(0)))]
        if self.at_once and wire["operation"] in (DEPLOY_OPERATION, IAC_OPERATION):
            await self._take_up(uuid.UUID(wire["args"]["change_set_id"]), wire["operation"], wire["args"])
        if wire["operation"] != SCAN_OPERATION:
            return None
        files = {p.relative_to(self.workspace).as_posix(): p for p in self.workspace.rglob("*") if p.is_file()}
        await index_project(
            self.http, str(self.project_id), {n: p.read_text(encoding="utf-8") for n, p in files.items()}
        )
        self.scans += 1
        return _Scanned()

    async def _works_out(self, command_id: str, report: dict[str, Any]) -> None:
        recorder = self.app.state.agent_hub._deps.results  # noqa: SLF001 - the composed one
        assert await recorder.record_read(command_id=command_id, status="planned", output=json.dumps(report))

    async def _take_up(self, change_set: uuid.UUID, operation: str, arguments: dict[str, Any]) -> None:
        if change_set not in self._done:
            self._done.add(change_set)
            await self._carry_out(change_set, operation, arguments)

    async def work(self) -> None:
        while True:
            await asyncio.sleep(0.05)
            async with self.app.state.sessionmaker() as session:
                await session.execute(
                    text("UPDATE agent_devices SET last_seen = now() WHERE project_id = :p"), {"p": self.project_id}
                )
                rows = (
                    await session.execute(
                        text(
                            "SELECT id, operation, operation_args FROM change_sets "
                            "WHERE project_id = :p AND status = 'applying' ORDER BY created_at"
                        ),
                        {"p": self.project_id},
                    )
                ).all()
                await session.commit()
            for change_set, operation, arguments in rows:
                await self._take_up(change_set, str(operation), arguments or {})

    async def _carry_out(self, change_set: uuid.UUID, operation: str, arguments: dict[str, Any]) -> None:
        async with self.app.state.sessionmaker() as session:
            if operation == IAC_OPERATION:
                self.delivered.append(arguments)
                status, output = "applied", json.dumps(applied())
            elif operation == DEPLOY_OPERATION:
                self.delivered.append(arguments)
                report = self.reports.pop(0) if len(self.reports) > 1 else self.reports[0]
                status, output = ("succeeded" if report["healthy"] else "failed"), json.dumps(report)
            else:
                items = await session.execute(
                    text("SELECT file_path, new_content FROM change_items WHERE change_set_id = :c"), {"c": change_set}
                )
                for path, content in items.all():
                    (self.workspace / path).write_text(content, encoding="utf-8", newline="\n")
                    self.wrote.append(path)
                status, output = "applied", None
            await self.app.state.governance_chokepoint.record_command_result(
                session, change_set_id=change_set, status=status, output=output
            )
            await session.commit()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "shop"
    folder.mkdir()
    for path, body in FILES.items():
        (folder / path).write_text(body, encoding="utf-8", newline="\n")
    return folder


@pytest_asyncio.fixture
async def project_id(client: AsyncClient, workspace: Path) -> str:
    created = await client.post(
        "/api/v1/projects", json={"name": f"shop-{uuid.uuid4().hex[:6]}", "path": str(workspace), "settings": {}}
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


@pytest_asyncio.fixture
async def provider(readiness_app: Any, project_id: str) -> Provider:
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    await pair_agent(readiness_app, project_id)
    readiness_app.state.reference_checker = None
    return install_provider(readiness_app)


@pytest_asyncio.fixture
async def agent(
    readiness_app: Any, client: AsyncClient, project_id: str, provider: Provider, workspace: Path
) -> AsyncIterator[Agent]:
    played = Agent(readiness_app, client, project_id, workspace)
    readiness_app.state.governance_chokepoint._sink = played  # noqa: SLF001 - the transport, and nothing behind it
    task = asyncio.create_task(played.work())
    yield played
    task.cancel()


Execute = Callable[..., Any]


@pytest_asyncio.fixture
async def execute(readiness_app: Any, client: AsyncClient, project_id: str) -> Execute:
    return runner(readiness_app, client, project_id)


def runner(readiness_app: Any, client: AsyncClient, project_id: str) -> Execute:
    """Start a run through the API and carry it out as the worker does."""

    async def go(*, context: dict[str, Any] | None = None, **body: Any) -> dict[str, Any]:
        context = context or {}
        started = await client.post(
            f"/api/v1/projects/{project_id}/autonomous-deploy", json={"strategy": "docker_only", **body}
        )
        assert started.status_code == 201, started.text
        run_id = started.json()["id"]
        async with (
            readiness_app.state.sessionmaker() as session,
            create_worker_asgi_client(readiness_app, _principal()) as http,
        ):
            async with asyncio.timeout(60):
                await run_pipeline(
                    session,
                    run_id=run_id,
                    worker_id="test-worker",
                    context={"app": readiness_app, "client": http, "redis": readiness_app.state.redis, **context},
                    sessionmaker=readiness_app.state.sessionmaker,
                )
        shown = await client.get(f"/api/v1/projects/{project_id}/autonomous-deploy/{run_id}")
        assert shown.status_code == 200, shown.text
        async with readiness_app.state.sessionmaker() as session:
            log = (
                await session.execute(
                    text("SELECT message FROM autonomous_deployment_logs WHERE run_id = :r ORDER BY log_seq"),
                    {"r": run_id},
                )
            ).scalars()
            events = (
                await session.execute(
                    text(
                        "SELECT payload FROM autonomous_deployment_outbox "
                        "WHERE run_id = :r AND event_type = 'recovery_attempted' ORDER BY event_seq"
                    ),
                    {"r": run_id},
                )
            ).scalars()
            return {**shown.json(), "log": "\n".join(log), "repairs": list(events)}

    return go


def _stages(run: dict[str, Any]) -> dict[str, str]:
    return {s["stage_name"]: s["status"] for s in run["stages"]}


async def test_a_run_nobody_planned_is_planned_by_the_engineer_and_delivered(
    execute: Execute, agent: Agent, provider: Provider, workspace: Path, client: AsyncClient
) -> None:
    provider.answers = [*PLANNED, _files(Dockerfile=DOCKERFILE), CLEAN]
    run = await execute()

    assert run["status"] == "succeeded", run["log"]
    assert _stages(run) == dict.fromkeys(
        ("G1_blueprint", "G2_artifact", "G3_consistency", "deliver_1", "G7_verification"), "succeeded"
    )
    assert agent.wrote == ["Dockerfile"] and (workspace / "Dockerfile").read_text(encoding="utf-8") == DOCKERFILE
    assert sorted(p.name for p in workspace.iterdir()) == sorted([*FILES, "Dockerfile"]), "nothing else is written"
    assert len(agent.delivered) == 1 and "http://localhost:4100" in run["log"]
    assert "Thinking" in run["log"] or "Writing Dockerfile" in run["log"]
    assert provider.answers == [], "every answer of the engineer was asked for once"
    before, after = run["initial_readiness"], run["post_generation_readiness"]
    assert after["score"] > before["score"] and after["score_delta"] == after["score"] - before["score"]
    assert before["warnings"], "what the engineer would do about the score is kept with it"


async def test_a_failed_delivery_is_diagnosed_repaired_and_delivered_again(
    execute: Execute, agent: Agent, provider: Provider, workspace: Path
) -> None:
    fixed = DOCKERFILE.replace("COPY server.js ./", "COPY server.js package-lock.json ./")
    agent.reports = [BUILD_FAILED, RUNNING]
    provider.answers = [*PLANNED, _files(Dockerfile=DOCKERFILE), CLEAN, _diagnosis(), _files(Dockerfile=fixed), CLEAN]
    run = await execute()

    assert run["status"] == "succeeded", run["log"]
    assert agent.wrote == ["Dockerfile", "Dockerfile"] and len(agent.delivered) == 2
    assert (workspace / "Dockerfile").read_text(encoding="utf-8") == fixed
    asked = "\n".join(provider.prompts[5:])
    assert BUILD_FAILED["output"] in asked and "const app = require('express')()" in asked
    assert [r["status"] for r in run["repairs"]] == ["repaired"]
    assert "Cause: The lockfile is excluded from the build." in run["log"]
    assert [c["checkpoint_type"] for c in run["readiness_checkpoints"]].count("recovery_recheck") == 1


async def test_what_only_the_user_can_do_ends_the_run_and_is_said(
    execute: Execute, agent: Agent, provider: Provider, client: AsyncClient, project_id: str
) -> None:
    agent.reports = [{**BUILD_FAILED, "output": "Cannot connect to the Docker daemon"}]
    provider.answers = [
        *PLANNED,
        _files(Dockerfile=DOCKERFILE),
        CLEAN,
        _diagnosis(
            cause="Docker is not running.",
            log_quote="Cannot connect to the Docker daemon",
            changes=[],
            user_must=["Start Docker Desktop and run this again."],
        ),
    ]
    run = await execute()

    assert run["status"] == "failed" and _stages(run)["deliver_1"] == "failed"
    assert _stages(run)["G7_verification"] == "skipped"
    assert "Start Docker Desktop and run this again." in run["error_summary"]
    assert [r["status"] for r in run["repairs"]] == ["stopped"] and len(agent.delivered) == 1
    plan = (await client.get(f"/api/v1/projects/{project_id}/plans?limit=1")).json()["plans"][0]
    source = plan["history"][-1]["source"]
    assert source["autonomous_run_id"] == run["id"] and source["deployment_id"], "so the run's page can show it"


async def test_a_failure_that_stays_is_given_up_after_three_repairs(
    execute: Execute, agent: Agent, provider: Provider
) -> None:
    agent.reports = [BUILD_FAILED]
    repair = [[_diagnosis(), _files(Dockerfile=DOCKERFILE + f"# try {n}\n"), CLEAN] for n in range(1, 4)]
    provider.answers = [*PLANNED, _files(Dockerfile=DOCKERFILE), CLEAN, *sum(repair, [])]
    run = await execute()

    assert run["status"] == "failed" and len(agent.delivered) == 4
    assert [r["iteration"] for r in run["repairs"]] == [1, 2, 3]


async def test_an_agent_that_answers_at_once_is_heard(execute: Execute, agent: Agent, provider: Provider) -> None:
    """Seen on GitHub: the answer was there before the deployment knew which command was its own. Nothing took it up, and
    the run waited for it for ever."""
    agent.at_once, agent.reports = True, [BUILD_FAILED, RUNNING]
    provider.answers = [*PLANNED, _files(Dockerfile=DOCKERFILE), CLEAN]
    provider.answers += [_diagnosis(), _files(Dockerfile=DOCKERFILE + "# the lockfile too\n"), CLEAN]
    run = await execute()

    assert run["status"] == "succeeded" and len(agent.delivered) == 2


async def _planned(
    client: AsyncClient, project_id: str, provider: Provider, proposal: dict[str, Any], *, wish: str = "", **choice: Any
) -> str:
    """The user goes through the plan on the page, up to the prompt."""
    plan = await _started(client, project_id, mode="automatic", wish=wish)
    paths = "".join(f"### {file['path']}\nWhat it has to contain.\n" for file in proposal["files"])
    brief = BRIEF if proposal is PROPOSAL else f"## Goal\nGet it running.\n\n## Files\n{paths}"
    provider.answers = [as_answered(CONSULTATION), json.dumps(proposal), brief]
    await _step(client, plan["id"], "consult")
    await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"decide_for_me": True})
    await _step(client, plan["id"], "files")
    await client.put(f"/api/v1/plans/{plan['id']}/files", json=choice)
    assert (await _step(client, plan["id"], "prompt"))[-1][0] == "complete"
    return str(plan["id"])


async def test_a_run_never_waits_for_itself(
    readiness_app: Any, client: AsyncClient, project_id: str, provider: Provider
) -> None:
    """Seen live after three minutes: the lease was renewed while a line of the log was being sent, the line's
    transaction stayed open with a lock on the run, and the next renewal waited for it. For ever, because it was the
    run itself that waited."""
    started = await client.post(f"/api/v1/projects/{project_id}/autonomous-deploy", json={"strategy": "docker_only"})
    run_id = uuid.UUID(started.json()["id"])
    sessionmaker = readiness_app.state.sessionmaker
    async with sessionmaker() as session:
        worker = AutonomousWorker(worker_id="test-worker")
        fence = await worker.claim_run(session, run_id=run_id)
        await session.commit()
        run = await session.get(AutonomousDeployment, run_id)
        assert run is not None and fence is not None
        context: dict[str, Any] = {"sessionmaker": sessionmaker, "outbox_publisher": AutonomousOutboxPublisher()}
        heartbeat = PipelineHeartbeat(worker, session, run_id, fence, context, run=run)

        class Redis:
            async def publish(self, *_: Any) -> None:
                await heartbeat.pulse()

            def __getattr__(self, name: str) -> Any:
                return self.publish

        context["redis"] = Redis()
        async with asyncio.timeout(10):
            for number in range(3):
                await plan_delivery.log(session, run, context, "G2_artifact", f"line {number}")
                await heartbeat.pulse()
                assert not session.in_transaction(), "nothing stays open while the model thinks"
        assert heartbeat.renewal_count >= 6 and heartbeat.heartbeat_error is None


async def test_a_run_carries_out_the_plan_the_user_made(
    execute: Execute, agent: Agent, provider: Provider, client: AsyncClient, project_id: str
) -> None:
    without_compose = {"files": [{"path": "deploy/compose.yaml", "include": False}]}
    plan = await _planned(client, project_id, provider, PROPOSAL, **without_compose)
    provider.answers = [_files(Dockerfile=DOCKERFILE), CLEAN]
    environment = await client.post(
        f"/api/v1/projects/{project_id}/environments",
        json={"name": "Staging", "kind": "staging", "requires_approval": False},
    )
    run = await execute(strategy="plan", plan_id=plan, environment_id=environment.json()["id"])

    assert run["status"] == "succeeded", run["log"]
    assert agent.wrote == ["Dockerfile"], "the file the user left out is not written"
    deployments = (await client.get(f"/api/v1/projects/{project_id}/deployments")).json()["deployments"]
    assert [d["environment_id"] for d in deployments] == [environment.json()["id"]], "and its step is not carried out"
    assert provider.answers == []


IN_AWS = {
    "decisions": ACCOUNTS,
    "left_out": [{"what": "Your own computer", "because": "It is to run for everybody, and this computer sleeps."}],
    "files": [
        {"path": "Dockerfile", "purpose": "Builds the image", "needed": True},
        {"path": "infra/main.tf", "purpose": "Everything it needs in AWS", "needed": True},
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
                "images": [{"name": "web", "dockerfile": "Dockerfile"}],
            },
        }
    ],
}
MODULE = (Path(__file__).resolve().parents[3] / "agent/internal/executor/testdata/shop/infra/main.tf").read_text(
    "utf-8"
)


@pytest.mark.parametrize("at_once", [False, True])
async def test_a_run_into_aws_waits_until_somebody_agrees_to_what_it_makes(
    execute: Execute,
    agent: Agent,
    provider: Provider,
    client: AsyncClient,
    project_id: str,
    readiness_app: Any,
    at_once: bool,
) -> None:
    (agent.workspace / "infra").mkdir()
    plan = await _planned(client, project_id, provider, IN_AWS)
    environment = (
        await client.post(
            f"/api/v1/projects/{project_id}/environments",
            json={"name": "staging", "kind": "staging", "requires_approval": False},
        )
    ).json()["id"]
    order = {"strategy": "plan", "plan_id": plan, "environment_id": environment}
    refused = await client.post(f"/api/v1/projects/{project_id}/autonomous-deploy", json=order)
    assert (
        refused.status_code == 409 and "Choose the account and the region for staging first" in refused.json()["detail"]
    )
    async with readiness_app.state.sessionmaker() as session:
        accounts = readiness_app.state.cloud_accounts
        await session.execute(text("DELETE FROM cloud_accounts"))
        account = await accounts.add(session, principal=_principal(), kind="profile", profile="work")
        await accounts.remember(session, account_id=account, seen=SEEN | {"state_ready": True})
        await accounts.place(session, environment_id=uuid.UUID(environment), account_id=account, region="eu-central-1")
        await session.commit()

    agent.at_once = at_once
    agent.plans = [planned(*MADE), planned(*NEW_VERSION, now=41.51)]
    provider.answers = [_files(**{"Dockerfile": DOCKERFILE, "infra/main.tf": MODULE}), CLEAN]
    agreed: list[int] = []
    shown: list[dict[str, Any]] = []

    async def person() -> None:
        """Waits for the run to say that it waits, looks at the plan, and says yes to it."""
        while not agreed:
            await asyncio.sleep(0.3)
            async with readiness_app.state.sessionmaker() as session:
                told = await session.execute(
                    text(
                        "SELECT 1 FROM autonomous_deployment_logs l JOIN autonomous_deployments r ON r.id = l.run_id "
                        "WHERE r.project_id = :p AND l.message LIKE '%until you say yes%'"
                    ),
                    {"p": project_id},
                )
                if told.first() is None:
                    continue
            [waiting] = (await client.get(f"/api/v1/projects/{project_id}/deployments")).json()["deployments"]
            agreed.append(len(agent.delivered))
            # Whoever opens the overview in the middle of it is told which run is on its way.
            shown.extend((await client.get("/api/v1/deployments")).json()["runs"])
            await client.post(
                f"/api/v1/projects/{project_id}/deployments/{waiting['id']}/apply", json={"plan_digest": DIGEST}
            )

    watching = asyncio.create_task(person())
    run = await execute(**order)
    watching.cancel()
    assert run["status"] == "succeeded", run["log"]
    assert agreed == [0] and len(agent.delivered) == 1, "nothing was made before the person agreed"
    mine = [one for one in shown if one["project_id"] == str(project_id)]
    assert [one["status"] for one in mine] == ["running"], mine
    over = (await client.get("/api/v1/deployments")).json()["runs"]
    assert all(one["project_id"] != str(project_id) for one in over), "one that has ended is on its way no more"
    assert (
        "It is worked out: 2 to create, about $41.51 a month. Nothing is created or changed until you say yes"
        in str(run["log"])
    )

    again = await execute(**order)
    assert again["status"] == "succeeded", again["log"]
    assert len(agent.delivered) == 2 and "until you say yes" not in str(again["log"]), "a new version needs nobody"


async def test_an_environment_that_asks_for_a_confirmation_gets_one_from_a_run_too(
    execute: Execute, agent: Agent, provider: Provider, client: AsyncClient, project_id: str
) -> None:
    provider.answers = [*PLANNED, _files(Dockerfile=DOCKERFILE), CLEAN]
    environment = await client.post(
        f"/api/v1/projects/{project_id}/environments",
        json={"name": "customers", "kind": "staging", "requires_approval": True},
    )
    confirmed: list[int] = []

    async def person() -> None:
        """Looks at the run's page and presses the button there."""
        while not confirmed:
            await asyncio.sleep(0.1)
            listed = (await client.get(f"/api/v1/projects/{project_id}/deployments")).json()["deployments"]
            for waiting in (d for d in listed if d["status"] == "pending_approval"):
                confirmed.append(len(agent.delivered))
                await client.post(f"/api/v1/approvals/{waiting['change_set_id']}/approve", json={})

    watching = asyncio.create_task(person())
    run = await execute(environment_id=environment.json()["id"])
    watching.cancel()

    assert run["status"] == "succeeded", run["log"]
    assert confirmed == [0] and len(agent.delivered) == 1, "nothing was delivered before the person agreed"
    assert "customers asks for one" in str(run["log"])


async def test_the_server_does_not_have_to_see_the_projects_folder(
    execute: Execute,
    agent: Agent,
    provider: Provider,
    readiness_app: Any,
    project_id: str,
) -> None:
    """The project is on somebody's computer, and only the agent there can read it."""
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(text("UPDATE projects SET path = '/home/somebody/shop' WHERE id = :p"), {"p": project_id})
        await session.commit()
    provider.answers = [*PLANNED, _files(Dockerfile=DOCKERFILE), CLEAN]
    run = await execute()

    assert run["status"] == "succeeded", run["log"]
    assert agent.scans == 1 and "this server cannot read that folder" in run["log"]
    assert agent.wrote == ["Dockerfile"] and len(agent.delivered) == 1


async def test_a_plan_can_end_in_a_pull_request_with_its_files_and_no_others(
    execute: Execute,
    agent: Agent,
    provider: Provider,
    client: AsyncClient,
    project_id: str,
    readiness_app: Any,
) -> None:
    github = FakeGitHub()
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="good")
    github.repository("me/shop", {"server.js": b"older()\n", "logo.png": b"\x89PNG\0"})
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE projects SET repo_url = 'https://github.com/me/shop.git' WHERE id = :p"), {"p": project_id}
        )
        await session.commit()
    proposal = {
        **ONE_IMAGE,
        "delivery": [
            *ONE_IMAGE["delivery"],
            {
                "kind": "github",
                "title": "Propose the files",
                "what_happens": "Opens a pull request.",
                "files": ["Dockerfile"],
            },
        ],
    }
    said = "Run it on my own computer and push it to GitHub."
    plan = await _planned(client, project_id, provider, proposal, wish=said, files=[{"path": "Dockerfile"}])
    provider.answers = [_files(Dockerfile=DOCKERFILE), CLEAN]
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as http:
        where = {"repository_name": "me/shop", "target_branch": "main", "publishing_mode": "pull_request"}
        run = await execute(strategy="plan", plan_id=plan, github_config=where, context={"http_client": http})
        asked, wrote = len(provider.prompts), list(agent.wrote)
        only = await execute(strategy="plan", plan_id=plan, step=1, github_config=where, context={"http_client": http})

    # The button beside one step carries out that step, with the files that are there already.
    assert only["status"] == "succeeded", only["log"]
    assert "deliver_1" not in _stages(only) and _stages(only)["github_release"] == "succeeded"
    assert len(provider.prompts) == asked and agent.wrote == wrote and len(agent.delivered) == 1

    assert run["status"] == "succeeded", run["log"]
    assert list(_stages(run)) == [
        "G1_blueprint",
        "G2_artifact",
        "G3_consistency",
        "deliver_1",
        "github_release",
        "G7_verification",
    ]
    pull = github.repositories["me/shop"]["pulls"][0]
    assert pull["title"] == "Propose the files" and "`Dockerfile`: Builds the image" in pull["body"]
    proposed = github.files("me/shop", pull["head"]["ref"])
    assert proposed["Dockerfile"] == DOCKERFILE.encode() and proposed["logo.png"] == b"\x89PNG\0"
    assert proposed["server.js"] == b"older()\n", "what else changed on the computer is the user's to commit"
    assert github.files("me/shop") == {"server.js": b"older()\n", "logo.png": b"\x89PNG\0"}
