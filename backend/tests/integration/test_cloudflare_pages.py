# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""Whoever chooses Cloudflare gets Cloudflare: connected once, published by the agent, listed, and taken down again."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from tests.support.consultation import as_answered

from .aws_support import Computer
from .engineer_support import Provider
from .test_cloud_accounts import computer, environment  # noqa: F401 - the computer with the agent on it
from .test_engineer_plans import ACCOUNTS, CONSULTATION, _started, _step
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies and an agent

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]
TOKEN = "cf-token-that-nobody-may-read"
SITE = {"dockerfile": "Dockerfile", "context": ".", "path": "/app/dist"}


def _step_for(kind: str, title: str, **settings: Any) -> dict[str, Any]:
    return {"kind": kind, "title": title, "files": ["Dockerfile"], "settings": settings}


def _proposal(*steps: dict[str, Any], **more: Any) -> str:
    files = [{"path": "Dockerfile", "purpose": "Builds the site", "needed": True}]
    return json.dumps({"decisions": ACCOUNTS, "files": files, "delivery": list(steps)} | more)


async def _asked(client: AsyncClient, project_id: str, provider: Provider, *answers: str) -> tuple[str, Any]:
    plan = await _started(client, project_id, wish="Deploy it to Cloudflare Pages.")
    provider.answers = [as_answered(CONSULTATION), *answers]
    await _step(client, plan["id"], "consult")
    await client.put(
        f"/api/v1/plans/{plan['id']}/answers",
        json={"decide_for_me": True},
    )
    return str(plan["id"]), (await _step(client, plan["id"], "files"))[-1]


async def _connect(app: Any, client: AsyncClient, **more: Any) -> httpx.Response:
    def cloudflare(request: httpx.Request) -> httpx.Response:
        if request.headers["authorization"] != " ".join(("Bearer", TOKEN)):
            return httpx.Response(403, json={"success": False, "errors": [{"message": "Invalid API Token"}]})
        return httpx.Response(200, json={"success": True, "result": [{"id": "a" * 32, "name": "Parag's account"}]})

    app.state.cloudflare_transport = httpx.MockTransport(cloudflare)
    return await client.put("/api/v1/integrations/cloudflare/token", json={"token": TOKEN} | more)


async def test_a_step_that_says_cloudflare_cannot_go_to_vercel(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    """What happened to the owner on 2026-12-27: 'Deploy to Cloudflare Pages', and the site was on Vercel."""
    wrong = _proposal(_step_for("vercel", "Deploy to Cloudflare Pages"))
    right = _proposal(_step_for("cloudflare", "Deploy to Cloudflare Pages", sites=[SITE]))
    _, (event, data) = await _asked(client, project_id, provider, wrong, right)
    assert event == "complete" and [s["kind"] for s in data["plan"]["delivery"]] == ["cloudflare"]
    assert "its kind goes somewhere else than Cloudflare" in provider.prompts[-1]


async def test_choices_that_exclude_each_other_are_said_and_nothing_is_planned(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    conflict = {
        "what": "You chose a platform that only serves files, and this project runs a server on port 4100",
        "instead": "Choose your own computer in Docker as the place",
    }
    plan, (event, data) = await _asked(
        client,
        project_id,
        provider,
        json.dumps({"impossible": [conflict], "decisions": [], "files": [], "delivery": []}),
    )
    assert event == "error" and conflict["what"] in data["detail"] and conflict["instead"] in data["detail"]
    kept = (await client.get(f"/api/v1/plans/{plan}")).json()
    assert kept["stage"] == "answered" and conflict["instead"] in kept["problem"], "the user can choose again"


async def test_from_the_token_to_the_website_and_back(
    client: AsyncClient, project_id: str, provider: Provider, computer: Computer, readiness_app: Any
) -> None:
    plan, _ = await _asked(
        client, project_id, provider, _proposal(_step_for("cloudflare", "Put it on Cloudflare Pages", sites=[SITE]))
    )
    where = await environment(client, project_id, "preview", requires_approval=False)
    at = f"/api/v1/projects/{project_id}/deployments"
    body = {"environment_id": where, "plan_id": plan, "step": 0, "auto_approve": True}
    early = await client.post(at, json=body)
    assert early.status_code == 409 and "no Cloudflare account is connected" in early.json()["detail"], early.text

    refused = await _connect(readiness_app, client, token="another-token-altogether")
    assert refused.status_code == 422 and "Cloudflare Pages, Edit" in refused.json()["detail"]
    assert (await client.get("/api/v1/integrations/cloudflare")).json()["connected"] is False
    linked = await _connect(readiness_app, client)
    assert linked.status_code == 200 and linked.json()["account"] == "Parag's account", linked.text

    old = await client.post(at, json=body)
    assert old.status_code == 409 and "The page Pairing has the newer one" in old.json()["detail"], (
        "this agent cannot do it yet"
    )
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(text("UPDATE agent_devices SET agent_version = '0.2.3'"))
        await session.commit()

    started = await client.post(at, json=body)
    assert started.status_code == 202, started.text
    assert started.json()["deployment"]["status"] == "applying", started.text
    [sent] = computer.sent("deployment.apply_manifests")
    assert sent["cloudflare"] == {"token": TOKEN, "account_id": "a" * 32}
    assert sent["delivery"]["site"] in {
        "indexed-subject-preview",
        f"indexed-subject-{project_id[:8]}-preview",
    } and sent["delivery"]["sites"] == [{"dockerfile": "Dockerfile", "path": "/app/dist"}]
    address = "https://shop.pages.dev"
    healthy = {
        "kind": "cloudflare",
        "healthy": True,
        "address": address,
        "workloads": [{"kind": "website", "name": "s", "ready": True}],
    }
    await computer.answers("applied", healthy)
    [place] = [p for p in (await client.get("/api/v1/deployments")).json()["places"] if p["project_id"] == project_id]
    assert place["running"]["address"] == address and place["running"]["kind"] == "cloudflare"

    one = place["running"]["id"]
    down = await client.post(f"{at}/{one}/take-down", json={"confirm": "preview"})
    assert down.status_code == 202, down.text
    assert computer.sent("deployment.apply_manifests")[-1]["delivery"]["destroy"] is True
    await computer.answers("applied", {"kind": "cloudflare", "healthy": True, "destroys": True, "workloads": []})
    [place] = [p for p in (await client.get("/api/v1/deployments")).json()["places"] if p["project_id"] == project_id]
    assert place["running"] is None

    async with readiness_app.state.sessionmaker() as session:
        written = await session.scalar(
            text(
                "SELECT (SELECT string_agg(c::text, '') FROM change_sets c) || (SELECT string_agg(d::text, '') FROM deployments d) "
                "|| (SELECT string_agg(a::text, '') FROM audit_events a) || (SELECT string_agg(p::text, '') FROM provider_credentials p)"
            )
        )
    assert TOKEN not in written, "the token is in the sealed command and nowhere else"
