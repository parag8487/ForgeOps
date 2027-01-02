# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""A project from GitHub gets to the user's computer by itself, is read there, and everybody is told how far it is."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from src.core.errors import ProblemException, problem
from src.core.project_source import ProjectSource, project_source
from src.engineer.thinking import Abilities
from src.engineer.watching import answer_instruction, look_around, remark_instruction
from src.integrations.github_link import GitHubLinkNotFoundError
from src.projects.keeper import ProjectKeeper

from tests.integration.chokepoint_support import (
    RecordingSink,
    ScriptedPolicy,
    allow,
    build_chokepoint,
    make_fixture,
    require_approval,
)

from .engineer_support import Provider
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies
from .wiring import wires

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

FOLDER = "C:\\Users\\sam\\Downloads\\New folder/shop"
FROM_GITHUB = {
    "clone_state": "awaiting_clone",
    "repo_full_name": "octo/shop",
    "clone_url": "https://github.com/octo/shop.git",
    "repo_default_branch": "main",
}


class _Agent(RecordingSink):
    """Takes commands like the hub, and answers a scan with what the test says."""

    def __init__(self, scan: Mapping[str, Any] | None = None) -> None:
        super().__init__()
        self.scan = scan or {"status": "succeeded", "output": json.dumps({"files_indexed": 3, "folder": FOLDER})}

    async def send_command(self, *, device_id: uuid.UUID, command: Any) -> Any:
        await super().send_command(device_id=device_id, command=command)
        answer = self.scan

        async def result(timeout: float | None = None) -> Mapping[str, Any]:
            return answer

        return SimpleNamespace(result=result, command_id=str(uuid.uuid4()))

    @property
    def operations(self) -> list[str]:
        return [str(command.envelope["operation"]) for _, command in self.sent]


class _Links:
    def __init__(self, credential: str | None = "a-login-of-this-test") -> None:
        self.credential = credential
        self.asked = 0

    async def usable_token(self, session: Any, *, user_id: Any, tenant_id: Any, client: Any = None) -> str:
        self.asked += 1
        if self.credential is None:
            raise GitHubLinkNotFoundError("none")
        return self.credential


class _World:
    """One project that was made from GitHub, with its agent, and the caretaker over real governance."""

    def __init__(self, sessions: Any, redis: Any, agent: _Agent, links: _Links, decision: Any) -> None:
        self.sessions, self.agent, self.links = sessions, agent, links
        self.chokepoint = build_chokepoint(policy=ScriptedPolicy(decision=decision), sink=agent, redis_client=redis)
        self.live = True

        async def live(_device: uuid.UUID) -> bool:
            return self.live

        self.keeper = ProjectKeeper(
            live=live, sessionmaker=sessions, redis=redis, chokepoint=lambda: self.chokepoint, links=lambda: links
        )
        self.chokepoint._settler = self.keeper

    async def begin(self, **settings: Any) -> _World:
        async with self.sessions() as session:
            self.fixture = await make_fixture(session)
            self.id = self.fixture.project_id
            await session.execute(
                text("UPDATE projects SET path = :path, settings = CAST(:s AS jsonb) WHERE id = :p"),
                {"path": FOLDER, "s": json.dumps(FROM_GITHUB | settings), "p": self.id},
            )
            await self._imported_by(session, self.fixture.user_id)
            await session.commit()
        return self

    async def _imported_by(self, session: Any, user: uuid.UUID) -> None:
        from src.audit.writer import AuditDraft, AuditWriter

        await AuditWriter(advisory_lock_key="forgeops-test").append(
            session,
            AuditDraft(
                action="project_imported", resource_kind="project", resource_id=str(self.id), reason="made",
                outcome="allowed", actor_kind="user", actor_user_id=user, tenant_id=None, project_id=self.id,
                before_state=None, after_state=None,
            ),
        )  # fmt: skip

    async def look(self) -> None:
        await self.keeper.look()
        await self.keeper.finish()

    async def source(self) -> ProjectSource:
        async with self.sessions() as session:
            source = await project_source(session, self.id)
        assert source is not None
        return source

    async def copied(self, *, error: str = "") -> None:
        """The agent's answer to the copy that was asked for last."""
        async with self.sessions() as session:
            change_set = (
                await session.execute(
                    text("SELECT id FROM change_sets WHERE project_id = :p ORDER BY created_at DESC LIMIT 1"),
                    {"p": self.id},
                )
            ).scalar_one()
            if error:
                await self.chokepoint.record_apply_rolled_back(session, change_set_id=change_set, reason=error)
            else:
                await self.chokepoint.record_command_result(
                    session, change_set_id=change_set, status="cloned", output=json.dumps({"path": FOLDER})
                )
            await session.commit()

    async def files(self, count: int) -> None:
        async with self.sessions() as session:
            for number in range(count):
                await session.execute(
                    text(
                        "INSERT INTO file_tree (id, project_id, path, size_bytes, content_hash, last_modified, created_at) VALUES (:id, :p, :f, 1, 'x', now(), now())"
                    ),
                    {"id": uuid.uuid4(), "p": self.id, "f": f"src/{number}.py"},
                )
            await session.commit()


@pytest.fixture
def world(sessions: Any, redis_client: Any) -> Any:
    def make(*, agent: _Agent | None = None, links: _Links | None = None, decision: Any = None) -> _World:
        return _World(sessions, redis_client, agent or _Agent(), links or _Links(), decision or allow())

    return make


@wires("project_keeper")
async def test_the_page_the_plan_and_the_engineer_are_told_the_same(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    """Through the real application: one answer for everybody, in the step by step and in the automatic mode."""
    assert isinstance(readiness_app.state.project_keeper, ProjectKeeper)
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(text("DELETE FROM github_account_links"))  # left by another test
        await session.execute(
            text("UPDATE projects SET path = :path, settings = CAST(:s AS jsonb) WHERE id = :p"),
            {"path": FOLDER, "s": json.dumps(FROM_GITHUB), "p": project_id},
        )
        await session.commit()
    source = (await client.get(f"/api/v1/projects/{project_id}/source")).json()
    assert (source["state"], source["repository"], source["can_fetch"]) == ("waiting", "octo/shop", True)
    pressed = await client.post(f"/api/v1/projects/{project_id}/source")
    assert pressed.status_code == 409 and "No GitHub account is linked" in pressed.json()["detail"]
    for mode in ("manual", "automatic"):
        refused = await client.post(f"/api/v1/projects/{project_id}/plans", json={"mode": mode})
        assert refused.status_code == 409 and "still on GitHub" in refused.json()["detail"], mode
    provider.answers = ["Your files are still on GitHub."]
    asked = await client.post(
        "/api/v1/engineer/ask", json={"project_id": project_id, "page": "/readiness", "question": "it shows 0"}
    )
    assert asked.status_code == 200 and "NOT on the user's computer yet" in provider.prompts[-1]
    status = (await client.get(f"/api/v1/analysis/codebase/{project_id}/status")).json()
    assert status["status"] == "awaiting_clone"


async def test_it_is_copied_and_read_without_anybody_pressing_anything(world: Any) -> None:
    it = await world().begin()
    assert (await it.source()).state == "waiting"

    await it.look()
    assert it.agent.operations == ["repository.clone"] and (await it.source()).state == "copying"
    await it.look()
    assert it.agent.operations == ["repository.clone"], "one copy is on its way, and a second one is not started"

    await it.copied()
    assert (await it.source()).state == "reading", "the page does not fall back to 'not read' in between"
    await it.files(3)
    await it.look()
    assert it.agent.operations == ["repository.clone", "scan.full"]
    source = await it.source()
    assert (source.state, source.files, source.can_fetch) == ("here", 3, False)
    await it.look()
    assert len(it.agent.sent) == 2, "and then it is left alone"


async def test_nothing_is_done_while_the_agent_is_away(world: Any, sessions: Any) -> None:
    it = await world().begin()
    async with sessions() as session:
        await session.execute(
            text("UPDATE agent_devices SET last_seen = now() - interval '10 minutes' WHERE project_id = :p"),
            {"p": it.id},
        )
        await session.commit()
    await it.look()
    assert it.agent.sent == [] and it.links.asked == 0
    source = await it.source()
    assert source.state == "waiting" and "has to be started first" in source.text()


async def test_an_agent_that_was_seen_and_cannot_be_reached_yet_is_waited_for(world: Any) -> None:
    """Right after pairing it had been seen, and its connection was not open. The copy was lost, and "copying" stood there for ever."""
    it = await world().begin()
    it.live = False
    await it.look()
    assert it.agent.sent == [] and it.links.asked == 0

    it.live = True
    it.agent._raises = problem("device-not-connected", detail="it has just gone")
    await it.look()
    assert (await it.source()).state == "waiting", "nothing is on its way"
    it.agent._raises = None
    await it.look()
    assert (await it.source()).state == "copying"
    await it.copied()
    it.agent._raises = problem("device-not-connected", detail="it has just gone")
    await it.look()
    it.agent._raises = None
    await it.files(1)
    await it.look()
    assert (await it.source()).state == "here", "a reading that could not be sent is made up for"


async def test_a_copy_that_did_not_work_says_why_and_waits_for_a_person(world: Any) -> None:
    it = await world().begin()
    await it.look()
    await it.copied(error=f"executor: the clone target exists and is not empty: {FOLDER} already contains 4 entry(ies)")
    source = await it.source()
    assert source.state == "failed" and source.can_fetch
    assert source.problem.startswith("the clone target exists and is not empty"), source.problem
    await it.look()
    assert len(it.agent.sent) == 1, "the same thing would only go wrong again every few seconds"

    async with it.sessions() as session:
        project = (await session.execute(text("SELECT * FROM projects WHERE id = :p"), {"p": it.id})).mappings().one()
        await it.keeper.fetch(session, project=project, principal=it.fixture.principal)
    source = await it.source()
    assert source.state == "copying" and source.problem == "", "somebody pressed 'try again'"


async def test_without_a_github_account_it_is_tried_once_and_said(world: Any) -> None:
    it = await world(links=_Links(None)).begin()
    await it.look()
    await it.look()
    source = await it.source()
    assert it.links.asked == 1 and source.state == "failed" and "No GitHub account" in source.problem


async def test_a_rule_that_wants_a_yes_gets_one_first(world: Any) -> None:
    it = await world(decision=require_approval()).begin()
    await it.look()
    await it.look()
    source = await it.source()
    assert it.agent.sent == [] and source.state == "approval" and "approvals page" in source.text()


async def test_reading_nothing_is_not_a_success(world: Any) -> None:
    """The user of 27 December pressed the button a dozen times, and every answer was 200."""
    agent = _Agent({"status": "succeeded", "output": json.dumps({"files_indexed": 0, "folder": "C:/elsewhere"})})
    it = await world(agent=agent).begin(clone_state=None)
    async with it.sessions() as session:
        with pytest.raises(ProblemException) as refused:
            await it.keeper.read(session, project_id=it.id, principal=it.fixture.principal)
    assert "found no files" in str(refused.value.problem.detail)
    source = await it.source()
    assert source.state == "empty" and source.elsewhere and source.as_json()["agent_folder"] == "C:/elsewhere"
    assert "NOT ONE file" in source.text() and "C:/elsewhere" in source.text()


async def test_a_folder_that_was_deleted_can_be_got_again(world: Any) -> None:
    agent = _Agent(
        {"status": "failed", "output": f"full scan failed: the folder {FOLDER} does not exist on this computer"}
    )
    it = await world(agent=agent).begin(clone_state=None)
    await it.files(5)
    assert (await it.source()).state == "here"
    async with it.sessions() as session:
        with pytest.raises(ProblemException):
            await it.keeper.read(session, project_id=it.id, principal=it.fixture.principal)
    source = await it.source()
    assert source.state == "gone" and source.can_fetch and "does not exist" in source.text()


async def test_the_engineer_knows_it_in_every_state(world: Any, sessions: Any) -> None:
    """It said "now that the scan is complete" about a project whose folder did not exist."""
    it = await world().begin()

    async def told() -> tuple[str, str]:
        async with sessions() as session:
            situation = await look_around(
                session, user_id=it.fixture.user_id, project_id=it.id, settings={}, page="/readiness"
            )
        asked = answer_instruction(
            situation, "it shows 0", abilities=Abilities(), dossier=None, finding=None,
            history=[("engineer", "Now that the scan is complete, check the score.")], pages={},
        )  # fmt: skip
        return asked, remark_instruction(situation, abilities=Abilities(), project="", said=[], pages={})

    for prompt in await told():
        assert "NOT on the user's computer yet" in prompt and "octo/shop" in prompt and FOLDER in prompt
        assert "do not say that the project was scanned or copied" in prompt
    await it.look()
    for prompt in await told():
        assert "being copied from GitHub (octo/shop)" in prompt
    await it.copied()
    for prompt in await told():
        assert "reading it right now" in prompt
    await it.files(2)
    await it.look()
    for prompt in await told():
        assert "2 files were read" in prompt and "do not say that the project was scanned" not in prompt


@pytest.mark.parametrize(
    "state", ["waiting", "approval", "copying", "failed", "reading", "gone", "unread", "empty", "here"]
)
async def test_every_state_has_words_for_the_engineer_and_for_people(state: str) -> None:
    source = ProjectSource(state=state, folder="/srv/shop", repository="octo/shop", problem="it is full")
    assert "Where the project's files are:" in source.text() and len(source.for_people()) > 20
    assert source.as_json()["state"] == state
