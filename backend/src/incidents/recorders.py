# SPDX-License-Identifier: Apache-2.0
"""What other domains write into the incidents. Phase 2 §2.11.

No domain imports another. Each caller declares the narrow Protocol it needs, this file implements them, and the app
factory puts the two together.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.incident_port import Conclusion, EvidenceRecord
from .ingestion import from_circuit_breaker, from_deployment_failure, from_stopped_part, ingest


class DeploymentIncidents:
    """Files incidents for deployment failures. Satisfies `deployments.DeploymentIncidentRecorder`."""

    async def record_deployment_failure(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        deployment_id: uuid.UUID,
        environment: str,
        reason: str,
    ) -> None:
        """File it, and DO NOT COMMIT.

        The caller is inside a transaction that is also writing the deployment's `failed` status, and the two
        must land together: an incident recorded for a deployment whose failure was rolled back would be an
        incident about something that did not happen. Committing here would break that, and it would also
        commit whatever else the caller had pending.
        """
        await ingest(
            session,
            from_deployment_failure(
                project_id=project_id,
                deployment_id=deployment_id,
                environment=environment,
                operation="deployment apply",
                reason=reason,
            ),
        )

    async def record_parts_stopped(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        deployment_id: uuid.UUID,
        environment: str,
        parts: Sequence[Mapping[str, object]],
    ) -> None:
        """One incident for each part that can be started again by itself. Not committed here either."""
        for part in parts:
            await ingest(
                session,
                from_stopped_part(
                    project_id=project_id, deployment_id=deployment_id, environment=environment, part=part
                ),
            )

    async def record_deployment_success(self, session: AsyncSession, *, deployment_id: uuid.UUID) -> None:
        """Close what this deployment put right: the open failures of the same delivery in the same environment.

        One plan can deliver several things, and one of them working says nothing about another, so within a plan the
        title has to agree. What a newer plan delivers replaces what the older one tried. Not committed here either.
        """
        await session.execute(
            text(
                "UPDATE incidents SET resolved_at = now() FROM deployments works, deployments failed "
                "WHERE works.id = :id AND incidents.project_id = works.project_id AND incidents.resolved_at IS NULL "
                "AND incidents.source IN ('deployment_failure', 'container_exit', 'kubernetes_event') "
                "AND incidents.origin_id = failed.id::text "
                "AND failed.environment_id = works.environment_id "
                "AND failed.delivery->>'kind' IS NOT DISTINCT FROM works.delivery->>'kind' "
                "AND (failed.plan_id IS DISTINCT FROM works.plan_id "
                "OR failed.delivery->>'title' IS NOT DISTINCT FROM works.delivery->>'title')"
            ),
            {"id": deployment_id},
        )

    async def record_breaker_opened(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        environment: str,
        failures: int,
    ) -> None:
        """A breaker opening is its own signal, not merely a consequence of the failures that opened it.

        Filed separately because an operator seeing three deployment failures and an open breaker is looking
        at a different situation from one seeing three failures: the second means further attempts are being
        refused, which is why their next deploy will not even be tried.
        """
        await ingest(
            session,
            from_circuit_breaker(project_id=project_id, environment=environment, failures=failures),
        )


class IncidentConclusions:
    """Keeps what the engineer found with the incident it is about. Satisfies `core.incident_port.ConclusionRecorder`."""

    async def record_conclusion(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        source: Mapping[str, str],
        conclusion: Conclusion | None,
        evidence: Sequence[EvidenceRecord],
        model: str,
    ) -> None:
        """An earlier conclusion stays in the record, because a later one may rest on more. Not committed here."""
        incident_id = (
            await session.execute(
                text(
                    "SELECT id FROM incidents WHERE project_id = :project AND (id::text = :incident "
                    "OR (origin_kind = 'deployment' AND origin_id = :deployment)) ORDER BY last_seen_at DESC LIMIT 1"
                ),
                {
                    "project": project_id,
                    "incident": source.get("incident_id"),
                    "deployment": source.get("deployment_id"),
                },
            )
        ).scalar_one_or_none()
        if incident_id is None:
            return
        for record in evidence:
            await session.execute(
                text(
                    "INSERT INTO incident_evidence (id, incident_id, kind, reachable, summary, detail) "
                    "VALUES (:id, :incident, :kind, :reachable, :summary, CAST(:detail AS jsonb))"
                ),
                {
                    "id": uuid.uuid4(),
                    "incident": incident_id,
                    "kind": record.kind,
                    "reachable": record.reachable,
                    "summary": record.summary,
                    "detail": json.dumps(record.detail, default=str),
                },
            )
        found = conclusion or Conclusion(problem="", location="")
        await session.execute(
            text(
                "INSERT INTO incident_analyses (id, incident_id, state, problem, location, fix, evidence_reachable, "
                "evidence_consulted, model, served_from) VALUES (:id, :incident, :state, :problem, :location, :fix, "
                ":reachable, :consulted, :model, 'provider')"
            ),
            {
                "id": uuid.uuid4(),
                "incident": incident_id,
                "state": "analysed" if conclusion is not None else "inconclusive",
                "problem": found.problem,
                "location": found.location,
                "fix": found.fix,
                "reachable": sum(record.reachable for record in evidence),
                "consulted": len(evidence),
                "model": model[:128],
            },
        )
