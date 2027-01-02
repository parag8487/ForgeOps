# SPDX-License-Identifier: Apache-2.0
"""Autonomous Deployment Orchestrator HTTP & Streaming Surface (Stage 7).

Reference:
- Specification: docs/superpowers/specs/2026-10-10-autonomous-deployment-orchestrator-design.md (§5.1, §5.2)
- Plan: docs/superpowers/plans/2026-10-10-autonomous-deployment-orchestrator.md (Stage 7)

Provides REST endpoints and Server-Sent Events (SSE) streaming:
1. `POST /api/v1/projects/{project_id}/autonomous-deploy`: Create run (201 new, 200 idempotent repeat, 409 conflict).
2. `GET /api/v1/projects/{project_id}/autonomous-deploy/{run_id}`: Authoritative snapshot with agent pairing status.
3. `POST /api/v1/projects/{project_id}/autonomous-deploy/{run_id}/start`:
   Initiate execution (the agent has to be connected).
4. `POST /api/v1/projects/{project_id}/autonomous-deploy/{run_id}/cancel`:
   Request cancellation (settles pending/running).
5. `POST /api/v1/projects/{project_id}/autonomous-deploy/{run_id}/retry`:
   Create immutable attempt for failed/rolled-back run.
6. `GET /api/v1/projects/{project_id}/autonomous-deploy/{run_id}/logs`: Cursor-paginated logs.
7. `GET /api/v1/projects/{project_id}/autonomous-deploy/{run_id}/events`:
   SSE stream with outbox replay and live Redis events.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import posixpath
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal, visible_project
from ..auth.principal import Principal
from ..core.agent_presence import is_connected
from ..core.db import get_session
from ..core.errors import ProblemException, problem
from ..core.places import place_of
from ..core.plan_store import load_plan
from ..core.sse import SSE_MEDIA_TYPE, SSEEventType, format_event
from ..core.where_it_is import places_of
from .autonomous_models import AutonomousDeployment, AutonomousDeploymentOutbox
from .autonomous_outbox import AutonomousOutboxPublisher, get_autonomous_event_channel
from .autonomous_recovery import CancellationSettlement
from .autonomous_schemas import (
    AutonomousRunPublicResponse,
    CreateAutonomousRunRequest,
    LogEntryPublicResponse,
    PaginatedLogsResponse,
)
from .autonomous_service import AutonomousDeploymentService, next_event, plan_steps
from .build_step import ABOUT_A_BUILD, build_of, building_stage
from .gates_view import gates_of
from .preflight import refuse_the_impossible

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/autonomous-deploy",
    tags=["autonomous-deploy"],
    dependencies=[Depends(require_principal), Depends(visible_project)],
)

_IDLE_KEEP_ALIVE_SECONDS = float(os.getenv("FORGEOPS_SSE_KEEPALIVE_SECONDS", "15.0"))
_MAX_STREAM_TIMEOUT_SECONDS = 3600.0
#: How often a live stream looks at the database, for an event the message broker lost.
_LOOK_SECONDS = 5.0
_LAST_EVENTS = ("run_succeeded", "run_failed", "run_cancelled", "run_completed")
#: A run in one of these states does nothing any more.
_ENDED = ("succeeded", "failed", "cancelled", "rolled_back")


async def _check_agent_connected(
    session: AsyncSession,
    request_or_app_state: Any,
    project_id: uuid.UUID,
) -> bool:
    """Inspects active agent device status and ensures heartbeat was recorded within 30 seconds."""
    device_service = getattr(request_or_app_state, "device_service", None)
    if device_service is None and hasattr(request_or_app_state, "app"):
        device_service = getattr(request_or_app_state.app.state, "device_service", None)
    if device_service is None and hasattr(request_or_app_state, "state"):
        device_service = getattr(request_or_app_state.state, "device_service", None)

    if device_service is not None and hasattr(device_service, "active_device_for"):
        active_device = await device_service.active_device_for(session, project_id)
        if active_device is None:
            return False
        return is_connected(getattr(active_device, "last_seen", None), getattr(active_device, "session_ended_at", None))

    from sqlalchemy import text

    result = await session.execute(
        text(
            "SELECT last_seen, session_ended_at FROM agent_devices WHERE project_id = :project AND status = 'active' "
            "ORDER BY last_seen DESC NULLS LAST, created_at DESC LIMIT 1"
        ),
        {"project": project_id},
    )
    row = result.first()
    return row is not None and is_connected(*row[:2])


def _map_event_type_to_sse(event_type: str) -> SSEEventType:
    """Map outbox event types to the canonical closed SSEEventType vocabulary."""
    norm = event_type.lower()
    if norm in ("run_created", "run_started"):
        return SSEEventType.STATUS
    if norm in ("stage_transition", "stage_started", "stage_completed", "progress_updated"):
        return SSEEventType.PROGRESS
    if norm in ("log", "log_emitted", "log_batch"):
        return SSEEventType.LOG
    if norm in ("run_succeeded", "run_completed"):
        return SSEEventType.COMPLETE
    if norm in ("run_failed", "run_cancelled", "error"):
        return SSEEventType.ERROR
    return SSEEventType.STATUS


@router.post(
    "",
    response_model=AutonomousRunPublicResponse,
    summary="Create or retrieve an autonomous deployment run (idempotent)",
)
async def create_run(
    project_id: uuid.UUID,
    body: CreateAutonomousRunRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> JSONResponse:
    """Create a new autonomous deployment run or return an existing run if idempotent."""
    if body.plan_id is not None and not body.simulation_mode:
        plan = await load_plan(session, plan_id=body.plan_id)
        if plan is not None and plan.project_id == project_id:
            asked = plan.delivery if body.step is None else plan.delivery[body.step : body.step + 1]
            asked = [one for one in asked if (place := place_of(one.kind)) is None or place.id not in body.without]
            await refuse_the_impossible(
                request, session, principal, plan=plan, steps=asked, environment_id=body.environment_id
            )
    service = AutonomousDeploymentService()
    run, is_created = await service.create_run(
        session,
        project_id=project_id,
        requested_by=principal.user_id,
        request=body,
        tenant_id=principal.tenant_id,
        link_service=getattr(request.app.state, "github_link_service", None),
    )

    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        publisher = AutonomousOutboxPublisher()
        with contextlib.suppress(Exception):
            await publisher.drain_run_events(session, redis, run.id)

    agent_connected = await _check_agent_connected(session, request.app.state, project_id)
    resp = AutonomousRunPublicResponse.model_validate(run)
    resp.agent_connected = agent_connected

    status_code = status.HTTP_201_CREATED if is_created else status.HTTP_200_OK
    return JSONResponse(
        status_code=status_code,
        content=json.loads(resp.model_dump_json(by_alias=True)),
    )


@router.get(
    "/{run_id}",
    response_model=AutonomousRunPublicResponse,
    summary="Get authoritative run snapshot and stages",
)
async def get_run(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AutonomousRunPublicResponse:
    """Fetch authoritative autonomous run record, stages, and agent connectivity."""
    service = AutonomousDeploymentService()
    run = await service.get_run(session, project_id=project_id, run_id=run_id)
    if run is None:
        raise problem(
            "deployment-absent",
            detail=f"Autonomous deployment run '{run_id}' not found in project '{project_id}'.",
        )

    agent_connected = await _check_agent_connected(session, request.app.state, project_id)
    resp = AutonomousRunPublicResponse.model_validate(run)
    resp.agent_connected = agent_connected
    resp.gates = await _gates(session, run)
    resp.places = places_of(plan_steps(run), run.stages)
    resp.build = await _build(session, run)
    return resp


async def _build(session: AsyncSession, run: AutonomousDeployment) -> dict[str, Any] | None:
    stage = building_stage(plan_steps(run), run.stages)
    if stage is None:
        return None
    lines = await session.execute(
        text(
            "SELECT message, created_at FROM autonomous_deployment_logs WHERE run_id = :r AND stage_name = :s "
            "AND message ~ :about ORDER BY log_seq"
        ),
        {"r": run.id, "s": stage.stage_name, "about": ABOUT_A_BUILD},
    )
    return build_of(stage, [(str(row.message), row.created_at) for row in lines])


async def _gates(session: AsyncSession, run: AutonomousDeployment) -> list[dict[str, Any]]:
    lines = await session.execute(
        text(
            "SELECT stage_name, message FROM autonomous_deployment_logs WHERE run_id = :r ORDER BY log_seq DESC LIMIT 40"
        ),
        {"r": run.id},
    )
    repairs = await session.execute(
        text(
            "SELECT payload ->> 'status' FROM autonomous_deployment_outbox WHERE run_id = :r "
            "AND event_type = 'recovery_attempted' ORDER BY event_seq"
        ),
        {"r": run.id},
    )
    return gates_of(
        sorted(run.stages, key=lambda s: s.position),
        run_status=str(run.status),
        lines=[(str(row["stage_name"]), str(row["message"])) for row in lines.mappings().all()],
        repairs=[str(one) for one in repairs.scalars().all()],
    )


@router.post(
    "/{run_id}/start",
    response_model=AutonomousRunPublicResponse,
    summary="Initiate execution of a pending autonomous deployment run",
)
async def start_run(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AutonomousRunPublicResponse:
    """Initiate execution of a pending run.

    Enforces:
    - The agent is connected, see `core.agent_presence` (412 Precondition Failed if not).
    - Status must be 'pending' (or returns idempotent 200 OK if already 'running').
    - Dispatches execution task to background task dispatcher.
    """
    service = AutonomousDeploymentService()
    run = await service.get_run(session, project_id=project_id, run_id=run_id)
    if run is None:
        raise problem(
            "deployment-absent",
            detail=f"Autonomous deployment run '{run_id}' not found in project '{project_id}'.",
        )

    # Idempotent repeat: if already running, return 200 OK immediately
    if run.status == "running":
        agent_connected = await _check_agent_connected(session, request.app.state, project_id)
        resp = AutonomousRunPublicResponse.model_validate(run)
        resp.agent_connected = agent_connected
        return resp

    if run.status != "pending":
        raise problem(
            "autonomous-run-conflict",
            detail=(
                f"Cannot start autonomous deployment run '{run_id}' in status '{run.status}'. "
                "Only runs in 'pending' status can be started."
            ),
        )

    agent_connected = await _check_agent_connected(session, request.app.state, project_id)
    if not agent_connected:
        raise ProblemException(
            status=412,
            type_suffix="agent-disconnected",
            title="Precondition Failed",
            detail=(
                f"Starting deployment requires an active paired agent with a recent heartbeat "
                f"(<= 30s) for project '{project_id}'."
            ),
        )

    # Preflight Source Preparation: if project requires a repository clone, dispatch it through governance chokepoint
    proj_stmt = text("SELECT path, repo_url, settings FROM projects WHERE id = :id")
    proj_res = await session.execute(proj_stmt, {"id": project_id})
    proj_row = proj_res.mappings().first()
    if proj_row:
        p_settings = proj_row.get("settings") or {}
        p_clone_state = p_settings.get("clone_state")
        if p_clone_state == "cloning":
            cs_stmt = text(
                "SELECT id, status FROM change_sets "
                "WHERE project_id = :p AND operation = 'repository.clone' "
                "ORDER BY created_at DESC LIMIT 1"
            )
            cs_res = await session.execute(cs_stmt, {"p": project_id})
            cs_row = cs_res.mappings().first()
            if cs_row and cs_row.get("status") == "applied":
                await session.execute(
                    text("UPDATE projects SET settings = settings - 'clone_state' WHERE id = :id"),
                    {"id": project_id},
                )
                p_clone_state = None
            elif not cs_row or cs_row.get("status") in ("rolled_back", "rejected"):
                p_clone_state = "clone_failed"

        if p_clone_state in ("awaiting_clone", "clone_failed"):
            chokepoint = getattr(request.app.state, "governance_chokepoint", None)
            link_service = getattr(request.app.state, "github_link_service", None)
            if chokepoint is not None and link_service is not None and p_settings.get("repo_full_name"):
                try:
                    stored_path = str(proj_row.get("path") or "")
                    norm_path = stored_path.replace("\\", "/").rstrip("/")
                    parent, directory = posixpath.split(norm_path)
                    import httpx

                    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
                        token = await link_service.usable_token(
                            session, user_id=principal.user_id, tenant_id=principal.tenant_id, client=client
                        )

                    submission = await chokepoint.clone_repository(
                        session,
                        project_id=project_id,
                        principal=principal,
                        repo_full_name=str(p_settings["repo_full_name"]),
                        clone_url=str(p_settings.get("clone_url") or proj_row.get("repo_url") or ""),
                        parent_directory=parent,
                        directory_name=directory,
                        branch=str(p_settings.get("repo_default_branch") or "main"),
                        credential=token,
                        reason=f"preflight clone for autonomous deploy {run.id}",
                        environment="dev",
                    )
                    next_state = "cloning" if submission.outcome == "applying" else "awaiting_clone"
                    await session.execute(
                        text(
                            "UPDATE projects SET settings = jsonb_set(settings, '{clone_state}', "
                            "to_jsonb(CAST(:state AS text))) WHERE id = :id"
                        ),
                        {"state": next_state, "id": project_id},
                    )
                    source_prep_cfg = dict(run.configuration.get("source_preparation") or {})
                    source_prep_cfg.update(
                        {
                            "status": "cloning_repository",
                            "status_label": "Cloning repository",
                            "change_set_id": str(submission.change_set_id),
                            "repo_full_name": str(p_settings.get("repo_full_name") or ""),
                            "clone_url": str(p_settings.get("clone_url") or proj_row.get("repo_url") or ""),
                            "branch": str(p_settings.get("repo_default_branch") or "main"),
                            "workspace_path": stored_path,
                        }
                    )
                    run.configuration["source_preparation"] = source_prep_cfg
                    from sqlalchemy.orm.attributes import flag_modified

                    flag_modified(run, "configuration")
                    await session.flush()
                except Exception as clone_err:
                    logger.warning("Could not pre-dispatch repository clone in start_run: %s", clone_err)

    now = datetime.now(UTC)
    run.status = "running"
    run.started_at = now
    run.dispatch_status = "dispatching"
    run.dispatch_requested_at = now

    event_seq = await next_event(session, run)
    outbox = AutonomousDeploymentOutbox(
        run_id=run.id,
        event_seq=event_seq,
        event_type="run_started",
        payload={
            "run_id": str(run.id),
            "project_id": str(run.project_id),
            "status": run.status,
            "started_at": now.isoformat(),
        },
        status="pending",
    )
    session.add(outbox)
    session.add(run)
    await session.flush()

    dispatcher = getattr(request.app.state, "task_dispatcher", None)
    if dispatcher is None:
        fail_now = datetime.now(UTC)
        run.status = "failed"
        run.dispatch_status = "failed"
        run.completed_at = fail_now
        run.error_summary = "Task dispatcher is not configured."
        run.primary_error = {
            "message": "Task dispatcher is not configured. Worker execution cannot be dispatched.",
            "details": {"run_id": str(run.id), "project_id": str(project_id)},
        }
        await session.flush()
        raise ProblemException(
            status=503,
            type_suffix="pipeline-engine-absent",
            title="Service Unavailable",
            detail="Task dispatcher is not configured. Worker execution cannot be dispatched.",
        )

    try:
        await dispatcher.enqueue(
            "autonomous_deploy_run",
            {"run_id": str(run.id), "project_id": str(project_id)},
        )
        run.dispatch_status = "enqueued"
        await session.flush()
    except Exception as exc:
        logger.error("Failed to enqueue autonomous_deploy_run for run %s", run.id, exc_info=True)
        fail_now = datetime.now(UTC)
        run.status = "failed"
        run.dispatch_status = "failed"
        run.completed_at = fail_now
        run.error_summary = f"Failed to enqueue deployment run to worker queue: {exc}"
        run.primary_error = {
            "message": f"Failed to enqueue deployment run to worker queue: {exc}",
            "details": {"error": str(exc), "run_id": str(run.id)},
        }
        await session.flush()
        raise ProblemException(
            status=503,
            type_suffix="worker-queue-unavailable",
            title="Service Unavailable",
            detail=f"Failed to enqueue deployment run to worker queue: {exc}",
        ) from exc

    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        publisher = AutonomousOutboxPublisher()
        with contextlib.suppress(Exception):
            await publisher.drain_run_events(session, redis, run.id)

    resp = AutonomousRunPublicResponse.model_validate(run)
    resp.agent_connected = True
    return resp


@router.post(
    "/{run_id}/cancel",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request cooperative cancellation of an autonomous deployment run",
)
async def cancel_run(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> JSONResponse:
    """Request cancellation.

    If pending: settles immediately to 'cancelled'.
    If running: marks 'cancelling' and signals worker settlement.
    Returns 202 Accepted.
    """
    service = AutonomousDeploymentService()
    run = await service.get_run(session, project_id=project_id, run_id=run_id)
    if run is None:
        raise problem(
            "deployment-absent",
            detail=f"Autonomous deployment run '{run_id}' not found in project '{project_id}'.",
        )

    settlement = CancellationSettlement()

    if run.status == "pending":
        await settlement.settle_cancellation(
            session,
            run=run,
            reason="Cancelled before execution",
        )
    elif run.status == "running":
        run.status = "cancelling"
        event_seq = await next_event(session, run)
        outbox = AutonomousDeploymentOutbox(
            run_id=run.id,
            event_seq=event_seq,
            event_type="run_cancelling",
            payload={"run_id": str(run.id), "status": "cancelling"},
            status="pending",
        )
        session.add(outbox)
        session.add(run)
        await session.flush()
        with contextlib.suppress(Exception):
            await settlement.terminate_processes(run.id, grace_period_seconds=0.1)
    elif run.status == "cancelling":
        # If already cancelling, cancelling again immediately settles it cleanly to cancelled
        await settlement.settle_cancellation(
            session,
            run=run,
            reason="Settled repeatedly cancelled deployment run",
        )
    elif run.status == "cancelled":
        pass  # Already cancelled
    else:
        raise problem(
            "autonomous-run-conflict",
            detail=f"Cannot cancel run in terminal status '{run.status}'.",
        )

    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        publisher = AutonomousOutboxPublisher()
        with contextlib.suppress(Exception):
            await publisher.drain_run_events(session, redis, run.id)

    agent_connected = await _check_agent_connected(session, request.app.state, project_id)
    resp = AutonomousRunPublicResponse.model_validate(run)
    resp.agent_connected = agent_connected

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=json.loads(resp.model_dump_json(by_alias=True)),
    )


@router.post(
    "/{run_id}/retry",
    response_model=AutonomousRunPublicResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new immutable attempt for a failed or rolled-back run",
)
async def retry_run(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> JSONResponse:
    """Create an immutable retry run chaining with parent_run_id and incremented attempt_number."""
    service = AutonomousDeploymentService()
    retry = await service.retry_run(
        session,
        project_id=project_id,
        run_id=run_id,
        requested_by=principal.user_id,
    )

    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        publisher = AutonomousOutboxPublisher()
        with contextlib.suppress(Exception):
            await publisher.drain_run_events(session, redis, retry.id)

    agent_connected = await _check_agent_connected(session, request.app.state, project_id)
    resp = AutonomousRunPublicResponse.model_validate(retry)
    resp.agent_connected = agent_connected

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=json.loads(resp.model_dump_json(by_alias=True)),
    )


@router.post(
    "/{run_id}/reconcile",
    response_model=AutonomousRunPublicResponse,
    summary="Reconcile an existing cloud deployment stage (e.g. Vercel) and verify without redeploying",
)
async def reconcile_run_endpoint(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AutonomousRunPublicResponse:
    """Reconciles in-progress or timed-out cloud deployments with live provider status without redeploying."""
    service = AutonomousDeploymentService()
    run = await service.get_run(session, project_id=project_id, run_id=run_id)
    if run is None:
        raise problem(
            "deployment-absent",
            detail=f"Autonomous deployment run '{run_id}' not found in project '{project_id}'.",
        )

    from .autonomous_recovery import reconcile_and_verify_run

    redis = getattr(request.app.state, "redis", None)
    context = {"redis": redis}
    ok, msg = await reconcile_and_verify_run(session, run, context=context)

    refreshed_run = await service.get_run(session, project_id=project_id, run_id=run_id)
    agent_connected = await _check_agent_connected(session, request.app.state, project_id)
    resp = AutonomousRunPublicResponse.model_validate(refreshed_run or run)
    resp.agent_connected = agent_connected
    return resp


@router.get(
    "/{run_id}/logs",
    response_model=PaginatedLogsResponse,
    summary="Cursor-paginated log retrieval strictly ordered by monotonic log_seq ASC",
)
async def get_logs(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    since_log_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=1000),
    stage_name: str | None = Query(default=None),
) -> PaginatedLogsResponse:
    """Fetch logs starting after `since_log_seq` up to `limit` entries."""
    service = AutonomousDeploymentService()
    run = await service.get_run(session, project_id=project_id, run_id=run_id)
    if run is None:
        raise problem(
            "deployment-absent",
            detail=f"Autonomous deployment run '{run_id}' not found in project '{project_id}'.",
        )

    logs, has_more, next_log_seq = await service.get_logs(
        session,
        run_id=run_id,
        since_log_seq=since_log_seq,
        limit=limit,
        stage_name=stage_name,
    )

    log_entries = [LogEntryPublicResponse.model_validate(entry) for entry in logs]
    return PaginatedLogsResponse(
        run_id=run_id,
        logs=log_entries,
        has_more=has_more,
        next_log_seq=next_log_seq,
        total_lines=run.log_sequence_counter,
    )


def _wire(event: AutonomousDeploymentOutbox) -> dict[str, Any]:
    return {
        "event_seq": event.event_seq,
        "event_type": event.event_type,
        "payload": event.payload,
        "run_id": str(event.run_id),
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }


@router.get(
    "/{run_id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {SSE_MEDIA_TYPE: {}}}},
    summary="What happens in a run, from the beginning or from `since_event_seq` on, as it happens",
)
async def stream_events(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    since_event_seq: int = Query(default=0, ge=0),
    max_events: int | None = Query(default=None, ge=1),
) -> StreamingResponse:
    """The stored events, then the live ones, until the run is over.

    Listening starts before the stored ones are read, so none falls in between. The database is asked again every few
    seconds in a session of its own: a page may stay open for an hour, and must neither keep a connection for that long
    nor wait for a last event that got lost.
    """
    run = await AutonomousDeploymentService().get_run(session, project_id=project_id, run_id=run_id)
    if run is None:
        raise problem(
            "deployment-absent",
            detail=f"Autonomous deployment run '{run_id}' not found in project '{project_id}'.",
        )
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        raise problem(
            "pipeline-engine-absent",
            detail="Redis client is not configured; real-time event streaming is unavailable.",
        )
    sessionmaker = request.app.state.sessionmaker
    await session.commit()  # gives the request's connection back; the stream outlives this function

    async def stored(after: int) -> tuple[str, list[AutonomousDeploymentOutbox]]:
        """How the run stands, and the events since. The state first, so its last event cannot be missed."""
        async with sessionmaker() as own:
            state = await own.scalar(select(AutonomousDeployment.status).where(AutonomousDeployment.id == run_id))
            events = await own.execute(
                select(AutonomousDeploymentOutbox)
                .where(AutonomousDeploymentOutbox.run_id == run_id, AutonomousDeploymentOutbox.event_seq > after)
                .order_by(AutonomousDeploymentOutbox.event_seq.asc())
            )
            return str(state), list(events.scalars().all())

    async def sse_generator() -> AsyncGenerator[bytes]:
        def frame(data: dict[str, Any]) -> bytes:
            return format_event(_map_event_type_to_sse(str(data.get("event_type", "status"))), data).encode("utf-8")

        channel = get_autonomous_event_channel(run_id)
        pubsub = redis.pubsub()
        await pubsub.subscribe(channel)
        # A comment, so the headers go out and the page knows it is connected.
        yield b": keep-alive\n\n"
        loop = asyncio.get_running_loop()
        started = looked = shown = loop.time()
        seen, sent, look = since_event_seq, 0, True
        try:
            while loop.time() - started < _MAX_STREAM_TIMEOUT_SECONDS:
                if look:
                    state, events = await stored(seen)
                    looked = loop.time()
                    for event in events:
                        yield frame(_wire(event))
                        seen, sent, shown = event.event_seq, sent + 1, loop.time()
                        if max_events is not None and sent >= max_events:
                            return
                    if state in _ENDED:
                        return
                if await request.is_disconnected():
                    return
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=_LOOK_SECONDS)
                look = message is None or loop.time() - looked > _LOOK_SECONDS
                if message is None:
                    if loop.time() - shown > _IDLE_KEEP_ALIVE_SECONDS:
                        yield b": keep-alive\n\n"
                        shown = loop.time()
                    continue
                raw = message.get("data")
                try:
                    data = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
                except (TypeError, ValueError):
                    yield format_event(
                        SSEEventType.ERROR, {"detail": "Unreadable event frame received from message broker."}
                    ).encode("utf-8")
                    continue
                if data.get("event_seq", 0) <= seen:
                    continue
                seen, sent, shown = data["event_seq"], sent + 1, loop.time()
                yield frame(data)
                if max_events is not None and sent >= max_events:
                    return
                look = look or data.get("event_type") in _LAST_EVENTS
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe(channel)
                await pubsub.close()

    return StreamingResponse(
        sse_generator(),
        media_type=SSE_MEDIA_TYPE,
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
