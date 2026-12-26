# SPDX-License-Identifier: Apache-2.0
"""Deployment records, and the stable-state snapshot a rollback targets. §2.2, read by §2.3.

WHAT THIS MODULE DOES NOT DO: send anything to an agent. The mutation goes through
`GovernanceChokepoint.deploy_manifests`, because §2.2.1 confines `send_command` to `governance/`. This
module writes the row before the transit and updates it from the agent's report afterwards, so a
deployment that was refused at the gate still has a record saying so.

THE ORDER IS ROW-THEN-TRANSIT, and it matters. The row is written first with `pending_approval`, so a
deployment blocked by the gate is still visible in the timeline with the reason. Writing it after a
successful transit would make refusals invisible — and "nothing happened and nothing says why" is the
failure mode this project keeps having to dig out of.

`stable` IS SET ON HEALTH, NOT ON APPLY, and that single choice is what makes rollback trustworthy. A
deployment whose manifests reached the cluster and whose workloads never converged is not a state to
return to. The database enforces it too (`ck_deployments_stable_implies_healthy`), because this service is
one writer and a support UPDATE is another.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.errors import problem

#: The lifecycle, identical to the CHECK of revision `0042`.
DEPLOYMENT_STATUSES: tuple[str, ...] = (
    "planning",
    "planned",
    "pending_approval",
    "applying",
    "applied",
    "degraded",
    "failed",
    "rolled_back",
    # Worked out, and then something else was worked out instead.
    "discarded",
)

#: The statuses a deployment can still move out of. Reading a terminal row and "completing" it again is
#: the at-least-once delivery bug the change-set transitions already guard against.
_OPEN_STATUSES: frozenset[str] = frozenset({"planning", "planned", "pending_approval", "applying"})

#: The manifest count one deployment may carry, matching the agent's `MaxDeploymentManifests`.
#:
#: Refused here as well as there, because a backend that accepted 100 and an agent that refused them
#: would produce a change set that can never be delivered — the failure would surface at the agent, three
#: layers from the request that caused it.
MAX_MANIFESTS: int = 32


@dataclass(frozen=True, slots=True)
class DeploymentRecord:
    id: uuid.UUID
    project_id: uuid.UUID
    environment_id: uuid.UUID
    change_set_id: uuid.UUID | None
    status: str
    healthy: bool | None
    stable: bool
    manifests: tuple[str, ...]
    manifest_digest: str
    cluster_context: str | None
    namespace: str | None
    report: dict[str, Any] | None
    created_at: str | None
    completed_at: str | None
    plan_id: uuid.UUID | None = None
    delivery: dict[str, Any] | None = None


def manifest_digest(manifests: list[str] | tuple[str, ...]) -> str:
    """A stable digest of the manifest SET, for §2.3's diff between two deployments.

    `sha256:` prefixed and computed over the sorted, newline-joined paths. Sorted because the deployment
    order does not change what was deployed, so two deployments of the same manifests in different orders
    must compare equal — otherwise the timeline would report a change where there was none.

    OVER THE PATHS, NOT THE CONTENT, and the limit is stated rather than left to be discovered: this says
    "the same set of files" and not "the same bytes". Content hashing belongs with the image digest that
    §2.2's build-and-push box will produce, since that is what actually pins what runs.
    """
    joined = "\n".join(sorted(manifests))
    return "sha256:" + hashlib.sha256(joined.encode("utf-8")).hexdigest()


def failure_reason(report: Mapping[str, Any] | None) -> str:
    """Why it failed, in the agent's own words. When it gave none, that is what is said."""
    for key in ("error", "message", "detail", "output"):
        value = (report or {}).get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:500]
    return "the agent reported that it does not work and sent no detail"


class DeploymentIncidentRecorder(Protocol):
    """Filing an incident for a failed deployment, closing it when the deployment works, and nothing else.

    A Protocol because `deployments` may not import `incidents` -- `check-chokepoint` enforces that, and
    it is right to: the two domains have no other business together. Narrow on purpose: there is no method
    here for reading incidents or for filing one of another kind, so this seam cannot become a general
    dependency on the incidents domain.
    """

    async def record_deployment_success(self, session: AsyncSession, *, deployment_id: uuid.UUID) -> None: ...

    async def record_deployment_failure(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        deployment_id: uuid.UUID,
        environment: str,
        reason: str,
    ) -> None: ...

    async def record_parts_stopped(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        deployment_id: uuid.UUID,
        environment: str,
        parts: Sequence[Mapping[str, object]],
    ) -> None: ...


class DeploymentService:
    """Writes and reads `deployments`."""

    def __init__(self, incidents: DeploymentIncidentRecorder | None = None) -> None:
        """`incidents` is optional and defaults to None.

        Optional because a deployment must still fail cleanly on a deployment that does not run incident
        ingestion, and defaulted so the existing construction sites -- which are many and all stateless --
        keep working unchanged rather than being edited to pass None.
        """
        self._incidents = incidents

    async def create(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        environment_id: uuid.UUID,
        tenant_id: uuid.UUID | None,
        manifests: list[str],
        cluster_context: str | None,
        namespace: str | None,
        requested_by: uuid.UUID | None,
        plan_id: uuid.UUID | None = None,
        delivery: dict[str, Any] | None = None,
    ) -> DeploymentRecord:
        """Record the intent, before the chokepoint is asked.

        `pending_approval` is the honest starting status: nothing has been sent, and whether a human is
        needed is the chokepoint's answer rather than this method's guess. The transit updates it.
        """
        cleaned = [path.strip() for path in manifests if path.strip()]
        if not cleaned:
            raise problem("deployment-invalid", detail="a deployment must name at least one manifest to apply")
        if len(cleaned) > MAX_MANIFESTS:
            raise problem(
                "deployment-invalid",
                detail=(
                    f"a deployment may carry at most {MAX_MANIFESTS} manifests and this one names "
                    f"{len(cleaned)}. The agent enforces the same bound, so a larger set would produce "
                    "a change set that could never be delivered."
                ),
            )
        # A path is workspace-RELATIVE. Refused here as well as in the agent's confinement, so the
        # message names the field instead of arriving as a resolution failure inside an operation.
        for path in cleaned:
            normalised = path.replace("\\", "/")
            # A WINDOWS DRIVE LETTER IS ALSO ABSOLUTE. `C:\windows\hosts` starts with neither slash and
            # is as absolute as `/etc`; the agent runs on Windows as a first-class host, so the backend
            # has to recognise both spellings or it would accept a path the agent will refuse.
            drive_absolute = len(normalised) > 1 and normalised[1] == ":"
            if normalised.startswith("/") or drive_absolute or ".." in normalised.split("/"):
                raise problem(
                    "deployment-invalid",
                    detail=(
                        f"the manifest path {path!r} is not workspace-relative. A deployment names files "
                        "inside the project the agent already holds; it cannot name an absolute path or "
                        "climb out of the workspace."
                    ),
                )

        deployment_id = uuid.uuid4()
        await session.execute(
            text(
                "INSERT INTO deployments (id, project_id, environment_id, tenant_id, status, "
                "manifests, manifest_digest, cluster_context, namespace, requested_by, plan_id, delivery) "
                "VALUES (:id, :project, :environment, :tenant, 'pending_approval', "
                "CAST(:manifests AS jsonb), :digest, :context, :namespace, :requested_by, :plan, CAST(:delivery AS jsonb))"
            ),
            {
                "id": deployment_id,
                "project": project_id,
                "environment": environment_id,
                "tenant": tenant_id,
                "manifests": json.dumps(cleaned),
                "digest": manifest_digest(cleaned),
                "context": cluster_context,
                "namespace": namespace,
                "requested_by": requested_by,
                "plan": plan_id,
                "delivery": json.dumps(delivery) if delivery is not None else None,
            },
        )
        return await self.read(session, deployment_id=deployment_id)

    async def attach_change_set(
        self, session: AsyncSession, *, deployment_id: uuid.UUID, change_set_id: uuid.UUID, status: str
    ) -> None:
        """Link the governance record and carry its status across.

        The deployment row is a PROJECTION for the timeline, not a second source of truth about whether
        the deployment was allowed — that is the change set, its approval and its audit chain. Linking
        them is what lets §2.3's timeline show a refusal next to the reason for it.

        Only a deployment that still waits takes the status. The agent may have answered by now, and what came of the
        deployment is not undone by the note that it has begun.
        """
        if status not in DEPLOYMENT_STATUSES:
            raise ValueError(f"{status!r} is not a deployment status")
        await session.execute(
            text(
                "UPDATE deployments SET change_set_id = :cs, status = :status "
                "WHERE id = :id AND status IN ('planning', 'planned', 'pending_approval')"
            ),
            {"cs": change_set_id, "status": status, "id": deployment_id},
        )

    async def complete(
        self,
        session: AsyncSession,
        *,
        deployment_id: uuid.UUID,
        healthy: bool,
        report: dict[str, Any] | None,
        environment: str | None = None,
    ) -> DeploymentRecord:
        """Record the agent's report, and mark the row stable only if it is genuinely healthy.

        GUARDED ON AN OPEN STATUS, because command delivery is at-least-once: a second report must not
        move a row that has already settled, or a redelivered `degraded` could un-stable a deployment a
        rollback is currently targeting.

        `degraded` IS NOT `failed`. The manifests are in the cluster; nothing needs retrying. Collapsing
        the two would tell an operator to re-apply what is already applied, and would tell 2.12's
        self-healing that the objects are absent when they are present.
        """
        status = "applied" if healthy else "degraded"
        cluster_ctx = report.get("cluster_context") if isinstance(report, dict) else None
        ns = report.get("namespace") if isinstance(report, dict) else None
        result = await session.execute(
            text(
                "UPDATE deployments SET status = :status, healthy = :healthy, stable = :stable, "
                # What was planned, and what it costs, stays beside what came of it.
                "report = coalesce(report, '{}'::jsonb) || CAST(:report AS jsonb), completed_at = now(), "
                "cluster_context = COALESCE(deployments.cluster_context, :cluster_ctx), "
                "namespace = COALESCE(deployments.namespace, :ns) "
                "WHERE id = :id AND status = ANY(:open) "
                "RETURNING id"
            ),
            {
                "status": status,
                "healthy": healthy,
                # Nothing can go back to a deployment that took everything down.
                "stable": healthy and not (report or {}).get("destroys"),
                "report": json.dumps(report or {}),
                "cluster_ctx": cluster_ctx,
                "ns": ns,
                "id": deployment_id,
                "open": list(_OPEN_STATUSES),
            },
        )
        if result.first() is None:
            current = await self.read(session, deployment_id=deployment_id)
            raise problem(
                "deployment-conflict",
                detail=(
                    f"deployment {deployment_id} is {current.status}, which is terminal, so this report "
                    "was ignored. Command delivery is at-least-once and only the first report moves a row."
                ),
            )
        record = await self.read(session, deployment_id=deployment_id)
        if self._incidents is not None and healthy:
            await self._incidents.record_deployment_success(session, deployment_id=deployment_id)
        elif self._incidents is not None and healthy is False:
            # It was started and does not run. For whoever uses it that is the same as not having been deployed.
            await self._incidents.record_deployment_failure(
                session,
                project_id=record.project_id,
                deployment_id=deployment_id,
                environment=environment or str(record.environment_id),
                reason=failure_reason(report),
            )
        return record

    async def stopped_working(
        self, session: AsyncSession, *, deployment_id: uuid.UUID, environment: str, report: dict[str, Any]
    ) -> None:
        """It worked when it was deployed. Until it works again, an earlier one is what can be gone back to."""
        parts = report.pop("restartable", None)
        await session.execute(
            text(
                "UPDATE deployments SET status = 'degraded', healthy = false, stable = false, "
                "report = coalesce(report, '{}'::jsonb) || "
                "CAST(:report AS jsonb) WHERE id = :id AND status = 'applied'"
            ),
            {"id": deployment_id, "report": json.dumps(report)},
        )
        if self._incidents is not None:
            record = await self.read(session, deployment_id=deployment_id)
            if parts:
                await self._incidents.record_parts_stopped(
                    session,
                    project_id=record.project_id,
                    deployment_id=deployment_id,
                    environment=environment,
                    parts=parts,
                )
                return
            await self._incidents.record_deployment_failure(
                session,
                project_id=record.project_id,
                deployment_id=deployment_id,
                environment=environment,
                reason=failure_reason(report),
            )

    async def works_again(self, session: AsyncSession, *, deployment_id: uuid.UUID) -> None:
        await session.execute(
            text(
                "UPDATE deployments SET status = 'applied', healthy = true, stable = true, "
                "report = report - 'phase' - 'error' - 'logs' "
                "WHERE id = :id AND status = 'degraded'"
            ),
            {"id": deployment_id},
        )
        if self._incidents is not None:
            await self._incidents.record_deployment_success(session, deployment_id=deployment_id)

    async def fail(
        self,
        session: AsyncSession,
        *,
        deployment_id: uuid.UUID,
        reason: str,
        environment: str | None = None,
        report: dict[str, Any] | None = None,
    ) -> DeploymentRecord:
        """The apply itself was refused. Nothing was verified, so `healthy` stays NULL.

        NULL rather than False, deliberately: False asserts that the workloads were checked and were not
        ready, and nothing checked them. The distinction is what stops a failed apply from looking like a
        cluster problem.
        """
        cluster_ctx = report.get("cluster_context") if isinstance(report, dict) else None
        ns = report.get("namespace") if isinstance(report, dict) else None
        payload = dict(report) if isinstance(report, dict) else {"error": reason}
        if "error" not in payload and reason:
            payload["error"] = reason
        await session.execute(
            text(
                "UPDATE deployments SET status = 'failed', stable = false, "
                "report = coalesce(report, '{}'::jsonb) || CAST(:report AS jsonb), completed_at = now(), "
                "cluster_context = COALESCE(deployments.cluster_context, :cluster_ctx), "
                "namespace = COALESCE(deployments.namespace, :ns) "
                "WHERE id = :id AND status = ANY(:open)"
            ),
            {
                "report": json.dumps(payload),
                "cluster_ctx": cluster_ctx,
                "ns": ns,
                "id": deployment_id,
                "open": list(_OPEN_STATUSES),
            },
        )
        record = await self.read(session, deployment_id=deployment_id)

        # 2.11: FILE AN INCIDENT, and this is the site precisely because of what reaching it means. The
        # agent RAN the command and it failed. A policy deny, a held approval and an agent timeout do not
        # pass through here, so they cannot produce an incident -- the same structural argument as the
        # circuit breaker's counting site. An ingestion hook placed one level up would have filed an
        # incident for every refused request, which is noise that buries real failures.
        #
        # Through a Protocol and only when one is composed: `deployments` may not import `incidents`, and
        # a deployment must still fail cleanly on a deployment that does not run incident ingestion.
        if self._incidents is not None:
            await self._incidents.record_deployment_failure(
                session,
                project_id=record.project_id,
                deployment_id=deployment_id,
                environment=environment or str(record.environment_id),
                reason=reason,
            )
        return record

    async def history(self, session: AsyncSession, *, project_id: uuid.UUID, limit: int = 50) -> list[DeploymentRecord]:
        """§2.3's timeline source: newest first."""
        result = await session.execute(
            text(
                "SELECT id, project_id, environment_id, change_set_id, status, healthy, stable, "
                "manifests, manifest_digest, cluster_context, namespace, report, plan_id, delivery, "
                "created_at::text AS created_at, completed_at::text AS completed_at "
                "FROM deployments WHERE project_id = :project "
                "ORDER BY created_at DESC LIMIT :limit"
            ),
            {"project": project_id, "limit": max(1, min(limit, 200))},
        )
        return [_record(row) for row in result.mappings()]

    async def rollback_target(self, session: AsyncSession, *, environment_id: uuid.UUID) -> DeploymentRecord | None:
        """The newest STABLE deployment of an environment, or `None` when there is not one.

        `None` is a real answer and the caller must render it as one: an environment whose only deployment
        was degraded has nothing to roll back to, and offering a rollback button that would restore a
        broken state is worse than offering none.

        The second-newest is NOT what this returns. It returns the newest stable one, which after a
        degraded deployment is the one before it — and after a healthy one is itself. §2.3's rollback
        chooses a target explicitly; this is the default it offers.
        """
        result = await session.execute(
            text(
                "SELECT id, project_id, environment_id, change_set_id, status, healthy, stable, "
                "manifests, manifest_digest, cluster_context, namespace, report, plan_id, delivery, "
                "created_at::text AS created_at, completed_at::text AS completed_at "
                "FROM deployments WHERE environment_id = :environment AND stable "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"environment": environment_id},
        )
        row = result.mappings().first()
        return _record(row) if row is not None else None

    async def read(self, session: AsyncSession, *, deployment_id: uuid.UUID) -> DeploymentRecord:
        result = await session.execute(
            text(
                "SELECT id, project_id, environment_id, change_set_id, status, healthy, stable, "
                "manifests, manifest_digest, cluster_context, namespace, report, plan_id, delivery, "
                "created_at::text AS created_at, completed_at::text AS completed_at "
                "FROM deployments WHERE id = :id"
            ),
            {"id": deployment_id},
        )
        row = result.mappings().first()
        if row is None:
            raise problem("deployment-absent", detail=f"no deployment {deployment_id}")
        return _record(row)


def _record(row: Any) -> DeploymentRecord:
    raw = row["manifests"]
    manifests = tuple(raw) if isinstance(raw, list) else tuple(json.loads(raw or "[]"))
    report = row["report"]
    return DeploymentRecord(
        id=row["id"],
        project_id=row["project_id"],
        environment_id=row["environment_id"],
        change_set_id=row["change_set_id"],
        status=str(row["status"]),
        healthy=row["healthy"],
        stable=bool(row["stable"]),
        manifests=manifests,
        manifest_digest=str(row["manifest_digest"]),
        cluster_context=row["cluster_context"],
        namespace=row["namespace"],
        report=report if isinstance(report, dict) else (json.loads(report) if report else None),
        created_at=row["created_at"],
        completed_at=row["completed_at"],
        plan_id=row["plan_id"],
        delivery=row["delivery"] if isinstance(row["delivery"], dict) else None,
    )
