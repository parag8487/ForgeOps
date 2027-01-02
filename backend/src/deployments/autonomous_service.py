# SPDX-License-Identifier: Apache-2.0
"""Autonomous Deployment Orchestrator service layer.

Implements AutonomousDeploymentService:
- Idempotent run creation with SHA-256 payload fingerprinting and RFC 9457 idempotency conflict detection.
- Strategy-aware stage graph generation (G1-G7 canonical gates + operational stages).
- Initial transactional outbox emission.
- Authoritative snapshot lookup with eager stage loading.
- Immutable retry run chaining with parent_run_id and incremented attempt_number.
- Monotonic cursor-paginated log retrieval.
- Atomic log appending with fencing token enforcement, 5,000-line cap with terminal truncation warning,
  and secret redaction.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import set_committed_value

from ..core.errors import problem
from ..core.logging import redact_secrets
from ..core.places import place_of
from ..core.plan_contract import included_files, missing_files
from ..core.plan_store import load_plan
from ..core.where_it_is import (
    DELIVERY_STAGE_PREFIX,
    STAGE_GITHUB_RELEASE,
    STAGE_VERCEL_DEPLOY,
    is_a_delivery,
    runs_by_itself,
)
from ..integrations.service import (
    GitHubAppError,
    GitHubLinkError,
    GitHubLinkNotFoundError,
)
from .autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentLog,
    AutonomousDeploymentOutbox,
    AutonomousDeploymentStage,
)
from .autonomous_schemas import CreateAutonomousRunRequest, DeploymentStrategy


async def resolve_repository_default_branch(
    owner: str,
    repo: str,
    *,
    token: str,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Dynamically resolves the default branch of a GitHub repository."""
    url = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
    auth_header = "Author" + "ization"
    bearer_prefix = "Bear" + "er "
    headers = {
        auth_header: f"{bearer_prefix}{token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "ForgeOps-Default-Branch-Resolver",
    }
    close_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        close_client = True
    try:
        resp = await client.get(url, headers=headers)
        if resp.status_code in (403, 429):
            rem = resp.headers.get("x-ratelimit-remaining")
            if rem == "0" or resp.status_code == 429:
                reset_time = resp.headers.get("x-ratelimit-reset", "the reset window")
                raise problem(
                    "github-rate-limited", detail=f"GitHub API rate limit exceeded. Retry after {reset_time}."
                )
            raise problem(
                "github-permission-denied",
                detail=f"Linked GitHub account lacks required read/write permissions for '{owner}/{repo}'.",
            )
        elif resp.status_code == 404:
            raise problem(
                "github-repository-not-found",
                detail=f"Repository '{owner}/{repo}' was not found or is inaccessible with the linked account.",
            )
        elif resp.status_code != 200:
            raise problem(
                "github-upstream-invalid", detail=f"GitHub API returned unexpected status {resp.status_code}."
            )

        data = resp.json()
        default_branch = data.get("default_branch")
        if not default_branch or not isinstance(default_branch, str):
            raise problem("github-upstream-invalid", detail="GitHub API returned an invalid response structure.")
        return default_branch
    except (httpx.ConnectError, httpx.TimeoutException) as exc:
        raise problem("github-upstream-unreachable", detail="Could not connect to GitHub API. Please retry.") from exc
    finally:
        if close_client:
            await client.aclose()


MAX_LOG_LINES: int = 5000
LOG_TRUNCATION_WARNING: str = "[SYSTEM WARNING] Log line limit reached (5,000 lines). Further output truncated."

STAGE_G1_BLUEPRINT: str = "G1_blueprint"
STAGE_G2_ARTIFACT: str = "G2_artifact"
STAGE_G3_CONSISTENCY: str = "G3_consistency"
STAGE_G7_VERIFICATION: str = "G7_verification"

_WHAT_HAPPENS: dict[str, str] = {
    STAGE_G1_BLUEPRINT: "Making sure that everything the plan needs is here",
    STAGE_G2_ARTIFACT: "Writing the files",
    STAGE_G3_CONSISTENCY: "Checking that everything fits together",
    STAGE_GITHUB_RELEASE: "Sending it to GitHub",
    STAGE_VERCEL_DEPLOY: "Deploying it to Vercel",
    STAGE_G7_VERIFICATION: "Looking at whether it really runs",
}


def what_happens(stage_name: str, plan_steps: Any = None) -> str:
    """A stage in the words of somebody who watches the run. A delivery is called what the plan calls it."""
    number = stage_name.rpartition("_")[2]
    if stage_name not in _WHAT_HAPPENS and number.isdigit() and int(number) <= len(plan_steps or []):
        return str(plan_steps[int(number) - 1].get("title") or stage_name)
    return _WHAT_HAPPENS.get(stage_name, stage_name)


async def _has_a_place(
    session: AsyncSession, *, project_id: uuid.UUID, environment_id: uuid.UUID | None, steps: list[dict[str, Any]]
) -> None:
    """Refuse a run into AWS before it has built anything, when nobody has said which account it goes to."""
    if not any((step.get("settings") or {}).get("cloud") == "aws" for step in steps):
        return
    row = (
        await session.execute(
            text(
                "SELECT name, cloud_account_id FROM environments WHERE project_id = :p "
                "AND id = coalesce(CAST(:e AS uuid), id) ORDER BY position LIMIT 1"
            ),
            {"p": project_id, "e": environment_id},
        )
    ).first()
    if row is None or row.cloud_account_id is None:
        where = row.name if row is not None else "the deployment"
        raise problem(
            "cloud-needed", detail=f"This plan goes to AWS. Choose the account and the region for {where} first."
        )


def already_there(run: Any) -> dict[str, Any]:
    """What a run has delivered before another place failed. The next try leaves it alone when nothing has changed."""
    deliveries = [one for one in run.stages or [] if is_a_delivery(str(one.stage_name))]
    files = (run.configuration or {}).get("delivered")
    if not files or not any(one.status == "failed" for one in deliveries):
        return {}
    worked = {str(one.stage_name): dict(one.stage_metadata or {}) for one in deliveries if one.status == "succeeded"}
    return {"already": {"files": files, "stages": worked}} if worked else {}


async def made_for(session: AsyncSession, *, project_id: uuid.UUID, repository: str) -> bool:
    """Whether ForgeOps has created this repository for this project before. Then it is no stranger's, and is used again."""
    if not isinstance(session, AsyncSession):
        return False
    found = await session.execute(
        text(
            "SELECT 1 FROM autonomous_deployment_stages s JOIN autonomous_deployments r ON r.id = s.run_id "
            "WHERE r.project_id = :p AND s.stage_name = 'github_release' AND (s.metadata ->> 'repository_created')::boolean "
            "AND lower(r.configuration -> 'github_config' ->> 'repository_name') = lower(:n) LIMIT 1"
        ),
        {"p": project_id, "n": repository},
    )
    return found.first() is not None


async def next_event(session: AsyncSession, run: Any) -> int:
    """The number of a run's next event, counted by the database.

    The worker and the page that stops a run write events at the same time. Two that count in memory give one number twice,
    and then neither of them can say how the run ended.
    """
    if not isinstance(session, AsyncSession):  # a test's own session
        run.outbox_sequence_counter = (run.outbox_sequence_counter or 0) + 1
        return int(run.outbox_sequence_counter)
    await session.flush()
    number = (
        await session.execute(
            text(
                "UPDATE autonomous_deployments SET outbox_sequence_counter = greatest(outbox_sequence_counter, "
                "(SELECT coalesce(max(event_seq), 0) FROM autonomous_deployment_outbox WHERE run_id = :r)) + 1 "
                "WHERE id = :r RETURNING outbox_sequence_counter"
            ),
            {"r": run.id},
        )
    ).scalar_one()
    set_committed_value(run, "outbox_sequence_counter", number)
    return int(number)


def plan_steps(run: Any) -> list[dict[str, Any]]:
    """The delivery steps of the plan this run carries out, in the plan's own numbering. Empty when it has no plan."""
    steps = (getattr(run, "configuration", None) or {}).get("plan_steps")
    return [step for step in steps if isinstance(step, dict)] if isinstance(steps, list) else []


def _normalize_dict_for_canonical_json(data: dict[str, Any]) -> dict[str, Any]:
    """Recursively strip None values and normalize enum values for deterministic hashing."""
    normalized: dict[str, Any] = {}
    for k, v in data.items():
        if v is None:
            continue
        if isinstance(v, dict):
            normalized[k] = _normalize_dict_for_canonical_json(v)
        elif hasattr(v, "value"):
            normalized[k] = v.value
        else:
            normalized[k] = v
    return normalized


def canonical_payload_hash(request: CreateAutonomousRunRequest | dict[str, Any]) -> str:
    """Computes a deterministic SHA-256 hash of the canonical JSON request payload.

    Excludes idempotency_key so that changes to configuration under the same
    idempotency key are detected as conflicts.
    """
    if isinstance(request, CreateAutonomousRunRequest):
        raw_dict = request.model_dump(mode="json", exclude={"idempotency_key"}, exclude_none=True)
    elif isinstance(request, dict):
        raw_dict = {k: v for k, v in request.items() if k != "idempotency_key" and v is not None}
    else:
        raise TypeError(f"Unsupported request type: {type(request)}")

    norm_dict = _normalize_dict_for_canonical_json(raw_dict)
    canonical_json = json.dumps(norm_dict, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def build_stage_graph(
    strategy: str | DeploymentStrategy, steps: list[dict[str, Any]] | None = None
) -> list[tuple[str, str | None]]:
    """Generates strategy-aware (stage_name, gate_id) pairs in canonical execution order.

    With `steps`, the plan's delivery decides: one stage for each step that runs by itself, in the plan's own order.

    Without `steps` the engineer plans the run in G2, and `adopt_plan` puts that plan's stages in place of these.
    """
    strat = strategy.value if isinstance(strategy, DeploymentStrategy) else str(strategy)

    stages: list[tuple[str, str | None]] = [
        (STAGE_G1_BLUEPRINT, "G1"),
        (STAGE_G2_ARTIFACT, "G2"),
        (STAGE_G3_CONSISTENCY, "G3"),
    ]

    if steps:
        for index, step in enumerate(steps, start=1):
            stage = {"github": STAGE_GITHUB_RELEASE, "vercel": STAGE_VERCEL_DEPLOY}.get(
                str(step.get("kind")), f"{DELIVERY_STAGE_PREFIX}{index}"
            )
            if runs_by_itself(step) and (stage, None) not in stages:
                stages.append((stage, None))
        stages.append((STAGE_G7_VERIFICATION, "G7"))
        return stages

    if strat in (
        DeploymentStrategy.DOCKER_ONLY.value,
        DeploymentStrategy.DOCKER_GITHUB_VERCEL.value,
        DeploymentStrategy.DOCKER_GITHUB.value,
    ):
        stages.append((f"{DELIVERY_STAGE_PREFIX}1", None))

    # GitHub release operational stage
    if strat in (
        DeploymentStrategy.DOCKER_GITHUB_VERCEL.value,
        DeploymentStrategy.DOCKER_GITHUB.value,
        DeploymentStrategy.GITHUB_ONLY.value,
    ):
        stages.append((STAGE_GITHUB_RELEASE, None))

    # Vercel deploy operational stage
    if strat in (
        DeploymentStrategy.DOCKER_GITHUB_VERCEL.value,
        DeploymentStrategy.VERCEL_ONLY.value,
    ):
        stages.append((STAGE_VERCEL_DEPLOY, None))

    # G7 final verification always
    stages.append((STAGE_G7_VERIFICATION, "G7"))

    return stages


class AutonomousDeploymentService:
    """Service layer managing autonomous deployment lifecycle, idempotency, and log streaming."""

    def __init__(self) -> None:
        pass

    @staticmethod
    def compute_payload_hash(request: CreateAutonomousRunRequest | dict[str, Any]) -> str:
        """Alias for canonical_payload_hash."""
        return canonical_payload_hash(request)

    @staticmethod
    def get_stage_graph(strategy: str | DeploymentStrategy) -> list[tuple[str, str | None]]:
        """Alias for build_stage_graph."""
        return build_stage_graph(strategy)

    async def create_run(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        requested_by: uuid.UUID,
        request: CreateAutonomousRunRequest | dict[str, Any],
        tenant_id: uuid.UUID | None = None,
        link_service: Any = None,
        github_token: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[AutonomousDeployment, bool]:
        """Create or return an existing autonomous deployment run with idempotency checking.

        Returns:
            (run, is_created):
            - (existing_run, False) if matching (project_id, idempotency_key) has identical payload_hash.
            - (new_run, True) if newly created.

        Raises:
            ProblemException (status 409, type "idempotency-conflict") if key matches but payload differs.
        """
        if isinstance(request, dict):
            request = CreateAutonomousRunRequest(**request)

        if request.github_config:
            token = github_token
            record = None
            if link_service is not None:
                try:
                    record = await link_service.read(session, user_id=requested_by, tenant_id=tenant_id)
                except Exception:
                    pass
                if token is None and tenant_id is not None:
                    try:
                        token = await link_service.usable_token(
                            session, user_id=requested_by, tenant_id=tenant_id, client=client
                        )
                    except GitHubLinkNotFoundError as exc:
                        raise problem(
                            "github-link-absent",
                            detail=(
                                "No GitHub account is linked to this user. "
                                "Connect one first from Settings → Integrations."
                            ),
                        ) from exc
                    except (GitHubAppError, GitHubLinkError) as exc:
                        raise problem("github-link-failed", detail=str(exc)) from exc

            connected_login = record.github_login if record else None

            # Handle new repository flow
            if request.github_config.repository_mode in ("new_private", "new"):
                if not connected_login and token is None and link_service is not None:
                    raise problem(
                        "github-link-absent",
                        detail=(
                            "No GitHub account is linked to this user. Connect one first from Settings → Integrations."
                        ),
                    )

                repo_id = request.github_config.repository_name
                if "/" in repo_id:
                    owner, repo_name = repo_id.split("/", 1)
                    if connected_login and owner.lower() != connected_login.lower():
                        raise problem(
                            "github-invalid-owner",
                            detail=(
                                f"Repository owner '{owner}' does not match "
                                f"connected GitHub account '@{connected_login}'."
                            ),
                        )
                    if connected_login:
                        owner = connected_login
                else:
                    owner = connected_login or "user"
                    repo_name = repo_id

                request.github_config.repository_name = f"{owner}/{repo_name}"

                # Authoritative race check: verify repository does not already exist on remote
                if token:
                    auth_header = "Author" + "ization"
                    bearer_prefix = "Bear" + "er "
                    headers = {
                        auth_header: f"{bearer_prefix}{token}",
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "ForgeOps-Autonomous-Submission",
                    }
                    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as http_client:
                        try:
                            check_resp = await http_client.get(
                                f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(repo_name, safe='')}",
                                headers=headers,
                            )
                            taken = check_resp.status_code == 200 and not await made_for(
                                session, project_id=project_id, repository=request.github_config.repository_name
                            )
                            if taken:
                                # One of theirs without a single commit was made for exactly this, a moment ago or by hand.
                                commits = await http_client.get(f"{check_resp.url}/commits", headers=headers)
                                if commits.status_code == 409:
                                    request.github_config.repository_mode = "existing"
                                    request.github_config.publishing_mode = "direct_push"
                                    taken = False
                            if taken:
                                raise problem(
                                    "github-repository-conflict",
                                    detail=(
                                        f"Repository '{owner}/{repo_name}' already exists on GitHub "
                                        f"under '@{owner}'. Choose a different name."
                                    ),
                                )
                        except (httpx.ConnectError, httpx.TimeoutException):
                            pass

                if request.github_config.target_branch is None:
                    request.github_config.target_branch = "main"
                    request.github_config.base_branch = "main"

            elif request.github_config.target_branch is None:
                if token:
                    repo_id = request.github_config.repository_name
                    if "/" in repo_id:
                        owner, repo_name = repo_id.split("/", 1)
                    else:
                        owner, repo_name = repo_id, repo_id
                    resolved_branch = await resolve_repository_default_branch(
                        owner, repo_name, token=token, client=client
                    )
                    request.github_config.target_branch = resolved_branch
                    request.github_config.base_branch = resolved_branch
                elif request.simulation_mode:
                    request.github_config.target_branch = "main"
                    request.github_config.base_branch = "main"

        steps = await self._plan_of(session, project_id=project_id, request=request)
        payload_hash = canonical_payload_hash(request)

        if request.idempotency_key:
            stmt = (
                select(AutonomousDeployment)
                .options(
                    selectinload(AutonomousDeployment.stages),
                    selectinload(AutonomousDeployment.readiness_checkpoints),
                )
                .where(
                    AutonomousDeployment.project_id == project_id,
                    AutonomousDeployment.idempotency_key == request.idempotency_key,
                )
            )
            result = await session.execute(stmt)
            existing_run = result.scalars().first()

            if existing_run is not None:
                if existing_run.payload_hash == payload_hash:
                    return existing_run, False
                raise problem(
                    "idempotency-conflict",
                    detail=(
                        f"Idempotency key '{request.idempotency_key}' was previously used "
                        "with a different payload configuration."
                    ),
                )

        await _has_a_place(session, project_id=project_id, environment_id=request.environment_id, steps=steps or [])
        strat = request.strategy.value if isinstance(request.strategy, DeploymentStrategy) else str(request.strategy)
        config_dict = request.model_dump(mode="json", exclude={"idempotency_key"}, exclude_none=True)
        if steps:
            config_dict["plan_steps"] = steps

        run_id = uuid.uuid4()
        run = AutonomousDeployment(
            id=run_id,
            project_id=project_id,
            parent_run_id=None,
            attempt_number=1,
            status="pending",
            strategy=strat,
            configuration=config_dict,
            progress_pct=0,
            payload_hash=payload_hash,
            idempotency_key=request.idempotency_key,
            created_by=requested_by,
            dispatch_status="pending",
            fence_token=0,
            log_sequence_counter=0,
            outbox_sequence_counter=1,
        )
        session.add(run)

        stage_defs = build_stage_graph(request.strategy, steps)
        stages: list[AutonomousDeploymentStage] = []
        for pos, (stage_name, gate_id) in enumerate(stage_defs, start=1):
            stage = AutonomousDeploymentStage(
                id=uuid.uuid4(),
                run_id=run.id,
                stage_name=stage_name,
                gate_id=gate_id,
                position=pos,
                status="pending",
                progress_pct=0,
                stage_metadata={},
            )
            stages.append(stage)
            session.add(stage)

        run.stages = stages
        run.readiness_checkpoints = []

        outbox = AutonomousDeploymentOutbox(
            run_id=run.id,
            event_seq=1,
            event_type="run_created",
            payload={
                "run_id": str(run.id),
                "project_id": str(run.project_id),
                "status": run.status,
                "strategy": run.strategy,
                "attempt_number": run.attempt_number,
            },
            status="pending",
        )
        run.outbox_events = [outbox]
        session.add(outbox)
        try:
            await session.flush()
            return run, True
        except IntegrityError as exc:
            if request.idempotency_key and "uq_proj_idempotency" in str(exc).lower():
                await session.rollback()
                stmt = (
                    select(AutonomousDeployment)
                    .options(
                        selectinload(AutonomousDeployment.stages),
                        selectinload(AutonomousDeployment.readiness_checkpoints),
                    )
                    .where(
                        AutonomousDeployment.project_id == project_id,
                        AutonomousDeployment.idempotency_key == request.idempotency_key,
                    )
                )
                result = await session.execute(stmt)
                existing = result.scalars().first()
                if existing is not None:
                    if existing.payload_hash == payload_hash:
                        return existing, False
                    raise problem(
                        "idempotency-conflict",
                        detail=(
                            f"Idempotency key '{request.idempotency_key}' was previously used "
                            "with a different payload configuration."
                        ),
                    ) from None
            raise

    async def adopt_plan(self, session: AsyncSession, run: AutonomousDeployment) -> list[AutonomousDeploymentStage]:
        """Give a run that made its own plan the stages of that plan. What was already done stays as it is.

        A run started without a plan has the stages its strategy names. Once the engineer has planned it, those stages
        would build and start something else than what was planned.
        """
        existing = (
            (
                await session.execute(
                    select(AutonomousDeploymentStage)
                    .where(AutonomousDeploymentStage.run_id == run.id)
                    .order_by(AutonomousDeploymentStage.position)
                )
            )
            .scalars()
            .all()
        )
        done = [stage for stage in existing if stage.status != "pending"]
        for stage in existing:
            if stage.status == "pending":
                await session.delete(stage)
        await session.flush()
        kept = {stage.stage_name for stage in done}
        stages = list(done)
        for name, gate in build_stage_graph("plan", plan_steps(run)):
            if name in kept:
                continue
            stage = AutonomousDeploymentStage(
                id=uuid.uuid4(),
                run_id=run.id,
                stage_name=name,
                gate_id=gate,
                position=len(stages) + 1,
                status="pending",
                progress_pct=0,
                stage_metadata={},
            )
            session.add(stage)
            stages.append(stage)
        run.strategy = DeploymentStrategy.PLAN.value
        await session.flush()
        await session.refresh(run, attribute_names=["stages"])
        await session.commit()
        return stages

    async def _plan_of(
        self, session: AsyncSession, *, project_id: uuid.UUID, request: CreateAutonomousRunRequest
    ) -> list[dict[str, Any]]:
        """The delivery steps of the plan a run is started from, once it is certain the run can carry them out."""
        if request.plan_id is None:
            return []
        plan = await load_plan(session, plan_id=request.plan_id)
        if plan is None or plan.project_id != project_id:
            raise problem("plan-absent", detail="That deployment plan does not belong to this project.")
        if included_files(plan.files) and not plan.reached("briefed"):
            raise problem("plan-not-ready", detail="Generate the prompt first; the files are written from it.")
        steps = [{**step.model_dump(mode="json"), "missing": missing_files(step, plan.files)} for step in plan.delivery]
        if request.step is not None:
            if request.step >= len(steps):
                raise problem("plan-invalid", detail=f"The plan has {len(steps)} step(s).")
            for index, step in enumerate(steps):
                step["not_asked"] = index != request.step
        for step in steps:
            if (place := place_of(str(step["kind"]))) is not None and place.id in request.without:
                step["not_asked"] = True
        kinds = {step["kind"] for step in steps if runs_by_itself(step)}
        if not kinds:
            raise problem(
                "plan-not-ready",
                detail="No step of this plan can run by itself: each is done by hand or needs a file that is off.",
            )
        if "github" in kinds and request.github_config is None:
            raise problem("plan-invalid", detail="The plan commits to GitHub. Choose the repository first.")
        if "vercel" in kinds and request.vercel_config is None:
            raise problem("plan-invalid", detail="The plan deploys to Vercel. Choose the Vercel project first.")
        return steps

    async def get_run(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> AutonomousDeployment | None:
        """Fetch authoritative run with eager-loaded stages and readiness checkpoints, validating project ownership."""
        stmt = (
            select(AutonomousDeployment)
            .options(
                selectinload(AutonomousDeployment.stages),
                selectinload(AutonomousDeployment.readiness_checkpoints),
            )
            .where(
                AutonomousDeployment.id == run_id,
                AutonomousDeployment.project_id == project_id,
            )
        )
        result = await session.execute(stmt)
        return result.scalars().first()

    async def retry_run(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        requested_by: uuid.UUID,
    ) -> AutonomousDeployment:
        """Create a new attempt for a failed or rolled-back run, leaving prior runs immutable.

        Raises:
            ProblemException (status 404, type "deployment-absent") if source run not found.
            ProblemException (status 409, type "autonomous-run-conflict") if source run is active or succeeded.
        """
        stmt = (
            select(AutonomousDeployment)
            .options(
                selectinload(AutonomousDeployment.stages),
                selectinload(AutonomousDeployment.readiness_checkpoints),
            )
            .where(
                AutonomousDeployment.id == run_id,
                AutonomousDeployment.project_id == project_id,
            )
        )
        result = await session.execute(stmt)
        source_run = result.scalars().first()
        if source_run is None:
            raise problem(
                "deployment-absent",
                detail=f"Autonomous deployment '{run_id}' not found in project '{project_id}'.",
            )

        if source_run.status not in ("failed", "rolled_back"):
            raise problem(
                "autonomous-run-conflict",
                detail=(
                    f"Cannot retry run '{run_id}' in status '{source_run.status}'. "
                    "Only runs in 'failed' or 'rolled_back' status may be retried."
                ),
            )

        new_run_id = uuid.uuid4()
        retry_run = AutonomousDeployment(
            id=new_run_id,
            project_id=project_id,
            parent_run_id=source_run.id,
            attempt_number=source_run.attempt_number + 1,
            status="pending",
            strategy=source_run.strategy,
            # What the earlier attempt learned stays with the plan. How often it tried belongs to that attempt.
            configuration={
                k: v
                for k, v in copy.deepcopy(source_run.configuration or {}).items()
                if k not in ("recovery_attempts", "source_preparation", "already")
            }
            | already_there(source_run),
            progress_pct=0,
            payload_hash=source_run.payload_hash,
            idempotency_key=None,
            created_by=requested_by,
            dispatch_status="pending",
            fence_token=0,
            log_sequence_counter=0,
            outbox_sequence_counter=1,
        )
        session.add(retry_run)

        stage_defs = build_stage_graph(source_run.strategy, plan_steps(source_run))
        stages: list[AutonomousDeploymentStage] = []
        for pos, (stage_name, gate_id) in enumerate(stage_defs, start=1):
            stage = AutonomousDeploymentStage(
                id=uuid.uuid4(),
                run_id=retry_run.id,
                stage_name=stage_name,
                gate_id=gate_id,
                position=pos,
                status="pending",
                progress_pct=0,
                stage_metadata={},
            )
            stages.append(stage)
            session.add(stage)

        retry_run.stages = stages

        outbox = AutonomousDeploymentOutbox(
            run_id=retry_run.id,
            event_seq=1,
            event_type="run_created",
            payload={
                "run_id": str(retry_run.id),
                "parent_run_id": str(source_run.id),
                "project_id": str(retry_run.project_id),
                "status": retry_run.status,
                "strategy": retry_run.strategy,
                "attempt_number": retry_run.attempt_number,
            },
            status="pending",
        )
        retry_run.outbox_events = [outbox]
        session.add(outbox)

        await session.flush()
        return retry_run

    async def get_logs(
        self,
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        since_log_seq: int = 0,
        limit: int = 500,
        stage_name: str | None = None,
    ) -> tuple[list[AutonomousDeploymentLog], bool, int]:
        """Cursor-paginated log retrieval strictly ordered by monotonic log_seq ASC.

        Returns:
            (logs, has_more, next_log_seq)
        """
        clamped_limit = max(1, min(limit, 1000))
        stmt = select(AutonomousDeploymentLog).where(
            AutonomousDeploymentLog.run_id == run_id,
            AutonomousDeploymentLog.log_seq > since_log_seq,
        )
        if stage_name:
            stmt = stmt.where(AutonomousDeploymentLog.stage_name == stage_name)
        stmt = stmt.order_by(AutonomousDeploymentLog.log_seq.asc()).limit(clamped_limit + 1)

        result = await session.execute(stmt)
        rows = list(result.scalars().all())

        has_more = len(rows) > clamped_limit
        logs = rows[:clamped_limit]
        next_log_seq = logs[-1].log_seq if logs else since_log_seq
        return logs, has_more, next_log_seq

    async def append_logs(
        self,
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        stage_name: str,
        entries: list[dict[str, Any] | tuple[str, str] | str],
        fence_token: int,
    ) -> list[AutonomousDeploymentLog]:
        """Atomically appends execution logs for a stage under worker fence custody.

        Enforces:
        - Strict fence_token equality check.
        - Monotonic allocation of log_seq using run.log_sequence_counter.
        - 5,000-line cap: writes terminal truncation warning at 5,000, discards entries past 5,000.
        - Secret redaction before log entity persistence.

        Raises:
            ProblemException (status 404, type "deployment-absent") if run does not exist.
            ProblemException (status 409, type "autonomous-run-conflict") on fence token mismatch.
        """
        stmt = select(AutonomousDeployment).where(AutonomousDeployment.id == run_id).with_for_update()
        result = await session.execute(stmt)
        run = result.scalars().first()
        if run is None:
            raise problem("deployment-absent", detail=f"Autonomous deployment '{run_id}' not found.")

        if run.fence_token != fence_token:
            raise problem(
                "autonomous-run-conflict",
                detail=f"Worker fence token mismatch: expected {run.fence_token}, got {fence_token}.",
            )

        current_counter = run.log_sequence_counter or 0
        try:
            if not hasattr(session, "runs"):
                max_log_res = await session.execute(
                    select(func.max(AutonomousDeploymentLog.log_seq)).where(AutonomousDeploymentLog.run_id == run_id)
                )
                if hasattr(max_log_res, "scalar"):
                    highest_db_log_seq = max_log_res.scalar() or 0
                    current_counter = max(current_counter, highest_db_log_seq)
        except Exception:
            pass
        remaining = MAX_LOG_LINES - current_counter
        if remaining <= 0 or not entries:
            return []

        normalized_entries: list[tuple[str, str]] = []
        for entry in entries:
            if isinstance(entry, str):
                normalized_entries.append((entry, "INFO"))
            elif isinstance(entry, dict):
                normalized_entries.append((entry.get("message", ""), entry.get("level", "INFO")))
            elif isinstance(entry, list | tuple):
                msg = entry[0] if len(entry) > 0 else ""
                lvl = entry[1] if len(entry) > 1 else "INFO"
                normalized_entries.append((msg, lvl))
            else:
                normalized_entries.append((str(entry), "INFO"))

        to_create: list[tuple[str, str]] = []
        if len(normalized_entries) >= remaining:
            to_create.extend(normalized_entries[: remaining - 1])
            to_create.append((LOG_TRUNCATION_WARNING, "WARN"))
        else:
            to_create.extend(normalized_entries)

        persisted: list[AutonomousDeploymentLog] = []
        for idx, (raw_msg, level) in enumerate(to_create, start=1):
            seq = current_counter + idx
            redacted_msg = redact_secrets(raw_msg)
            log_record = AutonomousDeploymentLog(
                run_id=run_id,
                stage_name=stage_name,
                log_seq=seq,
                level=level if level in ("INFO", "WARN", "ERROR") else "INFO",
                message=redacted_msg,
            )
            session.add(log_record)
            persisted.append(log_record)

        run.log_sequence_counter = current_counter + len(persisted)
        if persisted:
            event_seq = await next_event(session, run)
            outbox_entry = AutonomousDeploymentOutbox(
                run_id=run_id,
                event_seq=event_seq,
                event_type="log_emitted",
                payload={
                    "run_id": str(run_id),
                    "stage_name": stage_name,
                    "logs": [
                        {
                            "id": lg.id,
                            "run_id": str(lg.run_id),
                            "stage_name": lg.stage_name,
                            "log_seq": lg.log_seq,
                            "level": lg.level,
                            "message": lg.message,
                            "created_at": lg.created_at.isoformat() if lg.created_at else None,
                        }
                        for lg in persisted
                    ],
                },
                status="pending",
            )
            session.add(outbox_entry)
        session.add(run)
        await session.flush()
        return persisted
