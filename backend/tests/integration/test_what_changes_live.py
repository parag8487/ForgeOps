# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""`GET /live`: a page hears of a change in the second it happens, and in a sentence where a person wants to know."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from tests.support.live_stream import LiveStream, live

from .engineer_support import ensure_user, index_project, pair_agent
from .readiness_app_support import USER
from .test_plan_runs import readiness_app  # noqa: F401 - the app with real policies
from .wiring import wires

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]


async def _do(app: Any, sql: str, **values: Any) -> None:
    async with app.state.sessionmaker() as session:
        await session.execute(text(sql), values)
        await session.commit()


async def _added(client: AsyncClient, name: str) -> str:
    made = await client.post("/api/v1/projects", json={"name": name, "path": f"/srv/{uuid.uuid4().hex[:8]}"})
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


@pytest.fixture
async def page(readiness_app: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LiveStream]:
    monkeypatch.setattr("src.live.routes.LOOK_SECONDS", 0.05)
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    async with live(readiness_app, "/api/v1/live") as stream:
        assert (await stream.until(1))[0] == ("status", {"state": "listening"})
        yield stream


def _changes(stream: LiveStream, project: str) -> list[dict[str, Any]]:
    told = [one for event, data in stream.frames if event == "progress" for one in data["changes"]]
    return [one for one in told if project in (one["project_id"], one["id"])]


async def _until(stream: LiveStream, project: str, wanted: Any) -> dict[str, Any]:
    async with asyncio.timeout(10):
        while True:
            for one in _changes(stream, project):
                if wanted(one):
                    return one
            await asyncio.sleep(0.02)


def _says(words: str) -> Any:
    return lambda one: one["say"] is not None and words in one["say"]["text"]


@wires("live_watch")
async def test_a_project_is_told_of_from_its_first_moment_to_its_last(
    client: AsyncClient, readiness_app: Any, page: LiveStream
) -> None:
    project = await _added(client, "Fresh shop")
    said = await _until(page, project, _says("Fresh shop is added"))
    assert said["topic"] == "projects" and said["say"]["open"]["path"] == f"/pairing?project={project}"

    await pair_agent(readiness_app, project)
    await _until(page, project, _says("Your computer is connected to Fresh shop"))
    await index_project(client, project)
    read = await _until(page, project, _says("I have read Fresh shop: 3 files"))
    assert read["say"]["open"]["path"] == f"/projects/{project}/deploy"

    gone = await client.request(
        "DELETE", f"/api/v1/projects/{project}", json={"confirm_name": "Fresh shop", "reason": "done"}
    )
    assert gone.status_code == 200, gone.text
    assert (await _until(page, project, lambda one: one["topic"] == "projects" and one["gone"]))["say"] is None


async def test_a_run_says_that_it_began_and_why_it_failed(
    client: AsyncClient, readiness_app: Any, page: LiveStream
) -> None:
    project, run = await _added(client, "Ran shop"), str(uuid.uuid4())
    await _do(
        readiness_app,
        "INSERT INTO autonomous_deployments (id, project_id, attempt_number, status, strategy, configuration, progress_pct, "
        "payload_hash, created_by, dispatch_status, fence_token, log_sequence_counter, outbox_sequence_counter) VALUES "
        "(:r, :p, 1, 'running', 'plan', '{}', 0, 'x', :u, 'pending', 0, 0, 0)",
        r=uuid.UUID(run), p=uuid.UUID(project), u=USER,
    )  # fmt: skip
    began = await _until(page, project, _says("The deployment of Ran shop has started"))
    assert began["say"]["open"]["path"] == f"/projects/{project}/autonomous-deploy/{run}"
    await _do(
        readiness_app,
        "UPDATE autonomous_deployments SET status = 'failed', error_summary = 'the image could not be built' WHERE id = :r",
        r=uuid.UUID(run),
    )
    failed = await _until(page, project, _says("failed: the image could not be built"))
    assert failed["say"]["kind"] == "warning"


async def test_a_change_never_carries_a_value_and_other_organisations_hear_nothing(
    client: AsyncClient, readiness_app: Any, page: LiveStream
) -> None:
    project, stranger = await _added(client, "Ours"), uuid.uuid4()
    await _until(page, project, _says("Ours is added"))
    await _do(
        readiness_app,
        "INSERT INTO projects (id, tenant_id, name, path, settings) VALUES (:i, :t, 'Theirs', '/srv/theirs', '{}')",
        i=stranger, t=uuid.uuid4(),
    )  # fmt: skip
    made = await client.post(
        f"/api/v1/projects/{project}/environments",
        json={"name": "staging", "kind": "staging", "requires_approval": False},
    )
    kept = await client.put(
        f"/api/v1/projects/{project}/environments/{made.json()['id']}/variables",
        json={"key": "SESSION_SECRET", "value": "never-to-be-seen", "is_secret": True},
    )
    assert kept.status_code < 300, kept.text
    await _until(page, project, lambda one: one["topic"] == "values")
    everything = json.dumps(page.frames)
    assert "never-to-be-seen" not in everything and "Theirs" not in everything and str(stranger) not in everything


async def test_nobody_is_looked_after_when_nobody_listens(readiness_app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.live.routes.LOOK_SECONDS", 0.05)
    monkeypatch.setattr("src.live.routes.LINGER_SECONDS", 0.3)
    watch = readiness_app.state.live_watch
    async with live(readiness_app, "/api/v1/live") as one, live(readiness_app, "/api/v1/live") as other:
        await one.until(1)
        await other.until(1)
        assert len([task for task in watch._tasks.values() if not task.done()]) == 1, "one look serves every page"
    async with asyncio.timeout(5):
        while any(not task.done() for task in watch._tasks.values()):
            await asyncio.sleep(0.05)


async def test_what_happens_while_a_page_is_loaded_again_is_told(
    client: AsyncClient, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.live.routes.LOOK_SECONDS", 0.05)
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    async with live(readiness_app, "/api/v1/live") as before:
        await before.until(1)
        await asyncio.sleep(0.2)
    project = await _added(client, "Between two pages")
    async with live(readiness_app, "/api/v1/live") as after:
        await _until(after, project, _says("Between two pages is added"))
