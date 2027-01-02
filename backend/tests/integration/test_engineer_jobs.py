# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""What the engineer does for somebody, from the sentence in the chat to the result. `Browser` stands for the page: it makes
the calls it is told to make, to the real app, and says what came of them."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.integrations.github_link import GitHubUserClient, Repository

from tests.support.consultation import as_answered

from .engineer_support import Provider, frames, index_project, link_github
from .readiness_app_support import TENANT, USER
from .test_engineer_plans import BRIEF as ONE_FILE
from .test_engineer_plans import CONSULTATION, PROPOSAL
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies and an agent

#: The same brief for both files of the proposal, since the job takes all that are proposed.
BRIEF = ONE_FILE.replace("## Rules", "### deploy/compose.yaml\nRuns it.\n\n## Rules")


def do(*steps: dict[str, Any], say: str = "I am on it.", asked: bool = True, goal: str = "x") -> str:
    return f"{say}\n\n```do\n{json.dumps({'goal': goal, 'asked': asked, 'steps': steps})}\n```"


@pytest.fixture(autouse=True)
def no_disk_to_see(monkeypatch: pytest.MonkeyPatch) -> None:
    """The folders in these sentences are on nobody's computer. A test about the disk brings one of its own."""
    monkeypatch.setattr("src.core.folders.on_disk", lambda path: None)


class Browser:
    def __init__(self, client: AsyncClient, tab: str = "tab-one") -> None:
        self.client, self.tab, self.calls = client, tab, []  # type: ignore[var-annotated]

    async def ask(self, question: str, project_id: str | None) -> dict[str, Any]:
        response = await self.client.post("/api/v1/engineer/ask", json={"question": question, "project_id": project_id})
        event, data = frames(response.text)[-1]
        assert event == "complete", data
        return data

    async def go(self, job: str, **body: Any) -> dict[str, Any]:
        response = await self.client.post(f"/api/v1/engineer/jobs/{job}/go", json={"by": self.tab, **body})
        assert response.status_code == 200, response.text
        return dict(response.json())

    async def make(self, now: dict[str, Any]) -> dict[str, Any]:
        """The calls of one step, one after another, the way the page makes them."""
        kept: dict[str, str] = {}
        for call in now["calls"]:
            path = "/api/v1" + re.sub(r"\{(\w+)\}", lambda m: kept[m[1]], call["path"])
            self.calls.append((call["method"], call["path"]))
            response = await self.client.request(call["method"].replace("STREAM", "POST"), path, json=call["body"])
            if response.status_code >= 400:
                problem = response.json()
                code = problem["type"].rsplit("/", 1)[-1]
                return {
                    "token": now["token"],
                    "ok": False,
                    "code": code,
                    "status": response.status_code,
                    "detail": problem["detail"],
                }
            data = {} if response.status_code == 204 else response.json() if call["method"] != "STREAM" else None
            if data is None:
                event, data = frames(response.text)[-1]
                if event != "complete":
                    return {"token": now["token"], "ok": False, "code": "engineer-failed", "detail": data["detail"]}
            for path_in, name in call["keep"].items():
                found: Any = data
                for part in path_in.split("."):
                    found = found.get(part) if isinstance(found, dict) else None
                kept[name] = str(found or "")
        return {"token": now["token"], "ok": True, "kept": kept}

    async def run(self, job: str, **body: Any) -> dict[str, Any]:
        """Until something is needed that a page cannot do by itself."""
        view = await self.go(job, **body)
        for _ in range(40):
            now = view["now"]
            if now is None or now["kind"] not in {"do", "solve"}:
                return view
            if now["kind"] == "solve":
                answer = await self.client.post(f"/api/v1/engineer/jobs/{job}/solve")
                assert answer.status_code == 200, answer.text
                view = await self.go(job)
            else:
                view = await self.go(job, did=await self.make(now))
        raise AssertionError(f"it goes round in circles: {self.calls[-6:]}")


@pytest_asyncio.fixture
async def browser(client: AsyncClient, readiness_app: Any) -> Browser:
    # "Deploy it" is read together with what was asked for just before, and that must not be the test before this one.
    await _sql(readiness_app, "DELETE FROM engineer_jobs WHERE user_id = :u RETURNING id", u=USER)
    return Browser(client)


@pytest.fixture(autouse=True)
def looks_again(readiness_app: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The agent that is asked to read a folder once more, and finds it as it was."""
    asked: list[str] = []

    async def ask_to_read(_: Any, *, project_id: uuid.UUID, principal: Any) -> None:
        asked.append(str(project_id))

    monkeypatch.setattr(readiness_app.state.project_keeper, "ask_to_read", ask_to_read)
    _on_github(readiness_app, monkeypatch)  # nothing is there, unless a test says so
    return asked


async def _sql(app: Any, query: str, **values: Any) -> list[Any]:
    async with app.state.sessionmaker() as session:
        result = await session.execute(text(query), values)
        await session.commit()
        return list(result.all()) if result.returns_rows else []


def _states(view: dict[str, Any]) -> list[tuple[str, str]]:
    return [(one["label"], one["state"]) for one in view["steps"]]


async def test_what_is_harmless_goes_at_once_and_is_really_done(
    browser: Browser, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    provider.answers = [
        do(
            {"do": "add_environment", "with": {"name": "Try-out", "kind": "test"}},
            {"do": "store_placeholders", "with": {"names": "SESSION_KEY, DATABASE_URL", "environment": "Try-out"}},
            {"do": "tag_project", "with": {"tag": "shop"}},
        )
    ]
    said = await browser.ask("add an environment for trying things out, with dummy values, and tag it shop", project_id)
    assert said["answer"] == "I am on it." and said["job"]["status"] == "running"
    view = await browser.run(said["job"]["id"])
    assert view["status"] == "done" and [s["state"] for s in view["steps"]] == ["done"] * 3, view
    assert "SESSION_KEY" in view["steps"][1]["say"] and "(test)" in view["steps"][1]["say"]
    stored = await _sql(readiness_app, "SELECT key FROM secrets WHERE project_id = :p", p=uuid.UUID(project_id))
    assert {row.key for row in stored} == {"SESSION_KEY", "DATABASE_URL"}
    assert (
        len(
            await _sql(
                readiness_app,
                "SELECT 1 FROM project_tags WHERE project_id = :p AND tag = 'shop'",
                p=uuid.UUID(project_id),
            )
        )
        == 1
    )

    # Once more: everything is there already, so nothing is done a second time.
    browser.calls.clear()
    provider.answers = [
        do(
            {"do": "add_environment", "with": {"name": "Try-out"}},
            {"do": "store_placeholders", "with": {"names": "SESSION_KEY", "environment": "Try-out"}},
        )
    ]
    again = await browser.run((await browser.ask("again", project_id))["job"]["id"])
    assert again["status"] == "done" and browser.calls == []
    assert "had a value already" in again["steps"][1]["say"]


async def test_its_own_idea_and_what_changes_something_wait_for_one_press(
    browser: Browser, project_id: str, provider: Provider
) -> None:
    provider.answers = [do({"do": "tag_project", "with": {"tag": "idea"}}, asked=False)]
    idea = (await browser.ask("what would you do?", project_id))["job"]
    assert idea["status"] == "proposed" and (await browser.run(idea["id"]))["now"] is None and browser.calls == []
    done = await browser.run(idea["id"], word="start")
    assert done["status"] == "done" and browser.calls == [("PUT", f"/projects/{project_id}/tags")]


async def test_deleting_needs_its_own_press_whatever_was_agreed(
    browser: Browser, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    provider.answers = [
        do({"do": "tag_project", "with": {"tag": "old"}}, {"do": "delete_project"}, {"do": "read_messages"})
    ]
    job = (await browser.ask("delete this project", project_id))["job"]
    assert job["status"] == "running", "it asks when its turn comes, and once is enough"
    view = await browser.run(job["id"])
    assert view["now"]["kind"] == "ask" and "nobody can bring them back" in view["now"]["say"]
    assert [c["word"] for c in view["now"]["choices"]] == ["yes", "skip", "stop"]
    assert await _sql(readiness_app, "SELECT 1 FROM projects WHERE id = :p", p=uuid.UUID(project_id)), (
        "it is still there"
    )
    stopped = await browser.run(job["id"], word="stop")
    assert stopped["status"] == "stopped" and _states(stopped)[2][1] == "todo"
    assert await _sql(readiness_app, "SELECT 1 FROM projects WHERE id = :p", p=uuid.UUID(project_id))

    provider.answers = [do({"do": "delete_project"})]
    job = (await browser.ask("yes, really", project_id))["job"]
    await browser.run(job["id"])
    gone = await browser.run(job["id"], word="yes")
    assert gone["status"] == "done" and gone["project_id"] is None, "the job outlives the project it deleted"
    assert not await _sql(readiness_app, "SELECT 1 FROM projects WHERE id = :p", p=uuid.UUID(project_id))


async def test_a_folder_that_is_gone_is_fetched_again_before_anything_is_planned(
    browser: Browser,
    client: AsyncClient,
    project_id: str,
    provider: Provider,
    readiness_app: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner had emptied the folder, and ForgeOps still knew its 165 files."""
    await index_project(client, project_id)
    done: list[str] = []
    settings = "UPDATE projects SET settings = settings || CAST(:s AS jsonb) WHERE id = :p"

    async def ask_to_read(_: Any, *, project_id: uuid.UUID, principal: Any) -> None:
        done.append("read")
        await _sql(readiness_app, settings, p=project_id, s=json.dumps({"last_read": {"gone": True, "problem": "x"}}))

    async def fetch(_: Any, *, project: Any, principal: Any) -> None:
        done.append("fetch")
        await _sql(readiness_app, settings, p=project["id"], s=json.dumps({"last_read": {}}))

    await _sql(
        readiness_app, settings, p=uuid.UUID(project_id), s=json.dumps({"repo_full_name": "me/shop", "clone_url": "x"})
    )
    monkeypatch.setattr(readiness_app.state.project_keeper, "ask_to_read", ask_to_read)
    monkeypatch.setattr(readiness_app.state.project_keeper, "fetch", fetch)
    provider.answers = [
        do({"do": "deploy", "with": {"where": "this computer"}}),
        as_answered(CONSULTATION),
        json.dumps(PROPOSAL),
        BRIEF,
    ]
    job = (await browser.ask("deploy it on my pc", project_id))["job"]
    view = await browser.run(job["id"], word="start")
    assert done == ["read", "fetch"], "it is looked at once, fetched once, and then planned"
    assert view["now"]["kind"] == "wait" and "/autonomous-deploy/" in view["now"]["path"], view["steps"]


async def _run_ends(app: Any, project_id: str, status: str, error: str = "") -> None:
    await _sql(
        app,
        "UPDATE autonomous_deployments SET status = :s, error_summary = :e, completed_at = now() WHERE project_id = :p AND status IN ('pending', 'running')",
        s=status, e=error or None, p=uuid.UUID(project_id),
    )  # fmt: skip


async def test_from_one_sentence_to_a_running_deployment(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    await index_project(client, project_id)
    await _sql(
        readiness_app,
        "UPDATE agent_devices SET last_seen = now() - interval '1 hour' WHERE project_id = :p",
        p=uuid.UUID(project_id),
    )
    provider.answers = [do({"do": "deploy", "with": {"where": "this computer"}}, goal="Shop runs here")]
    job = (await browser.ask("deploy it on my pc", project_id))["job"]
    assert [s["label"] for s in job["steps"]] == ["Connect your computer", "Deploy it to this computer, with Docker"]
    assert job["steps"][0]["because"], "it says why this is needed first"

    waiting = await browser.run(job["id"], word="start")
    assert waiting["now"]["kind"] == "user" and "Copy this command" in waiting["now"]["say"]
    # The page makes the code and the whole command from this. The code itself never comes to the engineer.
    pair = waiting["now"]["pair"]
    assert pair == {"project_id": project_id, "folder": "/srv/projects/indexed", "installed": True, "version": "0.0.1"}
    assert waiting["now"]["path"] == f"/pairing?project={project_id}"
    await _sql(
        readiness_app, "UPDATE agent_devices SET last_seen = now() WHERE project_id = :p", p=uuid.UUID(project_id)
    )

    provider.answers = [as_answered(CONSULTATION), json.dumps(PROPOSAL), BRIEF]
    view = await browser.run(job["id"])
    # The model chose, the page did it, and the run is on its way.
    assert view["now"]["kind"] == "wait" and "/autonomous-deploy/" in view["now"]["path"], view
    made = [path for _, path in browser.calls]
    assert made[0].endswith("/source"), "what is planned is what is in the folder now"
    assert made[1].endswith("/environments") and made[2].endswith("/plans")
    assert [p.rsplit("/", 1)[-1] for p in made[3:]] == [
        "consult",
        "answers",
        "files",
        "files",
        "prompt",
        "autonomous-deploy",
        "start",
    ]
    [row] = await _sql(
        readiness_app, "SELECT wish, answers FROM deployment_plans WHERE project_id = :p", p=uuid.UUID(project_id)
    )
    assert row.wish == "Deploy it to this computer, with Docker.\nIn my own words: deploy it on my pc"

    await _run_ends(readiness_app, project_id, "succeeded")
    done = await browser.run(job["id"])
    assert done["status"] == "done" and done["said"].startswith("It runs")
    assert done["steps"][1]["link"]["path"].startswith(f"/projects/{project_id}/autonomous-deploy/")


async def _no_token(*_: Any, **__: Any) -> None:
    return None


def _on_github(app: Any, monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    async def repositories(*_: Any, **__: Any) -> Any:
        return tuple(SimpleNamespace(full_name=name) for name in names), False

    monkeypatch.setattr(app.state.github_link_service, "repositories", repositories)


async def test_the_repository_is_the_one_on_github_that_the_words_describe(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step had said "project code review platform", which is what the owner calls it and no name on GitHub."""
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/portfolio", "me/Code_review_platform", "me/code-review-old")
    folder = f"C:/tmp/{uuid.uuid4().hex[:8]}"
    provider.answers = [
        do({"do": "add_project", "with": {"repository": "project code review platform", "folder": folder}})
    ]
    job = (await browser.ask(f"get the project code review platform from github into {folder}", None))["job"]
    assert [one["label"] for one in job["steps"]] == [f"Get me/Code_review_platform from GitHub into {folder}"]

    # Two could be meant, so they choose, and nothing is guessed.
    provider.answers = [do({"do": "add_project", "with": {"repository": "the review project"}})]
    job = (await browser.ask("get the review project from github", None))["job"]
    view = await browser.go(job["id"], word="start")
    assert view["now"]["kind"] == "ask" and "I am not certain" in view["now"]["say"]
    assert [one["label"] for one in view["now"]["choices"]] == ["me/Code_review_platform", "me/code-review-old", "Stop"]
    chosen = await browser.go(job["id"], word="r1")
    assert chosen["now"]["calls"][0]["body"]["repo_full_name"] == "me/code-review-old"

    provider.answers = [do({"do": "add_project", "with": {"repository": "weather station"}})]
    job = (await browser.ask("get my weather station from github", None))["job"]
    view = await browser.go(job["id"], word="start")
    assert "None of your repositories on GitHub is called 'weather station'" in view["now"]["say"]


TWO_PLACES = PROPOSAL | {
    "delivery": [
        {"kind": "github", "title": "Send it to GitHub", "files": []},
        *PROPOSAL["delivery"],
    ]
}


async def test_every_place_and_name_that_was_said_is_what_happens(
    browser: Browser,
    client: AsyncClient,
    project_id: str,
    provider: Provider,
    readiness_app: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner named four places, and one was delivered, to a repository and a folder of the engineer's own choice."""
    await index_project(client, project_id)
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    monkeypatch.setattr(readiness_app.state.github_link_service, "usable_token", _no_token)  # so GitHub is not asked
    said = "deploy it to docker on my pc and push it to github as a private repo named test-shop-122"
    # The model forgets the second place. What was said is held against its steps by the server.
    named = {"where": "this computer", "repository": "test-shop-122"}
    provider.answers = [
        do({"do": "deploy", "with": named}), as_answered(CONSULTATION), json.dumps(TWO_PLACES), BRIEF,
    ]  # fmt: skip
    job = (await browser.ask(said, project_id))["job"]
    assert [s["label"] for s in job["steps"]] == [
        "Deploy it to this computer, with Docker and GitHub (repository 'test-shop-122')"
    ]
    view = await browser.run(job["id"], word="start")
    assert view["now"] and view["now"]["kind"] == "wait", view
    assert said in provider.prompts[1] and said in provider.prompts[2], "nothing of it gets lost on the way"
    assert "The user chose: target here, on your own computer, in Docker" in provider.prompts[2], provider.prompts[2]
    [run] = await _sql(
        readiness_app,
        "SELECT configuration FROM autonomous_deployments WHERE project_id = :p", p=uuid.UUID(project_id),
    )  # fmt: skip
    wanted = run.configuration["github_config"]
    assert (wanted["repository_name"], wanted["repository_mode"], wanted["repository_visibility"]) == (
        "me/test-shop-122",
        "new",
        "private",
    )
    kinds = [step["kind"] for step in run.configuration["plan_steps"]]
    assert kinds == ["docker", "compose", "github"], "their own computer shows first whether it builds"


async def _deploying(browser: Browser, client: AsyncClient, project_id: str, provider: Provider) -> str:
    await index_project(client, project_id)
    provider.answers = [
        do({"do": "deploy", "with": {"where": "this computer"}}),
        as_answered(CONSULTATION),
        json.dumps(PROPOSAL),
        BRIEF,
    ]
    job = str((await browser.ask("deploy it on my pc", project_id))["job"]["id"])
    view = await browser.run(job, word="start")
    assert view["now"] and view["now"]["kind"] == "wait", json.dumps([view["said"], view["steps"]])[:1500]
    return job


def _rescue(
    *steps: dict[str, Any], say: str = "The lock file is old, so I have it built with npm install.", **more: Any
) -> str:
    named = [{"do": s["do"], "words": [{"name": k, "value": v} for k, v in s.get("with", {}).items()]} for s in steps]
    return json.dumps(
        {"cause": "package-lock.json does not have ably", "say": say, "solvable": True, "steps": named, **more}
    )


async def test_an_error_is_thought_about_and_solved(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    job = await _deploying(browser, client, project_id, provider)
    await _run_ends(readiness_app, project_id, "failed", "npm ci: Missing: ably@2.3.0 from lock file")
    provider.prompts.clear()
    fix = {"do": "deploy", "with": {"where": "this computer", "wish": "Use npm install instead of npm ci."}}
    provider.answers = [_rescue(fix), as_answered(CONSULTATION), json.dumps(PROPOSAL), BRIEF]
    view = await browser.run(job)
    assert "Missing: ably@2.3.0 from lock file" in provider.prompts[0] and "deploy it on my pc" in provider.prompts[0]
    assert "[FAILED, this is the one] deploy" in provider.prompts[0]
    assert _states(view) == [
        ("Deploy it to this computer, with Docker", "changed"),
        ("Deploy it to this computer, with Docker", "doing"),
    ]
    assert view["steps"][0]["say"] == "The lock file is old, so I have it built with npm install."
    assert view["now"]["kind"] == "wait", "it goes on by itself, because it is what was agreed"
    wishes = await _sql(
        readiness_app,
        "SELECT wish FROM deployment_plans WHERE project_id = :p ORDER BY created_at DESC",
        p=uuid.UUID(project_id),
    )
    assert wishes[0].wish == (
        "Deploy it to this computer, with Docker.\nUse npm install instead of npm ci.\nIn my own words: deploy it on my pc"
    )
    await _run_ends(readiness_app, project_id, "succeeded")
    assert (await browser.run(job))["status"] == "done"


async def test_what_the_agent_does_is_done_when_the_agent_has_done_it(
    browser: Browser, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    """Being accepted is not being done. A restart of a container that does not exist was once reported as a success."""

    async def becomes(status: str, **result: str) -> None:
        await _sql(
            readiness_app,
            "UPDATE change_sets SET status = :s, result = CAST(:r AS jsonb) WHERE project_id = :p AND status NOT IN ('rolled_back', 'applied')",
            s=status, r=json.dumps(result), p=uuid.UUID(project_id),
        )  # fmt: skip

    restart = {"do": "container", "with": {"container": "shop-web", "action": "restart"}}
    provider.answers = [do(restart)]
    job = (await browser.ask("restart shop-web", project_id))["job"]["id"]
    waiting = await browser.run(job, word="start")
    assert waiting["now"]["kind"] == "user" and waiting["now"]["path"] == "/approvals", waiting["steps"]
    await becomes("applying")
    assert (await browser.run(job))["now"]["kind"] == "wait"
    await becomes("rolled_back", error="No such container: shop-web")
    provider.answers = [
        _rescue(restart | {"with": {"container": "shop", "action": "restart"}}, say="It is called 'shop'.")
    ]
    view = await browser.run(job)
    assert "No such container: shop-web" in provider.prompts[-1]
    assert _states(view) == [("Restart the container shop-web", "changed"), ("Restart the container shop", "doing")]
    await becomes("applied", output="shop")
    assert (await browser.run(job))["said"] == "shop: restart is done."


async def test_stopping_the_job_stops_the_deployment(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    job = await _deploying(browser, client, project_id, provider)
    view = await browser.run(job, word="stop")
    assert browser.calls[-1][1].endswith("/cancel") and view["status"] in {"running", "stopped"}
    await _sql(
        readiness_app,
        "UPDATE autonomous_deployments SET status = 'cancelled' WHERE project_id = :p",
        p=uuid.UUID(project_id),
    )
    view = await browser.run(job)
    assert view["status"] == "stopped" and _states(view)[-1] == ("Stop the deployment", "done")


async def test_an_agent_in_the_wrong_folder_is_noticed_before_anything_is_planned(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    await index_project(client, project_id)
    elsewhere = json.dumps({"last_read": {"folder": "/srv/projects", "files": 3, "at": datetime.now(UTC).isoformat()}})
    await _sql(
        readiness_app,
        "UPDATE projects SET settings = CAST(:s AS jsonb) WHERE id = :p",
        s=elsewhere,
        p=uuid.UUID(project_id),
    )
    provider.answers = [do({"do": "deploy", "with": {"where": "this computer"}})]
    job = (await browser.ask("deploy it on my pc", project_id))["job"]["id"]
    view = await browser.run(job, word="start")
    assert view["now"]["kind"] == "ask" and '--workspace "/srv/projects/indexed"' in view["now"]["say"]
    assert len(provider.prompts) == 1 and browser.calls == [], "nothing was thought about or made"


async def test_going_somewhere_else_is_asked_about_first(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    job = await _deploying(browser, client, project_id, provider)
    await _run_ends(readiness_app, project_id, "failed", "Docker cannot be used here")
    browser.calls.clear()
    provider.answers = [
        _rescue({"do": "deploy", "with": {"where": "vercel"}}, say="Docker cannot be used here, and Vercel can.")
    ]
    view = await browser.run(job)
    assert view["now"]["kind"] == "ask" and "more than you agreed to" in view["now"]["say"] and browser.calls == []
    view = await browser.run(job, word="yes")
    assert view["now"]["kind"] == "user" and "vercel.com" in view["now"]["say"], "the account is needed for it"
    assert view["steps"][-1]["label"] == "Deploy it to Vercel"


async def test_what_cannot_be_solved_is_said_with_what_is_left_to_do(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    job = await _deploying(browser, client, project_id, provider)
    await _run_ends(readiness_app, project_id, "failed", "the licence server refused the key")
    hopeless = {"cause": "the licence has ended", "say": "The licence of the font server has ended.", "solvable": False}
    deleting = _rescue({"do": "take_down"}, {"do": "deploy"})
    # Its first idea is to delete something. That goes back to it, and it has to be honest.
    provider.answers = [
        deleting,
        json.dumps(hopeless | {"left_for_the_user": "Renew it at fonts.example, then tell me to go on."}),
    ]
    provider.prompts.clear()
    view = await browser.run(job)
    assert "never done to get rid of an error" in provider.prompts[1]
    assert view["status"] == "failed" and view["said"].endswith("Renew it at fonts.example, then tell me to go on.")

    # Asked afterwards, it knows what it did itself.
    provider.answers = ["The licence has ended."]
    await browser.ask("what happened?", project_id)
    assert "Your last job, 'x', is failed: The licence of the font server has ended." in provider.prompts[-1]


async def test_a_no_of_a_rule_is_not_worked_around(browser: Browser, project_id: str, provider: Provider) -> None:
    provider.answers = [do({"do": "tag_project", "with": {"tag": "x"}})]
    job = (await browser.ask("tag it", project_id))["job"]["id"]
    now = (await browser.go(job))["now"]
    refused = {
        "token": now["token"],
        "ok": False,
        "code": "policy-denied",
        "status": 403,
        "detail": "Nobody changes this on a Friday.",
    }
    view = await browser.go(job, did=refused)
    assert (
        view["status"] == "failed" and "Nobody changes this on a Friday." in view["said"] and len(provider.prompts) == 1
    )


async def test_something_that_is_only_busy_is_tried_again_by_itself(
    browser: Browser, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    provider.answers = [do({"do": "tag_project", "with": {"tag": "busy"}})]
    job = (await browser.ask("tag it", project_id))["job"]["id"]
    now = (await browser.go(job))["now"]
    view = await browser.go(
        job, did={"token": now["token"], "ok": False, "code": "transport-error", "detail": "Failed to fetch"}
    )
    assert view["now"]["kind"] == "wait" and "again in 4 seconds" in view["now"]["say"]
    assert (await browser.go(job))["now"]["kind"] == "wait", "not before the time"
    await _sql(
        readiness_app,
        "UPDATE engineer_jobs SET document = jsonb_set(document, '{steps,0,kept,wait_until}', to_jsonb(CAST(:t AS text))) WHERE id = :j",
        t=(datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        j=uuid.UUID(job),
    )
    done = await browser.run(job)
    assert done["status"] == "done" and done["steps"][0]["solved"] == ["Failed to fetch"] and len(provider.prompts) == 1


async def test_a_page_that_is_loaded_again_goes_on_and_a_second_tab_only_watches(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider
) -> None:
    provider.answers = [
        do({"do": "add_environment", "with": {"name": "one"}}, {"do": "add_environment", "with": {"name": "two"}})
    ]
    job = (await browser.ask("two environments", project_id))["job"]["id"]
    first = (await browser.go(job))["now"]
    other = await Browser(client, "tab-two").go(job)
    assert other["elsewhere"] is True and other["now"]["kind"] == "wait"
    # The call was made and the page was closed before it could say so. Looking again shows that it is done.
    await browser.make(first)
    active = (await client.get("/api/v1/engineer/jobs?active=true")).json()["jobs"]
    assert job in {one["id"] for one in active}
    browser.calls.clear()
    view = await browser.run(job)
    assert view["status"] == "done" and len(browser.calls) == 1, "only the second one was still to do"
    late = await browser.go(job, did={"token": first["token"], "ok": False, "code": "x", "detail": "too late"})
    assert late["status"] == "done"


async def test_pause_holds_it_and_another_word_goes_on(browser: Browser, project_id: str, provider: Provider) -> None:
    provider.answers = [do({"do": "tag_project", "with": {"tag": "held"}})]
    job = (await browser.ask("tag it", project_id))["job"]["id"]
    held = await browser.go(job, word="pause")
    assert held["status"] == "paused" and held["now"] is None and (await browser.run(job))["now"] is None
    assert (await browser.run(job, word="resume"))["status"] == "done"


async def test_a_job_that_was_left_alone_does_not_go_on_by_itself(
    browser: Browser, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    provider.answers = [do({"do": "tag_project", "with": {"tag": "late"}})]
    job = (await browser.ask("tag it", project_id))["job"]["id"]
    await _sql(
        readiness_app, "UPDATE engineer_jobs SET updated_at = now() - interval '1 hour' WHERE id = :j", j=uuid.UUID(job)
    )
    assert (await browser.run(job))["status"] == "paused" and browser.calls == []
    assert (await browser.run(job, word="resume"))["status"] == "done"


async def test_nobody_sees_the_job_of_somebody_else(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    provider.answers = [do({"do": "tag_project", "with": {"tag": "mine"}})]
    job = (await browser.ask("tag it", project_id))["job"]["id"]
    await _sql(
        readiness_app,
        "INSERT INTO users (id, email, name, role, idp_subject, is_active) VALUES (:i, 'o@example.invalid', 'O', 'admin', 'o', true) ON CONFLICT DO NOTHING",
        i=uuid.UUID(int=77),
    )
    await _sql(
        readiness_app, "UPDATE engineer_jobs SET user_id = :o WHERE id = :j", o=uuid.UUID(int=77), j=uuid.UUID(job)
    )
    assert (await client.post(f"/api/v1/engineer/jobs/{job}/go", json={"by": "tab-one"})).status_code == 404
    assert (await client.post(f"/api/v1/engineer/jobs/{job}/solve")).status_code == 404
    assert job not in {one["id"] for one in (await client.get("/api/v1/engineer/jobs")).json()["jobs"]}


async def test_words_that_are_not_on_the_list_go_back_once(
    browser: Browser, project_id: str, provider: Provider
) -> None:
    right = json.dumps({"steps": [{"do": "tag_project", "words": [{"name": "tag", "value": "right"}]}]})
    provider.answers = [do({"do": "label_project", "with": {"label": "right"}}), right]
    job = (await browser.ask("label it 'right'", project_id))["job"]
    assert "there is nothing called 'label_project'" in provider.prompts[1]
    assert [s["label"] for s in job["steps"]] == ["Add the tag 'right'"]
    provider.answers = [httpx.Response(200, json={}) for _ in range(0)] + ["No block, only words."]
    assert (await browser.ask("hello there", project_id))["job"] is None


async def test_what_looks_like_a_secret_is_typed_by_the_user(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider
) -> None:
    provider.answers = [do({"do": "enter_values", "with": {"names": "STRIPE_SECRET"}})]
    job = (await browser.ask("store my stripe secret", project_id))["job"]["id"]
    view = await browser.run(job)
    assert view["now"]["kind"] == "user" and "I do not see it" in view["now"]["say"]
    assert {"at": "id:secret-key", "text": "STRIPE_SECRET"} in view["now"]["spots"]
    body = {"project_id": project_id, "environment": "dev", "key": "STRIPE_SECRET", "value": "typed-by-hand"}
    assert (await client.post("/api/v1/secrets", json=body)).status_code < 300
    done = await browser.run(job)
    assert done["status"] == "done" and "typed-by-hand" not in json.dumps(done)
    assert USER is not None


# ─── what the owner said on 2 January 2027 ────────────────────────────────────

WANTED = (
    "I want to deploy my portfolio named projject from githubrepo deployed on my docker vercel, and deploy it to AWS and, and "
    "deploy it to Cloudflare Pages,, and push it to GitHub as private repo named testing on portfolio\nalso in my pc at this path {}"
)


def _repository_on_github(monkeypatch: pytest.MonkeyPatch, app: Any) -> None:
    async def repository(*_: Any, owner: str, name: str, **__: Any) -> Any:
        return Repository(
            full_name=f"{owner}/{name}", owner=owner, name=name, private=False, default_branch="main",
            pushed_at="2027-01-01T00:00:00Z", language="TypeScript", size_kb=10, archived=False,
            clone_url=f"https://github.com/{owner}/{name}.git", html_url=f"https://github.com/{owner}/{name}",
        )  # fmt: skip

    monkeypatch.setattr(GitHubUserClient, "repository", repository)
    monkeypatch.setattr(app.state.github_link_service, "usable_token", _no_token)


async def _emptied(app: Any, folder: str, name: str = "projject") -> str:
    """A project made of a folder in which the agent looked and found nothing. The agent is still connected to it."""
    project = uuid.uuid4()
    settings = {"last_read": {"files": 0, "problem": "the agent looked and found no files there", "folder": folder}}
    await _sql(
        app,
        "INSERT INTO projects (id, tenant_id, name, path, settings) VALUES (:i, :t, :n, :f, CAST(:s AS jsonb))",
        i=project, t=TENANT, n=name, f=folder, s=json.dumps(settings),
    )  # fmt: skip
    await _sql(
        app,
        "INSERT INTO agent_devices (id, project_id, status, agent_version, platform, last_seen) "
        "VALUES (:i, :p, 'active', '0.2.3', 'windows/amd64', now())",
        i=uuid.uuid4(), p=project,
    )  # fmt: skip
    return str(project)


async def test_my_portfolio_from_github_is_not_an_empty_project_called_projject(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/testing-on-portfolio", "me/Portfolio", "me/garden")
    folder = f"C:\\tmp\\{uuid.uuid4().hex[:8]}\\New folder"
    # Word for word what the model had answered.
    provider.answers = [
        do(
            {"do": "add_project", "with": {"name": "projject", "folder": folder}},
            {
                "do": "deploy",
                "with": {"where": "this computer, vercel, cloudflare, github, aws", "repository": "testing"},
            },
        )
    ]
    job = (await browser.ask(WANTED.format(folder), None))["job"]
    labels = [one["label"] for one in job["steps"]]
    assert labels[0] == f"Get me/Portfolio from GitHub into {folder}" and "'testing-on-portfolio'" in labels[-1], labels
    assert "repository me/Portfolio on GitHub" in provider.prompts[0], "it is told which one their words mean"
    assert "me/garden" not in provider.prompts[0], "and nothing about the others"
    assert len(provider.prompts) == 1, "no second question to the model is needed for it"
    # What was understood is on the page before anything is done, and so is the way it goes.
    told = job["understood"]
    assert (told["from_github"], told["folder"], told["repository"]) == ("me/Portfolio", folder, "testing-on-portfolio")
    assert [one["id"] for one in told["places"]] == ["computer", "vercel", "cloudflare", "github", "aws"]
    assert told["way"] == "itself"
    view = await browser.go(job["id"], word="steps")
    assert view["status"] == "proposed" and view["understood"]["way"] == "steps"
    assert view["steps"][-1]["label"].endswith(", step by step")
    assert (await browser.go(job["id"], word="itself"))["understood"]["way"] == "itself"
    view = await browser.go(job["id"], word="start")
    assert view["now"]["calls"][0]["body"] == {"repo_full_name": "me/Portfolio", "parent_directory": folder}


async def test_a_correction_stays_with_what_was_asked_for_also_when_a_project_is_made_up(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/testing-on-portfolio", "me/Portfolio", "me/garden")
    folder = f"C:\\tmp\\{uuid.uuid4().hex[:8]}\\New folder"
    places = "this computer, vercel, cloudflare, github"
    provider.answers = [
        do(
            {"do": "add_project", "with": {"name": "projject", "folder": folder}},
            {"do": "deploy", "with": {"where": f"{places}, aws"}},
        ),
        # Word for word what the model made of the correction. Nobody has a project of that name.
        do(
            {"do": "use_project", "with": {"project": "projject"}},
            {"do": "deploy", "with": {"where": places, "repository": "testing", "mode": "manual"}},
        ),
    ]
    await browser.ask(WANTED.format(folder), None)
    told = (await browser.ask("no not aws, and do it step by step", None))["job"]["understood"]
    assert (told["from_github"], told["folder"], told["repository"]) == ("me/Portfolio", folder, "testing-on-portfolio")
    assert [one["id"] for one in told["places"]] == ["computer", "vercel", "cloudflare", "github"]
    assert told["way"] == "steps"
    # The next test begins without a sentence before it.
    await _sql(readiness_app, "DELETE FROM engineer_jobs WHERE user_id = :u RETURNING id", u=USER)


async def test_an_order_nobody_can_read_is_asked_for_again_and_not_only_promised(
    browser: Browser, provider: Provider, project_id: str
) -> None:
    again = {"steps": [{"do": "deploy", "with": [{"name": "where", "value": "vercel"}]}]}
    provider.answers = ['I am deploying it.\n\n```do\n{"steps": [{"do": "deploy", \n```', json.dumps(again)]
    job = (await browser.ask("deploy it to vercel", project_id))["job"]
    assert [one["id"] for one in job["understood"]["places"]] == ["vercel"]


async def test_github_is_not_looked_at_unless_it_was_said(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch, project_id: str
) -> None:
    """A project that is not there is asked for. What fits on GitHub is taken only after somebody said to look there."""
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/Folio-site", "me/garden")
    _repository_on_github(monkeypatch, readiness_app)
    provider.answers = [
        do(
            {"do": "add_project", "with": {"repository": "me/Folio-site"}},
            {"do": "deploy", "with": {"where": "vercel"}},
        )
    ]
    job = (await browser.ask("deploy my folio site to vercel", project_id))["job"]
    assert not any("GitHub" in one["label"] and one["label"].startswith("Get ") for one in job["steps"]), job["steps"]
    assert "They did not say that it is on GitHub" in provider.prompts[0]
    view = await browser.go(job["id"], word="start")
    now = view["now"]
    assert now["kind"] == "ask" and "You have no project called 'Folio-site' in ForgeOps" in now["say"], now
    assert [one["label"] for one in now["choices"]][-2:] == ["Look on my GitHub", "Stop"]
    view = await browser.go(job["id"], word="github")
    assert view["now"]["calls"][0]["body"]["repo_full_name"] == "me/Folio-site", view["now"]


async def test_an_answer_can_be_typed_when_none_of_the_buttons_is_meant(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(
        readiness_app, monkeypatch, "me/garden", "me/kitchen", "me/cellar", "me/Portfolio", "me/web-shop", "me/shop-api"
    )
    provider.answers = [
        do({"do": "add_project", "with": {"repository": "spaceship"}}, {"do": "deploy", "with": {"where": "vercel"}})
    ]
    job = (await browser.ask("deploy spaceship from github to vercel", None))["job"]
    assert (await browser.go(job["id"], word="start"))["now"]["kind"] == "ask"
    # One that nobody has: it says so, and asks once more.
    now = (await browser.go(job["id"], said="rocket"))["now"]
    assert now["kind"] == "ask" and "None of your repositories on GitHub is called 'rocket'" in now["say"]
    # Two that fit: these two are offered.
    now = (await browser.go(job["id"], said="the shop one"))["now"]
    assert [one["label"] for one in now["choices"]] == ["me/web-shop", "me/shop-api", "Stop"], now
    # A slip of the fingers, and it is clear all the same.
    now = (await browser.go(job["id"], said="portfollio"))["now"]
    assert now["kind"] == "do" and now["calls"][0]["body"]["repo_full_name"] == "me/Portfolio", now


async def test_a_folder_that_is_not_there_is_asked_for_and_never_made_up(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "work" / "New folder").mkdir(parents=True)
    monkeypatch.setattr("src.core.folders.on_disk", lambda path: tmp_path)
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/Portfolio", "me/garden")
    # Word for word what the model made of it: the sentence goes on inside the name of the folder.
    wrong = {"folder": "C:\\work\\New folder deploy my project", "repository": "me/Portfolio"}
    steps = do({"do": "add_project", "with": wrong}, {"do": "deploy", "with": {"where": "this computer, vercel"}})
    provider.answers = [steps, steps]
    said = "in my pc in this folder C:\\work\\{} deploy my project from github the repo is named portfollio i think so deploy it to vercel"
    job = (await browser.ask(said.format("New folder"), None))["job"]
    told = job["understood"]
    assert (told["from_github"], told["folder"]) == ("me/Portfolio", "C:\\work\\New folder")
    assert [one["id"] for one in told["places"]] == ["vercel"], "the folder is on this computer, and nobody said Docker"
    now = (await browser.go(job["id"], word="start"))["now"]
    assert now["calls"][0]["body"] == {"repo_full_name": "me/Portfolio", "parent_directory": "C:\\work\\New folder"}
    await browser.go(job["id"], word="stop")

    job = (await browser.ask(said.format("New foldr"), None))["job"]
    now = (await browser.go(job["id"], word="start"))["now"]
    assert now["kind"] == "ask" and "There is no folder C:\\work\\New foldr on your computer" in now["say"], now
    assert [one["label"] for one in now["choices"]] == ["C:\\work\\New folder", "Make this folder", "Stop"]
    now = (await browser.go(job["id"], said="nowhere"))["now"]
    assert now["kind"] == "ask" and "C:\\work\\nowhere" in now["say"], now
    # A folder that is there, and is none for a project: why it is not taken is said, and another one is asked for.
    (tmp_path / "Windows" / "fonts").mkdir(parents=True)
    now = (await browser.go(job["id"], said="C:\\Windows\\fonts"))["now"]
    assert now["kind"] == "ask" and "belongs to the system" in now["say"] and "Which folder" in now["say"], now
    now = (await browser.go(job["id"], said="C:\\work\\new folder"))["now"]
    assert now["kind"] == "do" and now["calls"][0]["body"]["parent_directory"] == "C:\\work\\New folder", now


async def test_no_project_is_made_in_a_folder_that_is_not_there_whoever_asks(
    browser: Browser, client: AsyncClient, readiness_app: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The form on the page Projects takes the same way as the engineer, and is told the same."""
    (tmp_path / "work" / "New folder").mkdir(parents=True)
    monkeypatch.setattr("src.core.folders.on_disk", lambda path: tmp_path)
    _repository_on_github(monkeypatch, readiness_app)
    wrong = "C:\\work\\New folder deploy my project"
    body = {"repo_full_name": "me/Portfolio", "parent_directory": wrong}
    refused = await client.post("/api/v1/projects/from-github", json=body)
    assert refused.status_code == 422 and f"There is no folder {wrong} on this computer" in refused.json()["detail"]
    refused = await client.post("/api/v1/projects", json={"name": "x", "path": "C:\\work\\New foldr"})
    assert refused.status_code == 422 and "Did you mean C:\\work\\New folder?" in refused.json()["detail"]
    # Capitals do not matter on Windows, and it is kept as it is written there.
    made = await client.post("/api/v1/projects/from-github", json=body | {"parent_directory": "c:\\work\\new FOLDER"})
    assert made.status_code == 201 and made.json()["path"] == "C:\\work\\New folder/Portfolio", made.text
    wished = await client.post(
        "/api/v1/projects/from-github", json=body | {"parent_directory": "C:\\new one", "make_folder": True}
    )
    assert wished.status_code == 201 and wished.json()["path"] == "C:\\new one/Portfolio", wished.text
    for path, why in (
        ("C:\\", "a whole disk"),
        ("C:\\Windows", "the system"),
        ("C:\\Users\\me\\.ssh", "keys and sign-ins"),
    ):
        refused = await client.post("/api/v1/projects", json={"name": "x", "path": path})
        assert refused.status_code == 422 and why in refused.json()["detail"]


async def test_a_question_about_a_repository_offers_the_ones_on_github(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/garden", "me/kitchen")
    wrong = {"question": "Which GitHub repository holds your spaceship?", "options": ["Test project 1", "projject"]}
    provider.answers = [f"```do\n{json.dumps(wrong)}\n```"]
    asked = (await browser.ask("deploy my spaceship from github to vercel", None))["question"]
    assert asked["options"] == ["me/garden", "me/kitchen"] and "find no repository" in asked["ask"]


async def test_a_repository_that_is_not_there_is_asked_for(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/garden", "me/kitchen")
    provider.answers = [
        do({"do": "add_project", "with": {"repository": "spaceship"}}, {"do": "deploy", "with": {"where": "vercel"}})
    ]
    job = (await browser.ask("deploy spaceship from github to vercel", None))["job"]
    now = (await browser.go(job["id"], word="start"))["now"]
    assert now["kind"] == "ask" and [one["label"] for one in now["choices"]] == ["me/garden", "me/kitchen", "Stop"]


async def test_it_does_not_promise_what_it_could_not_begin(
    browser: Browser, provider: Provider, project_id: str
) -> None:
    provider.answers = ["I am deploying it now.\n\n```do\nnothing anybody can read\n```", "no json", "no json either"]
    said = await browser.ask("do the thing", project_id)
    assert said["job"] is None and "nothing has begun" in said["answer"] and "I am deploying" not in said["answer"]


async def test_an_empty_folder_sends_the_engineer_to_github_and_not_the_user_to_their_files(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/Portfolio", "me/shop")
    _repository_on_github(monkeypatch, readiness_app)
    folder = f"C:\\tmp\\{uuid.uuid4().hex[:8]}"
    project = await _emptied(readiness_app, folder, "portfolio")
    provider.answers = [do({"do": "deploy", "with": {"where": "this computer"}})] * 2
    # When it is said, nobody has to fail first.
    told = (await browser.ask("deploy my portfolio from github on my pc", project))["job"]
    assert told["steps"][0]["label"] == f"Get me/Portfolio from GitHub into {folder}"
    job = (await browser.ask("deploy it on my pc", project))["job"]
    view = await browser.run(job["id"], word="start")
    # Nobody said GitHub this time, so what fits is offered and not simply fetched.
    assert view["now"]["kind"] == "ask" and f"There is nothing in {folder}" in view["now"]["say"], view["now"]
    assert [one["label"] for one in view["now"]["choices"]] == ["me/Portfolio", "Stop"]
    assert not any("repository" in path for _, path in browser.calls)
    view = await browser.run(job["id"], word="r0")
    assert len(provider.prompts) == 2, "nothing of this needs a model"
    fetched = next(one for one in view["steps"] if one["because"] == "The folder on your computer is empty.")
    assert fetched["state"] == "done", view["steps"]
    assert ("PUT", f"/projects/{project}/repository") in browser.calls
    [row] = await _sql(readiness_app, "SELECT name, path, settings FROM projects WHERE id = :p", p=uuid.UUID(project))
    assert (row.name, row.path, row.settings["clone_state"]) == ("Portfolio", folder, "awaiting_clone")
    assert view["project_id"] == project, "the folder and the computer that is connected to it stay"

    # With files in it, it is a project of its own, and no repository takes its place.
    await index_project(browser.client, project)
    answer = await browser.client.put(f"/api/v1/projects/{project}/repository", json={"repo_full_name": "me/shop"})
    assert answer.status_code >= 400 and "has files already" in answer.json()["detail"]


async def test_the_repository_named_afterwards_goes_into_the_folder_that_is_there(
    browser: Browser, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "The repo is on github named Portfolio" came after a job that had failed, and said none of the rest again."""
    await link_github(readiness_app, user_id=USER, tenant_id=TENANT, login="me", token="t")
    _on_github(readiness_app, monkeypatch, "me/testing-on-portfolio", "me/Portfolio")
    _repository_on_github(monkeypatch, readiness_app)
    folder = f"C:\\tmp\\{uuid.uuid4().hex[:8]}"
    project = await _emptied(readiness_app, folder)
    provider.answers = [do({"do": "deploy", "with": {"where": "this computer"}})]
    first = (await browser.ask(WANTED.format(folder), project))["job"]
    await browser.go(first["id"], word="stop")
    provider.answers = [
        do(
            {"do": "make_repository", "with": {"name": "testing on portfolio", "visibility": "private"}},
            {"do": "deploy", "with": {"where": "vercel, github", "repository": "Portfolio"}},
        )
    ]
    job = (await browser.ask("the repo is oo github named Portfolio", project))["job"]
    labels = [one["label"] for one in job["steps"]]
    assert labels[0] == f"Get me/Portfolio from GitHub into {folder}"
    assert not [one for one in labels if one.startswith("Make the repository")]
    assert labels[-1].startswith("Deploy it to this computer, with Docker, Vercel, Cloudflare Pages, GitHub and AWS")
    assert "'testing-on-portfolio'" in labels[-1]


async def test_step_by_step_every_choice_is_shown_and_waits_for_a_yes(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    await index_project(client, project_id)
    provider.answers = [
        do({"do": "deploy", "with": {"where": "this computer"}}), as_answered(CONSULTATION), json.dumps(PROPOSAL), BRIEF,
    ]  # fmt: skip
    job = (await browser.ask("deploy it on my pc step by step", project_id))["job"]
    assert job["steps"][-1]["label"].endswith(", step by step")
    view = await browser.run(job["id"], word="start")
    assert view["now"]["kind"] == "ask" and "answers I chose" in view["now"]["say"], view["now"]
    assert view["now"]["path"].endswith("/deploy?mode=manual")
    assert all(one["at"].startswith("pick:option-") for one in view["now"]["spots"]) and view["now"]["spots"]
    assert [one["word"] for one in view["now"]["choices"]] == ["go", "mine", "rest", "stop"]
    view = await browser.run(job["id"], word="go")
    assert "files it needs." in view["now"]["say"] and "- `Dockerfile`: " in view["now"]["say"]
    view = await browser.run(job["id"], word="go")
    assert "Shall I write the files?" in view["now"]["say"]
    [plan] = await _sql(
        readiness_app, "SELECT mode FROM deployment_plans WHERE project_id = :p", p=uuid.UUID(project_id)
    )
    assert plan.mode == "manual"
    # Somebody who has seen enough lets it go on by itself.
    view = await browser.run(job["id"], word="rest")
    assert view["now"]["kind"] == "wait" and "/autonomous-deploy/" in view["now"]["path"], view


async def test_without_a_word_about_it_the_page_shows_the_automatic_way(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider
) -> None:
    await index_project(client, project_id)
    provider.answers = [do({"do": "deploy", "with": {"where": "this computer"}})]
    job = (await browser.ask("deploy it on my pc", project_id))["job"]
    view = await browser.go(job["id"], word="start")
    assert view["now"]["path"].endswith("/deploy?mode=automatic")


async def test_it_asks_with_options_when_two_things_could_be_meant(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider
) -> None:
    asks = {"question": "Which shop?", "options": ["The web shop", "The shop's API", "The web shop"], "many": False}
    provider.answers = [f"There are two of them.\n\n```do\n{json.dumps(asks)}\n```"]
    said = await browser.ask("restart the shop on vercel and docker", project_id)
    assert said["answer"] == "There are two of them." and said["job"] is None
    assert said["question"] == {"ask": "Which shop?", "options": ["The web shop", "The shop's API"], "many": False}
    # The answer is two words, and what was said before it still counts.
    provider.answers = [do({"do": "deploy", "with": {"where": "vercel"}})]
    response = await client.post(
        "/api/v1/engineer/ask",
        json={"question": "The web shop", "before": "deploy the shop on vercel and docker", "project_id": project_id},
    )
    job = frames(response.text)[-1][1]["job"]
    assert [one["id"] for one in job["understood"]["places"]] == ["computer", "vercel"]


async def test_where_it_goes_is_asked_when_nobody_said_it(
    browser: Browser, client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    await index_project(client, project_id)
    provider.answers = [do({"do": "deploy"}), as_answered(CONSULTATION), json.dumps(PROPOSAL), BRIEF]
    job = (await browser.ask("deploy it", project_id))["job"]
    view = await browser.run(job["id"], word="start")
    now = view["now"]
    assert now["kind"] == "ask" and now["many"] is True and "Where shall it go?" in now["say"]
    assert [one["word"] for one in now["choices"]] == [
        "computer",
        "vercel",
        "cloudflare",
        "github",
        "aws",
        "decide",
        "stop",
    ]
    assert "I ask you to connect it first" in now["choices"][1]["label"] and "(" not in now["choices"][0]["label"]
    view = await browser.run(job["id"], word="computer")
    assert view["now"]["kind"] == "wait" and "/autonomous-deploy/" in view["now"]["path"], view
    assert view["now"]["spots"] == [], "while it runs, nothing on the page is pointed at"
    [plan] = await _sql(
        readiness_app, "SELECT wish FROM deployment_plans WHERE project_id = :p", p=uuid.UUID(project_id)
    )
    assert "Deploy it to this computer" in plan.wish
