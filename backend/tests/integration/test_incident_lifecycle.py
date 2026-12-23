# SPDX-License-Identifier: Apache-2.0
"""What becomes of an incident: what the engineer found is kept with it, and it is over when its deployment works."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from src.auth.dependencies import require_principal
from src.auth.models import UserRole
from src.auth.principal import Principal
from src.core.db import get_session
from src.core.errors import install_problem_handlers
from src.core.incident_port import Conclusion, EvidenceRecord
from src.core.plan_store import PlanState, create_plan, load_plan
from src.deployments.service import DeploymentService
from src.incidents.ingestion import from_container_exit, ingest
from src.incidents.recorders import DeploymentIncidents, IncidentConclusions
from src.incidents.routes import router


@pytest_asyncio.fixture
async def session(head_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(head_engine, expire_on_commit=False, autoflush=False)() as opened:
        yield opened


@pytest_asyncio.fixture
async def project_id(session: AsyncSession) -> AsyncIterator[uuid.UUID]:
    pid = uuid.uuid4()
    await session.execute(
        text("INSERT INTO projects (id, name, path) VALUES (:id, :name, :path)"),
        {"id": pid, "name": f"incident-{pid.hex[:8]}", "path": f"/tmp/{pid.hex[:8]}"},
    )
    await session.commit()
    yield pid
    await session.rollback()
    for table in ("incidents", "deployments", "deployment_plans", "environments"):
        await session.execute(text(f"DELETE FROM {table} WHERE project_id = :id"), {"id": pid})  # noqa: S608
    await session.execute(text("DELETE FROM projects WHERE id = :id"), {"id": pid})
    await session.commit()


async def _crashed(session: AsyncSession, project_id: uuid.UUID) -> uuid.UUID:
    filed = await ingest(session, from_container_exit(project_id=project_id, container="api", exit_code=137, image="a"))
    await session.commit()
    return filed.incident_id


def _evidence(kind: str, reachable: bool = True) -> EvidenceRecord:
    return EvidenceRecord(kind=kind, reachable=reachable, summary=f"{kind} {'answered' if reachable else 'was silent'}")


async def _analyses(session: AsyncSession, project_id: uuid.UUID) -> list[tuple[Any, ...]]:
    found = await session.execute(
        text(
            "SELECT a.state, a.problem, a.location, a.fix, a.evidence_reachable, a.evidence_consulted, a.model "
            "FROM incident_analyses a JOIN incidents i ON i.id = a.incident_id WHERE i.project_id = :p "
            "ORDER BY a.created_at"
        ),
        {"p": project_id},
    )
    return [tuple(row) for row in found.all()]


async def test_an_incident_keeps_what_the_engineer_found_and_looked_at(
    session: AsyncSession, project_id: uuid.UUID
) -> None:
    incident = await _crashed(session, project_id)
    write = IncidentConclusions().record_conclusion
    about = {"project_id": project_id, "source": {"incident_id": str(incident)}, "model": "gemini-3.8-flash"}
    found = Conclusion(problem="It runs out of memory.", location="deploy/api.yaml", fix="Raise the limit.")
    await write(
        session, conclusion=found, evidence=[_evidence("project"), _evidence("metrics", reachable=False)], **about
    )
    await session.commit()
    first = ("analysed", "It runs out of memory.", "deploy/api.yaml", "Raise the limit.", 1, 2, "gemini-3.8-flash")
    assert await _analyses(session, project_id) == [first]
    kept = await session.execute(
        text("SELECT kind, reachable FROM incident_evidence WHERE incident_id = :id ORDER BY kind"), {"id": incident}
    )
    assert [tuple(row) for row in kept.all()] == [("metrics", False), ("project", True)]

    # A guess is not a cause. What was concluded before stays in the record.
    await write(session, conclusion=None, evidence=[_evidence("project")], **about)
    await session.commit()
    assert await _analyses(session, project_id) == [first, ("inconclusive", "", "", "", 1, 1, "gemini-3.8-flash")]


async def test_an_incident_of_another_project_is_left_alone(session: AsyncSession, project_id: uuid.UUID) -> None:
    incident = await _crashed(session, project_id)
    await IncidentConclusions().record_conclusion(
        session,
        project_id=uuid.uuid4(),
        source={"incident_id": str(incident)},
        conclusion=Conclusion(problem="p", location="l", fix=""),
        evidence=[],
        model="m",
    )
    assert await _analyses(session, project_id) == []


async def _deployed(
    session: AsyncSession,
    project_id: uuid.UUID,
    environment: str,
    title: str,
    *,
    plan: uuid.UUID,
    fails: str = "",
    crashes: str = "",
) -> uuid.UUID:
    at = {"p": project_id, "n": environment, "id": uuid.uuid4()}
    await session.execute(
        text(
            "INSERT INTO environments (id, project_id, name, kind, position) SELECT :id, :p, CAST(:n AS varchar), 'custom', "
            "(SELECT count(*) FROM environments WHERE project_id = :p) "
            "WHERE NOT EXISTS (SELECT 1 FROM environments WHERE project_id = :p AND name = :n)"
        ),
        at,
    )
    known = await session.execute(text("SELECT id FROM environments WHERE project_id = :p AND name = :n"), at)
    if await load_plan(session, plan_id=plan) is None:
        await create_plan(session, PlanState(id=plan, project_id=project_id))
    service = DeploymentService(incidents=DeploymentIncidents())
    deployment = await service.create(
        session,
        project_id=project_id,
        environment_id=known.scalar_one(),
        tenant_id=None,
        manifests=["Dockerfile"],
        cluster_context=None,
        namespace=None,
        requested_by=None,
        plan_id=plan,
        delivery={"kind": "docker", "title": title},
    )
    if fails:
        await service.fail(session, deployment_id=deployment.id, reason=fails, environment=environment)
    else:
        await service.complete(
            session,
            deployment_id=deployment.id,
            healthy=not crashes,
            report={"error": crashes} if crashes else {},
            environment=environment,
        )
    await session.commit()
    return deployment.id


async def _open(session: AsyncSession, project_id: uuid.UUID) -> list[str]:
    found = await session.execute(
        text("SELECT detail->>'reason' FROM incidents WHERE project_id = :p AND resolved_at IS NULL ORDER BY 1"),
        {"p": project_id},
    )
    return [str(row[0]) for row in found.all()]


async def test_only_what_works_now_is_over(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Nothing ever closed an incident, so a failure that had been put right was shown as open for good."""
    plan = uuid.uuid4()
    await _deployed(session, project_id, "staging", "Run the api", plan=plan, fails="the api is broken")
    await _deployed(session, project_id, "staging", "Run the site", plan=plan, fails="the site is broken")
    await _deployed(session, project_id, "prod", "Run the api", plan=plan, fails="the api is broken there")

    await _deployed(session, project_id, "staging", "Run the api", plan=plan)
    assert await _open(session, project_id) == ["the api is broken there", "the site is broken"]

    # A new plan cuts the work differently, so what it delivers replaces what the old one tried.
    await _deployed(session, project_id, "staging", "Run everything", plan=uuid.uuid4())
    assert await _open(session, project_id) == ["the api is broken there"]


async def test_what_starts_and_then_crashes_is_an_incident_too(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Seen live: nginx started, crashed five times, and the incident page said that nothing had happened."""
    plan = uuid.uuid4()
    await _deployed(session, project_id, "staging", "Run it", plan=plan, crashes="it keeps crashing: exit code 1")
    assert await _open(session, project_id) == ["it keeps crashing: exit code 1"]
    await _deployed(session, project_id, "staging", "Run it", plan=plan)
    assert await _open(session, project_id) == []


async def test_a_repeat_points_at_the_latest_failure_and_a_relapse_is_new(
    session: AsyncSession, project_id: uuid.UUID
) -> None:
    plan = uuid.uuid4()
    await _deployed(session, project_id, "staging", "Run it", plan=plan, fails="no")
    latest = await _deployed(session, project_id, "staging", "Run it", plan=plan, fails="no")
    row = await session.execute(
        text("SELECT occurrences, origin_id FROM incidents WHERE project_id = :p"), {"p": project_id}
    )
    assert tuple(row.one()) == (2, str(latest)), "the newest output is the one worth reading"

    await _deployed(session, project_id, "staging", "Run it", plan=plan)
    assert await _open(session, project_id) == []
    await _deployed(session, project_id, "staging", "Run it", plan=plan, fails="no")
    count = await session.execute(text("SELECT count(*) FROM incidents WHERE project_id = :p"), {"p": project_id})
    assert count.scalar_one() == 2


async def test_somebody_who_may_can_close_an_incident(session: AsyncSession, project_id: uuid.UUID) -> None:
    incident = await _crashed(session, project_id)
    role = UserRole.VIEWER
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_principal] = lambda: Principal.for_user(
        user_id=uuid.uuid4(), subject="s", email="o@e.test", role=role
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        assert (await client.post(f"/incidents/{incident}/resolve")).status_code == 403
        role = UserRole.DEVELOPER
        closed = await client.post(f"/incidents/{incident}/resolve")
        again = await client.post(f"/incidents/{incident}/resolve")
        missing = await client.post(f"/incidents/{uuid.uuid4()}/resolve")
    assert closed.status_code == 200 and closed.json()["resolved_at"]
    assert again.json() == closed.json(), "closing it twice does not move the moment it was closed"
    assert missing.status_code == 404
