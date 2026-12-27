# SPDX-License-Identifier: Apache-2.0
"""The deployment HTTP surface. §2.2.

THE ONE ROUTE THAT MUTATES GOES THROUGH THE CHOKEPOINT, and this module's shape is chosen to make that
unavoidable rather than merely intended. `POST .../deployments` never touches an agent: it writes the
record, asks `GovernanceChokepoint.deploy_manifests` for a decision, and reports what came back. There is
no branch here that sends a command, and §2.2.1's gate asserts mechanically that there could not be.

WHAT THE ROUTE DOES THAT THE TRANSIT CANNOT. It reads the ENVIRONMENT — its approval requirement and its
cluster context — and hands them to the transit. The transit lives in `governance/` and TID251 forbids it
importing `environments/`, so the composition happens here, at the edge, where both are already in scope.
That is also why the approval requirement travels as a boolean argument rather than as a lookup inside the
transit: the transit's job is to enforce it, not to discover it.

THE ORDER IS ROW, THEN TRANSIT, THEN LINK. A deployment blocked at the gate still leaves a record saying
so, because the row is written before the decision is asked for. The alternative — writing it only on
success — is how "nothing happened and nothing says why" gets built.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal, visible_project
from ..auth.principal import Principal
from ..core.db import get_session
from ..core.errors import problem
from ..core.plan_contract import DeliveryStep, missing_files
from ..core.plan_store import PlanState, load_plan
from ..environments.service import EnvironmentService
from .breaker import CircuitOpenError, DeploymentCircuitBreaker
from .infrastructure import InfrastructurePlans
from .naming import outside_name, slug
from .preflight import refuse_the_impossible
from .service import DeploymentRecord, DeploymentService

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/deployments",
    tags=["deployments"],
    dependencies=[Depends(require_principal), Depends(visible_project)],
)


class DeploymentRequest(BaseModel):
    """What an operator asks for."""

    environment_id: uuid.UUID
    #: Workspace-relative manifest paths, applied in the order given. If empty or omitted,
    #: manifests are auto-detected from the project's indexed file tree.
    manifests: list[str] = Field(default_factory=list)
    #: Overrides the environment's recorded context. Absent means the environment's, then the operator's
    #: current one — resolved by the agent and reported back, so "which cluster" is never a guess.
    cluster_context: str | None = None
    namespace: str | None = None
    #: Per-workload health wait. The agent clamps it; naming it here lets a slow image pull be allowed
    #: for without changing a default that suits everything else.
    health_timeout_seconds: int = Field(default=0, ge=0, le=600)
    reason: str = Field(default="", max_length=500)
    #: Whoever asks has read what happens and confirms it by asking, so no second question follows. It does not answer for
    #: an environment that asks for a confirmation, nor for a step that costs money.
    auto_approve: bool = Field(default=False)
    #: Deliver one step of a plan. The files, the ports and the way of delivering them all come from the plan, and are
    #: the same whether the user pressed the button or the automatic worker did.
    plan_id: uuid.UUID | None = None
    step: int = Field(default=0, ge=0, le=32)


async def _detect_k8s_manifests(session: AsyncSession, *, project_id: uuid.UUID) -> list[str]:
    """Auto-detect Kubernetes or Docker Compose manifest paths in the project's indexed file tree."""
    res = await session.execute(
        text("SELECT path FROM file_tree WHERE project_id = :project_id ORDER BY path"),
        {"project_id": project_id},
    )
    paths = [row[0] for row in res.fetchall()]
    yaml_exts = (".yaml", ".yml")
    compose_manifests: list[str] = []
    dockerfile_manifests: list[str] = []
    k8s_dirs = ("k8s/", "kubernetes/", "manifests/", "deploy/")
    manifests: list[str] = []

    for p in paths:
        norm = p.replace("\\", "/").strip()
        low = norm.lower()
        if any(ignored in low for ignored in [".github/", ".gitlab/", ".circleci/"]):
            continue
        base = low.split("/")[-1]
        if base in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
            compose_manifests.append(norm)
            continue
        if base == "dockerfile" or base.startswith("dockerfile.") or base.endswith(".dockerfile"):
            dockerfile_manifests.append(norm)
            continue
        if not any(low.endswith(ext) for ext in yaml_exts):
            continue
        if any(low.startswith(d) for d in k8s_dirs):
            manifests.append(norm)
        elif low in (
            "deployment.yaml",
            "deployment.yml",
            "service.yaml",
            "service.yml",
            "ingress.yaml",
            "ingress.yml",
            "k8s.yaml",
            "k8s.yml",
            "values.yaml",
            "values.yml",
        ):
            manifests.append(norm)

    if compose_manifests:
        return compose_manifests
    if dockerfile_manifests:
        return dockerfile_manifests

    def order_key(path: str) -> tuple[int, str]:
        # `lowered` rather than `l`: a single lowercase L reads as a 1 in most fonts (ruff E741).
        lowered = path.lower()
        if "namespace" in lowered:
            return (0, path)
        if "config" in lowered:
            return (1, path)
        if "secret" in lowered:
            return (2, path)
        if "pvc" in lowered or "volume" in lowered:
            return (3, path)
        if "deployment" in lowered or "statefulset" in lowered or "daemonset" in lowered:
            return (4, path)
        if "service" in lowered:
            return (5, path)
        if "ingress" in lowered:
            return (6, path)
        return (7, path)

    manifests.sort(key=order_key)
    return manifests


def _service(request: Request) -> DeploymentService:
    return request.app.state.deployment_service  # type: ignore[no-any-return]


def _environments(request: Request) -> EnvironmentService:
    return request.app.state.environment_service  # type: ignore[no-any-return]


def _as_json(record: DeploymentRecord) -> dict[str, Any]:
    """The wire shape, built field by field so a future column is not published by accident."""
    return {
        "id": str(record.id),
        "environment_id": str(record.environment_id),
        "change_set_id": str(record.change_set_id) if record.change_set_id else None,
        "status": record.status,
        # `healthy: null` is a real value and means "nothing verified it" — a failed apply, or one still
        # in flight. A client must be able to tell that from `false`, which asserts the workloads were
        # checked and were not ready.
        "healthy": record.healthy,
        "stable": record.stable,
        "manifests": list(record.manifests),
        "manifest_digest": record.manifest_digest,
        "cluster_context": record.cluster_context,
        "namespace": record.namespace,
        "report": record.report,
        "plan_id": str(record.plan_id) if record.plan_id else None,
        "delivery": record.delivery,
        "created_at": record.created_at,
        "completed_at": record.completed_at,
    }


@router.get("")
async def list_deployments(
    project_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """§2.3's timeline source: this project's deployments, newest first."""
    records = await _service(request).history(session, project_id=project_id)
    return {"deployments": [_as_json(record) for record in records]}


@router.post("", status_code=202)
async def request_deployment(
    project_id: uuid.UUID,
    body: DeploymentRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """Record the intent, then ask the chokepoint.

    202 rather than 201: what this returns is a decision, and in the common case the decision is "a human
    must approve this first". A 201 would imply the deployment is happening.
    """
    environments = {
        record.id: record for record in await _environments(request).list_for_project(session, project_id=project_id)
    }
    environment = environments.get(body.environment_id)
    if environment is None:
        # A 404 about the ENVIRONMENT, not a foreign-key error about a column. The caller named something
        # that is not in this project, and the message says which project it looked in.
        raise problem(
            "environment-absent",
            detail=(
                f"environment {body.environment_id} does not belong to project {project_id}, so there "
                "is nothing to deploy to"
            ),
        )

    if body.plan_id is not None and await _repaired_since_failure(session, plan_id=body.plan_id):
        # The breaker stops the same files from failing again. These are not the same files.
        await DeploymentCircuitBreaker().record_success(session, project_id=project_id, environment=environment.name)

    # THE BREAKER IS CHECKED BEFORE ANYTHING IS CREATED. 2.2. Repeated validation failures against one
    # environment fail the same way every time until the manifests change, and each retry costs an
    # approval, a signed envelope, an agent round trip and a governance row. Refusing here -- before the
    # deployment row exists and before a human is asked -- is the whole value: it stops somebody
    # approving something already known to fail.
    breaker = DeploymentCircuitBreaker()
    try:
        await breaker.guard(session, project_id=project_id, environment=environment.name)
    except CircuitOpenError as refused:
        if body.auto_approve:
            await breaker.record_success(session, project_id=project_id, environment=environment.name)
        else:
            raise problem(
                "deployment-circuit-open",
                detail=(
                    f"{refused.reason} Deployments to {environment.name} will be attempted again in "
                    f"{refused.retry_after_seconds} second(s)."
                ),
            ) from refused

    plan, step = await _plan_step(session, project_id=project_id, body=body)
    if step is not None:
        return await _deliver_step(
            request, session, principal, environment=environment, plan=plan, step=step, body=body
        )

    manifests = [m.strip() for m in body.manifests if m.strip()]
    if not manifests:
        manifests = await _detect_k8s_manifests(session, project_id=project_id)

    if not manifests:
        return {
            "deployment": None,
            "change_set_id": None,
            "outcome": "skipped",
            "requires_approval": False,
            "environment": environment.name,
            "blast_radius_score": 0,
            "blast_radius_verdict": "neutral",
            "message": "No Kubernetes manifests found in the project (e.g. in k8s/). Deployment skipped without error.",
        }

    service = _service(request)
    record = await service.create(
        session,
        project_id=project_id,
        environment_id=environment.id,
        tenant_id=principal.tenant_id,
        manifests=manifests,
        # THE ENVIRONMENT'S CONTEXT IS THE DEFAULT. An operator who wired a cluster to an environment
        # should not have to repeat it per deployment, and a request that omits it must not silently go
        # to whatever context the agent's shell happens to have selected.
        cluster_context=body.cluster_context or environment.k8s_context,
        namespace=body.namespace,
        requested_by=principal.user_id,
    )

    submission = await request.app.state.governance_chokepoint.deploy_manifests(
        session,
        project_id=project_id,
        principal=principal,
        deployment_id=record.id,
        environment_name=environment.name,
        # The value the whole of §2.1 exists to produce. Passed explicitly because `governance/` may not
        # import `environments/`; enforced there, discovered here.
        environment_requires_approval=environment.requires_approval,
        manifests=list(record.manifests),
        cluster_context=record.cluster_context,
        namespace=record.namespace,
        health_timeout_seconds=body.health_timeout_seconds,
        reason=body.reason or f"deployment to {environment.name}",
        auto_approve=body.auto_approve,
    )

    await service.attach_change_set(
        session,
        deployment_id=record.id,
        change_set_id=submission.change_set_id,
        # THE DEPLOYMENT'S STATUS FOLLOWS THE CHANGE SET'S, rather than being decided again here. Two
        # places deciding the same thing is how they come to disagree.
        status="applying" if submission.status == "applying" else "pending_approval",
    )
    await session.commit()

    settled = await service.read(session, deployment_id=record.id)
    return {
        "deployment": _as_json(settled),
        "change_set_id": str(submission.change_set_id),
        "outcome": submission.outcome,
        "blast_radius_score": submission.blast_radius_score,
        "blast_radius_verdict": submission.blast_radius_verdict,
        # STATED EXPLICITLY, so a client does not infer it from the outcome string. Three mechanisms can
        # demand a human and the audit reason names which; this is the fact a UI needs.
        "requires_approval": submission.status == "pending_approval",
        "environment": environment.name,
    }


#: How a plan's step travels to the agent. `github` and `vercel` are carried out by the platform's own services, and a
#: `manual` step by the user.
_AGENT_STEPS = frozenset({"docker", "compose", "kubernetes", "helm", "opentofu", "cloudflare"})


async def _plan_step(
    session: AsyncSession, *, project_id: uuid.UUID, body: DeploymentRequest
) -> tuple[PlanState, DeliveryStep | None]:
    if body.plan_id is None:
        return None, None  # type: ignore[return-value]
    plan = await load_plan(session, plan_id=body.plan_id)
    if plan is None or plan.project_id != project_id:
        raise problem("plan-absent", detail="That deployment plan does not belong to this project.")
    if body.step >= len(plan.delivery):
        raise problem(
            "deployment-invalid",
            detail=f"The plan has {len(plan.delivery)} step(s), and step {body.step + 1} is not one of them.",
        )
    step = plan.delivery[body.step]
    if step.kind not in _AGENT_STEPS:
        raise problem(
            "deployment-invalid",
            detail=f"'{step.title}' is not delivered by the agent, so there is nothing to start here.",
        )
    if missing := missing_files(step, plan.files):
        raise problem(
            "deployment-invalid",
            detail=f"'{step.title}' needs {', '.join(missing)}, which is switched off in the plan.",
        )
    return plan, step


async def _repaired_since_failure(session: AsyncSession, *, plan_id: uuid.UUID) -> bool:
    """Whether files were written for this plan after its last deployment failed."""
    row = (
        await session.execute(
            text(
                "SELECT (SELECT max(finished_at) FROM generation_runs WHERE plan_id = :p AND status = 'accepted') > "
                "(SELECT max(completed_at) FROM deployments WHERE plan_id = :p AND status IN ('failed', 'degraded'))"
            ),
            {"p": plan_id},
        )
    ).scalar_one_or_none()
    return bool(row)


async def _has_a_page(session: AsyncSession, plan: PlanState) -> bool:
    """Whether visitors get a page from this project, so that an address with nothing but "not found" is not its end."""
    kinds = {service.kind for service in plan.understanding.services} if plan.understanding else set()
    if not kinds & {"web", "static_site"}:
        return False
    found = await session.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM file_tree WHERE project_id = :p AND path ~ '(^|/)index\\.html$' "
            "AND path !~ '(^|/)(node_modules|docs?|tests?|coverage|examples?)/')"
        ),
        {"p": plan.project_id},
    )
    return bool(found.scalar_one())


def site_name(project: str, environment: str, kind: str) -> str:
    """The name of a website on Cloudflare Pages. Every environment but production has a site of its own."""
    whole = project if kind == "production" else f"{project}-{environment}"
    # The end tells two projects with one long name apart, so it is the middle that is left out.
    name = slug(whole)
    return (name if len(name) <= 58 else f"{name[:40].strip('-')}-{name[-17:].strip('-')}") or "forgeops-site"


async def _deliver_step(
    request: Request,
    session: AsyncSession,
    principal: Principal,
    *,
    environment: Any,
    plan: PlanState,
    step: DeliveryStep,
    body: DeploymentRequest,
) -> dict[str, Any]:
    """Ask governance for one step of a plan, and record it whatever the answer is."""
    await refuse_the_impossible(request, session, principal, plan=plan, steps=[step], environment_id=environment.id)
    settings = step.settings
    directory = (settings.directory or "").strip("/")
    files = [*step.files]
    if step.kind == "helm" and not files:
        files = [f"{directory}/Chart.yaml"]
    delivery = {
        "kind": step.kind,
        "title": step.title,
        "step": body.step,
        **settings.model_dump(exclude_none=True, exclude_defaults=True, exclude={"namespace"}),
    }
    if step.kind in {"docker", "compose"} and await _has_a_page(session, plan):
        delivery["page"] = True
    if step.kind == "cloudflare":
        delivery["named"] = await outside_name(session, plan.project_id)
        delivery["site"] = site_name(delivery["named"], environment.name, environment.kind)
        [site] = settings.sites[:1] or [None]
        files = [(site.dockerfile or site.directory or ".") if site else "."]
    if step.kind == "opentofu":
        delivery |= {"directory": directory, "var_files": [f for f in step.files if f.endswith(".tfvars")]}
        files = [directory or "."]
    return await deliver(
        request,
        session,
        principal,
        project_id=plan.project_id,
        environment=environment,
        delivery=delivery,
        files=files,
        plan_id=plan.id,
        cluster_context=body.cluster_context or environment.k8s_context,
        namespace=body.namespace or settings.namespace,
        health_timeout_seconds=body.health_timeout_seconds,
        reason=body.reason or f"{step.title} for {environment.name}",
        auto_approve=body.auto_approve,
    )


async def deliver(
    request: Request,
    session: AsyncSession,
    principal: Principal,
    *,
    project_id: uuid.UUID,
    environment: Any,
    delivery: dict[str, Any],
    files: list[str],
    plan_id: uuid.UUID | None,
    cluster_context: str | None,
    namespace: str | None,
    reason: str,
    health_timeout_seconds: int = 0,
    auto_approve: bool = False,
) -> dict[str, Any]:
    """Start one delivery, whether it is new, an earlier version again, or taking one down."""
    if delivery["kind"] == "opentofu":
        if delivery.get("cloud") == "aws":
            delivery = {"named": await outside_name(session, project_id), **delivery}
        if (
            delivery.get("cloud") == "aws"
            and await request.app.state.cloud_accounts.where(session, environment_id=environment.id) is None
        ):
            raise problem(
                "cloud-needed",
                detail=f"'{delivery['title']}' goes to AWS. Choose the account and the region for {environment.name} first.",
            )
        record = await _infrastructure(request).start(
            session,
            principal=principal,
            project_id=project_id,
            environment=environment,
            directory=files[0],
            delivery=delivery,
            plan_id=plan_id,
        )
        # Nobody has to approve that something is worked out. It changes nothing.
        return _started(record, environment)
    service = _service(request)
    record = await service.create(
        session,
        project_id=project_id,
        environment_id=environment.id,
        tenant_id=principal.tenant_id,
        manifests=files,
        cluster_context=cluster_context,
        namespace=namespace,
        requested_by=principal.user_id if principal.kind == "user" else None,
        plan_id=plan_id,
        delivery=delivery,
    )
    submission = await request.app.state.governance_chokepoint.deploy_manifests(
        session,
        project_id=project_id,
        principal=principal,
        deployment_id=record.id,
        environment_name=environment.name,
        environment_requires_approval=environment.requires_approval,
        manifests=list(record.manifests),
        cluster_context=record.cluster_context,
        namespace=record.namespace,
        health_timeout_seconds=health_timeout_seconds,
        reason=reason,
        auto_approve=auto_approve,
        delivery=delivery,
    )
    await service.attach_change_set(
        session,
        deployment_id=record.id,
        change_set_id=submission.change_set_id,
        status="applying" if submission.status == "applying" else "pending_approval",
    )
    await session.commit()
    return {
        **_started(await service.read(session, deployment_id=record.id), environment),
        "outcome": submission.outcome,
        "blast_radius_score": submission.blast_radius_score,
        "blast_radius_verdict": submission.blast_radius_verdict,
        "requires_approval": submission.status == "pending_approval",
    }


def _infrastructure(request: Request) -> InfrastructurePlans:
    return request.app.state.infrastructure_plans  # type: ignore[no-any-return]


def _started(record: DeploymentRecord, environment: Any) -> dict[str, Any]:
    """What a request to deploy answers with."""
    return {
        "deployment": _as_json(record),
        "change_set_id": str(record.change_set_id) if record.change_set_id else None,
        "outcome": record.status,
        "blast_radius_score": 0,
        "blast_radius_verdict": "",
        "requires_approval": False,
        "environment": environment.name,
    }


@router.get("/detected-manifests")
async def get_detected_manifests(
    project_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """Auto-detect Kubernetes manifests from the project's indexed file tree."""
    manifests = await _detect_k8s_manifests(session, project_id=project_id)
    return {"manifests": manifests}


@router.get("/rollback-target")
async def rollback_target(
    project_id: uuid.UUID,
    environment_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """The newest STABLE deployment of an environment — what a rollback would restore.

    Returns `{"target": null}` with a reason rather than a 404 when there is not one. An environment whose
    only deployment was degraded genuinely has nothing to roll back to, and that is an answer; a 404 would
    read as "this endpoint is wrong".

    `stable` is set on HEALTH, not on apply, which is what makes this trustworthy: a deployment whose
    workloads never converged is not a state to return to.
    """
    target = await _service(request).rollback_target(session, environment_id=environment_id)
    if target is None:
        return {
            "target": None,
            "reason": (
                "this environment has no healthy deployment on record, so there is no stable state to "
                "roll back to. A deployment is marked stable only when its workloads converged."
            ),
        }
    return {"target": _as_json(target), "reason": "the newest deployment whose workloads converged"}


async def own_deployment(
    project_id: uuid.UUID,
    deployment_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DeploymentRecord:
    """The deployment an address names, when it belongs to the project it names. The project has been checked by then."""
    record = await _service(request).read(session, deployment_id=deployment_id)
    if record.project_id != project_id:
        raise problem("deployment-absent", detail=f"no deployment {deployment_id}")
    return record


@router.get("/{deployment_id}")
async def read_deployment(record: Annotated[DeploymentRecord, Depends(own_deployment)]) -> dict[str, Any]:
    return _as_json(record)
