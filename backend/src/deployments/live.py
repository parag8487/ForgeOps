# SPDX-License-Identifier: Apache-2.0
"""What was deployed, as it is now, and what can be done with it: look, read its log, start it again, pause it, go back to an
earlier version, take it down.

The same few addresses serve a container on the user's computer, a cluster and an AWS account. What differs is which of the
agent's operations answers, and that is decided here by how the deployment was delivered.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal, visible_project
from ..auth.principal import Principal
from ..core.db import get_session
from ..core.deployed import GONE, LEFT_SOMETHING, in_aws
from ..core.errors import ProblemException, problem
from ..core.places import place_of
from ..core.running_port import Running
from ..governance.chokepoint import (
    AWS_ACTION_OPERATION,
    AWS_OBSERVE_OPERATION,
    DOCKER_CONTAINER_OPERATION,
    DOCKER_INVENTORY_OPERATION,
    DOCKER_LOGS_OPERATION,
    KUBERNETES_INVENTORY_OPERATION,
    KUBERNETES_POD_DETAIL_OPERATION,
    KUBERNETES_WORKLOAD_OPERATION,
    GovernanceChokepoint,
)
from . import hosting
from .infrastructure import InfrastructurePlans
from .permission import published
from .routes import _as_json, _started, deliver, own_deployment
from .service import DeploymentRecord, DeploymentService

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/deployments/{deployment_id}",
    tags=["deployments"],
    dependencies=[Depends(require_principal), Depends(visible_project)],
)
#: Every project at once, for the page that shows what runs anywhere.
overview_router = APIRouter(
    prefix="/api/v1/deployments", tags=["deployments"], dependencies=[Depends(require_principal)]
)

Caller = Annotated[Principal, Depends(require_principal)]
Database = Annotated[AsyncSession, Depends(get_session)]
Own = Annotated[DeploymentRecord, Depends(own_deployment)]


class Agreement(BaseModel):
    """The plan somebody has seen, by its digest. Another one is refused, however alike it is."""

    plan_digest: str = Field(min_length=64, max_length=64)


class Wanted(BaseModel):
    action: Literal["restart", "pause", "resume"]
    #: One part of it, by its name. Without one it is all of them.
    part: str | None = Field(default=None, max_length=253)


class TakeDown(BaseModel):
    #: The environment's name, typed by whoever wants this. It is the one thing here that cannot be undone.
    confirm: str = Field(max_length=64)
    #: What a first deployment left behind when it failed. It goes without another question, because it never worked and
    #: nobody can have stored anything in it.
    leftover: bool = False


def _governance(request: Request) -> GovernanceChokepoint:
    return request.app.state.governance_chokepoint  # type: ignore[no-any-return]


async def _environment(request: Request, session: AsyncSession, record: DeploymentRecord) -> Any:
    for one in await request.app.state.environment_service.list_for_project(session, project_id=record.project_id):
        if one.id == record.environment_id:
            return one
    raise problem("environment-absent", detail="The environment of this deployment is not there any more.")


def _kind(record: DeploymentRecord) -> str:
    delivery = record.delivery or {}
    if delivery.get("cloud") == "aws":
        return "aws"
    return str((record.report or {}).get("kind") or delivery.get("kind") or "kubernetes")


def _in_aws(record: DeploymentRecord, environment: Any) -> dict[str, Any]:
    return {
        "project_id": str(record.project_id),
        "environment_name": environment.name,
        "directory": record.manifests[0],
    }


def _workloads(record: DeploymentRecord) -> list[dict[str, Any]]:
    return [dict(one) for one in (record.report or {}).get("workloads") or []]


# ── the plan and its yes ──────────────────────────────────────────────────────


@router.post("/apply", status_code=202, summary="Say yes to a plan that was worked out")
async def agree(body: Agreement, record: Own, request: Request, principal: Caller, session: Database) -> dict[str, Any]:
    """Carry out exactly the plan that was shown, with what it creates, deletes and costs."""
    environment = await _environment(request, session, record)
    plans: InfrastructurePlans = request.app.state.infrastructure_plans
    return _as_json(
        await plans.agree(
            session,
            principal=principal,
            record=record,
            environment_name=environment.name,
            plan_digest=body.plan_digest,
        )
    )


@router.post("/turn-down", summary="Say no to a plan that was worked out")
async def refuse(record: Own, request: Request, principal: Caller, session: Database) -> dict[str, Any]:
    """Nothing of the plan is carried out. It can be worked out again at any time."""
    environment = await _environment(request, session, record)
    plans: InfrastructurePlans = request.app.state.infrastructure_plans
    return _as_json(await plans.refuse(session, principal=principal, record=record, environment_name=environment.name))


# ── how it is doing ───────────────────────────────────────────────────────────


@router.get("/now", summary="How a deployment is doing now")
async def now(
    record: Own,
    request: Request,
    principal: Caller,
    session: Database,
    busy: Annotated[bool, Query(description="Also how busy each part was in the last two weeks.")] = False,
    costs: Annotated[bool, Query(description="Also what it really cost. AWS charges a cent for each look.")] = False,
) -> dict[str, Any]:
    environment = await _environment(request, session, record)
    if _kind(record) == "vercel":
        return await hosting.look(session, record, user_id=principal.user_id, app_state=request.app.state)
    return await look(
        _governance(request), session, principal, record=record, environment=environment, busy=busy, costs=costs
    )


async def look(
    governance: GovernanceChokepoint,
    session: AsyncSession,
    principal: Principal,
    *,
    record: DeploymentRecord,
    environment: Any,
    busy: bool = False,
    costs: bool = False,
) -> dict[str, Any]:
    """What the agent sees of a deployment at this moment."""
    kind = _kind(record)
    if kind == "aws":
        seen = await governance.read_inventory(
            session,
            project_id=record.project_id,
            principal=principal,
            operation=AWS_OBSERVE_OPERATION,
            args={**_in_aws(record, environment), "load": busy, "costs": costs},
            timeout_seconds=90.0,
        )
        return {"kind": kind, **seen}
    if kind in {"docker", "compose"}:
        found = await governance.read_inventory(
            session, project_id=record.project_id, principal=principal, operation=DOCKER_INVENTORY_OPERATION, args={}
        )
        there = [c for c in found.get("containers") or [] if _is_one_of(c, record)]
        return {
            "kind": kind,
            "parts": [_container(c) for c in there],
            "paused": bool(there) and all(_was_stopped(c) for c in there),
            "address": (record.report or {}).get("address"),
            "observed_at": found.get("observed_at"),
        }
    if kind not in {"kubernetes", "helm"}:
        # Nobody can look at a module for another cloud yet. Here is how it was when it was deployed.
        return {
            "kind": kind,
            "parts": [
                {"name": w.get("name"), "type": w.get("kind"), "state": w.get("detail"), "healthy": w.get("ready")}
                for w in _workloads(record)
            ],
            "address": (record.report or {}).get("address"),
            "observed_at": record.completed_at,
        }
    found = await governance.read_inventory(
        session,
        project_id=record.project_id,
        principal=principal,
        operation=KUBERNETES_INVENTORY_OPERATION,
        args=_in_cluster(record),
    )
    wanted = {(str(w.get("kind")).lower(), w.get("name")) for w in _workloads(record)}
    seen = [w for w in found.get("workloads") or [] if (str(w.get("kind")).lower(), w.get("name")) in wanted]
    return {
        "kind": kind,
        "parts": [_workload(w, found.get("pods") or []) for w in seen],
        "paused": bool(seen) and all(w.get("desired_replicas") == 0 for w in seen),
        "address": (record.report or {}).get("address"),
        "observed_at": found.get("observed_at"),
    }


def _in_cluster(record: DeploymentRecord) -> dict[str, Any]:
    context = {"context": record.cluster_context} if record.cluster_context else {}
    return {"namespace": record.namespace or "default", **context}


class RunningDeployments:
    """A deployment as the engineer has to see it before saying what should be different (`core.running_port`)."""

    def __init__(self, *, deployments: DeploymentService, environments: Any, chokepoint: Callable[[], Any]) -> None:
        self._deployments = deployments
        self._environments = environments
        self._chokepoint = chokepoint

    async def facts(
        self,
        session: AsyncSession,
        *,
        principal: Principal,
        project_id: uuid.UUID,
        deployment_id: uuid.UUID,
        bill: bool,
    ) -> Running:
        record = await self._deployments.read(session, deployment_id=deployment_id)
        if record.project_id != project_id:
            raise problem("deployment-absent", detail=f"no deployment {deployment_id}")
        known = await self._environments.list_for_project(session, project_id=project_id)
        environment = next((one for one in known if one.id == record.environment_id), None)
        now, unseen = {}, ""
        try:
            now = await look(
                self._chokepoint(), session, principal, record=record, environment=environment, busy=True, costs=bill
            )
        except ProblemException as refused:
            unseen = refused.problem.detail or refused.problem.title
        return Running(
            plan_id=record.plan_id,
            environment=environment.name if environment is not None else "",
            kind=_kind(record),
            title=str((record.delivery or {}).get("title") or "The deployment"),
            status=record.status,
            since=str(record.completed_at or record.created_at),
            files=record.manifests,
            report=dict(record.report or {}),
            now=now,
            unseen=unseen,
        )


#: How Docker words the end of a container that did its work (0) or that was told to stop (137 and 143).
_ON_PURPOSE: Final = re.compile(r"Exited \((?:0|137|143)\)")


def _is_one_of(container: dict[str, Any], record: DeploymentRecord, part: str | None = None) -> bool:
    """A container by its own name, or by the service it is in the deployment's stack: a report names it after that."""
    names = {part} if part else {str(w.get("name")) for w in _workloads(record)}
    stack = (record.report or {}).get("stack")
    if stack:
        return container.get("compose_project") == stack and str(container.get("compose_service")) in names
    return str(container.get("name")) in names


def _was_stopped(container: Mapping[str, Any]) -> bool:
    """Somebody stopped it, or it did its work and ended. One that crashes says so with another code."""
    return container.get("state") in {"paused", "created"} or (
        container.get("state") == "exited" and _ON_PURPOSE.match(str(container.get("status"))) is not None
    )


def _workload(workload: Mapping[str, Any], pods: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    ready, desired, name = workload.get("ready_replicas"), workload.get("desired_replicas"), str(workload.get("name"))
    own = (
        p for p in pods if str(p.get("name")).startswith(f"{name}-") and p.get("namespace") == workload.get("namespace")
    )
    known = ready is not None and desired is not None
    return {
        "name": name,
        "type": str(workload.get("kind")).lower(),
        "state": f"{ready} of {desired} ready" if known else "nobody knows how many are ready",
        "healthy": ready >= desired if known else None,
        "detail": ", ".join(sorted({str(p["reason"]) for p in own if p.get("reason")})),
    }


def _container(container: dict[str, Any]) -> dict[str, Any]:
    running, health = container.get("state") == "running", container.get("health") or ""
    return {
        "name": container.get("compose_service") or container.get("name"),
        "address": container.get("name"),
        "type": "container",
        "state": str(container.get("status") or container.get("state")),
        "healthy": None
        if (running and health == "starting") or _was_stopped(container)
        else running and health != "unhealthy",
        "figures": {k: container[k] for k in ("cpu_percent", "memory_bytes") if container.get(k) is not None},
    }


@router.get("/log", summary="What a part has written lately")
async def log(
    record: Own,
    request: Request,
    principal: Caller,
    session: Database,
    part: Annotated[str, Query(max_length=400)],
) -> dict[str, Any]:
    """`part` is what `now` calls it: the address of a resource in AWS, and a container's or a workload's name elsewhere."""
    environment, kind = await _environment(request, session, record), _kind(record)
    if kind == "aws":
        operation, args = AWS_OBSERVE_OPERATION, {**_in_aws(record, environment), "logs_of": part}
    elif kind in {"docker", "compose"}:
        operation, args = DOCKER_LOGS_OPERATION, {"container": part, "tail_lines": 400}
    else:
        operation = KUBERNETES_POD_DETAIL_OPERATION
        args = {
            "pod": part,
            "namespace": record.namespace or "default",
            "context": record.cluster_context or "",
            "tail_lines": 400,
        }
    answer = await _governance(request).read_inventory(
        session, project_id=record.project_id, principal=principal, operation=operation, args=args
    )
    return {"part": part, "log": answer.get("log") or "\n".join(answer.get("lines") or [])}


# ── what can be done with it ──────────────────────────────────────────────────


@router.post("/actions", status_code=202, summary="Restart, pause or resume a deployment")
async def act(body: Wanted, record: Own, request: Request, principal: Caller, session: Database) -> dict[str, Any]:
    """Pausing stops what is paid for by the hour, and keeps everything that is stored."""
    environment, kind = await _environment(request, session, record), _kind(record)
    if kind == "aws":
        targets: list[tuple[str, str, dict[str, Any]]] = [
            (AWS_ACTION_OPERATION, record.manifests[0], {**_in_aws(record, environment), "action": body.action})
        ]
    elif kind in {"docker", "compose"}:
        verb = {"restart": "restart", "pause": "stop", "resume": "start"}[body.action]
        found = await _governance(request).read_inventory(
            session, project_id=record.project_id, principal=principal, operation=DOCKER_INVENTORY_OPERATION, args={}
        )
        targets = [
            (DOCKER_CONTAINER_OPERATION, str(c["name"]), {"action": verb, "container": str(c["name"])})
            for c in found.get("containers") or []
            if _is_one_of(c, record, body.part)
        ]
    else:
        copies = await _copies(_governance(request), session, principal, record) if body.action != "restart" else {}
        targets = [
            (
                KUBERNETES_WORKLOAD_OPERATION,
                f"{w.get('kind')}/{w.get('name')}",
                {
                    "action": "restart" if body.action == "restart" else "scale",
                    "kind": w.get("kind"),
                    "name": w.get("name"),
                    "namespace": record.namespace or "default",
                    **_scaled(body.action, copies.get(str(w.get("name")), 1)),
                    **({"context": record.cluster_context} if record.cluster_context else {}),
                },
            )
            for w in _workloads(record)
            if w.get("kind") in {"deployment", "statefulset"} and body.part in (None, w.get("name"))
        ]
    if not targets:
        raise problem(
            "deployment-invalid", detail="Nothing of this deployment is there any more, so nothing can be done with it."
        )
    asked = []
    for operation, target, args in targets:
        submission = await _governance(request).transit_host_action(
            session,
            project_id=record.project_id,
            principal=principal,
            operation=operation,
            target=target,
            args={**args, "deployment_id": str(record.id)},
            environment_name=environment.name,
            environment_requires_approval=environment.requires_approval,
            auto_approve=True,
            reason=f"{body.action} asked for on the deployment's page",
        )
        asked += [{"change_set_id": str(submission.change_set_id), "status": submission.status, "target": target}]
    return {"action": body.action, "asked": asked}


def _scaled(action: str, copies: int) -> dict[str, int]:
    """`was` is for the change's own record: it is what a later resume reads."""
    return {"pause": {"replicas": 0, "was": copies}, "resume": {"replicas": copies}}.get(action, {})


async def _copies(
    governance: GovernanceChokepoint, session: AsyncSession, principal: Principal, record: DeploymentRecord
) -> dict[str, int]:
    """How many copies each workload has now, or had before it was paused."""
    rows = await session.execute(
        text(
            "SELECT DISTINCT ON (operation_args ->> 'name') operation_args ->> 'name', (operation_args ->> 'was')::int "
            "FROM change_sets WHERE project_id = :p AND operation_args ->> 'deployment_id' = :id "
            "AND operation_args ->> 'was' IS NOT NULL ORDER BY operation_args ->> 'name', created_at DESC"
        ),
        {"p": record.project_id, "id": str(record.id)},
    )
    copies = {str(name): int(was) for name, was in rows if was}
    seen = await governance.read_inventory(
        session,
        project_id=record.project_id,
        principal=principal,
        operation=KUBERNETES_INVENTORY_OPERATION,
        args=_in_cluster(record),
    )
    return copies | {
        str(w.get("name")): int(w["desired_replicas"]) for w in seen.get("workloads") or [] if w.get("desired_replicas")
    }


@router.post("/go-back", status_code=202, summary="Run the version of an earlier deployment again")
async def go_back(record: Own, request: Request, principal: Caller, session: Database) -> dict[str, Any]:
    """The images that deployment ran are started again with its settings. Nothing is built, so today's code plays no part."""
    environment = await _environment(request, session, record)
    images = (record.report or {}).get("images") or {}
    if not record.stable:
        raise problem("deployment-invalid", detail="That deployment did not work, so there is nothing to go back to.")
    if not images or not record.delivery:
        raise problem(
            "deployment-invalid", detail="That deployment built nothing itself, so there is no earlier version of it."
        )
    return await deliver(
        request,
        session,
        principal,
        project_id=record.project_id,
        environment=environment,
        delivery={**record.delivery, "versions": images, "went_back_to": str(record.id)},
        files=list(record.manifests),
        plan_id=record.plan_id,
        cluster_context=record.cluster_context,
        namespace=record.namespace,
        reason=f"back to the version of {str(record.created_at)[:16]}",
        auto_approve=True,
    )


async def _ever_worked(session: AsyncSession, record: DeploymentRecord) -> bool:
    """Whether a deployment to this place has run since it was last taken down. Then there may be data in it."""
    return bool(
        await session.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM deployments d WHERE d.environment_id = :e AND d.manifests ->> 0 = :m AND d.stable "
                "AND d.delivery ->> 'kind' IS NOT DISTINCT FROM CAST(:k AS text) "
                f"AND NOT coalesce((d.delivery ->> 'destroy')::boolean, false) AND NOT {GONE})"
            ),
            {"e": record.environment_id, "m": record.manifests[0], "k": (record.delivery or {}).get("kind")},
        )
    )


@router.post("/take-down", status_code=202, summary="Remove everything a deployment has made")
async def take_down(
    body: TakeDown, record: Own, request: Request, principal: Caller, session: Database
) -> dict[str, Any]:
    """In a cloud this is worked out first as well, and shown before anything is deleted. Elsewhere what is stored stays."""
    environment = await _environment(request, session, record)
    if body.confirm.strip() != environment.name:
        raise problem("deployment-invalid", detail=f"Type {environment.name} to take it down.")
    if _kind(record) == "vercel":
        return await _off_vercel(request, session, principal, record=record, environment=environment)
    if body.leftover and await _ever_worked(session, record):
        raise problem(
            "deployment-invalid",
            detail=f"Something has worked in {environment.name} before, so it is only taken down when somebody has seen what goes.",
        )
    delivery = {
        k: v for k, v in (record.delivery or {"kind": _kind(record)}).items() if k not in {"versions", "went_back_to"}
    }
    return await deliver(
        request,
        session,
        principal,
        project_id=record.project_id,
        environment=environment,
        delivery={
            **delivery,
            "destroy": True,
            "title": f"Remove it from {place.name if (place := place_of(_kind(record))) else environment.name}",
            **({"leftover": True} if body.leftover else {}),
        },
        files=list(record.manifests),
        plan_id=record.plan_id,
        cluster_context=record.cluster_context,
        namespace=record.namespace,
        reason=f"take down {environment.name}",
        auto_approve=True,
    )


async def _off_vercel(
    request: Request, session: AsyncSession, principal: Principal, *, record: DeploymentRecord, environment: Any
) -> dict[str, Any]:
    """The server does this itself, as it does the delivery, so the rules are asked here and no agent is needed."""
    agreed = (
        await session.execute(
            text(
                "SELECT id FROM change_sets WHERE project_id = :p AND operation = 'vercel.remove' AND status = 'approved' "
                "AND operation_args ->> 'target' = :site ORDER BY created_at DESC LIMIT 1"
            ),
            {"p": record.project_id, "site": record.manifests[0]},
        )
    ).scalar_one_or_none()
    if (
        agreed is None
        and (
            await _governance(request).permit(
                session,
                project_id=record.project_id,
                principal=principal,
                operation="vercel.remove",
                target=record.manifests[0],
                environment_name=environment.name,
            )
        ).change_set_id
        is not None
    ):
        raise problem(
            "deployment-invalid",
            detail="A rule of your organisation wants somebody to look at this first. It waits among the approvals. Take it down "
            "again once it is approved.",
        )
    told = await hosting.take_down(session, record, user_id=principal.user_id, app_state=request.app.state)
    await published(session, agreed)
    row = await hosting.record_removal(
        session, record, user_id=principal.user_id, told=told, environment=environment.name
    )
    done: DeploymentRecord = await request.app.state.deployment_service.read(session, deployment_id=row)
    return {**_started(done, environment), "told": told}


@router.post("/forget", status_code=204, summary="Leave something that does not run out of the list")
async def forget(record: Own, session: Database) -> None:
    """For what was taken down, never worked, or was removed by hand. Its history and the audit trail stay."""
    if (record.delivery or {}).get("cloud") == "aws":
        running = await in_aws(session, project_id=record.project_id, environment_id=record.environment_id)
        if running:
            raise problem(
                "deployment-invalid",
                detail=f"{running[0]} still has something in AWS that costs money. Take it down first, or nobody can find it.",
            )
    await session.execute(
        text(
            "UPDATE deployments SET delivery = coalesce(delivery, '{}'::jsonb) || '{\"forgotten\": true}'::jsonb "
            "WHERE environment_id = :e AND delivery ->> 'kind' IS NOT DISTINCT FROM CAST(:k AS text) "
            "AND manifests ->> 0 = :m AND status NOT IN ('planning', 'planned', 'applying', 'pending_approval')"
        ),
        {"e": record.environment_id, "k": (record.delivery or {}).get("kind"), "m": record.manifests[0]},
    )


@router.get("/events", summary="Everything that was done with a deployment")
async def events(record: Own, session: Database) -> dict[str, Any]:
    """Who asked for it, who said yes and to what, and every restart or pause since."""
    rows = await session.execute(
        text(
            "SELECT c.id, c.operation, c.operation_args ->> 'action' AS action, c.status, c.result ->> 'error' AS error, "
            "c.created_at::text AS created_at, c.applied_at::text AS applied_at, u.name AS by_name, u.email AS by_email, "
            "(SELECT a.comment FROM approvals a WHERE a.change_set_id = c.id AND a.status = 'approved' LIMIT 1) AS said "
            "FROM change_sets c LEFT JOIN users u ON u.id = c.created_by "
            "WHERE c.project_id = :project AND (c.id = :change_set OR c.operation_args ->> 'deployment_id' = :id) "
            "ORDER BY c.created_at"
        ),
        {"project": record.project_id, "change_set": record.change_set_id, "id": str(record.id)},
    )
    return {
        "events": [
            {
                "id": str(row.id),
                "what": row.action or ("taken down" if (record.delivery or {}).get("destroy") else "deployed"),
                "status": row.status,
                "error": row.error,
                "by": row.by_name or row.by_email,
                "said": row.said,
                "at": row.created_at,
                "ended_at": row.applied_at,
            }
            for row in rows
        ]
    }


# ── everything that runs anywhere ─────────────────────────────────────────────


@overview_router.get("", summary="What runs in every environment of every project")
async def overview(principal: Caller, session: Database) -> dict[str, Any]:
    """For each thing an environment runs: the deployment it is from, and the newest one if that is another. With the
    automatic runs that are on their way, so that a page opened in the middle of one can show it."""
    rows = await session.execute(
        text(
            "WITH ranked AS (SELECT d.*, count(*) OVER place AS total, "  # noqa: S608
            "row_number() OVER (place ORDER BY d.created_at DESC) AS age, "
            f"{LEFT_SOMETHING} AS left_something, "
            f"row_number() OVER (PARTITION BY d.environment_id, d.delivery ->> 'kind', d.manifests ->> 0, {LEFT_SOMETHING} "
            "ORDER BY d.created_at DESC) AS age_among_those, "
            "max(d.created_at) FILTER (WHERE d.status = 'applied' AND (d.delivery ->> 'destroy')::boolean) OVER place AS gone_at "
            "FROM deployments d WHERE d.status <> 'discarded' AND d.delivery ->> 'forgotten' IS NULL "
            "WINDOW place AS (PARTITION BY d.environment_id, d.delivery ->> 'kind', d.manifests ->> 0)) "
            "SELECT r.id, r.project_id, p.name AS project, r.environment_id, e.name AS environment, e.kind AS environment_kind, "
            "r.status, r.healthy, r.delivery, r.report, r.manifests ->> 0 AS what, r.total, r.age, "
            "r.created_at::text AS created_at, r.completed_at::text AS completed_at, "
            "r.left_something AND r.age_among_those = 1 AND (r.gone_at IS NULL OR r.created_at > r.gone_at) AS runs, "
            "a.name AS account, coalesce(e.cloud_region, a.region) AS region "
            "FROM ranked r JOIN projects p ON p.id = r.project_id JOIN environments e ON e.id = r.environment_id "
            "LEFT JOIN cloud_accounts a ON a.id = e.cloud_account_id AND r.delivery ->> 'cloud' = 'aws' "
            "WHERE p.tenant_id IS NOT DISTINCT FROM CAST(:tenant AS uuid) "
            "AND (r.age = 1 OR (r.left_something AND r.age_among_those = 1)) ORDER BY r.created_at DESC"
        ),
        {"tenant": principal.tenant_id},
    )
    places: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        report, delivery = row.report or {}, row.delivery or {}
        entry = places.setdefault(
            (str(row.environment_id), str(delivery.get("kind")), str(row.what)),
            {
                "key": f"{row.environment_id} {delivery.get('kind')} {row.what}",
                "project_id": str(row.project_id),
                "project": row.project,
                "environment_id": str(row.environment_id),
                "environment": row.environment,
                "environment_kind": row.environment_kind,
                "account": row.account,
                "region": row.region,
                "deployments": int(row.total),
                "running": None,
                "newest": None,
            },
        )
        one = {
            "id": str(row.id),
            "status": row.status,
            "healthy": row.healthy,
            "kind": "aws" if delivery.get("cloud") == "aws" else delivery.get("kind") or report.get("kind"),
            "title": delivery.get("title"),
            "address": report.get("address"),
            "monthly": (report.get("estimate") or {}).get("monthly"),
            "error": report.get("error"),
            "created_at": row.created_at,
            "completed_at": row.completed_at,
        }
        if row.age == 1:
            entry["newest"] = one
        if row.runs:
            entry["running"] = one
    runs = await session.execute(
        text(
            "SELECT r.id::text AS id, r.project_id::text AS project_id, p.name AS project, r.status "
            "FROM autonomous_deployments r JOIN projects p ON p.id = r.project_id "
            "WHERE p.tenant_id IS NOT DISTINCT FROM CAST(:tenant AS uuid) "
            # One that nobody ever started stays pending for good. It is on its way only while it is new.
            "AND (r.status IN ('running', 'cancelling') "
            "OR (r.status = 'pending' AND r.created_at > now() - interval '10 minutes')) ORDER BY r.created_at DESC"
        ),
        {"tenant": principal.tenant_id},
    )
    return {"places": list(places.values()), "runs": [dict(row) for row in runs.mappings()]}
