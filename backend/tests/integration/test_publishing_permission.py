# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""What the server publishes itself is asked about the same rules as what an agent does, and waits for a yes like it."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.auth.dependencies import require_principal
from src.deployments import permission
from src.deployments.autonomous_gates import execute_github_release, execute_vercel_deploy
from src.deployments.autonomous_governance import MaterializationError, approve_and_materialize_generation_change_set
from src.deployments.github_publish import PublishError
from src.deployments.permission import permission_to_publish, published

from .engineer_support import ensure_user
from .readiness_app_support import USER, client, project_id  # noqa: F401
from .test_cloud_accounts import environment
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def session(readiness_app: Any) -> AsyncIterator[Any]:
    async with readiness_app.state.sessionmaker() as session:
        yield session


@pytest_asyncio.fixture
async def rule(client: AsyncClient) -> AsyncIterator[Any]:
    kept: list[str] = []

    async def keep(decision: str, when: str = "true") -> None:
        rego = f'default decision := "allow"\n\ndecision := "{decision}" if {{\n\t{when}\n}}\n'
        answer = await client.post("/api/v1/policies", json={"name": "House rule", "rego_rules": rego})
        assert answer.status_code == 201, answer.text
        kept.append(answer.json()["id"])

    yield keep
    for one in kept:
        await client.delete(f"/api/v1/policies/{one}")


@pytest_asyncio.fixture
async def run(client: AsyncClient, project_id: str, provider: Any) -> Any:
    """As much of an automatic run as publishing looks at."""
    production = await environment(client, project_id, "production")
    stages = [SimpleNamespace(stage_name=name, stage_metadata=None) for name in ("github_release", "vercel_deploy")]
    return SimpleNamespace(
        id=uuid.uuid4(),
        project_id=uuid.UUID(project_id),
        created_by=USER,
        configuration={"environment_id": production},
        stages=stages,
    )


async def _ask(session: Any, run: Any, app: Any, operation: str = "github.publish") -> uuid.UUID | None:
    stage = "github_release" if operation == "github.publish" else "vercel_deploy"
    return await permission_to_publish(session, run, {"app": app}, stage=stage, operation=operation, target="acme/shop")


async def test_nothing_against_it_is_recorded_and_goes_on(session: Any, run: Any, readiness_app: Any) -> None:
    assert await _ask(session, run, readiness_app) is None
    [event] = (
        await session.execute(
            text("SELECT action, reason FROM audit_events WHERE resource_kind = 'publication' AND project_id = :p"),
            {"p": run.project_id},
        )
    ).all()
    assert event.action == "change_set_auto_approved" and event.reason.startswith("github.publish to acme/shop: ")


async def test_a_rule_stops_it_before_anything_is_sent(session: Any, run: Any, readiness_app: Any, rule: Any) -> None:
    await rule("deny", 'input.environment == "production"')
    with pytest.raises(PublishError) as refused:
        await _ask(session, run, readiness_app, "vercel.deploy")
    assert "House rule" in str(refused.value) and refused.value.user_must

    class Nobody:
        """GitHub and Vercel, neither of which may hear of it."""

        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"something was sent: {name}")

    context = {"app": readiness_app, "github_token": "t", "vercel_token": "t", "http_client": Nobody(), "live": True}
    run.strategy, run.configuration = (
        "docker_github_vercel",
        run.configuration
        | {
            "github_config": {"repository_name": "acme/shop"},
            "vercel_config": {"project_name": "shop"},
        },
    )
    for publish in (execute_github_release, execute_vercel_deploy):
        result = await publish(session, run, context)
        assert not result.passed and "House rule" in result.message and result.details["user_must"], result


async def test_it_waits_for_a_second_person(
    session: Any, run: Any, readiness_app: Any, rule: Any, client: AsyncClient
) -> None:
    await rule("require_second_person", 'input.operation == "github.publish"')
    waiting = asyncio.create_task(_ask(session, run, readiness_app))
    listed: list[dict[str, Any]] = []
    for _ in range(50):
        await asyncio.sleep(0.1)
        listed = (await client.get("/api/v1/approvals?status=pending_approval&limit=50")).json()["change_sets"]
        if listed := [one for one in listed if one["project_id"] == str(run.project_id)]:
            break
    [asked] = listed
    seen = (await client.get(f"/api/v1/approvals/{asked['id']}")).json()
    about = {key: seen[key] for key in ("operation", "target", "environment", "because", "asked_by", "deployment_id")}
    assert about == {
        "operation": "github.publish",
        "target": "acme/shop",
        "environment": "production",
        "because": "House rule",
        "asked_by": "Tester",
        "deployment_id": None,
    }
    alone = await client.post(f"/api/v1/approvals/{asked['id']}/approve", json={})
    assert alone.status_code == 403 and alone.json()["type"].endswith("/approval-forbidden"), alone.text
    assert not waiting.done()

    other = uuid.uuid4()
    await ensure_user(readiness_app, user_id=other, email=f"{other}@example.invalid", subject=f"other-{other}")
    before = readiness_app.dependency_overrides[require_principal]
    readiness_app.dependency_overrides[require_principal] = lambda: replace(before(), user_id=other)
    agreed = await client.post(f"/api/v1/approvals/{asked['id']}/approve", json={})
    readiness_app.dependency_overrides[require_principal] = before
    assert agreed.status_code == 200, agreed.text
    change_set = await asyncio.wait_for(waiting, 10)
    assert str(change_set) == asked["id"]
    assert await _ask(session, run, readiness_app) == change_set, "tried again, it does not ask again"
    await published(session, change_set)
    status = await session.execute(text("SELECT status FROM change_sets WHERE id = :id"), {"id": change_set})
    assert status.scalar_one() == "applied"


async def test_nobody_agreeing_ends_it(
    session: Any, run: Any, readiness_app: Any, rule: Any, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rule("require_approval")

    async def in_a_hurry(session: Any, change_set_id: uuid.UUID, **_: Any) -> str:
        return await waits(session, change_set_id, seconds=0)

    waits = permission.answer_of_a_person
    monkeypatch.setattr(permission, "answer_of_a_person", in_a_hurry)
    with pytest.raises(PublishError, match="Nobody agreed to it in time"):
        await _ask(session, run, readiness_app)
    asked = run.stages[0].stage_metadata["permission"]
    rejected = await client.post(f"/api/v1/approvals/{asked}/reject", json={"comment": "not today"})
    assert rejected.status_code == 200, rejected.text
    with pytest.raises(PublishError, match="It was turned down"):
        await _ask(session, run, readiness_app)


async def test_a_run_can_not_agree_to_files_a_rule_wants_seen(
    session: Any, run: Any, readiness_app: Any, rule: Any, client: AsyncClient
) -> None:
    """Automatic mode approves the files of its plan by itself. Where a person has to look, it waits for one."""
    await rule("require_approval", 'some item in input.change_items; item.file_path == "infra/main.tf"')
    change_set, generation = uuid.uuid4(), uuid.uuid4()
    tenant = (
        await session.execute(text("SELECT tenant_id FROM projects WHERE id = :p"), {"p": run.project_id})
    ).scalar_one()
    await session.execute(
        text(
            "INSERT INTO generation_runs (id, project_id, tenant_id, requested_by, status, iterations_used, served_from, tier, "
            "prompt_tokens, completion_tokens) VALUES (:id, :p, :t, :u, 'accepted', 1, 'provider', 'coding', 0, 0)"
        ),
        {"id": generation, "p": run.project_id, "t": tenant, "u": USER},
    )
    await session.execute(
        text(
            "INSERT INTO change_sets (id, project_id, tenant_id, status, created_by, origin, generation_run_id, version, "
            "blast_radius_score, blast_radius_verdict, policy_bundle_digest) "
            "VALUES (:id, :p, :t, 'pending_approval', :u, 'generation', :g, 1, 0, 'allow', '')"
        ),
        {"id": change_set, "p": run.project_id, "t": tenant, "u": USER, "g": generation},
    )
    await session.execute(
        text(
            "INSERT INTO change_items (id, change_set_id, file_path, action, new_content, new_hash, ordinal) "
            "VALUES (:id, :cs, 'infra/main.tf', 'create', 'x', :h, 0)"
        ),
        {"id": uuid.uuid4(), "cs": change_set, "h": "0" * 64},
    )
    await session.commit()
    said: list[str] = []

    async def say(line: str) -> None:
        said.append(line)
        answer = await client.post(f"/api/v1/approvals/{change_set}/reject", json={"comment": "no"})
        assert answer.status_code == 200, answer.text

    with pytest.raises(MaterializationError, match="turned down"):
        await approve_and_materialize_generation_change_set(
            session,
            chokepoint=readiness_app.state.governance_chokepoint,
            change_set_id=change_set,
            generation_run_id=generation,
            run_id=run.id,
            project_id=run.project_id,
            tenant_id=tenant,
            initiating_user_id=USER,
            workspace_dir=None,
            allowed_files=["infra/main.tf"],
            say=say,
        )
    assert len(said) == 1 and "a person has to say yes to this: House rule" in said[0]
