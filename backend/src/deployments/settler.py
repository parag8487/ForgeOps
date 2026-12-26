# SPDX-License-Identifier: Apache-2.0
"""Settling a deployment when its change set settles, and telling somebody. §2.2, §2.6.

WHY THIS FILE EXISTS. `DeploymentService.complete` had no production caller: only tests invoked it, so a real
deployment stayed `applying` for ever, `healthy` and `stable` were never written, and `rollback_target` could
never find anything to offer. The mechanism was correct and nothing reached it — this repository's most
repeated defect. This is the runtime path.

It satisfies `governance.chokepoint.ChangeSetSettler` structurally, so `governance/` never learns what a
deployment is, and it is composed at the app factory like every other collaborator.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.lessons import Delivered, LessonPort
from .breaker import DeploymentCircuitBreaker
from .service import DeploymentRecord, DeploymentService, failure_reason


@runtime_checkable
class NotificationRaiser(Protocol):
    """How this module tells somebody, without importing the domain that does the telling.

    `notifications` is a banned cross-domain import and the parse-based boundary check enforces that even
    where the linter is exempted -- which it caught when the first version of this file imported
    `NotificationService` directly. A Protocol the service satisfies structurally keeps the boundary and the
    behaviour.
    """

    async def raise_notification(
        self,
        session: Any,
        *,
        project_id: uuid.UUID,
        tenant_id: uuid.UUID | None,
        kind: str,
        values: dict[str, Any],
        resource_kind: str | None = ...,
        resource_id: str | None = ...,
    ) -> Any: ...


def _what_works(report: Mapping[str, Any] | None) -> str:
    report = report or {}
    if report.get("destroys"):
        return "Everything of it was taken down."
    address = report.get("address")
    running = [str(w.get("name")) for w in report.get("workloads") or [] if isinstance(w, Mapping)]
    return (
        f"It answers at {address}." if address else f"Running: {', '.join(running)}." if running else "It was applied."
    )


def _delivered(row: Any, report: Mapping[str, Any] | None) -> Delivered:
    return Delivered(
        deployment_id=row["id"],
        project_id=row["project_id"],
        tenant_id=row["tenant_id"],
        plan_id=row["plan_id"],
        report=dict(report or {}),
    )


#: What AWS answers to an account it has not verified, and the action that is closed to it until then.
_SAID_WHEN_TRIED: Final = {
    "account must be verified before you can add new CloudFront resources": "cloudfront:CreateDistribution",
}


@dataclass(slots=True)
class DeploymentSettler:
    """Completes the deployment a change set carried, then raises a notification about it."""

    deployments: DeploymentService
    notifications: NotificationRaiser
    # 2.2's breaker. A field with a default rather than a constructor argument, so every existing
    # composition of this settler gets one -- a breaker that only counted when somebody remembered to
    # wire it would be a breaker that never opened in production and always opened in tests.
    _breaker: DeploymentCircuitBreaker = field(default_factory=DeploymentCircuitBreaker)
    #: Hears how every deployment ended. Without it nothing is learned, and nothing else changes.
    lessons: LessonPort | None = None

    async def settle(
        self,
        session: AsyncSession,
        *,
        change_set_id: uuid.UUID,
        succeeded: bool,
        report: Mapping[str, Any] | None,
    ) -> None:
        row = await self._row(session, "d.change_set_id = :value", change_set_id)
        if row is None:
            # Not every change set is a deployment — an apply, a clone and a dashboard action all reach
            # here. Check if this is a repository.clone change set and settle its clone_state in project settings.
            cs_row = (
                (
                    await session.execute(
                        text("SELECT project_id, operation FROM change_sets WHERE id = :cs"),
                        {"cs": change_set_id},
                    )
                )
                .mappings()
                .first()
            )
            if cs_row and cs_row.get("operation") == "repository.clone":
                p_id = cs_row["project_id"]
                if succeeded:
                    await session.execute(
                        text("UPDATE projects SET settings = settings - 'clone_state' WHERE id = :id"),
                        {"id": p_id},
                    )
                else:
                    await session.execute(
                        text(
                            "UPDATE projects SET settings = jsonb_set(settings, '{clone_state}', '\"clone_failed\"') "
                            "WHERE id = :id"
                        ),
                        {"id": p_id},
                    )
            return

        if not succeeded:
            await self._did_not_work(session, row, report)
            return
        deployment_id = row["id"]
        environment = str(row["environment"])
        project_name = await self._project_name(session, row["project_id"])

        # HEALTH COMES FROM THE AGENT'S REPORT, and its ABSENCE is not health. A report that does not say
        # whether the workloads converged leaves `healthy` null, which is the state the schema has for
        # "nothing verified it" — inferring true from a successful apply is exactly the conflation
        # `degraded` exists to prevent.
        healthy = None
        detail = "the agent reported no workload health"
        if report is not None:
            if "healthy" in report:
                healthy = bool(report["healthy"])
            elif "plan_had_changes" in report:
                # An infrastructure apply has no workload to watch: OpenTofu's own verdict is the whole answer.
                healthy = bool(report.get("applied"))
                detail = "the infrastructure was applied" if healthy else "the infrastructure could not be applied"
            workloads = report.get("workloads")
            if isinstance(workloads, list) and workloads:
                unready = [
                    str(item.get("name", "?"))
                    for item in workloads
                    if isinstance(item, dict) and item.get("ready") is not True
                ]
                # The agent may know better than its list of parts: all of them run, and the address says nothing.
                healthy = healthy is not False and not unready
                detail = (
                    f"these workloads did not become ready: {', '.join(unready)}"
                    if unready
                    else "every workload became ready"
                    if healthy
                    else str(report.get("error") or "it does not work, although every part of it runs")
                )

        await self.deployments.complete(
            session,
            deployment_id=deployment_id,
            healthy=healthy,
            report=dict(report) if report is not None else None,
            environment=environment,
        )

        # A COMMAND THAT RAN CLOSES THE BREAKER, even when the workloads did not become ready. The
        # breaker is about the cluster REFUSING the manifests, and a `degraded` deployment was accepted
        # -- the manifests are valid and a pod is unhappy, which is a different problem and one that
        # retrying can legitimately fix once a node frees up. Counting it would stop deployments for a
        # condition outside the manifests.
        await self._breaker.record_success(session, project_id=row["project_id"], environment=environment)

        delivered = _delivered(row, report)
        if self.lessons is not None:
            await (self.lessons.it_worked if healthy else self.lessons.it_failed)(session, delivered)

        if healthy:
            await self.notifications.raise_notification(
                session,
                project_id=row["project_id"],
                tenant_id=row["tenant_id"],
                kind="deploy_completed",
                values={"project": project_name, "environment": environment, "detail": _what_works(report)},
                resource_kind="deployment",
                resource_id=str(deployment_id),
            )
            return

        await self._notify_failure(
            session,
            project_id=row["project_id"],
            tenant_id=row["tenant_id"],
            project_name=project_name,
            environment=environment,
            deployment_id=deployment_id,
            detail=detail,
        )

    async def _row(self, session: AsyncSession, where: str, value: Any) -> Any:
        result = await session.execute(
            text(
                "SELECT d.id, d.project_id, d.tenant_id, d.manifests, d.plan_id, e.name AS environment "  # noqa: S608
                f"FROM deployments d JOIN environments e ON e.id = d.environment_id WHERE {where}"
            ),
            {"value": value},
        )
        return result.mappings().first()

    async def fail(self, session: AsyncSession, *, deployment_id: uuid.UUID, report: Mapping[str, Any] | None) -> None:
        """A deployment that ended before anything was carried out: its plan could not be worked out."""
        await self._did_not_work(session, await self._row(session, "d.id = :value", deployment_id), report)

    async def stopped_working(
        self, session: AsyncSession, *, record: DeploymentRecord, report: Mapping[str, Any]
    ) -> None:
        """Something that worked when it was deployed does not any more. Nobody was looking, so somebody is told."""
        row = await self._row(session, "d.id = :value", record.id)
        environment = str(row["environment"])
        await self.deployments.stopped_working(
            session, deployment_id=record.id, environment=environment, report=dict(report)
        )
        await self._notify_failure(
            session,
            project_id=record.project_id,
            tenant_id=row["tenant_id"],
            project_name=await self._project_name(session, record.project_id),
            environment=environment,
            deployment_id=record.id,
            detail=f"It worked, and stopped. {failure_reason(report)}",
        )

    async def works_again(self, session: AsyncSession, *, record: DeploymentRecord) -> None:
        """What had stopped works again, whoever or whatever put it right."""
        row = await self._row(session, "d.id = :value", record.id)
        await self.deployments.works_again(session, deployment_id=record.id)
        await self.notifications.raise_notification(
            session,
            project_id=record.project_id,
            tenant_id=row["tenant_id"],
            kind="deploy_completed",
            values={
                "project": await self._project_name(session, record.project_id),
                "environment": str(row["environment"]),
                "detail": "It works again.",
            },
            resource_kind="deployment",
            resource_id=str(record.id),
        )

    async def _did_not_work(self, session: AsyncSession, row: Any, report: Mapping[str, Any] | None) -> None:
        environment, reason = str(row["environment"]), failure_reason(report)
        await self._remember_refusal(session, row["id"], str((report or {}).get("error") or ""))
        if self.lessons is not None:
            await self.lessons.it_failed(session, _delivered(row, report))
        await self.deployments.fail(
            session,
            deployment_id=row["id"],
            reason=reason,
            environment=environment,
            report=dict(report) if report is not None else None,
        )
        await self._notify_failure(
            session,
            project_id=row["project_id"],
            tenant_id=row["tenant_id"],
            project_name=await self._project_name(session, row["project_id"]),
            environment=environment,
            deployment_id=row["id"],
            detail=reason,
        )
        # The breaker counts this and nothing else: the agent ran the command and it failed, which it will do again until
        # somebody changes a file. A policy deny, a held approval and an agent that says nothing never come here.
        await self._breaker.record_validation_failure(
            session, project_id=row["project_id"], environment=environment, reason=reason
        )

    async def _remember_refusal(self, session: AsyncSession, deployment_id: uuid.UUID, error: str) -> None:
        """Keep with the AWS account what AWS says only when it is tried. "Look again" at the account forgets it."""
        for said, action in _SAID_WHEN_TRIED.items():
            if said in error:
                await session.execute(
                    text(
                        "UPDATE cloud_accounts a SET seen = jsonb_set(coalesce(a.seen, '{}'::jsonb), '{may_not}', "
                        "coalesce(a.seen -> 'may_not', '[]'::jsonb) || to_jsonb(CAST(:action AS text))) "
                        "FROM deployments d JOIN environments e ON e.id = d.environment_id "
                        "WHERE d.id = :id AND a.id = e.cloud_account_id "
                        "AND NOT coalesce(a.seen -> 'may_not', '[]'::jsonb) ? :action"
                    ),
                    {"id": deployment_id, "action": action},
                )

    async def tell_that_it_waits(
        self, session: AsyncSession, *, record: DeploymentRecord, project: str, environment: str, what: str
    ) -> None:
        """Nobody may be looking at the page. A plan that nobody says yes to is a deployment that never happens."""
        row = await self._row(session, "d.id = :value", record.id)
        await self.notifications.raise_notification(
            session,
            project_id=record.project_id,
            tenant_id=row["tenant_id"],
            kind="approval_required",
            values={
                "project": project,
                "detail": f"The deployment to {environment} is worked out: {what}. Look at it and say yes.",
            },
            resource_kind="deployment",
            resource_id=str(record.id),
        )

    async def _notify_failure(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        tenant_id: uuid.UUID | None,
        project_name: str,
        environment: str,
        deployment_id: uuid.UUID,
        detail: str,
    ) -> None:
        await self.notifications.raise_notification(
            session,
            project_id=project_id,
            tenant_id=tenant_id,
            kind="deploy_failed",
            values={"project": project_name, "environment": environment, "detail": detail},
            resource_kind="deployment",
            resource_id=str(deployment_id),
        )

    async def _project_name(self, session: AsyncSession, project_id: uuid.UUID) -> str:
        name = (
            await session.execute(text("SELECT name FROM projects WHERE id = :id"), {"id": project_id})
        ).scalar_one_or_none()
        # The id rather than a placeholder when the row is gone: a template that required a name and got
        # "unknown" would send a message naming nothing an operator can look up.
        return str(name) if name else str(project_id)
