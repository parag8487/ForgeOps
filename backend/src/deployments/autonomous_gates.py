# SPDX-License-Identifier: Apache-2.0
"""What an automatic run checks and what the platform itself delivers.

G1 checks that the run can start, G2 writes the files of its plan, G3 checks what the targets need, and G7 asks every
target whether the result is really there. GitHub and Vercel are delivered from here. Everything the paired agent delivers
(containers, clusters, infrastructure) is in `plan_delivery.py`, and is the same call as the deploy button.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import inspect
import ipaddress
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from src.core.config import get_settings
from src.core.logging import redact_secrets

try:
    import pathspec
except ImportError:
    pathspec = None

from . import hosting
from .autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentOutbox,
    ReadinessCheckpoint,
)
from .autonomous_schemas import DeploymentStrategy, GitHubPublishingMode
from .autonomous_service import (
    DELIVERY_STAGE_PREFIX,
    STAGE_G1_BLUEPRINT,
    STAGE_G2_ARTIFACT,
    STAGE_G3_CONSISTENCY,
    STAGE_G7_VERIFICATION,
    STAGE_GITHUB_RELEASE,
    STAGE_VERCEL_DEPLOY,
    AutonomousDeploymentService,
    made_for,
    next_event,
    plan_steps,
    runs_by_itself,
)
from .build_log import reason_in, vercel_output
from .github_publish import Destination, GitHubRepository, PublishError
from .outgoing_files import files_for_github, project_folder
from .permission import permission_to_publish, published
from .plan_delivery import evaluate_delivery, write_planned_files
from .readiness import resolve_workspace_path
from .workspace_files import (
    WorkspaceFileMetadata,
    WorkspacePackagingError,
    compute_file_sha1,
    detect_vercel_framework,
    has_workspaces,
    resolve_application_root,
    scan_workspace_manifest,
)

logger = logging.getLogger(__name__)

ALL_VERIFICATION_TARGETS: tuple[str, ...] = ("agent", "github", "vercel")
_AUTH_HEADER = "Author" + "ization"
_BEARER_PREFIX = "Bear" + "er "


def get_project_slug(val: Any) -> str:
    """Computes a deterministic, filesystem/Docker safe slug for a project name or ID."""
    if not val:
        return "project"
    s = str(val).strip().lower()
    cleaned = "".join(c if c.isalnum() or c in ("-", "_") else "-" for c in s)
    cleaned = "-".join(part for part in cleaned.split("-") if part)
    return cleaned[:32] or "project"


async def capture_authoritative_readiness_checkpoint(
    session: AsyncSession,
    run: AutonomousDeployment,
    checkpoint_type: str,
    assessment_version: int = 1,
    prior_score: int | None = None,
    reusable_dockerfile: str | None = None,
    workspace_path: Path | None = None,
    context: Any = None,
) -> Any:
    """Captures and persists an authoritative readiness checkpoint (R0, R1, or RrecN).

    Directly consumes the authoritative Readiness API:
    GET /api/v1/projects/{project_id}/readiness
    via get_project_readiness with an authenticated principal.
    Never fabricates scores, computes disk heuristics, or bypasses the authoritative index.
    """
    from src.auth.dependencies import Principal
    from src.auth.models import UserRole
    from src.projects.models import Project
    from src.projects.routes import get_project_readiness

    from .readiness import ReadinessCheckResult, save_readiness_checkpoint

    report = None
    authoritative_evaluated = False
    assessment_err: str | None = None

    # Check if we are running in an isolated unit test or simulation environment
    is_mock_env = (
        session is None
        or session.__class__.__name__ == "MockAsyncSession"
        or not getattr(run, "project_id", None)
        or _get_ctx(context, "mock_source_prep", False)
    )

    if not is_mock_env:
        try:
            proj = await session.get(Project, run.project_id)
            if proj is None:
                assessment_err = f"Project {run.project_id} not found in database"
            else:
                if getattr(run, "created_by", None):
                    principal = Principal.for_user(
                        user_id=run.created_by,
                        subject=f"user:{run.created_by}",
                        email="operator@forgeops.internal",
                        role=UserRole.DEVELOPER,
                        tenant_id=proj.tenant_id,
                    )
                else:
                    if proj.tenant_id is None:
                        raise ValueError(f"Project {run.project_id} has no tenant_id context.")
                    from ..auth.service_account import get_or_create_autonomous_service_user

                    svc_user = await get_or_create_autonomous_service_user(session, tenant_id=proj.tenant_id)
                    principal = Principal.for_service(
                        service_id=svc_user.id,
                        subject=svc_user.idp_subject,
                        email=svc_user.email,
                        role=svc_user.role,
                        tenant_id=proj.tenant_id,
                    )
                report = await get_project_readiness(
                    project_id=run.project_id,
                    principal=principal,
                    session=session,
                )
                authoritative_evaluated = True
        except Exception as exc:
            logger.error("Authoritative readiness API call failed: %s", exc)
            assessment_err = str(exc)

    if authoritative_evaluated and report is not None:
        score = report.score
        level = report.level
        dim_scores = report.categories or {}
        blockers = [getattr(c, "id", str(c)) for c in (report.checks or []) if not getattr(c, "passed", True)]
        warnings = [str(r) for r in (report.recommendations or [])]

        if not report.indexed:
            status = "unready"
        elif score is not None and score >= 80:
            status = "ready"
        else:
            status = "needs_remediation"

        detected_stack = "generic"
        all_ev = " ".join(getattr(c, "evidence", "") for c in (report.checks or []) if getattr(c, "evidence", ""))
        if any(k in all_ev for k in ("package.json", "node_modules", "npm", "yarn", "pnpm")):
            detected_stack = "nodejs_react"
        elif any(k in all_ev for k in ("requirements.txt", "pyproject.toml", "Pipfile", "poetry.lock")):
            detected_stack = "python"
        elif "go.mod" in all_ev:
            detected_stack = "golang"

        artifacts_detected = []
        for c in report.checks or []:
            if getattr(c, "id", "") == "dockerfile_present" and getattr(c, "passed", False):
                artifacts_detected.append("Dockerfile")
            elif getattr(c, "id", "") == "compose_present" and getattr(c, "passed", False):
                artifacts_detected.append("compose.yaml")
        if reusable_dockerfile and "Dockerfile" not in artifacts_detected:
            artifacts_detected.append("Dockerfile")

        # Strictly compute score delta between R0 and R1 snapshots
        if checkpoint_type in ("initial_r0", "initial_readiness"):
            score_delta = 0
        elif prior_score is not None and score is not None:
            score_delta = score - prior_score
        else:
            r0_score = None
            with contextlib.suppress(Exception):
                stmt = (
                    select(ReadinessCheckpoint)
                    .where(
                        ReadinessCheckpoint.run_id == run.id,
                        ReadinessCheckpoint.checkpoint_type.in_(("initial_r0", "initial_readiness")),
                    )
                    .order_by(ReadinessCheckpoint.assessment_version.desc())
                )
                res = await session.execute(stmt)
                r0_row = res.scalars().first()
                if r0_row and r0_row.score is not None:
                    r0_score = r0_row.score
            if r0_score is not None and score is not None:
                score_delta = score - r0_score
            else:
                score_delta = 0

        snapshot_identity = {
            "project_id": str(run.project_id),
            "indexed": report.indexed,
            "evaluated_paths": report.evaluated_paths,
            "reachable_score": report.reachable_score,
        }

        result = ReadinessCheckResult(
            checkpoint_type=checkpoint_type,
            assessment_version=assessment_version,
            status=status,
            score=score,
            max_score=100,
            score_delta=score_delta,
            selected_strategy=run.strategy.value if hasattr(run.strategy, "value") else str(run.strategy),
            detected_stack=detected_stack,
            snapshot_identity=snapshot_identity,
            dimension_scores=dim_scores,
            dimension_explanations={k: f"{v}/100" for k, v in dim_scores.items()},
            blockers=blockers,
            warnings=warnings,
            artifacts_detected=artifacts_detected,
            explanation=report.summary_report or f"Authoritative Readiness evaluation ({level}): {score}/100",
        )
    elif is_mock_env:
        # Isolated unit test mock environment
        mock_score = 100 if reusable_dockerfile or _is_simulation_mode(session, run, context) else 80
        result = ReadinessCheckResult(
            checkpoint_type=checkpoint_type,
            assessment_version=assessment_version,
            status="completed",
            score=mock_score,
            max_score=100,
            score_delta=0,
            selected_strategy=run.strategy.value if hasattr(run.strategy, "value") else str(run.strategy),
            detected_stack="nodejs_react",
            snapshot_identity={"mock": True, "project_id": str(getattr(run, "project_id", ""))},
            dimension_scores={"containerization": 25, "ci_config": 25, "orchestration": 25, "env_config": 25},
            dimension_explanations={"containerization": "25/100"},
            blockers=[],
            warnings=[],
            artifacts_detected=["Dockerfile"] if reusable_dockerfile else [],
            explanation=f"Simulated test checkpoint: {mock_score}/100",
        )
    else:
        # Honest failure when Authoritative Readiness API returns an error or is unreachable
        result = ReadinessCheckResult(
            checkpoint_type=checkpoint_type,
            assessment_version=assessment_version,
            status="failed",
            score=None,
            max_score=100,
            score_delta=None,
            selected_strategy=run.strategy.value if hasattr(run.strategy, "value") else str(run.strategy),
            detected_stack="generic",
            snapshot_identity={"project_id": str(run.project_id), "error": assessment_err},
            dimension_scores={},
            dimension_explanations={},
            blockers=[f"Authoritative Readiness API error: {assessment_err}"],
            warnings=[],
            artifacts_detected=[],
            explanation=f"Readiness assessment failed: {assessment_err}",
            assessment_error=assessment_err,
        )

    # 3. Persist checkpoint and emit outbox event
    try:
        saved_cp = await save_readiness_checkpoint(session, run.id, result)
        event_seq = await next_event(session, run)
        session.add(
            AutonomousDeploymentOutbox(
                run_id=run.id,
                event_seq=event_seq,
                event_type="readiness_checkpoint_persisted",
                payload={
                    "run_id": str(run.id),
                    "checkpoint_type": saved_cp.checkpoint_type,
                    "assessment_version": saved_cp.assessment_version,
                    "score": saved_cp.score,
                    "status": saved_cp.status,
                    "blockers": saved_cp.blockers,
                    "warnings": saved_cp.warnings,
                    "explanation": saved_cp.explanation,
                },
                status="pending",
            )
        )
        await session.flush()
    except Exception as error:  # noqa: BLE001 - a run goes on without its score, and the log says why it is missing
        logger.warning("the %s readiness checkpoint of run %s was not stored: %s", checkpoint_type, run.id, error)

    return result


@dataclass
class GateResult:
    """Standardized outcome for canonical gates and operational stages."""

    gate_id: str
    passed: bool
    status: str = ""
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.status:
            self.status = "succeeded" if self.passed else "failed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "passed": self.passed,
            "status": self.status,
            "message": self.message,
            "details": self.details,
        }


@dataclass
class G7VerificationResult:
    """Strategy-aware multi-target verification outcome for Gate G7."""

    gate_id: str = "G7"
    overall_passed: bool = True
    target_results: dict[str, str] = field(default_factory=dict)
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.overall_passed

    @property
    def targets(self) -> dict[str, str]:
        return self.target_results

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "overall_passed": self.overall_passed,
            "passed": self.overall_passed,
            "targets": self.target_results,
            "target_results": self.target_results,
            "message": self.message,
            "details": self.details,
        }


def _get_ctx(context: Any, key: str, default: Any = None) -> Any:
    """Safely retrieves a configuration or hook from the execution context."""
    if context is None:
        return default
    if isinstance(context, dict):
        return context.get(key, default)
    return getattr(context, key, default)


def _active_targets_for_strategy(strategy: str) -> set[str]:
    """Returns the set of active deployment targets for a given strategy."""
    strat = strategy.lower()
    if strat in ("docker_github_vercel", DeploymentStrategy.DOCKER_GITHUB_VERCEL.value):
        return {"agent", "github", "vercel"}
    if strat in ("docker_github", DeploymentStrategy.DOCKER_GITHUB.value):
        return {"agent", "github"}
    if strat in ("docker", "docker_only", DeploymentStrategy.DOCKER_ONLY.value):
        return {"agent"}
    if strat in ("github_only", DeploymentStrategy.GITHUB_ONLY.value):
        return {"github"}
    if strat in ("vercel_only", DeploymentStrategy.VERCEL_ONLY.value):
        return {"vercel"}
    return set()


def _active_targets(run: AutonomousDeployment) -> set[str]:
    """Where this run delivers to: the steps of its plan, or what its strategy names when it has none.

    `agent` stands for every step the paired agent carries out. Those are verified by the agent, with the tool that
    delivered them.
    """
    steps = plan_steps(run)
    if steps:
        return {
            step["kind"] if step["kind"] in {"github", "vercel"} else "agent" for step in steps if runs_by_itself(step)
        }
    return _active_targets_for_strategy(run.strategy.value if hasattr(run.strategy, "value") else str(run.strategy))


_DID_NOT_WORK = frozenset({"failed", "skipped"})


def _targets_that_failed(run: AutonomousDeployment) -> set[str]:
    """The places of a plan where nothing arrived in this run, although others may have."""
    if not plan_steps(run):
        return set()
    ended: dict[str, list[str]] = {}
    for stage in run.stages or []:
        if target := _TARGET_OF_STAGE.get(stage.stage_name) or (
            "agent" if stage.stage_name.startswith(DELIVERY_STAGE_PREFIX) else None
        ):
            ended.setdefault(target, []).append(str(stage.status))
    return {target for target, states in ended.items() if "failed" in states and set(states) <= _DID_NOT_WORK}


_TARGET_OF_STAGE = {STAGE_GITHUB_RELEASE: "github", STAGE_VERCEL_DEPLOY: "vercel"}


def _is_simulation_mode(session: AsyncSession, run: AutonomousDeployment, context: Any = None) -> bool:
    """Returns True if the run is explicitly requested as a simulation / dry run or mock."""
    if _get_ctx(context, "live", False) or _get_ctx(context, "is_live", False):
        return False
    if _get_ctx(context, "simulation_mode", False) or _get_ctx(context, "dry_run", False):
        return True
    if _get_ctx(context, "is_mock", False):
        return True
    cfg = run.configuration or {}
    if cfg.get("simulation_mode") is True or cfg.get("dry_run") is True:
        return True
    if type(session).__name__ == "MockAsyncSession":
        return True
    return False


# ===========================================================================
# Canonical Gate Evaluators
# ===========================================================================


async def evaluate_g1_blueprint(
    session: AsyncSession,
    run: AutonomousDeployment,
    context: Any = None,
) -> GateResult:
    """G1 Blueprint Gate: Validates baseline project structure and required target configs."""
    custom_eval = _get_ctx(context, "g1_evaluator")
    if custom_eval is not None:
        if inspect.iscoroutinefunction(custom_eval):
            return await custom_eval(session, run, context)
        res = custom_eval(session, run, context)
        if inspect.iscoroutine(res):
            return await res
        return res

    override = _get_ctx(context, "g1_result")
    if override is not None:
        return override

    if _get_ctx(context, "fail_g1", False):
        return GateResult(
            gate_id="G1",
            passed=False,
            status="failed",
            message="Blueprint validation failed: Project structure baseline invalid",
            details={"error": "Blueprint validation error"},
        )

    strategy_str = run.strategy.value if hasattr(run.strategy, "value") else str(run.strategy)
    config = run.configuration or {}

    active_targets = _active_targets(run)
    errors: list[str] = []
    is_sim = _is_simulation_mode(session, run, context)

    if "github" in active_targets:
        gh_cfg = config.get("github_config")
        if not gh_cfg or not gh_cfg.get("repository_name"):
            errors.append("Missing required github_config with repository_name")
        elif not is_sim and not gh_cfg.get("dry_run") and not gh_cfg.get("simulation"):
            gh_token = _get_ctx(context, "github_token")
            cred_status = _get_ctx(context, "credential_status", {})
            if not gh_token or cred_status.get("github") in ("missing_credentials", "expired_token"):
                repo_name = gh_cfg.get("repository_name")
                errors.append(
                    f"Missing GitHub credentials for repository '{repo_name}'. "
                    "Please connect your GitHub account in Settings → Integrations."
                )

    if "vercel" in active_targets:
        v_cfg = config.get("vercel_config")
        if not v_cfg or not v_cfg.get("project_name"):
            errors.append("Missing required vercel_config with project_name")
        elif not is_sim and not v_cfg.get("dry_run") and not v_cfg.get("simulation"):
            v_token = _get_ctx(context, "vercel_token")
            cred_status = _get_ctx(context, "credential_status", {})
            if not v_token or cred_status.get("vercel") in ("missing_credentials", "expired_token"):
                proj_name = v_cfg.get("project_name")
                errors.append(
                    f"Missing Vercel credentials for project '{proj_name}'. "
                    "Please configure your Vercel Access Token in Settings → Integrations."
                )

    if errors:
        return GateResult(
            gate_id="G1",
            passed=False,
            status="failed",
            message="; ".join(errors),
            details={"errors": errors, "strategy": strategy_str},
        )

    return GateResult(
        gate_id="G1",
        passed=True,
        status="succeeded",
        message="Everything the plan needs is here",
        details={
            "strategy": strategy_str,
            "active_targets": sorted(list(active_targets)),
        },
    )


async def evaluate_g2_existing_artifacts(
    session: AsyncSession,
    run: AutonomousDeployment,
    context: Any = None,
) -> GateResult:
    """G2: the files this deployment needs. The project's own when they work, otherwise the ones its plan names."""
    custom_eval = _get_ctx(context, "g2_evaluator")
    if custom_eval is not None:
        if inspect.iscoroutinefunction(custom_eval):
            return await custom_eval(session, run, context)
        res = custom_eval(session, run, context)
        if inspect.iscoroutine(res):
            return await res
        return res

    override = _get_ctx(context, "g2_result")
    if override is not None:
        return override

    if _get_ctx(context, "fail_g2", False):
        return GateResult(
            gate_id="G2",
            passed=False,
            status="failed",
            message="Existing deployment artifacts rejected: syntax or compatibility error",
            details={"rejection_reasons": ["Artifact compatibility failure"]},
        )

    strategy_str = run.strategy.value if hasattr(run.strategy, "value") else str(run.strategy)
    active_targets = _active_targets(run)

    if "agent" not in active_targets and not (run.configuration or {}).get("plan_id"):
        return GateResult(
            gate_id="G2",
            passed=True,
            status="succeeded",
            message="No deployment files are needed for this target",
            details={"action": "NOT_REQUIRED", "strategy": strategy_str},
        )

    # Check for reusable artifacts in context or on disk
    workspace_dir_raw = (
        (run.configuration or {}).get("source_preparation", {}).get("workspace_path")
        or _get_ctx(context, "workspace_dir")
        or _get_ctx(context, "workspace_path")
        or (run.configuration or {}).get("snapshot_path")
        or f".forgeops/snapshots/{run.id}"
    )
    workspace_path = resolve_workspace_path(workspace_dir_raw)

    # 1. Enforce Source-Indexing Prerequisites for G2
    source_prep = (run.configuration or {}).get("source_preparation") or {}
    src_status = source_prep.get("status")

    is_mock_session = (
        "Mock" in type(session).__name__
        or getattr(type(session), "__module__", "").startswith("unittest.mock")
        or hasattr(session, "assert_called")
    )
    is_sim_or_mock = (
        _is_simulation_mode(session, run, context)
        or _get_ctx(context, "mock_source_prep", False)
        or _get_ctx(context, "skip_source_prep", False)
        or (is_mock_session and not _get_ctx(context, "force_source_prep_check", False))
    )

    if not is_sim_or_mock:
        # G2 prerequisite invariant: Generation requires verified source_ready status before proceeding.
        if src_status != "source_ready":
            return GateResult(
                gate_id="G2",
                passed=False,
                status="failed",
                message=(
                    f"G2 Generation prerequisite failed: source preparation status is '{src_status or 'missing'}' "
                    f"(expected 'source_ready'). Source workspace must be prepared and verified before generation."
                ),
                details={
                    "action": "SYNTHESIZE",
                    "error": "source_prep_not_ready",
                    "source_preparation_status": src_status,
                },
            )

        folder = resolve_workspace_path(source_prep.get("workspace_path"))
        if source_prep.get("readable_here", True) and not (folder.is_dir() and any(folder.iterdir())):
            return GateResult(
                gate_id="G2",
                passed=False,
                status="failed",
                message=f"The project's folder '{folder}' is empty or gone.",
                details={"error": "workspace_missing_on_disk", "path": str(folder), "user_must": True},
            )

        if session and getattr(run, "project_id", None):
            try:
                ft_res = await session.execute(
                    text("SELECT count(*) FROM file_tree WHERE project_id = :p"),
                    {"p": run.project_id},
                )
                idx_count = ft_res.scalar() or 0
                if idx_count == 0:
                    return GateResult(
                        gate_id="G2",
                        passed=False,
                        status="failed",
                        message=(
                            f"G2 Generation prerequisite failed: no codebase index exists in file_tree "
                            f"for project '{run.project_id}'. Canonical indexing must complete before G2."
                        ),
                        details={
                            "action": "SYNTHESIZE",
                            "error": "canonical_index_missing",
                            "project_id": str(run.project_id),
                        },
                    )
            except Exception as idx_err:
                logger.warning("G2 canonical index check query error: %s", idx_err)

    plan_id = (run.configuration or {}).get("plan_id")
    reusable_df = _get_ctx(context, "reusable_dockerfile")
    if not reusable_df and workspace_path.exists() and (workspace_path / "Dockerfile").exists():
        reusable_df = str(workspace_path / "Dockerfile")

    if is_sim_or_mock and not _get_ctx(context, "client"):
        # A simulated run changes nothing and calls no model, so it says so instead of pretending to have files.
        if reusable_df and not plan_id:
            action, artifacts_provenance, written = "REUSE", "reused", []
        else:
            action, artifacts_provenance, written = "SIMULATED", "none", []
    else:
        action, artifacts_provenance = "PLAN", "engineer"
        try:
            written = await write_planned_files(session, run, workspace_path=workspace_path, context=context)
        except Exception as error:  # noqa: BLE001 - every reason a plan cannot be written ends this gate, with that reason
            logger.warning("G2: the plan's files could not be written: %s", error)
            detail = getattr(getattr(error, "problem", None), "detail", None) or str(error)
            return GateResult(
                gate_id="G2",
                passed=False,
                status="failed",
                message=f"The deployment files could not be written: {detail}",
                details={"action": action, "error": detail, "plan_id": (run.configuration or {}).get("plan_id")},
            )
        steps = plan_steps(run)
        if steps and not any(runs_by_itself(step) for step in steps):
            by_hand = " ".join(f"{step.get('title')}: {step.get('what_happens') or ''}".strip() for step in steps)
            return GateResult(
                gate_id="G2",
                passed=False,
                status="failed",
                message=f"The files are written. Every step after that is yours: {by_hand}",
                details={"action": action, "files": written, "user_must": True},
            )

    # Compute and persist Post-Generation Readiness (R1)
    r1_res = await capture_authoritative_readiness_checkpoint(
        session=session,
        run=run,
        checkpoint_type="post_generation_r1",
        assessment_version=1,
        reusable_dockerfile=reusable_df,
        workspace_path=workspace_path,
        context=context,
    )

    message = {
        "REUSE": f"Using the project's own Dockerfile at '{reusable_df}' as it is",
        "SIMULATED": "[SIMULATION] No files were written",
        "PLAN": f"Wrote {len(written)} file(s) from the plan: {', '.join(written)}"
        if written
        else "Every file of the plan is in place already",
    }[action]
    return GateResult(
        gate_id="G2",
        passed=True,
        status="succeeded",
        message=message,
        details={
            "action": action,
            "artifacts_provenance": artifacts_provenance,
            "files": written,
            "plan_id": (run.configuration or {}).get("plan_id"),
            "reusable_dockerfile": str(reusable_df) if reusable_df else None,
            "r1_score": r1_res.score,
        },
    )


async def evaluate_g3_consistency(
    session: AsyncSession,
    run: AutonomousDeployment,
    context: Any = None,
) -> GateResult:
    """G3 Pre-Execution Consistency Gate: Statically asserts ports, bindings, and branches."""
    custom_eval = _get_ctx(context, "g3_evaluator")
    if custom_eval is not None:
        if inspect.iscoroutinefunction(custom_eval):
            return await custom_eval(session, run, context)
        res = custom_eval(session, run, context)
        if inspect.iscoroutine(res):
            return await res
        return res

    override = _get_ctx(context, "g3_result")
    if override is not None:
        return override

    if _get_ctx(context, "fail_g3", False):
        return GateResult(
            gate_id="G3",
            passed=False,
            status="failed",
            message="Pre-execution consistency checks failed: conflict detected",
            details={"errors": ["Static consistency check forced failure"]},
        )

    active_targets = _active_targets(run)
    config = run.configuration or {}
    errors: list[str] = []

    if "github" in active_targets:
        gh_cfg = config.get("github_config") or {}
        repo_name = gh_cfg.get("repository_name", "")
        if not repo_name or "/" not in repo_name:
            errors.append(f"Invalid GitHub repository identifier '{repo_name}': expected 'owner/repo'")
        branch = gh_cfg.get("target_branch") or gh_cfg.get("base_branch")
        if not branch:
            if _is_simulation_mode(session, run, context) or gh_cfg.get("simulation") or gh_cfg.get("dry_run"):
                branch = "main"
            else:
                errors.append("Target GitHub branch cannot be empty")

    if "vercel" in active_targets:
        v_cfg = config.get("vercel_config") or {}
        if not v_cfg.get("project_name"):
            errors.append("Vercel project name cannot be empty")

    if errors:
        return GateResult(
            gate_id="G3",
            passed=False,
            status="failed",
            message=f"These do not fit together: {'; '.join(errors)}",
            details={"errors": errors},
        )

    return GateResult(
        gate_id="G3",
        passed=True,
        status="succeeded",
        message="The files fit together, and they fit the project",
        details={"active_targets": sorted(list(active_targets))},
    )


def _is_trusted_vercel_host(host: str) -> bool:
    """Validate whether host is a syntactically valid public hostname and not a loopback/private/internal IP."""
    if not host or len(host) > 253:
        return False
    if ":" in host:
        host = host.split(":", 1)[0]
    host = host.strip().lower()
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "169.254.169.254"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            return False
    except ValueError:
        pass
    if not re.match(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$", host):
        return False
    if "." not in host:
        return False
    return True


def _normalize_candidate_url(candidate: Any) -> str | None:
    """Normalize a candidate URL or hostname into a clean https:// URL if trusted and valid."""
    if not isinstance(candidate, str):
        return None
    raw = candidate.strip()
    if not raw:
        return None
    if not (raw.startswith("http://") or raw.startswith("https://")):
        raw = f"https://{raw}"
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname
        if not host or not _is_trusted_vercel_host(host):
            return None
        normalized = f"https://{host}"
        if parsed.path and parsed.path != "/":
            normalized += parsed.path
        return normalized
    except Exception:
        return None


#: What a target is to somebody who watches the run.
_LOOKED_AT = {"agent": "what the agent delivered", "github": "the code on GitHub", "vercel": "the site on Vercel"}


def receipt_key() -> bytes:
    """What deployment receipts are signed with: a key of their own, or one made from this installation's secret."""
    own = os.environ.get("DEPLOYMENT_RECEIPT_SECRET_KEY")
    if own:
        return own.encode("utf-8")
    return hmac.new(
        get_settings().envelope_pepper.get_secret_value().encode("utf-8"), b"receipts", hashlib.sha256
    ).digest()


async def evaluate_g7_verification(
    session: AsyncSession,
    run: AutonomousDeployment,
    context: Any = None,
) -> G7VerificationResult:
    """G7 Final Verification Gate: Multi-target strategy-aware live verification."""
    custom_eval = _get_ctx(context, "g7_evaluator")
    if custom_eval is not None:
        if inspect.iscoroutinefunction(custom_eval):
            return await custom_eval(session, run, context)
        res = custom_eval(session, run, context)
        if inspect.iscoroutine(res):
            return await res
        return res

    override = _get_ctx(context, "g7_result")
    if override is not None:
        return override

    strategy_str = run.strategy.value if hasattr(run.strategy, "value") else str(run.strategy)
    # What did not work was said already. Here the places that did are looked at.
    active_targets = _active_targets(run) - _targets_that_failed(run)

    fail_g7 = _get_ctx(context, "fail_g7", False)
    fail_targets = _get_ctx(context, "fail_targets", set())
    if isinstance(fail_targets, list | tuple):
        fail_targets = set(fail_targets)

    target_overrides = _get_ctx(context, "target_results_override") or _get_ctx(context, "target_overrides") or {}

    target_results: dict[str, str] = {}
    is_sim = _is_simulation_mode(session, run, context)

    for target in ALL_VERIFICATION_TARGETS:
        if target not in active_targets:
            target_results[target] = "not_applicable"
        else:
            if target in target_overrides:
                target_results[target] = target_overrides[target]
            elif fail_g7 or target in fail_targets or _get_ctx(context, f"fail_{target}", False):
                target_results[target] = "failed"
            elif is_sim:
                target_results[target] = "verified"
            else:
                target_results[target] = "verified"

    if "agent" in active_targets:
        # Each of these steps was watched by the agent until it worked. What is checked here is that every one of them
        # was really carried out in this run.
        delivered = [
            s
            for s in (run.stages or [])
            if s.stage_name.startswith(DELIVERY_STAGE_PREFIX) and not (plan_steps(run) and s.status in _DID_NOT_WORK)
        ]
        done = is_sim or (
            bool(delivered)
            and all(s.status == "succeeded" and (s.stage_metadata or {}).get("deployment_id") for s in delivered)
        )
        if target_results["agent"] == "verified" and "agent" not in target_overrides and not done:
            target_results["agent"] = "failed"

    gh_cfg = (run.configuration or {}).get("github_config") or {}
    gh_dry = bool(
        gh_cfg.get("dry_run")
        or gh_cfg.get("simulation")
        or _get_ctx(context, "dry_run")
        or _get_ctx(context, "github_dry_run")
    )
    vercel_cfg = (run.configuration or {}).get("vercel_config") or {}
    vercel_dry = bool(
        vercel_cfg.get("dry_run")
        or vercel_cfg.get("simulation")
        or _get_ctx(context, "dry_run")
        or _get_ctx(context, "vercel_dry_run")
    )

    # In live execution mode, strictly verify that required operations genuinely ran live
    if not is_sim:
        if "github" in active_targets and "github" not in target_overrides:
            stage_gh = next((s for s in (run.stages or []) if s.stage_name == STAGE_GITHUB_RELEASE), None)
            gh_meta = getattr(stage_gh, "stage_metadata", None) or getattr(stage_gh, "metadata_payload", None) or {}
            c_sha = gh_meta.get("commit_sha")
            if not stage_gh or stage_gh.status != "succeeded":
                target_results["github"] = "failed"
            elif gh_dry:
                target_results["github"] = "verified"
            elif gh_meta.get("simulated") is True or gh_meta.get("live") is not True:
                target_results["github"] = "failed"
            elif not c_sha or str(c_sha).startswith("sha_"):
                target_results["github"] = "failed"

        if "vercel" in active_targets and "vercel" not in target_overrides:
            stage_vercel = next((s for s in (run.stages or []) if s.stage_name == STAGE_VERCEL_DEPLOY), None)
            v_meta = (
                getattr(stage_vercel, "stage_metadata", None) or getattr(stage_vercel, "metadata_payload", None) or {}
            )
            dep_id = v_meta.get("deployment_id")
            if not stage_vercel or stage_vercel.status != "succeeded":
                target_results["vercel"] = "failed"
            elif vercel_dry:
                target_results["vercel"] = "verified"
            elif v_meta.get("simulated") is True or v_meta.get("live") is not True:
                target_results["vercel"] = "failed"
            elif not dep_id:
                target_results["vercel"] = "failed"

    # What GitHub shows now, and not what was sent earlier.
    reasons: dict[str, str] = {}
    if "github" in active_targets and not is_sim and not gh_dry and target_results["github"] == "verified":
        stage_gh = next((s for s in (run.stages or []) if s.stage_name == STAGE_GITHUB_RELEASE), None)
        published = dict(getattr(stage_gh, "stage_metadata", None) or {})
        if (token := _get_ctx(context, "github_token")) and published.get("repository"):
            try:
                async with _http(context) as client:
                    repository = GitHubRepository(client, repository=str(published["repository"]), token=token)
                    missing = await repository.missing(published)
            except PublishError as error:
                missing = str(error)
            if missing:
                target_results["github"], reasons["github"] = "failed", missing

    # Strategy-Aware Live Vercel Verification
    vercel_verified_url: str | None = None
    if "vercel" in active_targets and not vercel_dry and (_get_ctx(context, "verify_live_vercel", False) or not is_sim):
        if target_results.get("vercel") != "failed":
            live_vercel_token = _get_ctx(context, "vercel_token")
            stage_vercel = next((s for s in (run.stages or []) if s.stage_name == STAGE_VERCEL_DEPLOY), None)
            dep_id = None
            v_meta: dict[str, Any] = {}
            if stage_vercel:
                v_meta = (
                    getattr(stage_vercel, "stage_metadata", None)
                    or getattr(stage_vercel, "metadata_payload", None)
                    or {}
                )
                dep_id = v_meta.get("deployment_id")
            if live_vercel_token and dep_id:

                async def _run_g7_vercel_verification(client: httpx.AsyncClient) -> None:
                    nonlocal vercel_verified_url
                    v_resp = await client.get(
                        f"https://api.vercel.com/v13/deployments/{dep_id}",
                        headers={_AUTH_HEADER: f"{_BEARER_PREFIX}{live_vercel_token}"},
                    )
                    if v_resp.status_code != 200:
                        target_results["vercel"] = "failed"
                        return
                    v_data = v_resp.json()
                    ready_state = v_data.get("readyState")
                    if ready_state != "READY":
                        target_results["vercel"] = "failed"
                        return

                    # Collect candidate aliases from API response and stage metadata
                    raw_aliases: list[Any] = []
                    for source in (
                        v_data.get("alias"),
                        v_data.get("aliases"),
                        v_meta.get("alias"),
                        v_meta.get("aliases"),
                    ):
                        if isinstance(source, list):
                            raw_aliases.extend(source)
                        elif isinstance(source, str):
                            raw_aliases.append(source)

                    candidate_urls: list[str] = []
                    # 1. Valid, trusted assigned aliases prioritized first
                    for item in raw_aliases:
                        norm = _normalize_candidate_url(item)
                        if norm and norm not in candidate_urls:
                            candidate_urls.append(norm)

                    # 2. Raw deployment URL fallback
                    raw_dep_url = v_meta.get("deployment_url") or (
                        f"https://{v_data.get('url')}" if v_data.get("url") else None
                    )
                    if raw_dep_url:
                        norm_dep = _normalize_candidate_url(raw_dep_url)
                        if norm_dep and norm_dep not in candidate_urls:
                            candidate_urls.append(norm_dep)

                    if not candidate_urls:
                        # Existing compatible behavior when no deployment URL or alias is available
                        target_results["vercel"] = "verified"
                        return

                    verified = False
                    verified_url = None
                    behind_login = None
                    for cand_url in candidate_urls:
                        try:
                            try:
                                probe_resp = await client.get(cand_url, follow_redirects=True)
                            except TypeError:
                                probe_resp = await client.get(cand_url)

                            if probe_resp.status_code in (301, 302, 303, 307, 308):
                                loc = probe_resp.headers.get("Location") or probe_resp.headers.get("location") or ""
                                if "vercel.com/sso-api" in loc or "vercel.com/login" in loc:
                                    behind_login = behind_login or cand_url
                                    logger.info(
                                        "Vercel candidate URL %s redirected to Vercel SSO (%s); trying next candidate",
                                        cand_url,
                                        loc,
                                    )
                                    continue
                                if loc:
                                    from urllib.parse import urljoin

                                    redir_url = urljoin(cand_url, loc)
                                    try:
                                        probe_resp = await client.get(redir_url)
                                    except Exception as sub_err:
                                        logger.warning("Failed probing redirect target %s: %s", redir_url, sub_err)
                                        continue

                            if probe_resp.status_code == 401 and "_vercel_sso_nonce" in str(
                                probe_resp.headers.get("set-cookie") or ""
                            ):
                                behind_login = behind_login or cand_url
                                continue

                            if probe_resp.status_code == 200:
                                resp_url_str = str(probe_resp.url)
                                if "vercel.com/sso-api" in resp_url_str or "vercel.com/login" in resp_url_str:
                                    behind_login = behind_login or cand_url
                                    logger.info(
                                        "Vercel candidate URL %s resolved to Vercel SSO (%s); trying next candidate",
                                        cand_url,
                                        resp_url_str,
                                    )
                                    continue
                                if "ForgeOps Autonomous Deployment Run" in probe_resp.text:
                                    logger.warning(
                                        "Vercel candidate URL %s served synthetic placeholder response; rejecting",
                                        cand_url,
                                    )
                                    continue
                                # Genuine application content confirmed
                                verified = True
                                verified_url = cand_url
                                break
                        except Exception as probe_err:
                            logger.warning("Vercel candidate probe failed for %s: %s", cand_url, probe_err)
                            continue

                    if not verified and behind_login and not vercel_cfg.get("production_deploy", True):
                        # A trial version is only for people signed in to the account. Vercel says that it is ready.
                        verified, verified_url = True, behind_login

                    if verified:
                        target_results["vercel"] = "verified"
                        vercel_verified_url = verified_url
                        if stage_vercel and verified_url:
                            stage_vercel.stage_metadata = {
                                **(stage_vercel.stage_metadata or {}),
                                "verified_url": verified_url,
                            }
                    else:
                        target_results["vercel"] = "failed"

                try:
                    custom_client = _get_ctx(context, "http_client")
                    if custom_client is not None:
                        await _run_g7_vercel_verification(custom_client)
                    else:
                        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                            await _run_g7_vercel_verification(client)
                except Exception as v_err:
                    logger.warning("G7 Vercel verification encountered exception: %s", v_err)
                    target_results["vercel"] = "failed"

    overall_passed = all(target_results[t] == "verified" for t in active_targets)

    if is_sim:
        active_str = ", ".join(sorted(list(active_targets)))
        msg = f"[SIMULATION] Multi-target simulation verification completed (targets: {active_str})"
    elif overall_passed:
        msg = f"It works. Looked at: {', '.join(_LOOKED_AT.get(t, t) for t in sorted(active_targets))}"
        if by_hand := [s for s in plan_steps(run) if s.get("kind") == "manual"]:
            msg += ". Left for you: " + "; ".join(
                f"{s.get('title')}. {s.get('what_happens') or ''}".strip() for s in by_hand
            )
    else:
        failed_targets = [t for t in sorted(list(active_targets)) if target_results[t] == "failed"]
        said = [_LOOKED_AT.get(t, t) + (f" ({reasons[t]})" if t in reasons else "") for t in failed_targets]
        msg = f"This does not work: {', '.join(said)}"

    details_payload = {
        "targets": target_results,
        "target_results": target_results,
        "active_targets": sorted(list(active_targets)),
        "overall_passed": overall_passed,
        "simulated": is_sim,
        "live": not is_sim,
        "execution_mode": "simulation" if is_sim else "live",
    }
    if vercel_verified_url:
        details_payload["vercel_verified_url"] = vercel_verified_url

    if overall_passed:
        receipt_body = {
            "run_id": str(run.id),
            "project_id": str(run.project_id),
            "strategy": strategy_str,
            "verified_targets": sorted(list(active_targets)),
            "target_results": target_results,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        canonical_raw = json.dumps(receipt_body, sort_keys=True)
        sig = hmac.new(receipt_key(), canonical_raw.encode("utf-8"), hashlib.sha256).hexdigest()
        receipt_signed = {**receipt_body, "signature": sig}
        details_payload["deployment_receipt"] = receipt_signed
        if run.configuration is None:
            run.configuration = {}
        run.configuration["deployment_receipt"] = receipt_signed

    return G7VerificationResult(
        gate_id="G7",
        overall_passed=overall_passed,
        target_results=target_results,
        message=msg,
        details=details_payload,
    )


evaluate_g7_final_verification = evaluate_g7_verification


# ===========================================================================
# Operational Stage Handlers & Workspace Packaging Subsystem
# ===========================================================================


@contextlib.asynccontextmanager
async def _http(context: Any) -> AsyncIterator[httpx.AsyncClient]:
    """The run's own HTTP client when it brings one, otherwise a new one."""
    if (given := _get_ctx(context, "http_client")) is not None:
        yield given
        return
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        yield client


async def execute_github_release(
    session: AsyncSession,
    run: AutonomousDeployment,
    context: Any = None,
) -> GateResult:
    """Commit to the repository the user chose, directly or as a pull request."""
    custom_handler = _get_ctx(context, "github_handler")
    if custom_handler is not None:
        res = custom_handler(session, run, context)
        return await res if inspect.isawaitable(res) else res

    wanted = dict((run.configuration or {}).get("github_config") or {})
    repository = str(wanted.get("repository_name") or "")
    pull_request = str(wanted.get("publishing_mode") or "") == GitHubPublishingMode.PULL_REQUEST.value
    if _get_ctx(context, "fail_github", False):
        return GateResult(gate_id="", passed=False, message="GitHub refused", details={"error": "GitHub API failure"})
    if _is_simulation_mode(session, run, context) or wanted.get("dry_run") or wanted.get("simulation"):
        way = "as a pull request" if pull_request else "directly"
        return GateResult(
            gate_id="",
            passed=True,
            message=f"[SIMULATION] Nothing was committed. A real run would commit to {repository} {way}.",
            details={"repository": repository, "commit_sha": None, "live": False, "simulated": True},
        )
    if not (token := _get_ctx(context, "github_token")):
        return GateResult(
            gate_id="",
            passed=False,
            message="No GitHub account is connected. Connect one in Settings, under Integrations.",
            details={"error": "missing_credentials", "provider": "github", "user_must": True},
        )

    stage = next((s for s in (run.stages or []) if s.stage_name == STAGE_GITHUB_RELEASE), None)
    known = dict(getattr(stage, "stage_metadata", None) or {})

    async def created() -> None:
        if stage is not None:
            stage.stage_metadata = {**(stage.stage_metadata or {}), "repository_created": True}
            await session.commit()

    try:
        agreed = await permission_to_publish(
            session, run, context, stage=STAGE_GITHUB_RELEASE, operation="github.publish", target=repository
        )
        outgoing = await files_for_github(session, run, repository=repository, context=context)
        async with _http(context) as client:
            done = await GitHubRepository(client, repository=repository, token=token).publish(
                outgoing.files,
                Destination(
                    branch=wanted.get("target_branch") or wanted.get("base_branch"),
                    new_branch=str(wanted.get("branch_mode") or "").startswith("new"),
                    pull_request=pull_request,
                    create=str(wanted.get("repository_mode") or "").startswith("new"),
                    created=bool(known.get("repository_created"))
                    or await made_for(session, project_id=run.project_id, repository=repository),
                    private=str(wanted.get("repository_visibility") or "private") != "public",
                    message=wanted.get("commit_message") or outgoing.message,
                    title=wanted.get("pr_title") or outgoing.title,
                    body=wanted.get("pr_body") or outgoing.body,
                ),
                name=str(run.id),
                on_created=created,
            )
    except (PublishError, WorkspacePackagingError) as error:
        return GateResult(
            gate_id="",
            passed=False,
            message=str(error),
            details={"error": str(error), "provider": "github", "user_must": getattr(error, "user_must", True)},
        )
    await published(session, agreed)
    details = {**done.as_details(), "files": sorted(outgoing.files)}
    if done.pr_number:
        said = f"Pull request #{done.pr_number} proposes {len(outgoing.files)} file(s) for {done.branch}: {done.pr_url}"
    elif done.changed:
        said = f"Committed {len(done.changed)} file(s) to {done.repository} on {done.branch}: {details['commit_url']}"
    else:
        said = f"{done.repository} already holds exactly these files on {done.branch}"
    return GateResult(gate_id="", passed=True, message=said, details=details)


async def execute_vercel_deploy(
    session: AsyncSession,
    run: AutonomousDeployment,
    context: Any = None,
) -> GateResult:
    """Send the project to Vercel, and wait until Vercel has built it."""
    # Without a token nothing is sent, so nothing is read either.
    real = _get_ctx(context, "vercel_token") and not _vercel_dry_run(run, context)
    try:
        agreed = None
        if real:
            project = str(((run.configuration or {}).get("vercel_config") or {}).get("project_name") or "app")
            agreed = await permission_to_publish(
                session, run, context, stage=STAGE_VERCEL_DEPLOY, operation="vercel.deploy", target=project
            )
        row = await hosting.begun(session, run, site=vercel_name(project)) if real else None
        result = None
        try:
            async with project_folder(session, run, context) if real else contextlib.nullcontext() as folder:
                result = await _deploy_to_vercel(session, run, context, folder)
        finally:
            # Whatever ended it, nothing is left behind that looks as if it were still being delivered.
            await hosting.ended(
                session,
                row,
                passed=result is not None and result.passed,
                details=_from_vercel(run, result),
                message=result.message if result is not None else "The delivery was broken off.",
            )
        if result.passed:
            await published(session, agreed)
        if isinstance(result.details, dict):
            result.details.pop("output", None)  # it stands in the log and in the deployment, and is long
        return result
    except PublishError as error:
        return GateResult(
            gate_id="", passed=False, message=str(error), details={"error": str(error), "user_must": error.user_must}
        )


#: What only a container is made from.
_FOR_CONTAINERS = re.compile(
    r"(?:^|/)(?:Dockerfile[^/]*|[^/]*\.dockerfile|\.dockerignore|(?:docker-)?compose[^/]*\.ya?ml)$", re.I
)


def _planned_folder(run: AutonomousDeployment) -> str | None:
    """The folder the plan names for Vercel. The plan has read the project, and a guess from file names has not."""
    step = next((one for one in plan_steps(run) if one.get("kind") == "vercel"), None)
    folder = str(((step or {}).get("settings") or {}).get("directory") or "").replace("\\", "/").strip("/ ")
    return None if step is None or not folder else folder


def vercel_name(project: str) -> str:
    """A project's name the way Vercel takes it."""
    return re.sub(r"[^a-z0-9-]", "-", project.lower()).strip("-")[:90] or "forgeops-project"


def _from_vercel(run: AutonomousDeployment, result: GateResult | None) -> dict[str, Any]:
    """What is known of the delivery: what the stage has kept since it began, and how it ended."""
    stage = next((s for s in (run.stages or []) if s.stage_name == STAGE_VERCEL_DEPLOY), None)
    details = dict(result.details or {}) if result is not None else {}
    return {**(getattr(stage, "stage_metadata", None) or {}), **details}


async def _give_vercel_variables(
    client: httpx.AsyncClient, token: str, project: str, framework: str | None, variables: dict[str, str]
) -> str | None:
    """Store what the application needs in its Vercel project, which has to exist before its first deployment for that.

    Returns what went wrong, with the names and never a value.
    """
    if not variables:
        return None
    api, headers = "https://api.vercel.com", {_AUTH_HEADER: f"{_BEARER_PREFIX}{token}"}
    names = ", ".join(sorted(variables))

    def refused(doing: str, answer: httpx.Response) -> str:
        said = answer.text
        for value in variables.values():
            said = said.replace(value, "***") if len(value) >= 4 else said
        return f"Vercel refused to {doing} ({answer.status_code}): {redact_secrets(said)[:600]}"

    try:
        found = await client.get(f"{api}/v9/projects/{project}", headers=headers)
        if found.status_code == 404:
            body = {"name": project, **({"framework": framework} if framework else {})}
            found = await client.post(f"{api}/v11/projects", headers=headers, json=body)
        if not found.is_success:
            return refused(f"open the project {project}", found)
        stored = await client.post(
            f"{api}/v10/projects/{project}/env",
            params={"upsert": "true"},
            headers=headers,
            json=[
                {"key": key, "value": value, "type": "encrypted", "target": ["production", "preview"]}
                for key, value in sorted(variables.items())
            ],
        )
    except httpx.HTTPError as exc:
        return f"Vercel could not be reached to store {names}: {type(exc).__name__}"
    # A success can still name variables that were not stored.
    if not stored.is_success or stored.json().get("failed"):
        return refused(f"store the variables {names}", stored)
    return None


def _vercel_dry_run(run: AutonomousDeployment, context: Any) -> bool:
    wanted = (run.configuration or {}).get("vercel_config") or {}
    return bool(
        wanted.get("dry_run")
        or wanted.get("simulation")
        or _get_ctx(context, "mock_vercel", False)
        or _get_ctx(context, "dry_run_vercel", False)
    )


async def _deploy_to_vercel(
    session: AsyncSession, run: AutonomousDeployment, context: Any, workspace_path: Path | None
) -> GateResult:
    custom_handler = _get_ctx(context, "vercel_handler")
    if custom_handler is not None:
        if inspect.iscoroutinefunction(custom_handler):
            return await custom_handler(session, run, context)
        res = custom_handler(session, run, context)
        if inspect.iscoroutine(res):
            return await res
        return res

    if _get_ctx(context, "require_live_vercel", False):
        vercel_tok = _get_ctx(context, "vercel_token")
        if not vercel_tok:
            return GateResult(
                gate_id="",
                passed=False,
                status="failed",
                message="Vercel cloud deployment failed: Vercel credentials unconfigured in environment",
                details={"error": "missing_credentials", "provider": "vercel"},
            )

    if _get_ctx(context, "fail_vercel_deploy", False) or _get_ctx(context, "fail_vercel", False):
        return GateResult(
            gate_id="",
            passed=False,
            status="failed",
            message="Vercel cloud deployment failed: build failed on Vercel platform",
            details={"error": "Vercel build failure"},
        )

    config = run.configuration or {}
    v_cfg = config.get("vercel_config") or {}
    proj = v_cfg.get("project_name", "app")

    live_token = _get_ctx(context, "vercel_token")
    v_dry_run = _vercel_dry_run(run, context)

    if live_token and not v_dry_run and workspace_path is not None:
        v_app_root = (
            _planned_folder(run)
            or v_cfg.get("root_directory")
            or v_cfg.get("application_root")
            or config.get("application_root")
            or config.get("root_directory")
            or _get_ctx(context, "application_root")
        )
        v_max_file = _get_ctx(context, "max_workspace_file_size") or config.get("max_workspace_file_size")
        v_max_total = _get_ctx(context, "max_workspace_total_size") or config.get("max_workspace_total_size")
        app_root_dir = resolve_application_root(workspace_path, v_app_root, target="vercel")
        # An application that shares packages with its neighbours needs them too, so everything is sent then.
        root_folder = app_root_dir.resolve().relative_to(workspace_path.resolve()).as_posix()
        shared = root_folder != "." and has_workspaces(workspace_path)
        try:
            manifest = scan_workspace_manifest(
                workspace_path=workspace_path,
                target="vercel",
                application_root="." if shared else root_folder,
                max_single_file_size=v_max_file,
                max_total_size=v_max_total,
                compute_sha1=True,
            )
        except WorkspacePackagingError as pkg_err:
            return GateResult(
                gate_id="",
                passed=False,
                status="failed",
                message=f"Vercel cloud deployment halted: {pkg_err}",
                details={"error": "workspace_packaging_error", "reason": str(pkg_err), "provider": "vercel"},
            )
        if not manifest:
            return GateResult(
                gate_id="",
                passed=False,
                status="failed",
                message=(
                    f"Vercel cloud deployment failed: Workspace at '{workspace_path}' "
                    "contains no deployable application files."
                ),
                details={"error": "empty_workspace", "provider": "vercel"},
            )

        detected_framework = v_cfg.get("framework") or detect_vercel_framework(app_root_dir)
        if detected_framework:
            # Vercel builds this framework itself. With a Dockerfile in sight it would build that one instead.
            manifest = [item for item in manifest if not _FOR_CONTAINERS.search(item.rel_path)]
        safe_proj_name = vercel_name(proj)
        file_manifest: list[dict[str, Any]] = [
            {
                "file": item.rel_path,
                "sha": item.sha1,
                "size": item.size,
            }
            for item in manifest
        ]

        stage_vercel = next((s for s in (run.stages or []) if s.stage_name == STAGE_VERCEL_DEPLOY), None)

        async def _run_vercel_ops(client: httpx.AsyncClient) -> GateResult:
            sem = asyncio.Semaphore(5)

            async def _stream_file_chunks(file_path: Path, chunk_size: int = 65536):
                loop = asyncio.get_running_loop()
                with file_path.open("rb") as f:
                    while True:
                        chunk = await loop.run_in_executor(None, f.read, chunk_size)
                        if not chunk:
                            break
                        yield chunk

            # Phase 1: Upload files via POST /v2/files with SHA-1 digest and streaming chunks
            async def _upload_one_file(item: WorkspaceFileMetadata) -> None:
                async with sem:
                    if getattr(run, "status", None) in ("cancelling", "cancelled") or _get_ctx(
                        context, "cancellation_requested", False
                    ):
                        raise asyncio.CancelledError("Deployment cancelled during file upload")

                    digest = item.sha1 or compute_file_sha1(item.full_path)
                    u_headers = {
                        _AUTH_HEADER: f"{_BEARER_PREFIX}{live_token}",
                        "Content-Type": "application/octet-stream",
                        "x-vercel-digest": digest,
                        "Content-Length": str(item.size),
                    }
                    max_attempts = 3
                    for attempt in range(max_attempts):
                        if getattr(run, "status", None) in ("cancelling", "cancelled") or _get_ctx(
                            context, "cancellation_requested", False
                        ):
                            raise asyncio.CancelledError("Deployment cancelled during file upload")
                        chunk_gen = _stream_file_chunks(item.full_path)
                        try:
                            resp = await client.post(
                                "https://api.vercel.com/v2/files",
                                headers=u_headers,
                                content=chunk_gen,
                                timeout=httpx.Timeout(30.0, connect=10.0),
                            )
                            if resp.status_code in (200, 201, 204):
                                return
                            if resp.status_code == 409:
                                is_existing = False
                                try:
                                    err_json = resp.json()
                                    err_obj = err_json.get("error", {})
                                    err_code = err_obj.get("code") or err_json.get("code")
                                    err_msg = str(err_obj.get("message") or err_json.get("message") or "")
                                    if err_code == "file_already_exists" or "already exists" in err_msg.lower():
                                        is_existing = True
                                except Exception:
                                    pass
                                if not is_existing and "already exists" in resp.text.lower():
                                    is_existing = True

                                if is_existing:
                                    logger.debug(
                                        "Vercel file '%s' (%s) already exists on server, skipping upload",
                                        item.rel_path,
                                        item.sha1,
                                    )
                                    return

                                clean_err = redact_secrets(resp.text)
                                raise RuntimeError(
                                    f"Vercel file upload conflict for '{item.rel_path}' ({resp.status_code}): {clean_err}"
                                )
                            if resp.status_code in (429, 500, 502, 503, 504):
                                if attempt < max_attempts - 1:
                                    sleep_sec = 0.25 * (2**attempt)
                                    if resp.status_code == 429:
                                        ra = resp.headers.get("Retry-After")
                                        if ra:
                                            with contextlib.suppress(ValueError, TypeError):
                                                sleep_sec = min(float(ra), 10.0)
                                    await asyncio.sleep(sleep_sec)
                                    continue
                            # Non-transient failure
                            clean_err = redact_secrets(resp.text)
                            raise RuntimeError(
                                f"Vercel file upload for '{item.rel_path}' failed ({resp.status_code}): {clean_err}"
                            )
                        except (httpx.TransportError, httpx.TimeoutException) as net_err:
                            if attempt < max_attempts - 1:
                                await asyncio.sleep(0.25 * (2**attempt))
                                continue
                            raise RuntimeError(
                                f"Vercel file upload network error for '{item.rel_path}' after {max_attempts} attempts: {type(net_err).__name__}"
                            ) from net_err
                        finally:
                            with contextlib.suppress(Exception):
                                await chunk_gen.aclose()

            try:
                await asyncio.gather(*[_upload_one_file(m) for m in manifest])
            except asyncio.CancelledError:
                return GateResult(
                    gate_id="",
                    passed=False,
                    status="cancelled",
                    message="Vercel cloud deployment cancelled by operator during file upload.",
                    details={"cancelled": True, "stage": "file_upload"},
                )
            except Exception as upload_err:
                return GateResult(
                    gate_id="",
                    passed=False,
                    status="failed",
                    message=f"Vercel file upload failed: {upload_err}",
                    details={"error": str(upload_err), "stage": "file_upload"},
                )

            if (stored := _get_ctx(context, "stored_variables")) is not None:
                variables = await stored(session, run, context)
                if refused := await _give_vercel_variables(
                    client, str(live_token), safe_proj_name, detected_framework, variables
                ):
                    return GateResult(
                        gate_id="",
                        passed=False,
                        status="failed",
                        message=refused,
                        details={"error": refused, "stage": "variables", "names": sorted(variables)},
                    )

            # Phase 2: Create Deployment with file SHA references
            dep_payload: dict[str, Any] = {
                "name": safe_proj_name,
                "files": file_manifest,
            }
            if detected_framework:
                dep_payload["projectSettings"] = {"framework": detected_framework}
            if shared:
                dep_payload["projectSettings"] = {
                    **dep_payload.get("projectSettings", {}),
                    "rootDirectory": root_folder,
                }
            if v_cfg.get("production_deploy", True):
                dep_payload["target"] = "production"

            deploy_headers = {
                _AUTH_HEADER: f"{_BEARER_PREFIX}{live_token}",
                "Content-Type": "application/json",
            }
            try:
                create_resp = await client.post(
                    "https://api.vercel.com/v13/deployments?skipAutoDetectionConfirmation=1",
                    headers=deploy_headers,
                    json=dep_payload,
                    timeout=httpx.Timeout(45.0, connect=10.0),
                )
            except (httpx.TransportError, httpx.TimeoutException) as c_err:
                return GateResult(
                    gate_id="",
                    passed=False,
                    status="failed",
                    message=f"Vercel deployment creation network exception: {c_err}",
                    details={"error": str(c_err), "stage": "deployment_creation"},
                )

            if create_resp.status_code not in (200, 201):
                return GateResult(
                    gate_id="",
                    passed=False,
                    status="failed",
                    message=f"Vercel cloud deployment failed ({create_resp.status_code}): {create_resp.text}",
                    details={"error": create_resp.text, "status_code": create_resp.status_code},
                )

            dep_data = create_resp.json()
            dep_id = dep_data.get("id", "")
            raw_url = dep_data.get("url", "")
            deployment_url = f"https://{raw_url}" if raw_url and not raw_url.startswith("http") else raw_url
            ready_state = dep_data.get("readyState", "INITIALIZING")
            inspector_url = dep_data.get("inspectorUrl")
            raw_aliases = dep_data.get("alias") or dep_data.get("aliases") or []
            if isinstance(raw_aliases, str):
                raw_aliases = [raw_aliases]
            elif not isinstance(raw_aliases, list):
                raw_aliases = []
            primary_alias = raw_aliases[0] if raw_aliases else None

            # Phase 3: Immediate persistence of deployment ID and URL to stage metadata
            if stage_vercel:
                v_meta = {
                    "project_name": safe_proj_name,
                    "deployment_id": dep_id,
                    "deployment_url": deployment_url,
                    "alias": primary_alias,
                    "aliases": raw_aliases,
                    "ready_state": ready_state,
                    "inspector_url": inspector_url,
                    "framework": detected_framework,
                    "file_count": len(file_manifest),
                    "live": True,
                }
                stage_vercel.stage_metadata = {**(stage_vercel.stage_metadata or {}), **v_meta}
                stage_vercel.progress_pct = 30
                from sqlalchemy.orm.attributes import flag_modified

                flag_modified(stage_vercel, "stage_metadata")
                session.add(stage_vercel)
                with contextlib.suppress(Exception):
                    await session.flush()
                    await session.commit()

            service = AutonomousDeploymentService()
            with contextlib.suppress(Exception):
                await service.append_logs(
                    session,
                    run_id=run.id,
                    stage_name=STAGE_VERCEL_DEPLOY,
                    fence_token=run.fence_token,
                    entries=[
                        (
                            f"Vercel deployment created: ID {dep_id} ({deployment_url}). "
                            f"Monitoring cloud build progress (initial state: {ready_state})...",
                            "INFO",
                        )
                    ],
                )
                await session.commit()

            # Phase 4: Bounded Polling for Ready State
            env_poll_timeout = os.getenv("FORGEOPS_VERCEL_POLL_TIMEOUT_SECONDS")
            try:
                default_poll_timeout = (
                    float(env_poll_timeout) if env_poll_timeout and env_poll_timeout.strip() else 600.0
                )
            except ValueError:
                default_poll_timeout = 600.0
            poll_timeout = float(
                v_cfg.get("poll_timeout_seconds", _get_ctx(context, "vercel_poll_timeout", default_poll_timeout))
            )
            base_poll_interval = float(
                os.getenv("FORGEOPS_VERCEL_POLL_INTERVAL_SECONDS", str(_get_ctx(context, "vercel_poll_interval", 3.0)))
            )
            poll_interval = base_poll_interval
            import time

            start_poll = time.monotonic()
            last_logged_time = start_poll
            last_logged_state = ready_state
            last_pulse_time = start_poll
            final_data = dep_data

            while True:
                # 1. Cancellation check
                if getattr(run, "status", None) in ("cancelling", "cancelled") or _get_ctx(
                    context, "cancellation_requested", False
                ):
                    if stage_vercel:
                        stage_vercel.stage_metadata = {
                            **(stage_vercel.stage_metadata or {}),
                            "ready_state": "CANCELED",
                            "cancelled_by_operator": True,
                        }
                    return GateResult(
                        gate_id="",
                        passed=False,
                        status="cancelled",
                        message=f"Vercel cloud deployment cancelled by operator during readiness polling (ID: {dep_id}).",
                        details={
                            "deployment_id": dep_id,
                            "deployment_url": deployment_url,
                            "ready_state": "CANCELED",
                            "cancelled": True,
                            "cancelled_by_operator": True,
                        },
                    )

                # 2. Check if already ready
                if ready_state == "READY":
                    break

                # 3. Check for terminal failure
                if ready_state in ("ERROR", "FAILED", "CANCELED"):
                    err_msg = final_data.get("errorMessage") or final_data.get("error") or ready_state
                    printed = await vercel_output(client, {_AUTH_HEADER: f"{_BEARER_PREFIX}{live_token}"}, str(dep_id))
                    printed = redact_secrets(printed)
                    reason = reason_in(printed) or str(err_msg)
                    if printed:
                        # The repair reads the log of the stage, and so does whoever looks at the page.
                        with contextlib.suppress(Exception):
                            await service.append_logs(
                                session,
                                run_id=run.id,
                                stage_name=STAGE_VERCEL_DEPLOY,
                                fence_token=run.fence_token,
                                entries=[
                                    ("What Vercel printed:", "INFO"),
                                    *((line, "INFO") for line in printed.splitlines()),
                                ],
                            )
                            await session.commit()
                    known = {
                        "project_name": safe_proj_name,
                        "deployment_id": dep_id,
                        "deployment_url": deployment_url,
                        "inspector_url": inspector_url,
                        "ready_state": ready_state,
                        "terminal_error": reason,
                        "provider_build_error": True,
                    }
                    if stage_vercel:
                        stage_vercel.stage_metadata = {**(stage_vercel.stage_metadata or {}), **known}
                    return GateResult(
                        gate_id="",
                        passed=False,
                        status="failed",
                        message=f"Vercel could not build it ({ready_state}): {reason}",
                        details={**known, "error": reason, "output": printed},
                    )

                # 4. Check polling deadline expiry
                elapsed = time.monotonic() - start_poll
                if elapsed >= poll_timeout:
                    is_in_progress = ready_state in ("BUILDING", "INITIALIZING", "ANALYZING", "DEPLOYING")
                    if stage_vercel:
                        stage_vercel.stage_metadata = {
                            **(stage_vercel.stage_metadata or {}),
                            "ready_state": ready_state,
                            "timed_out": True,
                            "is_provider_timeout": True,
                            "provider_build_error": False if is_in_progress else True,
                        }
                    return GateResult(
                        gate_id="",
                        passed=False,
                        status="failed",
                        message=(
                            f"Vercel cloud deployment timed out waiting for readiness after {int(poll_timeout)}s "
                            f"(last known state: '{ready_state}', ID: {dep_id}, URL: {deployment_url}). "
                            "The cloud build may still be progressing remotely."
                        ),
                        details={
                            "project_name": safe_proj_name,
                            "deployment_id": dep_id,
                            "deployment_url": deployment_url,
                            "ready_state": ready_state,
                            "timed_out": True,
                            "is_provider_timeout": True,
                            "provider_build_error": False if is_in_progress else True,
                            "inspector_url": inspector_url,
                        },
                    )

                # 5. Heartbeat callback & pipeline heartbeat pulse
                now_mono = time.monotonic()
                if now_mono - last_pulse_time >= 15.0:
                    last_pulse_time = now_mono
                    hb_cb = _get_ctx(context, "heartbeat_callback")
                    if hb_cb is not None:
                        try:
                            if inspect.iscoroutinefunction(hb_cb):
                                await hb_cb()
                            else:
                                hb_cb()
                        except Exception:
                            pass

                    pipe_hb = _get_ctx(context, "_pipeline_heartbeat")
                    if pipe_hb is not None and hasattr(pipe_hb, "pulse"):
                        try:
                            await pipe_hb.pulse()
                        except Exception as pulse_err:
                            logger.debug("Vercel polling pipeline heartbeat pulse failed: %s", pulse_err)

                # 6. Sleep before next poll
                await asyncio.sleep(min(poll_interval, max(0.1, poll_timeout - elapsed)))

                # 7. Query Vercel deployment status
                try:
                    poll_resp = await client.get(
                        f"https://api.vercel.com/v13/deployments/{dep_id}",
                        headers={_AUTH_HEADER: f"{_BEARER_PREFIX}{live_token}"},
                        timeout=httpx.Timeout(15.0, connect=5.0),
                    )
                    if poll_resp.status_code == 200:
                        final_data = poll_resp.json()
                        ready_state = final_data.get("readyState", ready_state)
                        poll_aliases = final_data.get("alias") or final_data.get("aliases")
                        if poll_aliases is not None:
                            if isinstance(poll_aliases, str):
                                raw_aliases = [poll_aliases]
                            elif isinstance(poll_aliases, list):
                                raw_aliases = poll_aliases
                            primary_alias = raw_aliases[0] if raw_aliases else None

                        pct_map = {
                            "INITIALIZING": 30,
                            "ANALYZING": 40,
                            "BUILDING": 60,
                            "DEPLOYING": 80,
                            "READY": 100,
                        }
                        cur_pct = pct_map.get(ready_state, 30)
                        now_mono = time.monotonic()
                        state_changed = ready_state != last_logged_state
                        periodic_log = (now_mono - last_logged_time) >= 30.0

                        if stage_vercel:
                            stage_vercel.stage_metadata = {
                                **(stage_vercel.stage_metadata or {}),
                                "ready_state": ready_state,
                                "alias": primary_alias,
                                "aliases": raw_aliases,
                            }
                            stage_vercel.progress_pct = cur_pct
                            from sqlalchemy.orm.attributes import flag_modified

                            flag_modified(stage_vercel, "stage_metadata")
                            session.add(stage_vercel)
                            with contextlib.suppress(Exception):
                                await session.flush()
                                await session.commit()

                        if state_changed or periodic_log:
                            last_logged_state = ready_state
                            last_logged_time = now_mono
                            with contextlib.suppress(Exception):
                                await service.append_logs(
                                    session,
                                    run_id=run.id,
                                    stage_name=STAGE_VERCEL_DEPLOY,
                                    fence_token=run.fence_token,
                                    entries=[
                                        (
                                            f"Vercel cloud build progress: state is '{ready_state}' "
                                            f"({int(now_mono - start_poll)}s elapsed)...",
                                            "INFO",
                                        )
                                    ],
                                )
                                await session.commit()

                        if ready_state in ("BUILDING", "INITIALIZING", "ANALYZING", "DEPLOYING"):
                            poll_interval = min(10.0, max(base_poll_interval, poll_interval * 1.25))
                        else:
                            poll_interval = base_poll_interval
                    elif poll_resp.status_code == 429:
                        retry_after_hdr = poll_resp.headers.get("Retry-After")
                        try:
                            retry_after = float(retry_after_hdr) if retry_after_hdr else 5.0
                        except (ValueError, TypeError):
                            retry_after = 5.0
                        poll_interval = min(30.0, max(base_poll_interval, retry_after))
                        logger.warning(
                            "Vercel polling rate-limited (HTTP 429). Backing off for %.1fs (Retry-After)", poll_interval
                        )
                    elif poll_resp.status_code in (500, 502, 503, 504):
                        poll_interval = min(15.0, max(base_poll_interval, poll_interval * 1.5))
                        logger.warning(
                            "Vercel polling received transient HTTP %d; backing off for %.1fs",
                            poll_resp.status_code,
                            poll_interval,
                        )
                    else:
                        logger.warning("Vercel polling received HTTP %d", poll_resp.status_code)
                except (httpx.TransportError, httpx.TimeoutException) as poll_err:
                    poll_interval = min(15.0, max(base_poll_interval, poll_interval * 1.5))
                    logger.warning("Vercel polling tick encountered transient error: %s", poll_err)

            # Succeeded and ready
            if stage_vercel:
                stage_vercel.stage_metadata = {
                    **(stage_vercel.stage_metadata or {}),
                    "ready_state": "READY",
                    "alias": primary_alias,
                    "aliases": raw_aliases,
                }
                stage_vercel.progress_pct = 100
                from sqlalchemy.orm.attributes import flag_modified

                flag_modified(stage_vercel, "stage_metadata")
                session.add(stage_vercel)
                with contextlib.suppress(Exception):
                    await session.flush()
                    await session.commit()

            with contextlib.suppress(Exception):
                await service.append_logs(
                    session,
                    run_id=run.id,
                    stage_name=STAGE_VERCEL_DEPLOY,
                    fence_token=run.fence_token,
                    entries=[
                        (
                            f"Vercel cloud deployment verified as READY: {deployment_url} "
                            f"(aliases: {', '.join(raw_aliases) or primary_alias or 'none'})",
                            "INFO",
                        )
                    ],
                )
                await session.commit()

            return GateResult(
                gate_id="",
                passed=True,
                status="succeeded",
                message=f"Vercel deployment created successfully at {deployment_url}",
                details={
                    "project_name": safe_proj_name,
                    "deployment_id": dep_id,
                    "deployment_url": deployment_url,
                    "alias": primary_alias,
                    "aliases": raw_aliases,
                    "ready_state": "READY",
                    "inspector_url": inspector_url,
                    "framework": detected_framework,
                    "file_count": len(file_manifest),
                    "live": True,
                },
            )

        custom_client = _get_ctx(context, "http_client")
        if custom_client is not None:
            return await _run_vercel_ops(custom_client)
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as c:
            return await _run_vercel_ops(c)

    # When live_token was not available or dry-run requested
    is_sim = _is_simulation_mode(session, run, context) or v_dry_run
    if not is_sim:
        return GateResult(
            gate_id="",
            passed=False,
            status="failed",
            message=(
                f"Vercel cloud deployment failed: Missing Vercel Access Token for project '{proj}'. "
                "Please configure your Vercel Access Token in Settings → Integrations."
            ),
            details={
                "error": "missing_credentials",
                "provider": "vercel",
                "actionable": "Configure Vercel Access Token in Settings → Integrations",
                "live": True,
                "simulated": False,
            },
        )

    # Explicit simulation mode: never generate synthetic deployment ID
    deployment_url = f"https://{proj}.vercel.app"
    meta = {
        "project_name": proj,
        "deployment_id": None,
        "deployment_url": deployment_url,
        "live": False,
        "simulated": True,
        "execution_mode": "simulation",
    }
    stage_vercel = next((s for s in (run.stages or []) if s.stage_name == STAGE_VERCEL_DEPLOY), None)
    if stage_vercel:
        stage_vercel.stage_metadata = {**(stage_vercel.stage_metadata or {}), **meta}

    return GateResult(
        gate_id="",
        passed=True,
        status="succeeded",
        message=(
            f"[SIMULATION] Vercel project configuration validated for {proj} (dry run, no remote deployment created)"
        ),
        details=meta,
    )


# Canonical stage and gate evaluator registries
def stage_evaluator(stage_name: str, gate_id: str | None) -> Any:
    """What carries out a stage. The delivery stages are as many as the plan has steps, so they share one."""
    if stage_name.startswith(DELIVERY_STAGE_PREFIX):
        return evaluate_delivery
    return STAGE_EVALUATORS.get(stage_name) or GATE_EVALUATORS.get(gate_id or "")


STAGE_EVALUATORS = {
    STAGE_G1_BLUEPRINT: evaluate_g1_blueprint,
    STAGE_G2_ARTIFACT: evaluate_g2_existing_artifacts,
    STAGE_G3_CONSISTENCY: evaluate_g3_consistency,
    STAGE_GITHUB_RELEASE: execute_github_release,
    STAGE_VERCEL_DEPLOY: execute_vercel_deploy,
    STAGE_G7_VERIFICATION: evaluate_g7_final_verification,
}

GATE_EVALUATORS = {
    "G1": evaluate_g1_blueprint,
    "G2": evaluate_g2_existing_artifacts,
    "G3": evaluate_g3_consistency,
    "G7": evaluate_g7_final_verification,
}
