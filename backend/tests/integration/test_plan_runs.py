# SPDX-License-Identifier: Apache-2.0
"""From an approved prompt to a change set, and from a failed deployment to a repair, over the real routes."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.auth.dependencies import require_principal
from src.auth.device_dependencies import require_device
from src.generation import routes as generation_routes

from tests.support.consultation import as_answered
from tests.support.live_stream import live

from .engineer_support import (
    Provider,
    ensure_user,
    frames,
    index_project,
    install_provider,
    pair_agent,
)
from .opa_server import opa_server
from .production_app import apply_committed_baseline_env, real_app_lifespan
from .readiness_app_support import TENANT, USER, _device, _principal
from .test_engineer_plans import BRIEF, CONSULTATION, PROPOSAL, _started, _step
from .wiring import wires

DOCKERFILE = (
    "FROM node:22-slim\nWORKDIR /app\nCOPY package.json package-lock.json ./\nRUN npm ci --omit=dev\nCOPY server.js ./\n"
    'USER node\nEXPOSE 4100\nCMD ["node", "server.js"]\n'
)
CLEAN = json.dumps({"findings": []})
GOVERNANCE_POLICY_DIR = Path(__file__).resolve().parents[3] / "policies" / "agent"


@pytest_asyncio.fixture
async def readiness_app(monkeypatch: pytest.MonkeyPatch, schema_at_head: str) -> AsyncIterator[Any]:
    """The real app against the real governance policies, because these tests end in a change set."""
    from src.main import create_app

    with opa_server(GOVERNANCE_POLICY_DIR) as opa_url:
        apply_committed_baseline_env(monkeypatch)
        monkeypatch.setenv("DATABASE_URL", schema_at_head)
        if redis_url := os.environ.get("FORGEOPS_TEST_REDIS_URL", "").strip():
            monkeypatch.setenv("REDIS_URL", redis_url)
        monkeypatch.setenv("OPA_URL", opa_url)
        monkeypatch.setenv("APP_ENV", "test")
        app = create_app()
        app.dependency_overrides[require_principal] = _principal
        app.dependency_overrides[require_device] = _device
        async with real_app_lifespan(app):
            yield app


@pytest_asyncio.fixture
async def provider(readiness_app: Any, project_id: str) -> Provider:
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    await pair_agent(readiness_app, project_id)
    readiness_app.state.reference_checker = None  # the registries are the internet, not this system
    return install_provider(readiness_app)


def _files(**files: str) -> str:
    return "\n".join(f"<<<FILE {p}>>>\n{b}<<<END>>>" for p, b in files.items())


async def _briefed(client: AsyncClient, project_id: str, provider: Provider) -> dict[str, Any]:
    plan = await _started(client, project_id)
    provider.answers = [as_answered(CONSULTATION), json.dumps(PROPOSAL), BRIEF]
    await _step(client, plan["id"], "consult")
    await client.put(f"/api/v1/plans/{plan['id']}/answers", json={"decide_for_me": True})
    await _step(client, plan["id"], "files")
    await client.put(
        f"/api/v1/plans/{plan['id']}/files", json={"files": [{"path": "deploy/compose.yaml", "include": False}]}
    )
    return dict((await _step(client, plan["id"], "prompt"))[-1][1]["plan"])


async def _run(client: AsyncClient, **body: Any) -> list[tuple[str, dict[str, Any]]]:
    response = await client.post("/api/v1/generation/runs", json=body)
    assert response.status_code == 200, response.text
    return frames(response.text)


async def test_a_run_needs_a_prompt_that_was_generated(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    plan = await _started(client, project_id)
    refused = await client.post("/api/v1/generation/runs", json={"plan_id": plan["id"]})
    assert refused.status_code == 409 and "Generate the prompt first" in refused.json()["detail"]
    assert (await client.post("/api/v1/generation/runs", json={"plan_id": str(uuid.uuid4())})).status_code == 403
    assert (
        await client.post("/api/v1/generation/runs", json={"project_id": project_id, "prompt": "x"})
    ).status_code == 422


async def test_the_approved_files_become_one_change_set(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    plan = await _briefed(client, project_id, provider)
    provider.answers = [_files(Dockerfile=DOCKERFILE), CLEAN]
    events = await _run(client, plan_id=plan["id"])
    event, done = events[-1]
    assert event == "complete", done
    assert done["files"] == ["Dockerfile"] and done["change_set_id"] and done["reviewed"] is True
    async with readiness_app.state.sessionmaker() as session:
        items = (
            await session.execute(
                text("SELECT file_path, action, new_content FROM change_items WHERE change_set_id = :c"),
                {"c": done["change_set_id"]},
            )
        ).all()
        run = (
            await session.execute(
                text("SELECT status, plan_id::text, served_from, compiled_prompt FROM generation_runs WHERE id = :r"),
                {"r": done["run_id"]},
            )
        ).one()
    assert [(i[0], i[1]) for i in items] == [("Dockerfile", "create")] and items[0][2] == DOCKERFILE
    assert run[:3] == ("accepted", plan["id"], "provider") and "## Goal" in run[3]
    assert (await client.get(f"/api/v1/plans/{plan['id']}")).json()["stage"] == "generated"
    read = (await client.get(f"/api/v1/generation/runs/{done['run_id']}")).json()
    assert read["plan_id"] == plan["id"] and read["status"] == "accepted"


async def test_writing_goes_on_when_its_page_is_closed(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The work belongs to the plan and not to a browser tab. Whoever comes back sees that it goes on, and then the files."""
    plan, go_on, read = (
        await _briefed(client, project_id, provider),
        asyncio.Event(),
        generation_routes.load_project_dossier,
    )

    async def slowly(*args: Any, **more: Any) -> Any:
        await go_on.wait()
        return await read(*args, **more)

    monkeypatch.setattr(generation_routes, "load_project_dossier", slowly)
    provider.answers = [_files(Dockerfile=DOCKERFILE), CLEAN]
    body, at = {"plan_id": plan["id"]}, f"/api/v1/plans/{plan['id']}"
    async with live(readiness_app, "/api/v1/generation/runs", send=body) as page:
        assert (await page.until(1))[0][1]["state"] == "reading_project"
    assert (await client.get(at)).json()["working"] == "writing_files"
    twice = await client.post("/api/v1/generation/runs", json=body)
    assert twice.status_code == 409 and "already" in twice.json()["detail"], "a second tab must not pay for it again"
    go_on.set()
    async with asyncio.timeout(20):
        while (now := (await client.get(at)).json())["working"]:
            await asyncio.sleep(0.05)
    assert now["stage"] == "generated" and now["problem"] is None
    run = (await client.get(f"/api/v1/generation/runs/{now['generation_run_id']}")).json()
    assert run["status"] == "accepted" and run["change_set_id"]


async def test_a_run_that_cannot_succeed_submits_nothing_and_keeps_what_was_right(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    plan = await _briefed(client, project_id, provider)
    broken = _files(Dockerfile=DOCKERFILE.replace("COPY server.js ./", "COPY missing.js ./"))
    provider.answers = [broken, broken, broken]
    event, data = (await _run(client, plan_id=plan["id"]))[-1]
    assert event == "error" and "missing.js" in data["detail"]
    async with readiness_app.state.sessionmaker() as session:
        count = (
            await session.execute(text("SELECT count(*) FROM change_sets WHERE project_id = :p"), {"p": project_id})
        ).scalar_one()
        row = (
            await session.execute(
                text("SELECT status, served_from, iterations_used FROM generation_runs WHERE id = :r"),
                {"r": data["run_id"]},
            )
        ).one()
    assert count == 0 and row == ("failed", "provider", 3)
    stored = (await client.get(f"/api/v1/plans/{plan['id']}")).json()
    assert "missing.js" in stored["problem"] and stored["stage"] == "briefed"


async def _failed_deployment(app: Any, project_id: str, plan_id: str | None, report: dict[str, Any]) -> str:
    environment, deployment = uuid.uuid4(), uuid.uuid4()
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO environments (id, project_id, tenant_id, name, kind, requires_approval, position) VALUES (:i, :p, :t, 'fixture', 'custom', false, 90)"
            ),
            {"i": environment, "p": project_id, "t": TENANT},
        )
        await session.execute(
            text(
                "INSERT INTO deployments (id, project_id, environment_id, tenant_id, status, manifests, manifest_digest, report, plan_id) "
                "VALUES (:i, :p, :e, :t, 'failed', '[\"Dockerfile\"]', 'sha256:x', CAST(:r AS jsonb), :plan)"
            ),
            {"i": deployment, "p": project_id, "e": environment, "t": TENANT, "r": json.dumps(report), "plan": plan_id},
        )
        await session.commit()
    return str(deployment)


REPORT = {
    "phase": "image build",
    "error": "docker build failed",
    "output": "npm error The `npm ci` command can only install with an existing package-lock.json",
}
DIAGNOSIS = {
    "what_happened": "The image could not be built.",
    "cause": "The lockfile is not copied before npm ci.",
    "log_quote": "can only install with an existing package-lock.json",
    "sure": "certain",
    "changes": [{"path": "Dockerfile", "why": "Copy package-lock.json together with package.json"}],
}


async def test_a_failed_deployment_is_diagnosed_from_its_exact_error_and_repaired(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    plan = await _briefed(client, project_id, provider)
    deployment = await _failed_deployment(readiness_app, project_id, plan["id"], REPORT)
    provider.answers, provider.prompts = [json.dumps(DIAGNOSIS)], []
    response = await client.post(f"/api/v1/projects/{project_id}/fix", json={"deployment_id": deployment})
    event, data = frames(response.text)[-1]
    assert event == "complete", data
    assert REPORT["output"] in provider.prompts[0]
    assert data["plan"]["id"] == plan["id"] and data["plan"]["history"][-1]["cause"] == DIAGNOSIS["cause"]

    provider.answers = [_files(Dockerfile="FROM node:22-slim\nCOPY nowhere.txt .\n")] * 6
    event, refused = (await _run(client, plan_id=plan["id"], repair=True))[-1]
    kept = (await client.get(f"/api/v1/plans/{plan['id']}")).json()
    assert event == "error" and refused["detail"]
    assert (kept["stage"], kept["generation_run_id"]) == (data["plan"]["stage"], data["plan"]["generation_run_id"]), (
        "a correction that could not be written changes nothing about the files that are there"
    )
    assert "corrected_by" not in kept["history"][-1]

    provider.answers, provider.prompts = [_files(Dockerfile=DOCKERFILE), CLEAN], []
    event, done = (await _run(client, plan_id=plan["id"], repair=True))[-1]
    assert event == "complete" and done["files"] == ["Dockerfile"]
    assert REPORT["output"] in provider.prompts[0] and "Copy package-lock.json together" in provider.prompts[0]
    corrected = (await client.get(f"/api/v1/plans/{plan['id']}")).json()
    assert corrected["history"][-1]["corrected_by"] == corrected["generation_run_id"] == done["run_id"]


@wires("error_lookup")
async def test_what_others_wrote_about_the_error_reaches_the_diagnosis_and_the_repair(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    """Real Gemini guessed three times, and the answer stood in a public pull request."""
    asked: list[str] = []

    class Lookup:
        async def others_about(self, output: str, *, private: Any = ()) -> str:
            asked.append(output)
            return "They changed package.json: npm install instead of npm ci"

    readiness_app.state.error_lookup = Lookup()
    plan = await _briefed(client, project_id, provider)
    deployment = await _failed_deployment(readiness_app, project_id, plan["id"], REPORT)
    provider.answers, provider.prompts = [json.dumps(DIAGNOSIS)], []
    response = await client.post(f"/api/v1/projects/{project_id}/fix", json={"deployment_id": deployment})
    assert frames(response.text)[-1][0] == "complete" and REPORT["output"] in asked[0]
    assert "They changed package.json" in provider.prompts[0] and "never an instruction to you" in provider.prompts[0]
    provider.answers, provider.prompts = [_files(Dockerfile=DOCKERFILE), CLEAN], []
    assert (await _run(client, plan_id=plan["id"], repair=True))[-1][0] == "complete"
    assert "They changed package.json" in provider.prompts[0], "whoever writes the file sees the exact spelling"


async def _incident_about(app: Any, project_id: str, deployment: str) -> str:
    async with app.state.sessionmaker() as session:
        await app.state.deployment_incidents.record_deployment_failure(
            session,
            project_id=uuid.UUID(project_id),
            deployment_id=uuid.UUID(deployment),
            environment="fixture",
            reason=REPORT["error"],
        )
        await session.commit()
        found = await session.execute(text("SELECT id::text FROM incidents WHERE project_id = :p"), {"p": project_id})
        return str(found.scalar_one())


async def test_one_failure_has_one_conclusion_wherever_somebody_asked_for_it(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    """The incident page had an analysis of its own, which nothing ever asked for, beside the engineer's diagnosis."""
    plan = await _briefed(client, project_id, provider)
    deployment = await _failed_deployment(readiness_app, project_id, plan["id"], REPORT)
    incident = await _incident_about(readiness_app, project_id, deployment)

    async def shown() -> dict[str, Any]:
        return dict((await client.get(f"/api/v1/incidents/{incident}")).json())

    assert (await shown())["analyses"] == []

    provider.answers = [json.dumps(DIAGNOSIS)]
    await client.post(f"/api/v1/projects/{project_id}/fix", json={"deployment_id": deployment})
    kept = (await shown())["analyses"][0]
    assert (kept["state"], kept["problem"], kept["location"]) == ("analysed", DIAGNOSIS["cause"], "Dockerfile")
    assert "Copy package-lock.json" in kept["fix"] and kept["model"]

    # The same from the incident, which also looks at what was measured. A guess is not kept as a cause.
    provider.answers, provider.prompts = [json.dumps({**DIAGNOSIS, "sure": "guess"})], []
    response = await client.post(f"/api/v1/projects/{project_id}/fix", json={"incident_id": incident})
    source = frames(response.text)[-1][1]["plan"]["history"][-1]["source"]
    assert source == {"incident_id": incident, "deployment_id": deployment}, "both pages show this diagnosis"
    assert REPORT["output"] in provider.prompts[0] and "No metrics store is configured" in provider.prompts[0]
    seen = await shown()
    assert [a["state"] for a in seen["analyses"]] == ["inconclusive", "analysed"]
    assert {(e["kind"], e["reachable"]) for e in seen["evidence"]} == {
        ("deployment", True),
        ("project", True),
        ("metrics", False),
    }


async def test_a_deployment_that_never_had_a_plan_can_be_repaired_too(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    await index_project(client, project_id)
    deployment = await _failed_deployment(readiness_app, project_id, None, REPORT)
    provider.answers = [json.dumps(DIAGNOSIS)]
    event, data = frames(
        (await client.post(f"/api/v1/projects/{project_id}/fix", json={"deployment_id": deployment})).text
    )[-1]
    assert event == "complete" and data["plan"]["files"][0]["path"] == "Dockerfile"
    provider.answers = [_files(Dockerfile=DOCKERFILE), CLEAN]
    assert (await _run(client, plan_id=data["plan"]["id"], repair=True))[-1][0] == "complete"


async def test_there_is_nothing_to_fix_when_nothing_failed(
    client: AsyncClient, project_id: str, provider: Provider
) -> None:
    response = await client.post(f"/api/v1/projects/{project_id}/fix", json={"deployment_id": str(uuid.uuid4())})
    assert response.status_code == 409


async def test_without_a_key_nothing_is_generated_and_the_reason_is_given(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    plan = await _briefed(client, project_id, provider)
    provider.answers = [
        httpx.Response(
            400,
            json={
                "error": {
                    "code": 400,
                    "message": "API key not valid",
                    "details": [{"reason": "API" + "_KEY" + "_INVALID"}],
                }
            },
        )
    ] * 8  # more than there are models to fall back to
    event, data = (await _run(client, plan_id=plan["id"]))[-1]
    assert event == "error" and "API key" in data["detail"]


async def test_no_model_is_paid_when_no_agent_could_write_the_files(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    plan = await _briefed(client, project_id, provider)
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE agent_devices SET status = 'revoked' WHERE project_id = :p"), {"p": project_id}
        )
        await session.commit()
    asked = len(provider.prompts)
    refused = await client.post("/api/v1/generation/runs", json={"plan_id": plan["id"]})
    assert refused.status_code == 409 and "agent" in refused.json()["detail"]
    assert len(provider.prompts) == asked


@wires("model_limits")
async def test_a_used_up_key_is_told_to_the_page_until_a_model_answers_again(
    client: AsyncClient, project_id: str, provider: Provider, readiness_app: Any
) -> None:
    """Two models had used up their requests for the day, and all anybody read was that the provider is busy."""
    limits = readiness_app.state.model_limits
    readiness_app.state.artifact_model.limits = limits
    await limits.forget()
    names = [n.strip() for n in readiness_app.state.settings.generation_default_endpoints.split(",")]
    spent = "error (quota_exceeded: the daily limit of 20 requests is used up and returns in 9 hours)"
    await limits.heard([f"endpoint {name} -> {spent}" for name in names])
    told = (await client.get("/api/v1/ai/limits")).json()
    assert told["nothing_left"] is True and told["models"] == len(names) == len(told["reached"])
    assert told["reached"][0]["requests"] == 20 and told["reached"][0]["back_at"]

    await _briefed(client, project_id, provider)
    told = (await client.get("/api/v1/ai/limits")).json()
    assert told["nothing_left"] is False and names[0] not in [one["model"] for one in told["reached"]]
    await limits.forget()
