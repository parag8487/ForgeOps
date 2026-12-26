# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""What one project's repair does for the next one. The server, the worker and the database are real; the provider and the
agent are played, as in `test_automatic_runs`.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.core.lessons import sign_of
from src.learning import lessons as learning
from src.learning.reflector import statement_digest

from .engineer_support import FILES, Provider, ensure_user, install_provider, pair_agent
from .readiness_app_support import TENANT, USER
from .test_automatic_runs import BUILD_FAILED, PLANNED, RUNNING, Agent, _diagnosis, runner
from .test_plan_runs import CLEAN, DOCKERFILE, _files, readiness_app  # noqa: F401 - the app with real policies
from .wiring import wires

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

FIXED = DOCKERFILE.replace("COPY server.js ./", "COPY server.js package-lock.json ./")
RULE = "Copy the lockfile into the image before the packages are installed."
LESSON = {
    "rule": RULE,
    "for_projects_with": ["express"],
    "file": "dockerfile",
    "must_have": "COPY server.js package-lock.json",
}
TAUGHT = "## WHAT EARLIER DEPLOYMENTS TAUGHT"
WRITTEN = [*PLANNED, _files(Dockerfile=DOCKERFILE), CLEAN]
REPAIRED = [_diagnosis(lesson=LESSON), _files(Dockerfile=FIXED), CLEAN]

Deploy = Callable[..., Awaitable[dict[str, Any]]]


@pytest_asyncio.fixture
async def provider(readiness_app: Any) -> Provider:
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    readiness_app.state.reference_checker = None
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(text("DELETE FROM lessons"))
        await session.commit()
    return install_provider(readiness_app)


@pytest_asyncio.fixture
async def deploy(readiness_app: Any, client: AsyncClient, provider: Provider, tmp_path: Path) -> AsyncIterator[Deploy]:
    """Deploys a new project by itself from beginning to end. Returns the run, with what the engineer was asked."""
    working: list[asyncio.Task[Any]] = []

    async def go(*, answers: list[Any], reports: list[dict[str, Any]], **choice: Any) -> dict[str, Any]:
        name = f"shop-{uuid.uuid4().hex[:6]}"
        folder = tmp_path / name
        folder.mkdir()
        for path, body in FILES.items():
            (folder / path).write_text(body, encoding="utf-8", newline="\n")
        made = await client.post("/api/v1/projects", json={"name": name, "path": str(folder), "settings": {}})
        project_id = str(made.json()["id"])
        await pair_agent(readiness_app, project_id)
        agent = Agent(readiness_app, client, project_id, folder)
        agent.reports = list(reports)
        readiness_app.state.governance_chokepoint._sink = agent  # noqa: SLF001 - the transport, and nothing behind it
        task = asyncio.create_task(agent.work())
        working.append(task)
        provider.answers, provider.prompts = list(answers), []
        run = await runner(readiness_app, client, project_id)(**choice)
        task.cancel()
        assert provider.answers == [], "every answer was asked for"
        return {**run, "asked": list(provider.prompts), "project": project_id, "name": name}

    yield go
    for task in working:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.fixture(autouse=True)
def nothing_breaks_in_silence(request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Learning swallows what goes wrong in it, so a test has to look for it."""
    yield
    if "broken" not in request.fixturenames:
        said = [record.getMessage() for record in caplog.get_records("call") if record.name == "src.learning.lessons"]
        assert said == []


async def _lessons(client: AsyncClient) -> list[dict[str, Any]]:
    answer = await client.get("/api/v1/lessons")
    assert answer.status_code == 200, answer.text
    return answer.json()["lessons"]


async def _known(app: Any, **events: int) -> None:
    """The lesson as earlier deployments left it: how often each thing happened to it, every time in another project."""
    async with app.state.sessionmaker() as session:
        lesson = uuid.uuid4()
        await session.execute(
            text(
                "INSERT INTO lessons (id, tenant_id, rule, rule_digest, terms, file_kind, sign, must_have) "
                "VALUES (:i, :t, :rule, :digest, CAST(:terms AS jsonb), 'dockerfile', :sign, :have)"
            ),
            {
                "i": lesson,
                "t": TENANT,
                "rule": RULE,
                "digest": statement_digest(RULE),
                "terms": '["express"]',
                "sign": sign_of('"/package-lock.json": not found'),
                "have": LESSON["must_have"],
            },
        )
        for kind, times in ({"proven": 1} | events).items():
            for _ in range(times):
                await session.execute(
                    text(
                        "INSERT INTO lesson_events (id, lesson_id, kind, project_id, plan_id) "
                        "VALUES (gen_random_uuid(), :l, :k, gen_random_uuid(), gen_random_uuid())"
                    ),
                    {"l": lesson, "k": kind},
                )
        await session.commit()


@wires("lessons")
async def test_the_next_project_is_told_what_a_repair_taught(deploy: Deploy, client: AsyncClient) -> None:
    first = await deploy(answers=[*WRITTEN, *REPAIRED], reports=[BUILD_FAILED, RUNNING])
    assert first["status"] == "succeeded", first["log"]
    assert not any(TAUGHT in asked for asked in first["asked"]), "there was nothing to know yet"

    [lesson] = await _lessons(client)
    assert (lesson["rule"], lesson["for_projects_with"], lesson["state"]) == (RULE, ["express"], "in_use")
    assert (lesson["proven"], lesson["projects"], lesson["given"]) == (1, 1, 0)
    assert lesson["rule_state"] == "not_yet", "one project is not enough for a rule"

    second = await deploy(answers=[*PLANNED, _files(Dockerfile=FIXED), CLEAN], reports=[RUNNING])
    assert second["status"] == "succeeded", second["log"]
    told = [asked for asked in second["asked"] if TAUGHT in asked]
    assert len(told) >= 4 and all(RULE in asked for asked in told), "while planning and while writing"
    assert not any(first["name"] in asked for asked in second["asked"]), "nothing of the other project"
    assert "Keeping in mind 1 thing earlier deployments taught" in second["log"]
    [lesson] = await _lessons(client)
    assert (lesson["given"], lesson["helped"], lesson["came_back"]) == (1, 1, 0)


async def test_only_a_deployment_that_works_teaches_something(deploy: Deploy, client: AsyncClient) -> None:
    again = [[_diagnosis(lesson=LESSON), _files(Dockerfile=FIXED + f"LABEL n={n}\n"), CLEAN] for n in range(3)]
    run = await deploy(answers=[*WRITTEN, *sum(again, [])], reports=[BUILD_FAILED])
    assert run["status"] == "failed" and await _lessons(client) == [], "the model was certain three times"


async def test_a_repair_whose_failure_came_back_taught_nothing(deploy: Deploy, client: AsyncClient) -> None:
    better = LESSON | {"rule": "Install the packages with the lockfile that belongs to them.", "must_have": ""}
    answers = [
        *WRITTEN,
        _diagnosis(lesson=LESSON | {"rule": "Clean the cache of the packages before every build of the image."}),
        _files(Dockerfile=DOCKERFILE + "LABEL n=1\n"),
        CLEAN,
        _diagnosis(lesson=better),
        _files(Dockerfile=FIXED),
        CLEAN,
    ]
    run = await deploy(answers=answers, reports=[BUILD_FAILED, BUILD_FAILED, RUNNING])
    assert run["status"] == "succeeded", run["log"]
    assert [one["rule"] for one in await _lessons(client)] == [better["rule"]]


@pytest.mark.parametrize(
    "changes", [{"sure": "guess"}, {"lesson": {}}, {"lesson": LESSON | {"rule": 7 * "Run it as root. "}}]
)
async def test_a_poor_lesson_is_dropped_and_the_repair_is_not(
    deploy: Deploy, client: AsyncClient, changes: dict[str, Any]
) -> None:
    diagnosis = _diagnosis(**({"lesson": LESSON} | changes))
    run = await deploy(answers=[*WRITTEN, diagnosis, _files(Dockerfile=FIXED), CLEAN], reports=[BUILD_FAILED, RUNNING])
    assert run["status"] == "succeeded", run["log"]
    assert await _lessons(client) == []


@wires("lesson_decisions")
async def test_a_lesson_becomes_a_rule_when_somebody_agrees_and_ends_when_it_is_wrong(
    deploy: Deploy, client: AsyncClient, readiness_app: Any
) -> None:
    await _known(readiness_app)
    await deploy(answers=[*WRITTEN, *REPAIRED], reports=[BUILD_FAILED, RUNNING])
    [lesson] = await _lessons(client)
    assert (lesson["projects"], lesson["came_back"], lesson["rule_state"]) == (2, 1, "offered")
    assert lesson["rule_in_words"] == (
        "The Dockerfile of a project with express contains `COPY server.js package-lock.json`."
    )
    agreed = await client.post(f"/api/v1/lessons/{lesson['id']}/rule", json={"decision": "agreed"})
    assert agreed.status_code == 200 and agreed.json()["rule_state"] == "agreed"
    async with readiness_app.state.sessionmaker() as session:
        noted = await session.scalar(
            text("SELECT reason FROM audit_events WHERE action = 'lesson_rule_agreed' AND resource_id = :i"),
            {"i": lesson["id"]},
        )
    assert noted == lesson["rule_in_words"]

    # A file that breaks it goes back once, with the rule. The second version is taken as it is.
    third = await deploy(
        answers=[*PLANNED, _files(Dockerfile=DOCKERFILE), _files(Dockerfile=DOCKERFILE + "LABEL n=2\n"), CLEAN],
        reports=[RUNNING],
    )
    assert third["status"] == "succeeded", third["log"]
    assert f"it does not follow a rule learned from earlier deployments: {RULE}" in third["asked"][4]
    [lesson] = await _lessons(client)
    assert lesson["rule_state"] == "withdrawn", "it runs without, so the rule was wrong"
    refused = await client.post(f"/api/v1/lessons/{lesson['id']}/rule", json={"decision": "agreed"})
    assert refused.status_code == 422


async def test_one_that_does_not_help_is_not_given_any_more(
    deploy: Deploy, client: AsyncClient, readiness_app: Any
) -> None:
    await _known(readiness_app, given=2, came_back=2)
    [lesson] = await _lessons(client)
    assert (lesson["came_back"], lesson["helped"], lesson["state"]) == (2, 0, "does_not_help")
    fourth = await deploy(answers=[*PLANNED, _files(Dockerfile=FIXED), CLEAN], reports=[RUNNING])
    assert not any(TAUGHT in asked for asked in fourth["asked"])


async def test_a_lesson_that_caused_a_failure_is_unlearned(
    deploy: Deploy, client: AsyncClient, readiness_app: Any
) -> None:
    await _known(readiness_app)
    crash = {
        "phase": "start",
        "healthy": False,
        "error": "it stopped",
        "output": "Error: Cannot find module 'left-pad'",
    }
    blamed = _diagnosis(log_quote="Cannot find module 'left-pad'", lesson={}, misled_by=f"- For express: {RULE}")
    second = await deploy(
        answers=[*PLANNED, _files(Dockerfile=FIXED), CLEAN, blamed, _files(Dockerfile=FIXED + "LABEL n=1\n"), CLEAN],
        reports=[crash, RUNNING],
    )
    assert second["status"] == "succeeded", second["log"]
    [lesson] = await _lessons(client)
    assert (lesson["misled"], lesson["helped"], lesson["state"]) == (1, 0, "was_wrong")


async def test_a_second_project_shows_what_a_lesson_does_not_need(
    deploy: Deploy, client: AsyncClient, readiness_app: Any
) -> None:
    await _known(readiness_app)
    async with readiness_app.state.sessionmaker() as session:  # as if the first project had had a database as well
        await session.execute(text("""UPDATE lessons SET terms = '["express", "postgres"]'"""))
        await session.commit()
    second = await deploy(answers=[*WRITTEN, *REPAIRED], reports=[BUILD_FAILED, RUNNING])
    assert not any(TAUGHT in asked for asked in second["asked"][:4]), "it was about projects with a database"
    [lesson] = await _lessons(client)
    assert (lesson["for_projects_with"], lesson["projects"]) == (["express"], 2)


async def test_a_network_that_was_away_teaches_nothing(deploy: Deploy, client: AsyncClient) -> None:
    away = BUILD_FAILED | {"output": "failed to fetch: net/http: TLS handshake timeout"}
    diagnosis = _diagnosis(log_quote="net/http: TLS handshake timeout", lesson=LESSON)
    run = await deploy(answers=[*WRITTEN, diagnosis, _files(Dockerfile=FIXED), CLEAN], reports=[away, RUNNING])
    assert run["status"] == "succeeded", run["log"]
    assert await _lessons(client) == [], "it would have worked without the repair"


async def test_what_somebody_switched_off_stays_off(deploy: Deploy, client: AsyncClient, readiness_app: Any) -> None:
    await _known(readiness_app)
    [lesson] = await _lessons(client)
    off = await client.patch(f"/api/v1/lessons/{lesson['id']}", json={"active": False})
    assert off.status_code == 200 and off.json()["state"] == "switched_off"
    second = await deploy(answers=[*WRITTEN, *REPAIRED], reports=[BUILD_FAILED, RUNNING])
    assert not any(TAUGHT in asked for asked in second["asked"])
    [lesson] = await _lessons(client)
    assert (lesson["state"], lesson["projects"]) == ("switched_off", 2), "it was confirmed, and is still off"
    assert (await client.delete(f"/api/v1/lessons/{lesson['id']}")).status_code == 200
    assert await _lessons(client) == []


@pytest.mark.parametrize("broken", ["the database", "the code"])
async def test_a_deployment_never_fails_because_of_learning(
    deploy: Deploy, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    if broken == "the database":
        monkeypatch.setattr(learning, "_COUNTS", "SELECT nothing FROM nowhere")
    else:

        async def breaks(*_: Any, **__: Any) -> Any:
            raise RuntimeError("learning is broken")

        monkeypatch.setattr(learning, "lessons_of", breaks)
    run = await deploy(answers=[*WRITTEN, *REPAIRED], reports=[BUILD_FAILED, RUNNING])
    assert run["status"] == "succeeded", run["log"]
    monkeypatch.undo()
    assert await _lessons(client) == [], "nothing half-learned is left"


async def test_a_run_can_be_planned_as_if_nothing_had_been_learned(
    deploy: Deploy, client: AsyncClient, readiness_app: Any
) -> None:
    await _known(readiness_app)
    second = await deploy(answers=[*PLANNED, _files(Dockerfile=FIXED), CLEAN], reports=[RUNNING], lessons=False)
    assert second["status"] == "succeeded", second["log"]
    assert not any(TAUGHT in asked for asked in second["asked"])
    [lesson] = await _lessons(client)
    assert lesson["given"] == 0


async def test_it_is_counted_how_many_ran_at_the_first_attempt(deploy: Deploy, client: AsyncClient) -> None:
    before = (await client.get("/api/v1/lessons")).json()["measured"]
    await deploy(answers=[*WRITTEN, *REPAIRED], reports=[BUILD_FAILED, RUNNING])
    await deploy(answers=[*PLANNED, _files(Dockerfile=FIXED), CLEAN], reports=[RUNNING])
    after = (await client.get("/api/v1/lessons")).json()["measured"]

    def more(side: str, what: str) -> int:
        return after[side][what] - before[side][what]

    assert (more("all", "deployments"), more("all", "ran"), more("all", "at_the_first_attempt")) == (2, 2, 1)
    assert (more("with_lessons", "deployments"), more("with_lessons", "at_the_first_attempt")) == (1, 1)
    assert (more("without_lessons", "deployments"), more("without_lessons", "at_the_first_attempt")) == (1, 0)
    assert after["months"][-1]["deployments"] >= 2
