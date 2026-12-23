"""How incidents are filed, and what the database refuses to keep about them. Phase 2 §2.11.

An analysis is a thing an operator ACTS on: they restart the wrong service, or roll back a release that was fine. So the
database refuses a cause without the state that stands behind it, and the constraints are exercised against a real
Postgres, because one that is spelled wrong silently accepts exactly the row it was meant to refuse.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from src.incidents.ingestion import (
    IncidentSourceError,
    Observation,
    from_build_failure,
    from_circuit_breaker,
    from_container_exit,
    from_deployment_failure,
    from_kubernetes_event,
    ingest,
)


@pytest_asyncio.fixture
async def session(head_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A real session against the migrated database.

    Not the rolled-back `conn` fixture: `ingest` COMMITs, and the commit is part of what is under test --
    the ON CONFLICT arbitration only happens against committed rows.
    """
    maker = async_sessionmaker(head_engine, expire_on_commit=False, autoflush=False)
    async with maker() as opened:
        yield opened


@pytest_asyncio.fixture
async def project_id(session: AsyncSession) -> AsyncIterator[uuid.UUID]:
    """A real `projects` row, because `incidents.project_id` is a real foreign key."""
    pid = uuid.uuid4()
    await session.execute(
        text("INSERT INTO projects (id, name, path) VALUES (:id, :name, :path)"),
        {"id": pid, "name": f"incident-{pid.hex[:8]}", "path": f"/tmp/{pid.hex[:8]}"},
    )
    await session.commit()
    try:
        yield pid
    finally:
        # ON DELETE CASCADE removes the evidence, analyses and suggestions with the incidents.
        await session.execute(text("DELETE FROM incidents WHERE project_id = :id"), {"id": pid})
        await session.execute(text("DELETE FROM projects WHERE id = :id"), {"id": pid})
        await session.commit()


class TestIngestionDeduplicatesByFingerprint:
    async def test_the_same_failure_increments_rather_than_inserting(
        self, session: AsyncSession, project_id: uuid.UUID
    ) -> None:
        """A crash loop must be one incident saying 47 times, not 47 incidents burying everything else."""
        observation = from_container_exit(project_id=project_id, container="api", exit_code=137, image="api:1")
        first = await ingest(session, observation)
        second = await ingest(session, observation)
        third = await ingest(session, observation)
        await session.commit()

        assert first.created is True
        assert second.created is False
        assert third.occurrences == 3
        assert second.incident_id == first.incident_id

        count = (
            await session.execute(text("SELECT count(*) FROM incidents WHERE project_id = :p"), {"p": project_id})
        ).scalar_one()
        assert count == 1

    async def test_a_different_exit_code_is_a_different_incident(
        self, session: AsyncSession, project_id: uuid.UUID
    ) -> None:
        a = await ingest(
            session, from_container_exit(project_id=project_id, container="api", exit_code=137, image="api:1")
        )
        b = await ingest(
            session, from_container_exit(project_id=project_id, container="api", exit_code=1, image="api:1")
        )
        await session.commit()
        assert a.incident_id != b.incident_id

    async def test_severity_rises_but_never_falls(self, session: AsyncSession, project_id: uuid.UUID) -> None:
        """The worst thing this incident has ever been is what an operator needs to see."""
        warning = Observation(
            project_id=project_id,
            source="kubernetes_event",
            severity="warning",
            title="pod is unhappy",
            identity=("default", "Pod", "api"),
        )
        critical = Observation(
            project_id=project_id,
            source="kubernetes_event",
            severity="critical",
            title="pod is failing",
            identity=("default", "Pod", "api"),
        )
        await ingest(session, warning)
        await ingest(session, critical)
        await ingest(session, warning)  # a later warning must NOT downgrade it
        await session.commit()

        severity = (
            await session.execute(text("SELECT severity FROM incidents WHERE project_id = :p"), {"p": project_id})
        ).scalar_one()
        assert severity == "critical"

    async def test_a_resolved_incident_recurring_files_a_new_one(
        self, session: AsyncSession, project_id: uuid.UUID
    ) -> None:
        """Folding a regression back into a dismissed row would hide it inside something already closed."""
        observation = from_circuit_breaker(project_id=project_id, environment="prod", failures=3)
        first = await ingest(session, observation)
        await session.execute(
            text("UPDATE incidents SET resolved_at = now() WHERE id = :id"), {"id": first.incident_id}
        )
        await session.commit()

        second = await ingest(session, observation)
        await session.commit()
        assert second.incident_id != first.incident_id
        assert second.created is True


class TestAnObservationRefusesWhatCannotBeGrouped:
    def test_an_identity_free_observation_is_refused(self) -> None:
        with pytest.raises(IncidentSourceError, match="cannot be deduplicated"):
            Observation(
                project_id=uuid.uuid4(),
                source="log_pattern",
                severity="info",
                title="something",
                identity=(),
            )

    def test_an_unknown_source_is_refused_before_the_database_sees_it(self) -> None:
        with pytest.raises(IncidentSourceError, match="not an incident source"):
            Observation(
                project_id=uuid.uuid4(),
                source="invented",
                severity="info",
                title="something",
                identity=("x",),
            )

    def test_a_clean_container_exit_is_not_an_incident(self) -> None:
        """Admitting exit 0 would fill the list with every completed job and bury the failures."""
        with pytest.raises(IncidentSourceError, match="clean exit"):
            from_container_exit(project_id=uuid.uuid4(), container="job", exit_code=0, image="job:1")

    def test_a_deployment_failure_is_keyed_on_the_failure_not_the_attempt(self) -> None:
        """Keying on the deployment id would make a redeploy loop look like progress."""
        one = from_deployment_failure(
            project_id=uuid.UUID(int=1),
            deployment_id=uuid.uuid4(),
            environment="prod",
            operation="tofu apply",
            reason="quota exceeded",
        )
        two = from_deployment_failure(
            project_id=uuid.UUID(int=1),
            deployment_id=uuid.uuid4(),  # a different attempt
            environment="prod",
            operation="tofu apply",
            reason="quota exceeded",
        )
        assert one.fingerprint == two.fingerprint

    def test_a_build_failure_is_keyed_on_the_failing_checks(self) -> None:
        """Twenty runs failing one check are one incident saying the check cannot be satisfied."""
        one = from_build_failure(
            project_id=uuid.UUID(int=2),
            run_id=uuid.uuid4(),
            findings=("dockerfile_healthcheck_present: missing HEALTHCHECK",),
        )
        two = from_build_failure(
            project_id=uuid.UUID(int=2),
            run_id=uuid.uuid4(),
            findings=("dockerfile_healthcheck_present: still missing",),
        )
        assert one.fingerprint == two.fingerprint

    def test_two_projects_with_the_same_container_name_do_not_share_an_incident(self) -> None:
        one = from_container_exit(project_id=uuid.UUID(int=3), container="api", exit_code=1, image="a")
        two = from_container_exit(project_id=uuid.UUID(int=4), container="api", exit_code=1, image="a")
        assert one.fingerprint != two.fingerprint

    def test_a_kubernetes_crashloop_is_critical_and_a_plain_warning_is_not(self) -> None:
        crash = from_kubernetes_event(
            project_id=uuid.uuid4(),
            namespace="default",
            kind="Pod",
            name="api",
            reason="CrashLoopBackOff",
            message="back-off restarting",
        )
        unhealthy = from_kubernetes_event(
            project_id=uuid.uuid4(),
            namespace="default",
            kind="Pod",
            name="api",
            reason="Unhealthy",
            message="probe failed",
        )
        assert crash.severity == "critical"
        assert unhealthy.severity == "warning"


class TestTheDatabaseRefusesADishonestAnalysis:
    """Asserted against a real Postgres, because a CHECK constraint never exercised might be misspelled."""

    async def test_analysed_without_a_problem_is_refused(self, session: AsyncSession, project_id: uuid.UUID) -> None:
        result = await ingest(
            session, from_container_exit(project_id=project_id, container="api", exit_code=1, image="a")
        )
        await session.commit()
        with pytest.raises(IntegrityError):
            await session.execute(
                text(
                    "INSERT INTO incident_analyses (id, incident_id, state, problem, location) "
                    "VALUES (:id, :inc, 'analysed', '', '')"
                ),
                {"id": uuid.uuid4(), "inc": result.incident_id},
            )
        await session.rollback()

    async def test_a_cause_without_the_analysed_state_is_refused(
        self, session: AsyncSession, project_id: uuid.UUID
    ) -> None:
        """A conclusion nothing stands behind."""
        result = await ingest(
            session, from_container_exit(project_id=project_id, container="api", exit_code=1, image="a")
        )
        await session.commit()
        with pytest.raises(IntegrityError):
            await session.execute(
                text(
                    "INSERT INTO incident_analyses (id, incident_id, state, problem, location) "
                    "VALUES (:id, :inc, 'inconclusive', 'the disk is full', 'node-1')"
                ),
                {"id": uuid.uuid4(), "inc": result.incident_id},
            )
        await session.rollback()

    async def test_more_reachable_than_consulted_is_refused(self, session: AsyncSession, project_id: uuid.UUID) -> None:
        result = await ingest(
            session, from_container_exit(project_id=project_id, container="api", exit_code=1, image="a")
        )
        await session.commit()
        with pytest.raises(IntegrityError):
            await session.execute(
                text(
                    "INSERT INTO incident_analyses (id, incident_id, state, evidence_reachable, "
                    "evidence_consulted) VALUES (:id, :inc, 'inconclusive', 5, 2)"
                ),
                {"id": uuid.uuid4(), "inc": result.incident_id},
            )
        await session.rollback()


class TestTheProductionCallerActuallyFilesAnIncident:
    """The recurring defect this project keeps finding is an ingestion path with no production caller.

    `DeploymentService.complete` had none. `record_command_result`'s failure branch could not run.
    `evaluate_policy` took an argument nobody passed. So this drives the real `DeploymentService.fail`
    and reads the incident row back, rather than calling `ingest` directly and assuming the wiring.
    """

    async def test_a_real_deployment_failure_produces_an_incident_row(
        self, session: AsyncSession, project_id: uuid.UUID
    ) -> None:
        from src.deployments.service import DeploymentService
        from src.incidents.recorders import DeploymentIncidents

        environment_id = uuid.uuid4()
        await session.execute(
            text(
                "INSERT INTO environments (id, project_id, name, kind, position) "
                "VALUES (:id, :p, 'prod', 'production', 1)"
            ),
            {"id": environment_id, "p": project_id},
        )
        await session.commit()

        service = DeploymentService(incidents=DeploymentIncidents())
        deployment = await service.create(
            session,
            project_id=project_id,
            environment_id=environment_id,
            tenant_id=None,
            manifests=["deploy/api.yaml"],
            cluster_context=None,
            namespace=None,
            requested_by=None,
        )
        await session.commit()

        # THE REAL FAILURE BRANCH -- reached only when the agent ran the command and it failed.
        await service.fail(
            session,
            deployment_id=deployment.id,
            reason="the apply was refused: quota exceeded",
        )
        await session.commit()

        row = (
            (
                await session.execute(
                    text("SELECT source, severity, title, origin_kind, origin_id FROM incidents WHERE project_id = :p"),
                    {"p": project_id},
                )
            )
            .mappings()
            .one()
        )
        assert row["source"] == "deployment_failure"
        assert row["severity"] == "critical"
        assert "quota exceeded" in row["title"]
        assert row["origin_kind"] == "deployment"
        # The incident traces back to the deployment that produced it.
        assert row["origin_id"] == str(deployment.id)

    async def test_a_deployment_service_without_a_recorder_still_fails_cleanly(
        self, session: AsyncSession, project_id: uuid.UUID
    ) -> None:
        """Incident ingestion is optional; a deployment must not depend on it to fail."""
        from src.deployments.service import DeploymentService

        environment_id = uuid.uuid4()
        await session.execute(
            text(
                "INSERT INTO environments (id, project_id, name, kind, position) "
                "VALUES (:id, :p, 'dev', 'development', 1)"
            ),
            {"id": environment_id, "p": project_id},
        )
        await session.commit()

        service = DeploymentService()  # no recorder
        deployment = await service.create(
            session,
            project_id=project_id,
            environment_id=environment_id,
            tenant_id=None,
            manifests=["deploy/api.yaml"],
            cluster_context=None,
            namespace=None,
            requested_by=None,
        )
        await session.commit()
        record = await service.fail(session, deployment_id=deployment.id, reason="refused")
        await session.commit()

        assert record.status == "failed"
        # `healthy` stays NULL: nothing checked the workloads, and False would assert that they were
        # checked and not ready.
        assert record.healthy is None
        count = (
            await session.execute(text("SELECT count(*) FROM incidents WHERE project_id = :p"), {"p": project_id})
        ).scalar_one()
        assert count == 0
