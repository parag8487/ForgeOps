# SPDX-License-Identifier: Apache-2.0
"""A deployment of infrastructure: worked out first, shown with what it costs, and carried out after somebody's yes.

A container on the user's own computer costs nothing and is replaced by the next one. A database in a cloud account costs
money every hour, and deleting it deletes what is in it. So this kind of deployment has two halves. `start` has the agent
work out what would happen, which changes nothing. `agree` carries out exactly that plan, named by its digest.

Three kinds of plan go on by themselves. One changes nothing at all, and then it is only looked whether everything runs. The
second is a new version of what runs already, that creates nothing, deletes nothing and costs no more, in an environment whose
owner has switched its confirmation off. The third removes what a first deployment had made before it failed for good.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.models import UserRole
from ..auth.principal import Principal
from ..core.errors import problem
from ..governance.chokepoint import IAC_OPERATION, IAC_PLAN_OPERATION, GovernanceChokepoint
from .service import DeploymentRecord, DeploymentService
from .settler import DeploymentSettler

#: What a new version of an application consists of, and what may happen to each of them on the way.
_NEW_VERSION: Final[dict[str, frozenset[str]]] = {
    "aws_ecs_task_definition": frozenset({"create", "update", "replace"}),
    "aws_ecs_service": frozenset({"update"}),
    "aws_ecs_express_gateway_service": frozenset({"update"}),
    "aws_lambda_function": frozenset({"update"}),
    "aws_lambda_alias": frozenset({"update"}),
    "aws_s3_object": frozenset({"create", "update", "replace"}),
}


def only_a_new_version(report: Mapping[str, Any]) -> bool:
    """Whether a plan does nothing but replace the running version, for the same money.

    One without any change may be that as well: the files of a website are sent after it and are not in it."""
    if report.get("destroys"):
        return False
    if not report.get("plan_had_changes"):
        return True
    if any(a.get("action") not in _NEW_VERSION.get(str(a.get("type")), ()) for a in report.get("actions") or []):
        return False
    before, after = report.get("monthly_now"), (report.get("estimate") or {}).get("monthly")
    return before is not None and after is not None and float(after) <= float(before) + 0.01


def in_words(report: Mapping[str, Any], delivery: Mapping[str, Any] | None = None) -> str:
    """What somebody says yes to, for the record of it."""
    counted: dict[str, int] = {}
    for action in report.get("actions") or []:
        counted[str(action.get("action"))] = counted.get(str(action.get("action")), 0) + 1
    said = ", ".join(f"{counted[a]} to {a}" for a in ("create", "update", "replace", "delete") if a in counted)
    if not said and (delivery or {}).get("sites"):
        said = "a new version of the website"
    monthly = (report.get("estimate") or {}).get("monthly")
    return (said or "nothing to create or change") + (f", about ${monthly:.2f} a month" if monthly is not None else "")


def _why_by_itself(record: DeploymentRecord, said: str) -> str:
    if (record.delivery or {}).get("leftover"):
        return f"what a deployment that never worked had made is removed, so that it costs nothing: {said}"
    return f"a new version of what runs already: {said}"


class InfrastructurePlans:
    def __init__(
        self, *, deployments: DeploymentService, settler: DeploymentSettler, chokepoint: Callable[[], Any]
    ) -> None:
        self._deployments = deployments
        self._settler = settler
        # Governance is composed after the hub this answers to, so it is looked up when it is needed.
        self._chokepoint = chokepoint

    def _governance(self) -> GovernanceChokepoint:
        composed = self._chokepoint()
        if composed is None:
            raise problem("dependency-unavailable", detail="governance is not composed yet")
        return composed  # type: ignore[no-any-return]

    async def start(
        self,
        session: AsyncSession,
        *,
        principal: Principal,
        project_id: uuid.UUID,
        environment: Any,
        directory: str,
        delivery: dict[str, Any],
        plan_id: uuid.UUID | None,
    ) -> DeploymentRecord:
        """Record the deployment and have the agent work out what it would do."""
        record = await self._deployments.create(
            session,
            project_id=project_id,
            environment_id=environment.id,
            tenant_id=principal.tenant_id,
            manifests=[directory or "."],
            cluster_context=None,
            namespace=None,
            requested_by=principal.user_id if principal.kind == "user" else None,
            plan_id=plan_id,
            delivery=delivery,
        )
        # The agent keeps one plan for a module in an environment. What waited for a yes until now is gone with this one, also
        # where it waited for somebody else among the approvals.
        await session.execute(
            text(
                "WITH gone AS (UPDATE deployments SET status = 'discarded', completed_at = now() "
                "WHERE environment_id = :environment AND status IN ('planned', 'pending_approval') AND id <> :id "
                "AND manifests = CAST(:manifests AS jsonb) RETURNING change_set_id) UPDATE change_sets c SET status = 'expired' "
                "FROM gone WHERE c.id = gone.change_set_id AND c.status = 'pending_approval'"
            ),
            {"environment": environment.id, "id": record.id, "manifests": json.dumps(list(record.manifests))},
        )

        async def remember(command_id: str) -> None:
            await session.execute(
                text("UPDATE deployments SET status = 'planning', command_id = :command WHERE id = :id"),
                {"command": command_id, "id": record.id},
            )

        try:
            await self._governance().start_read(
                session,
                project_id=project_id,
                principal=principal,
                operation=IAC_PLAN_OPERATION,
                args=await self._args(session, record=record, environment_name=environment.name),
                remember=remember,
            )
        except Exception:
            # Nothing was started, so nothing will ever answer.
            await session.rollback()
            await session.execute(text("DELETE FROM deployments WHERE id = :id"), {"id": record.id})
            await session.commit()
            raise
        return await self._deployments.read(session, deployment_id=record.id)

    async def _args(self, session: AsyncSession, *, record: DeploymentRecord, environment_name: str) -> dict[str, Any]:
        """What the agent needs for the plan, and again for carrying it out. No value and no credential is among it."""
        delivery = dict(record.delivery or {})
        name = (
            await session.execute(text("SELECT name FROM projects WHERE id = :id"), {"id": record.project_id})
        ).scalar_one()
        return {
            "deployment_id": str(record.id),
            "project_id": str(record.project_id),
            # Two projects may have one name, and in the account each needs one of its own. See `naming`.
            "project_name": str(delivery.get("named") or name),
            "environment_name": environment_name,
            **{
                key: delivery[key]
                for key in ("directory", "var_files", "environment", "images", "versions", "sites", "destroy")
                if delivery.get(key)
            },
        }

    async def agree(
        self,
        session: AsyncSession,
        *,
        principal: Principal,
        record: DeploymentRecord,
        environment_name: str,
        plan_digest: str,
        by_itself: bool = False,
    ) -> DeploymentRecord:
        """Carry out the plan that was seen. Whoever says yes is recorded with what they said yes to."""
        report = dict(record.report or {})
        if record.status != "planned" or plan_digest != report.get("plan_digest"):
            raise problem(
                "deployment-conflict",
                detail="This plan is not waiting for a yes any more. Work it out again to see what would happen now.",
            )
        governance, said = self._governance(), in_words(report, record.delivery)
        submission = await governance.transit_host_action(
            session,
            project_id=record.project_id,
            principal=principal,
            operation=IAC_OPERATION,
            target=record.manifests[0],
            args={
                **await self._args(session, record=record, environment_name=environment_name),
                "plan_digest": plan_digest,
            },
            environment_name=environment_name,
            environment_requires_approval=not by_itself,
            auto_approve=by_itself,
            reason=_why_by_itself(record, said) if by_itself and report.get("plan_had_changes") else said,
        )
        await self._deployments.attach_change_set(
            session,
            deployment_id=record.id,
            change_set_id=submission.change_set_id,
            status="applying" if submission.status == "applying" else "pending_approval",
        )
        await session.commit()
        if submission.status == "pending_approval" and not by_itself:
            # The person who asks is the person who has seen it, so nobody is asked twice.
            await governance.approve(
                session, change_set_id=submission.change_set_id, principal=principal, comment=f"Saw the plan: {said}."
            )
        return await self._deployments.read(session, deployment_id=record.id)

    async def refuse(
        self, session: AsyncSession, *, principal: Principal, record: DeploymentRecord, environment_name: str
    ) -> DeploymentRecord:
        """End a plan that was not agreed to. Who said no, and to what, is recorded."""
        gone = await session.execute(
            text(
                "UPDATE deployments SET status = 'discarded', completed_at = now() "
                "WHERE id = :id AND status = 'planned' RETURNING id"
            ),
            {"id": record.id},
        )
        if gone.scalar_one_or_none() is None:
            raise problem("deployment-conflict", detail="This plan is not waiting for an answer any more.")
        said = in_words(record.report or {}, record.delivery)
        await self._governance().plan_turned_down(
            session,
            project_id=record.project_id,
            deployment_id=record.id,
            principal=principal,
            reason=f"Said no to a plan for {environment_name}: {said}.",
        )
        await session.commit()
        return await self._deployments.read(session, deployment_id=record.id)

    async def answered(self, session: AsyncSession, *, command_id: str, status: str, output: Any) -> bool:
        """The agent's answer to `start`. False when the command was no plan of a deployment."""
        deployment_id = (
            await session.execute(
                text("SELECT id FROM deployments WHERE command_id = :command FOR UPDATE"), {"command": command_id}
            )
        ).scalar_one_or_none()
        if deployment_id is None:
            return False
        record = await self._deployments.read(session, deployment_id=deployment_id)
        if record.status != "planning":
            return True  # a command's result may arrive twice
        report = _as_report(output)
        if status != "planned":
            await self._settler.fail(session, deployment_id=record.id, report=report)
            await session.commit()
            return True
        await session.execute(
            text("UPDATE deployments SET status = 'planned', report = CAST(:report AS jsonb) WHERE id = :id"),
            {"id": record.id, "report": json.dumps(report)},
        )
        await session.commit()
        await self._go_on(session, deployment_id=record.id)
        return True

    async def _go_on(self, session: AsyncSession, *, deployment_id: uuid.UUID) -> None:
        """Carry a plan out that needs nobody, or tell somebody that one is waiting."""
        record = await self._deployments.read(session, deployment_id=deployment_id)
        row = (
            await session.execute(
                text(
                    "SELECT e.name, e.requires_approval, u.id AS user_id, u.idp_subject, u.email, p.tenant_id, p.name AS project "
                    "FROM deployments d JOIN environments e ON e.id = d.environment_id JOIN projects p ON p.id = d.project_id "
                    "LEFT JOIN users u ON u.id = d.requested_by WHERE d.id = :id"
                ),
                {"id": deployment_id},
            )
        ).one()
        report, delivery = dict(record.report or {}), record.delivery or {}
        nothing = not report.get("plan_had_changes") and not delivery.get("sites")
        leftover = bool(delivery.get("leftover") and report.get("destroys"))
        if row.user_id is not None and (
            nothing or leftover or (not row.requires_approval and only_a_new_version(report))
        ):
            asked = Principal.for_user(
                user_id=row.user_id,
                subject=row.idp_subject,
                email=row.email,
                role=UserRole.DEVELOPER,
                tenant_id=row.tenant_id,
            )
            await self.agree(
                session,
                principal=asked,
                record=record,
                environment_name=row.name,
                plan_digest=str(report.get("plan_digest")),
                by_itself=True,
            )
            return
        await self._settler.tell_that_it_waits(
            session, record=record, project=row.project, environment=row.name, what=in_words(report, delivery)
        )
        await session.commit()


def _as_report(output: Any) -> dict[str, Any]:
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except json.JSONDecodeError:
            return {"error": output}
    return dict(output) if isinstance(output, Mapping) else {"error": "the agent gave no reason"}
