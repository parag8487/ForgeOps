# SPDX-License-Identifier: Apache-2.0
"""One plan, from the readiness score to the prompt, over the real routes and a real database."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.core import plan_work
from src.core.plan_contract import TOPICS
from src.core.plan_store import load_plan
from src.deployments.routes import _has_a_page
from src.engineer import runner
from src.engineer.checks import STILL_OPEN

from tests.support.consultation import as_answered

from .engineer_support import (
    FILES,
    Provider,
    ensure_user,
    frames,
    index_project,
    install_provider,
)
from .readiness_app_support import USER

ASKED = ("target", "packaging", "scaling", "recovery")
CONSULTATION = {
    "understanding": {
        "summary": "An Express shop with one process and no database.",
        "services": [{"name": "shop", "kind": "web", "path": ".", "runs_with": "node server.js", "port": 4100}],
        "concerns": [
            {
                "title": "No graceful stop",
                "detail": "It drops requests on deploy.",
                "severity": "warning",
                "evidence": [{"path": "server.js", "quote": "app.listen(process.env.PORT || 4100)"}],
            }
        ],
    },
    "questions": [
        {
            "id": t,
            "topic": t,
            "ask": f"What about {t}?",
            "why": "it matters",
            "kind": "one",
            "options": [
                {"id": "here", "label": f"{t} here, on your own computer"},
                {"id": "aws", "label": f"{t} on AWS"},
            ],
            "recommended": ["here"],
        }
        for t in ASKED
    ],
    "settled": [{"topic": t, "decision": "nothing", "because": "not needed"} for t in TOPICS if t not in ASKED],
}
#: Each decision is carried out by the first file. A plan that forgets one is sent back.
ACCOUNTS = [{"decision": t, "files": ["Dockerfile"]} for t in ASKED]
PROPOSAL = {
    "decisions": ACCOUNTS,
    "files": [
        {
            "path": "Dockerfile",
            "purpose": "Builds the image",
            "needed": True,
            "details": [{"id": "health", "label": "Health check"}, {"id": "nonroot", "label": "Non-root user"}],
        },
        {"path": "deploy/compose.yaml", "purpose": "Runs it"},
    ],
    "delivery": [
        {
            "kind": "docker",
            "title": "Run it",
            "files": ["Dockerfile"],
            "settings": {"context": ".", "container_port": 4100},
        },
        {"kind": "compose", "title": "Compose it", "files": ["deploy/compose.yaml"]},
    ],
}
#: The same when the user chose AWS, which was not recommended. What they left to the engineer is decided with the files then.
ON_AWS = PROPOSAL | {
    "decisions": [ACCOUNTS[0], *({"decision": t, "instead": f"For AWS: {t}."} for t in ASKED if t != "target")],
    "left_out": [{"what": "AWS", "because": "Its account is not open yet, so it runs here first."}],
}
BRIEF = "## Goal\nRun the shop.\n\n## Files\n\n### Dockerfile\nNode 22.\n\n## Rules\nNothing else.\n"


@pytest_asyncio.fixture
async def provider(readiness_app: Any) -> Provider:
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    return install_provider(readiness_app)


async def _step(client: AsyncClient, plan_id: str, step: str) -> list[tuple[str, dict[str, Any]]]:
    response = await client.post(f"/api/v1/plans/{plan_id}/{step}")
    assert response.status_code == 200, response.text
    return frames(response.text)


async def _started(client: AsyncClient, project_id: str, **body: Any) -> dict[str, Any]:
    await index_project(client, project_id)
    response = await client.post(f"/api/v1/projects/{project_id}/plans", json=body)
    assert response.status_code == 201, response.text
    return dict(response.json())


async def test_a_plan_cannot_start_before_there_is_a_readiness_score(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    response = await client.post(f"/api/v1/projects/{project_id}/plans", json={})
    assert response.status_code == 409
    assert "has not been read yet" in response.json()["detail"]
    assert provider.prompts == []


async def test_from_the_score_to_the_prompt(client: AsyncClient, project_id: str, provider: Provider) -> None:
    plan = await _started(client, project_id, wish="cheap, please")
    assert plan["stage"] == "created" and plan["readiness"]["checks"] and plan["brief"] is None
    assert provider.prompts == []  # nothing is thought about until the user asks

    provider.answers = [as_answered(CONSULTATION)]
    events = await _step(client, plan["id"], "consult")
    assert ("progress", "thinking") in [(e, d.get("state")) for e, d in events]
    assert events[-1][0] == "complete"
    plan = events[-1][1]["plan"]
    assert [q["id"] for q in plan["questions"]] == list(ASKED)
    assert plan["understanding"]["concerns"][0]["evidence"][0]["line"] == 3
    assert all(body.strip() in provider.prompts[0] for path, body in FILES.items() if path != "package-lock.json")
    assert "cheap, please" in provider.prompts[0]

    answers = {"target": {"choice": ["aws"]}}
    refused = await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"answers": answers})
    assert refused.status_code == 422 and "no answer yet" in refused.json()["detail"]
    answered = await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"answers": answers, "decide_for_me": True})
    assert {k: v["by"] for k, v in answered.json()["answers"].items()}["target"] == "user"
    assert answered.json()["answers"]["scaling"] == {"choice": [], "text": STILL_OPEN, "by": "engineer"}

    provider.answers = [json.dumps(ON_AWS)]
    plan = (await _step(client, plan["id"], "files"))[-1][1]["plan"]
    assert plan["answers"]["scaling"] == {"choice": [], "text": "For AWS: scaling.", "by": "engineer"}
    assert "target on AWS" in provider.prompts[1]
    assert [f["path"] for f in plan["files"]] == ["Dockerfile", "deploy/compose.yaml"]

    early = await client.post(f"/api/v1/plans/{plan['id']}/prompt")
    assert early.status_code == 409  # the user has not chosen yet
    chosen = await client.put(
        f"/api/v1/plans/{plan['id']}/files",
        json={
            "files": [
                {"path": "Dockerfile", "details": {"health": False, "nonroot": True}},
                {"path": "deploy/compose.yaml", "include": False},
            ]
        },
    )
    assert chosen.status_code == 200
    assert any("Compose it" in w for w in chosen.json()["warnings"])
    assert chosen.json()["brief"] is None

    provider.answers = [BRIEF]
    plan = (await _step(client, plan["id"], "prompt"))[-1][1]["plan"]
    assert plan["stage"] == "briefed" and plan["brief"] == BRIEF.strip()
    assert "NOT WANTED, leave it out: Health check" in provider.prompts[2]
    assert plan["usage"]["prompt_tokens"] == 300

    edited = BRIEF.replace("## Rules", "### ops/run.sh\nStarts it.\n\n## Rules")
    plan = (await client.put(f"/api/v1/plans/{plan['id']}/prompt", json={"text": edited})).json()
    assert {f["path"]: f["include"] for f in plan["files"]} == {
        "Dockerfile": True,
        "deploy/compose.yaml": False,
        "ops/run.sh": True,
    }
    assert plan["brief_edited"] is True

    # Going back to an earlier decision clears what was built on it.
    again = await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"answers": {}, "decide_for_me": True})
    assert again.json()["stage"] == "answered" and again.json()["files"] == [] and again.json()["brief"] is None


async def test_a_failure_is_kept_on_the_plan_and_the_step_can_be_repeated(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    plan = await _started(client, project_id)
    rejected = httpx.Response(
        400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "bad", "details": []}}
    )
    provider.answers = [rejected, rejected, rejected]
    event, data = (await _step(client, plan["id"], "consult"))[-1]
    assert event == "error" and data["detail"]
    stored = (await client.get(f"/api/v1/plans/{plan['id']}")).json()
    assert stored["problem"] == data["detail"] and stored["working"] is None and stored["stage"] == "created"

    provider.answers = [as_answered(CONSULTATION)]
    assert (await _step(client, plan["id"], "consult"))[-1][0] == "complete"
    assert (await client.get(f"/api/v1/plans/{plan['id']}")).json()["problem"] is None


async def _claimed(app: Any, plan_id: str, *, seconds_ago: int) -> None:
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "UPDATE deployment_plans SET working = 'consulting', "
                "working_since = now() - make_interval(secs => :ago) WHERE id = :id"
            ),
            {"id": plan_id, "ago": seconds_ago},
        )
        await session.commit()


async def test_work_that_was_cut_off_by_a_restart_does_not_hold_the_plan(
    client: AsyncClient, readiness_app: Any, project_id: str, provider: Provider
) -> None:
    """Seen live: the server was restarted while the engineer was thinking, and nobody could use the plan for 15 minutes."""
    plan = await _started(client, project_id)
    await _claimed(readiness_app, plan["id"], seconds_ago=5)
    assert (await client.get(f"/api/v1/plans/{plan['id']}")).json()["working"] == "consulting"
    busy = await client.post(f"/api/v1/plans/{plan['id']}/consult")
    assert busy.status_code == 409 and "already working" in busy.json()["detail"]

    await _claimed(readiness_app, plan["id"], seconds_ago=60)
    shown = (await client.get(f"/api/v1/plans/{plan['id']}")).json()
    assert shown["working"] is None and "was interrupted" in shown["problem"]
    provider.answers = [as_answered(CONSULTATION)]
    assert (await _step(client, plan["id"], "consult"))[-1][0] == "complete"


async def test_somebody_who_thinks_for_long_keeps_the_plan(
    client: AsyncClient, readiness_app: Any, project_id: str, provider: Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plan_work, "SIGN_OF_LIFE_SECONDS", 0.05)
    plan = await _started(client, project_id)

    async def think(state: Any, stream: Any) -> dict[str, Any]:
        await _claimed(readiness_app, plan["id"], seconds_ago=3600)
        for _ in range(100):
            await asyncio.sleep(0.05)
            if (await client.get(f"/api/v1/plans/{plan['id']}")).json()["working"]:
                return {"brief": "It was still mine."}
        return {"brief": "Somebody else could have taken it."}

    async with readiness_app.state.sessionmaker() as session:
        state = await load_plan(session, plan_id=uuid.UUID(plan["id"]))
        response = await runner.run_and_stream(
            SimpleNamespace(app=readiness_app),
            session,
            plan=state,
            label="consulting",
            job=think,
            present=lambda p: {"brief": p.brief},
        )
        said = "".join([bytes(chunk).decode() async for chunk in response.body_iterator])
    assert "It was still mine." in said


async def test_a_plan_made_for_older_code_says_so(client: AsyncClient, project_id: str, provider: Provider) -> None:
    plan = await _started(client, project_id)
    assert (await client.get(f"/api/v1/plans/{plan['id']}")).json()["stale"] is False
    await index_project(client, project_id, {**FILES, "server.js": "changed\n"})
    listed = (await client.get(f"/api/v1/projects/{project_id}/plans")).json()["plans"]
    assert listed[0]["id"] == plan["id"] and listed[0]["stale"] is True


async def test_the_files_of_the_plan_itself_are_not_a_change_in_the_project(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    """Seen live: ForgeOps wrote the Dockerfile, and then warned that the project had changed since the plan."""
    plan = await _started(client, project_id)
    provider.answers = [as_answered(CONSULTATION), json.dumps(PROPOSAL)]
    await _step(client, plan["id"], "consult")
    await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"answers": {}, "decide_for_me": True})
    await _step(client, plan["id"], "files")

    async def stale() -> bool:
        listed = (await client.get(f"/api/v1/projects/{project_id}/plans")).json()["plans"][0]
        assert listed["stale"] == (await client.get(f"/api/v1/plans/{plan['id']}")).json()["stale"]
        return bool(listed["stale"])

    written = {**FILES, "Dockerfile": "FROM node:22\n", "deploy/compose.yaml": "services: {}\n"}
    await index_project(client, project_id, written)
    assert await stale() is False
    await index_project(client, project_id, {**written, "server.js": "changed\n"})
    assert await stale() is True

    # Deciding again about the files does not make the code any newer than the plan.
    await client.put(f"/api/v1/plans/{plan['id']}/files", json={"files": [{"path": "Dockerfile"}]})
    assert await stale() is True


async def test_a_plan_that_is_not_yours_looks_like_one_that_does_not_exist(
    client: AsyncClient, provider: Provider
) -> None:
    absent = await client.get(f"/api/v1/plans/{uuid.uuid4()}")
    assert absent.status_code == 403


async def test_an_unknown_model_is_refused_before_a_plan_exists(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    await index_project(client, project_id)
    response = await client.post(f"/api/v1/projects/{project_id}/plans", json={"endpoint_id": "nope"})
    assert response.status_code == 422
    assert (await client.get(f"/api/v1/projects/{project_id}/plans")).json()["plans"] == []


async def test_what_the_plan_does_not_need_stops_costing_points(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    async def readiness() -> tuple[int, dict[str, Any]]:
        shown = (await client.get(f"/api/v1/projects/{project_id}/readiness")).json()
        return shown["score"], {c["id"]: c for c in shown["checks"]}

    plan = await _started(client, project_id)
    before, _ = await readiness()
    left_out = [
        {
            "what": "Kubernetes",
            "because": "One container on one machine is enough.",
            "findings": ["kubernetes_manifests_present", "helm_chart_present", "security_policy_present", "made_up"],
        },
        {"what": "Cloud servers", "because": "It runs on a computer you own.", "findings": ["iac_sources_present"]},
    ]
    provider.answers = [as_answered(CONSULTATION), json.dumps(PROPOSAL | {"left_out": left_out})]
    await _step(client, plan["id"], "consult")
    await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"decide_for_me": True})
    proposed = (await _step(client, plan["id"], "files"))[-1][1]["plan"]
    assert "made_up" not in proposed["left_out"][0]["findings"]

    after, checks = await readiness()
    assert after > before
    assert checks["helm_chart_present"]["needed"] is False
    assert checks["helm_chart_present"]["not_needed_because"] == "One container on one machine is enough."
    assert checks["iac_remote_state_configured"]["needed"] is False, "nobody has to keep the state of nothing"
    assert checks["security_policy_present"]["needed"] is True, "security is not the plan's to waive"

    # Other answers mean another destination, so the decision goes with the plan it was part of.
    await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"decide_for_me": True})
    assert (await readiness())[0] == before


async def test_the_engineer_remembers_what_the_owner_said_and_decided(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    said = {"scope": "general", "statement": "Never use an image that is built on Alpine."}
    kept = await client.post(f"/api/v1/projects/{project_id}/learning/preferences", json=said)
    assert kept.status_code == 200, kept.text
    first = await _started(client, project_id)
    provider.answers = [as_answered(CONSULTATION), json.dumps(ON_AWS)]
    await _step(client, first["id"], "consult")
    assert "Never use an image that is built on Alpine." in provider.prompts[0]
    assert "LAST TIME" not in provider.prompts[0]
    await client.put(
        f"/api/v1/plans/{first['id']}/answers", json={"answers": {"target": {"choice": ["aws"]}}, "decide_for_me": True}
    )
    await _step(client, first["id"], "files")
    choices = {
        "files": [
            {"path": "Dockerfile", "details": {"health": False}, "note": "Port 8080"},
            {"path": "deploy/compose.yaml", "include": False},
        ]
    }
    assert (await client.put(f"/api/v1/plans/{first['id']}/files", json=choices)).status_code == 200

    # Weeks later, in a new plan, the owner does not start from nothing.
    second = await _started(client, project_id)
    provider.answers = [as_answered(CONSULTATION)]
    await _step(client, second["id"], "consult")
    last_time = provider.prompts[-1].partition("## WHAT THE OWNER DECIDED LAST TIME")[2].partition("\n## ")[0]
    assert "target on AWS" in last_time
    assert "Dockerfile: Health check" in last_time and "deploy/compose.yaml" in last_time and "Port 8080" in last_time
    assert "Never use an image that is built on Alpine." in provider.prompts[-1]


@pytest.mark.parametrize(
    ("kind", "extra", "expected"),
    [
        ("web", "client/index.html", True),
        ("api", "client/index.html", False),
        ("web", "node_modules/x/index.html", False),
        ("web", "docs/index.html", False),
        ("web", "client/index.htm", False),
    ],
)
async def test_a_page_is_expected_where_the_project_has_one(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any, kind: str, extra: str, expected: bool
) -> None:
    await index_project(client, project_id, {**FILES, extra: "<html></html>"})
    started = await client.post(f"/api/v1/projects/{project_id}/plans", json={})
    services = [CONSULTATION["understanding"]["services"][0] | {"kind": kind}]
    provider.answers = [
        as_answered(CONSULTATION | {"understanding": CONSULTATION["understanding"] | {"services": services}})
    ]
    await _step(client, started.json()["id"], "consult")
    async with readiness_app.state.sessionmaker() as session:
        plan = await load_plan(session, plan_id=uuid.UUID(started.json()["id"]))
        assert plan is not None and await _has_a_page(session, plan) is expected
