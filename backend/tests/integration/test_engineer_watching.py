# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""The engineer beside the user: what it is told about their work, when it speaks, and what it answers."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from src.engineer import watching

from .engineer_support import Provider, frames
from .test_deployment_variables import _environment, _planned
from .test_engineer_plans import _started
from .test_plan_runs import _failed_deployment, provider, readiness_app  # noqa: F401 - the app with real policies

WARNING = {
    "worth_saying": True,
    "kind": "warning",
    "text": "Staging now takes deployments without anybody confirming them.",
    "because": "You created it with the approval switched off.",
    "open": "/projects/PROJECT",
    "open_label": "Look at the environments",
}


async def _observe(client: AsyncClient, project_id: str | None, **body: Any) -> dict[str, Any]:
    response = await client.post("/api/v1/engineer/observe", json={"project_id": project_id, "page": "/", **body})
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.fixture(autouse=True)
async def nothing_said_yet(readiness_app: Any) -> None:
    async for key in readiness_app.state.redis.scan_iter("forgeops:engineer:*"):
        await readiness_app.state.redis.delete(key)


async def test_a_remark_comes_from_what_the_user_really_did(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    await _started(client, project_id)
    await _environment(client, project_id, DATABASE_URL=("postgres://a-real-value@db/shop", True))
    provider.answers = [json.dumps(WARNING).replace("PROJECT", project_id)]
    did = [{"method": "POST", "path": f"/projects/{project_id}/environments?x=1", "status": 201}]
    seen = await _observe(client, project_id, page=f"/projects/{project_id}", did=did)

    assert seen["remark"] == {
        "kind": "warning",
        "text": WARNING["text"],
        "because": WARNING["because"],
        "open": {"path": f"/projects/{project_id}", "label": "Look at the environments"},
    }
    [prompt] = provider.prompts
    assert "created environment 'staging'" in prompt and "approval waived" in prompt, "from the audit trail"
    assert "DATABASE_URL" in prompt and "a-real-value" not in prompt
    assert "out of 100" in prompt and "package.json" in prompt, "it knows the score and the project"

    again = await _observe(client, project_id, page=f"/projects/{project_id}", did=did)
    assert again == {"remark": None, "why": "nothing_new"} and len(provider.prompts) == 1


async def test_the_engineer_can_have_nothing_to_say_and_does_not_repeat_itself(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    await _started(client, project_id)
    provider.answers = [
        json.dumps(WARNING | {"open": ""}),
        json.dumps({"worth_saying": False, "kind": "advice", "text": "", "because": ""}),
    ]
    first = await _observe(client, project_id)
    assert first["remark"]["open"] is None
    assert await _observe(client, project_id, page="/vault") == {"remark": None, "why": "nothing_to_say"}
    assert WARNING["text"] in provider.prompts[1], "what was said is not said again"


async def test_it_knows_which_values_the_page_asks_for_itself(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    """In the first live run eight remarks in a row told the user to store addresses that the files set themselves."""
    await _environment(client, project_id, DATABASE_URL=("postgres://a-real-value@db/shop", True))
    await _planned(client, project_id, provider)
    provider.answers = [json.dumps({"worth_saying": False})]
    await _observe(client, project_id)
    told = provider.prompts[-1]
    assert "not stored in ForgeOps: TF_VAR_db_password" in told and "asks for them itself" in told

    # A file that was switched off takes its step with it, and is nothing to talk about any more.
    plan = (await client.get(f"/api/v1/projects/{project_id}/plans?limit=1")).json()["plans"][0]
    declined = await client.put(
        f"/api/v1/plans/{plan['id']}/files", json={"files": [{"path": "infra/main.tf", "include": False}]}
    )
    assert declined.status_code == 200, declined.text
    provider.answers = [json.dumps({"worth_saying": False})]
    await _observe(client, project_id)
    told = provider.prompts[-1]
    assert "do not want these files" in told and "infra/main.tf" in told
    assert "Create the server" not in told and "TF_VAR_db_password" not in told


async def test_the_same_advice_in_other_words_is_not_given_again(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    again = "The API will fail to start because it is missing DATABASE_URL and REDIS_URL in the vault."
    provider.answers = [
        json.dumps(WARNING | {"open": "", "text": text})
        for text in (
            "You have to add DATABASE_URL, REDIS_URL and SESSION_SECRET to the vault before the API can start.",
            again,
            "Nothing stores the uploads: compose.yaml gives the API no volume, so they are gone after a restart.",
        )
    ]
    assert (await _observe(client, project_id, page="/vault"))["remark"] is not None
    assert await _observe(client, project_id, page="/audit") == {"remark": None, "why": "nothing_to_say"}
    assert "volume" in (await _observe(client, project_id, page="/policies"))["remark"]["text"]


async def test_a_page_that_does_not_exist_is_sent_back(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    await _started(client, project_id)
    provider.answers = [json.dumps(WARNING | {"open": "/made-up"}), json.dumps(WARNING | {"open": "/vault"})]
    seen = await _observe(client, project_id)
    assert seen["remark"]["open"]["path"] == "/vault"
    assert "/made-up" in provider.prompts[1]


async def test_it_is_quiet_when_it_has_said_enough_or_has_no_model(
    client: AsyncClient, project_id: str, provider: Provider, monkeypatch: pytest.MonkeyPatch, readiness_app: Any
) -> None:
    await _started(client, project_id)
    monkeypatch.setattr(watching, "REMARKS_PER_HOUR", 0)
    assert (await _observe(client, project_id))["why"] == "enough_for_now"
    monkeypatch.setattr(readiness_app.state, "artifact_model", None)
    assert (await _observe(client, project_id))["why"] == "no_model"
    assert provider.prompts == []


async def test_a_provider_that_cannot_answer_is_left_alone_for_a_while(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    """Its allowance is small, and asking at every click would use up what a plan needs."""
    await _started(client, project_id)
    refused = httpx.Response(400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "no"}})
    provider.answers = [refused] * 8
    assert (await _observe(client, project_id))["why"] == "unavailable"
    asked = len(provider.prompts)
    assert (await _observe(client, project_id, page="/vault"))["why"] == "unavailable"
    assert len(provider.prompts) == asked >= 1
    [key] = [k async for k in readiness_app.state.redis.scan_iter("forgeops:engineer:*rest")]
    assert 0 < await readiness_app.state.redis.ttl(key) <= 600


async def test_a_question_is_answered_from_the_whole_project(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    plan = await _started(client, project_id)
    await _failed_deployment(readiness_app, project_id, plan["id"], {"error": "port 4100 is taken", "phase": "ports"})
    finding = next(c for c in plan["readiness"]["checks"] if not c["passed"])
    provider.answers = ["Your server already reads `PORT` in server.js."]
    response = await client.post(
        "/api/v1/engineer/ask",
        json={
            "project_id": project_id,
            "page": "/readiness",
            "question": "Do I really need this?",
            "finding": finding["id"],
            "history": [
                {"who": "user", "text": "hello"},
                {"who": "engineer", "text": "Hello. What are you deploying?"},
            ],
        },
    )
    assert response.status_code == 200, response.text
    events = frames(response.text)
    assert "".join(d["text"] for e, d in events if e == "token") == provider_said(provider)
    assert events[-1][0] == "complete" and events[-1][1]["answer"] == provider_said(provider)
    [prompt] = provider.prompts
    for known in (
        "process.env.PORT",
        finding["id"],
        "port 4100 is taken",
        "What are you deploying?",
        "Do I really need",
    ):
        assert known in prompt


def provider_said(_: Provider) -> str:
    return "Your server already reads `PORT` in server.js."


async def test_another_tenants_project_is_not_talked_about(client: AsyncClient, provider: Provider) -> None:
    somewhere = str(uuid.uuid4())
    for path, body in (("observe", {}), ("ask", {"question": "What is in there?"})):
        refused = await client.post(f"/api/v1/engineer/{path}", json={"project_id": somewhere, "page": "/", **body})
        assert refused.status_code == 403
    assert provider.prompts == []


async def _ask(client: AsyncClient, project_id: str, question: str, **more: Any) -> dict[str, Any]:
    answer = await client.post("/api/v1/engineer/ask", json={"question": question, "project_id": project_id, **more})
    assert answer.status_code == 200, answer.text
    event, data = frames(answer.text)[-1]
    assert event == "complete", data
    return dict(data)


async def _running(app: Any, project_id: str, *, status: str = "running") -> str:
    from sqlalchemy import text

    from .readiness_app_support import USER

    run = uuid.uuid4()
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO autonomous_deployments (id, project_id, attempt_number, status, strategy, configuration, "
                "progress_pct, payload_hash, created_by, dispatch_status, fence_token, log_sequence_counter, "
                "outbox_sequence_counter, started_at, lease_expires_at, current_stage) VALUES (:r, :p, 2, :s, 'plan', "
                "CAST(:c AS jsonb), 60, 'x', :u, 'pending', 0, 1, 0, now() - interval '4 minutes', now() + interval '5 minutes', "
                "'deliver_1')"
            ),
            {
                "r": run,
                "p": uuid.UUID(project_id),
                "s": status,
                "u": USER,
                "c": json.dumps({"plan_steps": [{"kind": "compose", "title": "Start it here"}]}),
            },
        )
        for at, (name, state) in enumerate(
            [("G1_blueprint", "succeeded"), ("deliver_1", "running"), ("G7_verification", "pending")]
        ):
            await session.execute(
                text(
                    "INSERT INTO autonomous_deployment_stages (id, run_id, stage_name, position, status, progress_pct, metadata, "
                    "started_at) VALUES (gen_random_uuid(), :r, :n, :at, :s, 0, '{}', now() - interval '3 minutes')"
                ),
                {"r": run, "n": name, "at": at, "s": state},
            )
        await session.execute(
            text(
                "INSERT INTO autonomous_deployment_logs (run_id, log_seq, level, stage_name, message) "
                "VALUES (:r, 1, 'INFO', 'deliver_1', '#10 [builder 4/6] RUN npm install')"
            ),
            {"r": run},
        )
        await session.commit()
    return str(run)


async def test_a_running_deployment_is_the_first_thing_the_engineer_knows(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    run = await _running(readiness_app, project_id)
    provider.answers = ["Yes, it is building the image now."]
    await _ask(client, project_id, "is it getting deployed? how much time?")
    [prompt] = provider.prompts
    now = prompt[prompt.index("## RIGHT NOW\n") : prompt.index("## WHAT YOU CAN DO FOR THEM")]
    assert "A DEPLOYMENT IS RUNNING: attempt 2, for 4 minutes" in now and run in now
    assert "at step 2 of 3, 'Start it here', for 3 minutes" in now and "Done: read the project" in now
    assert "RUN npm install" in now, "the last lines of its log"
    assert "It is newer than anything in the conversation" in now
    assert prompt.rstrip().endswith("is it getting deployed? how much time?"), (
        "what is asked stands last, behind the code"
    )

    # While it runs nobody is spoken to unasked, because a repair may need what the provider still allows today.
    assert await _observe(client, project_id) == {"remark": None, "why": "deploying"} and len(provider.prompts) == 1


async def test_the_engineer_does_what_it_is_told_and_the_values_are_really_there(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    await _planned(client, project_id, provider)
    provider.answers = [
        'I am filling them in.\n\n```do\n{"actions": [{"do": "store_placeholders", "asked": true}]}\n```'
    ]
    done = await _ask(client, project_id, "go to the vault and add dummy values")
    assert done["answer"] == "I am filling them in."
    [action] = done["actions"]
    assert action["ask"] is False and action["calls"]
    names = {call["body"]["key"] for call in action["calls"]}
    for call in action["calls"]:
        kept = await client.request(call["method"], f"/api/v1{call['path']}", json=call["body"])
        assert kept.status_code == 200, kept.text
    listed = (await client.get(f"/api/v1/secrets?project_id={project_id}")).json()
    assert names <= {one["key"] for one in listed}

    # Now that they are there, nobody can overwrite them this way.
    provider.answers = ['Done.\n```do\n{"actions": [{"do": "store_placeholders", "asked": true}]}\n```']
    assert (await _ask(client, project_id, "again"))["actions"] == []
