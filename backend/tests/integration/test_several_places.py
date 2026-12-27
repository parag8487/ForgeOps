# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""One run to several places, on a real database: one that fails does not stop the others, the next try delivers only what is
missing, and a failed build is read from what the platform really printed."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select, text
from src.deployments import autonomous_worker
from src.deployments.autonomous_gates import GateResult
from src.deployments.autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentOutbox,
    AutonomousDeploymentStage,
)
from src.deployments.autonomous_service import AutonomousDeploymentService, build_stage_graph, next_event

from .engineer_support import Provider, index_project
from .readiness_app_support import USER
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies and an agent

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

STEPS = [
    {"kind": "docker", "title": "Run it here", "files": ["Dockerfile"]},
    {"kind": "vercel", "title": "Put it online", "files": []},
    {"kind": "github", "title": "Send it to GitHub", "files": []},
]
WORKED = {
    "deliver_1": {"address": "http://localhost:3000", "deployment_id": str(uuid.uuid4())},
    "vercel_deploy": {"alias": "shop.vercel.app", "deployment_id": "dpl_2"},
    "github_release": {"repository": "me/shop", "commit_url": "https://github.com/me/shop/commit/abc"},
}


class World:
    """What each stage comes to. `broken` are the places that do not work at the moment."""

    def __init__(self) -> None:
        self.broken: dict[str, str] = {}
        self.done: list[str] = []

    def evaluator(self, stage_name: str, _: str | None) -> Any:
        async def carry_out(session: Any, run: Any, context: Any) -> GateResult:
            self.done.append(stage_name)
            if stage_name in self.broken:
                known = {"deployment_id": "dpl_1"} if stage_name == "vercel_deploy" else {}
                return GateResult(gate_id="", passed=False, message=self.broken[stage_name], details=known)
            return GateResult(gate_id="", passed=True, message="It works.", details=WORKED.get(stage_name, {}))

        return carry_out

    @property
    def delivered(self) -> list[str]:
        return [one for one in self.done if one in WORKED]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    there = World()
    monkeypatch.setattr(autonomous_worker, "stage_evaluator", there.evaluator)
    return there


@pytest_asyncio.fixture(autouse=True)
async def folder(readiness_app: Any, project_id: str, tmp_path: Path) -> None:
    """The project's folder, on this computer, so that nothing is fetched from GitHub."""
    (tmp_path / "server.js").write_text("listen()", encoding="utf-8")
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE projects SET path = :f, repo_url = NULL WHERE id = :p"),
            {"f": str(tmp_path), "p": uuid.UUID(project_id)},
        )
        await session.commit()


async def _new_run(app: Any, project_id: str, *, repairs: bool = False) -> uuid.UUID:
    run = AutonomousDeployment(
        id=uuid.uuid4(),
        project_id=uuid.UUID(project_id),
        status="running",
        strategy="plan",
        payload_hash=uuid.uuid4().hex,
        created_by=USER,
        configuration={"plan_steps": STEPS, "enable_ai_recovery": repairs},
    )
    async with app.state.sessionmaker() as session:
        session.add(run)
        await session.flush()
        for number, (name, gate) in enumerate(build_stage_graph("plan", STEPS), start=1):
            session.add(AutonomousDeploymentStage(run_id=run.id, stage_name=name, gate_id=gate, position=number))
        await session.commit()
    return run.id


async def _carried_out(app: Any, run_id: uuid.UUID, client: AsyncClient) -> None:
    async with app.state.sessionmaker() as session:
        await autonomous_worker.run_pipeline(
            session,
            run_id=run_id,
            context={"app": app, "client": client, "skip_indexing": True},  # no agent is there to read the folder
            sessionmaker=app.state.sessionmaker,
        )


async def _read(client: AsyncClient, project_id: str, run_id: uuid.UUID) -> dict[str, Any]:
    response = await client.get(f"/api/v1/projects/{project_id}/autonomous-deploy/{run_id}")
    assert response.status_code == 200, response.text
    return dict(response.json())


async def test_one_place_that_fails_does_not_stop_the_others_and_is_all_that_is_tried_again(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any, world: World
) -> None:
    await index_project(client, project_id)
    world.broken = {"vercel_deploy": "Vercel could not build it: 'super' keyword outside a method"}
    run_id = await _new_run(readiness_app, project_id)
    waiting = (await _read(client, project_id, run_id))["places"]
    assert [(one["kind"], one["state"]) for one in waiting] == [(s["kind"], "waiting") for s in STEPS]

    await _carried_out(readiness_app, run_id, client)
    run = await _read(client, project_id, run_id)
    assert world.delivered == ["deliver_1", "vercel_deploy", "github_release"] and "G7_verification" in world.done
    assert run["status"] == "failed" and run["error_summary"].startswith("1 of 3 places did not work.")
    assert "[me/shop](https://github.com/me/shop)" in run["error_summary"] and "'super' keyword" in run["error_summary"]
    assert [one["state"] for one in run["places"]] == ["online", "failed", "sent"]
    assert run["places"][0]["links"] == [{"label": "localhost:3000", "url": "http://localhost:3000"}]
    assert run["primary_error"]["stage_name"] == "vercel_deploy"

    async def again(before: str) -> dict[str, Any]:
        world.done.clear()
        at = f"/api/v1/projects/{project_id}/autonomous-deploy/{before}"
        made = await client.post(f"{at}/retry")
        assert made.status_code in (200, 201), made.text
        await _carried_out(readiness_app, uuid.UUID(made.json()["id"]), client)
        return await _read(client, project_id, uuid.UUID(made.json()["id"]))

    still = await again(str(run_id))
    assert world.delivered == ["vercel_deploy"], "what worked is left alone while nothing has changed"
    assert [one["state"] for one in still["places"]] == ["online", "failed", "sent"]

    world.broken = {}
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE file_tree SET content_hash = 'other' WHERE project_id = :p AND path = 'server.js'"),
            {"p": uuid.UUID(project_id)},
        )
        await session.commit()
    done = await again(still["id"])
    assert world.delivered == ["deliver_1", "vercel_deploy", "github_release"], (
        "a changed project goes everywhere again"
    )
    assert done["status"] == "succeeded" and {one["state"] for one in done["places"]} == {"online", "sent"}


async def test_when_nothing_works_that_is_what_is_said(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any, world: World
) -> None:
    await index_project(client, project_id)
    world.broken = dict.fromkeys(WORKED, "The network is gone.")
    run_id = await _new_run(readiness_app, project_id)
    await _carried_out(readiness_app, run_id, client)
    run = await _read(client, project_id, run_id)
    assert run["status"] == "failed" and run["error_summary"].startswith("None of the places worked.")
    assert "G7_verification" not in world.done, "there is nothing to look at"


async def test_a_failed_build_on_vercel_is_diagnosed_from_what_vercel_printed(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any, world: World
) -> None:
    """Vercel's own number for the deployment was sent where only ours fit. So no build that failed there was ever repaired."""
    await index_project(client, project_id)
    printed = "./node_modules/ably/build/ably-node.js: 'super' keyword outside a method"
    world.broken = {"vercel_deploy": f"Vercel could not build it: {printed}"}
    diagnosis = {
        "what_happened": "The site could not be built.",
        "cause": "webpack bundles ably for the server.",
        "log_quote": "'super' keyword outside a method",
        "sure": "certain",
        "changes": [],
        "user_must": ["Upgrade the account."],
    }
    provider.answers = [json.dumps(diagnosis)]
    run_id = await _new_run(readiness_app, project_id, repairs=True)
    await _carried_out(readiness_app, run_id, client)
    run = await _read(client, project_id, run_id)
    assert printed in provider.prompts[0]
    [vercel] = [one for one in run["stages"] if one["stage_name"] == "vercel_deploy"]
    assert "What you have to do: Upgrade the account." in vercel["error_message"], vercel["error_message"]
    assert [one["state"] for one in run["places"]] == ["online", "failed", "sent"]


async def test_two_that_write_events_at_once_never_use_one_number(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    """Pressing Stop while the worker wrote an event once left a run in 'stopping' for good."""
    run_id = await _new_run(readiness_app, project_id)

    async def write(kind: str) -> None:
        async with readiness_app.state.sessionmaker() as session:
            run = (
                await session.execute(select(AutonomousDeployment).where(AutonomousDeployment.id == run_id))
            ).scalar_one()
            await asyncio.sleep(0.02)  # both have read the run before either of them writes
            for _ in range(3):
                number = await next_event(session, run)
                session.add(AutonomousDeploymentOutbox(run_id=run_id, event_seq=number, event_type=kind, payload={}))
                await AutonomousDeploymentService().append_logs(
                    session, run_id=run_id, stage_name="G1_blueprint", entries=[(kind, "INFO")], fence_token=0
                )
            await session.commit()

    await asyncio.gather(write("one"), write("two"))
    async with readiness_app.state.sessionmaker() as session:
        numbers = (
            await session.execute(
                text("SELECT event_seq FROM autonomous_deployment_outbox WHERE run_id = :r ORDER BY event_seq"),
                {"r": run_id},
            )
        ).scalars()
        found = list(numbers)
    assert len(found) == 12 and len(set(found)) == 12
