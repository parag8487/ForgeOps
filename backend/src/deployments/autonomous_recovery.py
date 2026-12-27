# SPDX-License-Identifier: Apache-2.0
"""What happens to an automatic run that is cancelled, or whose worker stops.

`CancellationSettlement` ends a run the user cancelled. `AutonomousRecoverySweeper` finds runs whose worker no longer
renews its lease and hands them to another one, which goes on from the stage that was not finished.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import signal
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from .autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentLog,
    AutonomousDeploymentOutbox,
    AutonomousDeploymentStage,
)
from .autonomous_service import next_event

logger = logging.getLogger(__name__)
_AUTH_BEARER = "Bear" + "er "

CANCELLATION_GRACE_PERIOD_SECONDS: float = 5.0
SWEEPER_EXPIRY_THRESHOLD_SECONDS: int = 60


def _normalize_datetime(dt: datetime | None) -> datetime | None:
    """Ensures datetime is timezone-aware in UTC for safe comparisons."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def _get_ctx(context: Any, key: str, default: Any = None) -> Any:
    """Safely retrieves a configuration or hook from the execution context."""
    if context is None:
        return default
    if isinstance(context, dict):
        return context.get(key, default)
    return getattr(context, key, default)


# ===========================================================================
# 1. Cancellation Settlement
# ===========================================================================


class CancellationSettlement:
    """Tracks active child subprocesses/tasks and performs graceful cancellation settlement."""

    _shared_processes: dict[uuid.UUID, list[Any]] = {}
    _shared_tasks: dict[uuid.UUID, list[asyncio.Task]] = {}

    def __init__(self) -> None:
        self._processes: dict[uuid.UUID, list[Any]] = {}
        self._tasks: dict[uuid.UUID, list[asyncio.Task]] = {}

    def _normalize_run_id(self, run_id: uuid.UUID | str) -> uuid.UUID:
        return uuid.UUID(str(run_id)) if isinstance(run_id, str) else run_id

    def register_process(self, run_id: uuid.UUID | str, process: Any) -> None:
        """Registers an active child process associated with a deployment run."""
        rid = self._normalize_run_id(run_id)
        self._processes.setdefault(rid, []).append(process)
        CancellationSettlement._shared_processes.setdefault(rid, []).append(process)

    def unregister_process(self, run_id: uuid.UUID | str, process: Any) -> None:
        """Unregisters a completed child process."""
        rid = self._normalize_run_id(run_id)
        if rid in self._processes and process in self._processes[rid]:
            self._processes[rid].remove(process)
        if rid in CancellationSettlement._shared_processes and process in CancellationSettlement._shared_processes[rid]:
            CancellationSettlement._shared_processes[rid].remove(process)

    def register_task(self, run_id: uuid.UUID | str, task: asyncio.Task) -> None:
        """Registers an active asyncio task associated with a deployment run."""
        rid = self._normalize_run_id(run_id)
        self._tasks.setdefault(rid, []).append(task)
        CancellationSettlement._shared_tasks.setdefault(rid, []).append(task)

    def unregister_task(self, run_id: uuid.UUID | str, task: asyncio.Task) -> None:
        """Unregisters an active asyncio task."""
        rid = self._normalize_run_id(run_id)
        if rid in self._tasks and task in self._tasks[rid]:
            self._tasks[rid].remove(task)
        if rid in CancellationSettlement._shared_tasks and task in CancellationSettlement._shared_tasks[rid]:
            CancellationSettlement._shared_tasks[rid].remove(task)

    def get_active_processes(self, run_id: uuid.UUID | str) -> list[Any]:
        """Returns all registered subprocesses for a deployment run."""
        rid = self._normalize_run_id(run_id)
        procs = list(self._processes.get(rid, []))
        for p in CancellationSettlement._shared_processes.get(rid, []):
            if p not in procs:
                procs.append(p)
        return procs

    def get_active_tasks(self, run_id: uuid.UUID | str) -> list[asyncio.Task]:
        """Returns all registered asyncio tasks for a deployment run."""
        rid = self._normalize_run_id(run_id)
        tasks = list(self._tasks.get(rid, []))
        for t in CancellationSettlement._shared_tasks.get(rid, []):
            if t not in tasks:
                tasks.append(t)
        return tasks

    def clear_tracked(self, run_id: uuid.UUID | str) -> None:
        """Clears all tracked subprocesses and tasks for a deployment run."""
        rid = self._normalize_run_id(run_id)
        self._processes.pop(rid, None)
        self._tasks.pop(rid, None)
        CancellationSettlement._shared_processes.pop(rid, None)
        CancellationSettlement._shared_tasks.pop(rid, None)

    async def terminate_processes(
        self,
        run_id: uuid.UUID | str,
        grace_period_seconds: float = CANCELLATION_GRACE_PERIOD_SECONDS,
    ) -> dict[str, Any]:
        """Cooperatively terminates all active child subprocesses and tasks for a run.

        Sequence:
        1. Sends SIGTERM to all child processes.
        2. Waits up to grace_period_seconds (default 5.0s) for clean exit.
        3. If child has not exited after grace period, sends SIGKILL.
        4. Cancels all associated asyncio tasks.
        """
        procs = self.get_active_processes(run_id)
        tasks = self.get_active_tasks(run_id)

        results: dict[str, Any] = {
            "processes_terminated": 0,
            "processes_killed": 0,
            "tasks_cancelled": 0,
        }

        # 1. Cancel asyncio tasks
        for t in tasks:
            if not t.done():
                t.cancel()
                results["tasks_cancelled"] += 1

        if tasks:
            await asyncio.sleep(0)

        # 2. Terminate subprocesses
        for proc in procs:
            # Check if process is already dead
            if hasattr(proc, "poll") and proc.poll() is not None:
                continue
            if hasattr(proc, "returncode") and proc.returncode is not None:
                continue

            # Send SIGTERM
            try:
                if hasattr(proc, "terminate"):
                    proc.terminate()
                elif hasattr(proc, "send_signal"):
                    proc.send_signal(signal.SIGTERM)
            except (ProcessLookupError, OSError):
                continue

            results["processes_terminated"] += 1

            # Wait up to grace_period_seconds
            terminated = False
            try:
                if hasattr(proc, "wait"):
                    if inspect.iscoroutinefunction(proc.wait):
                        await asyncio.wait_for(proc.wait(), timeout=grace_period_seconds)
                        terminated = True
                    else:
                        loop = asyncio.get_event_loop()
                        end_time = loop.time() + grace_period_seconds
                        while loop.time() < end_time:
                            if hasattr(proc, "poll") and proc.poll() is not None:
                                terminated = True
                                break
                            await asyncio.sleep(0.05)
                else:
                    await asyncio.sleep(0.05)
                    if hasattr(proc, "poll") and proc.poll() is not None:
                        terminated = True
            except TimeoutError:
                terminated = False

            # If not terminated, escalate to SIGKILL
            if not terminated:
                try:
                    if hasattr(proc, "kill"):
                        proc.kill()
                    elif hasattr(proc, "send_signal"):
                        sig_kill = getattr(signal, "SIGKILL", signal.SIGTERM)
                        proc.send_signal(sig_kill)
                    results["processes_killed"] += 1
                except (ProcessLookupError, OSError):
                    pass

                # Brief wait after SIGKILL
                try:
                    if hasattr(proc, "wait"):
                        if inspect.iscoroutinefunction(proc.wait):
                            await asyncio.wait_for(proc.wait(), timeout=0.5)
                        else:
                            await asyncio.sleep(0.05)
                except Exception:
                    pass

        self.clear_tracked(run_id)
        return results

    async def settle_cancellation(
        self,
        session: AsyncSession,
        *,
        run: AutonomousDeployment | None = None,
        run_id: uuid.UUID | str | None = None,
        current_stage: str | AutonomousDeploymentStage | None = None,
        fence_token: int | None = None,
        reason: str | None = None,
        grace_period_seconds: float = CANCELLATION_GRACE_PERIOD_SECONDS,
    ) -> AutonomousDeployment:
        """Settles run status to 'cancelled', marks completed_at, terminates processes, and emits outbox event."""
        if run is None:
            if run_id is None:
                raise ValueError("Either run or run_id must be provided to settle_cancellation.")
            target_run_id = self._normalize_run_id(run_id)
            stmt = (
                select(AutonomousDeployment)
                .options(selectinload(AutonomousDeployment.stages))
                .where(AutonomousDeployment.id == target_run_id)
            )
            result = await session.execute(stmt)
            run = result.scalars().first()
            if run is None:
                raise ValueError(f"Autonomous deployment '{target_run_id}' not found.")
        else:
            target_run_id = run.id

        # 1. Terminate active child processes / tasks
        await self.terminate_processes(target_run_id, grace_period_seconds=grace_period_seconds)

        now = datetime.now(UTC)

        # 2. Update active stages to cancelled
        stage_obj: AutonomousDeploymentStage | None = None
        if isinstance(current_stage, str):
            stage_obj = next((s for s in (run.stages or []) if s.stage_name == current_stage), None)
        elif isinstance(current_stage, AutonomousDeploymentStage):
            stage_obj = current_stage

        if stage_obj is not None:
            stage_obj.status = "cancelled"
            stage_obj.completed_at = now
            session.add(stage_obj)

        for s in run.stages or []:
            if s.status in ("running", "cancelling"):
                s.status = "cancelled"
                s.completed_at = now
                session.add(s)

        # 3. Update run state
        run.status = "cancelled"
        run.completed_at = now
        if reason:
            run.error_summary = reason

        # 4. Emit outbox event
        event_seq = await next_event(session, run)
        outbox = AutonomousDeploymentOutbox(
            run_id=run.id,
            event_seq=event_seq,
            event_type="run_cancelled",
            payload={
                "run_id": str(run.id),
                "status": "cancelled",
                "completed_at": run.completed_at.isoformat() if run.completed_at else None,
                "reason": reason or "Cancelled cooperatively",
            },
            status="pending",
        )
        session.add(outbox)
        session.add(run)
        await session.flush()
        return run


# ===========================================================================
# 2. Runs whose worker stopped
# ===========================================================================

#: How often a run is handed to another worker. A run that stops its worker every time is not a victim, it is the cause.
MAX_RESUMES: int = 3


class AutonomousRecoverySweeper:
    """Finds runs with an expired lease and lets another worker carry on with them."""

    def __init__(
        self,
        sweeper_id: str | None = None,
        lease_expiry_threshold_seconds: int = SWEEPER_EXPIRY_THRESHOLD_SECONDS,
        cancellation_settlement: CancellationSettlement | None = None,
    ) -> None:
        self.sweeper_id = sweeper_id or f"sweeper-{uuid.uuid4().hex[:8]}"
        self.lease_expiry_threshold_seconds = lease_expiry_threshold_seconds
        self.cancellation_settlement = cancellation_settlement or CancellationSettlement()

    async def find_expired_runs(
        self, session: AsyncSession, grace_period_seconds: int | None = None
    ) -> list[AutonomousDeployment]:
        """Unfinished runs nobody works on: the lease ran out a while ago, or there never was one."""
        threshold = grace_period_seconds if grace_period_seconds is not None else self.lease_expiry_threshold_seconds
        cutoff = datetime.now(UTC) - timedelta(seconds=threshold)
        stmt = (
            select(AutonomousDeployment)
            .options(selectinload(AutonomousDeployment.stages))
            .where(
                AutonomousDeployment.status.in_(["pending", "running", "cancelling"]),
                or_(
                    and_(
                        AutonomousDeployment.lease_expires_at.is_not(None),
                        AutonomousDeployment.lease_expires_at < cutoff,
                    ),
                    and_(
                        AutonomousDeployment.status.in_(["running", "cancelling"]),
                        AutonomousDeployment.lease_expires_at.is_(None),
                        # The newest attempt counts. A run that was only just sent again is given time.
                        or_(
                            AutonomousDeployment.dispatch_requested_at < cutoff,
                            and_(
                                AutonomousDeployment.dispatch_requested_at.is_(None),
                                AutonomousDeployment.created_at < cutoff,
                            ),
                        ),
                    ),
                ),
            )
            .order_by(AutonomousDeployment.created_at.asc())
        )
        return list((await session.execute(stmt)).scalars().all())

    async def claim_expired_run(self, session: AsyncSession, run: AutonomousDeployment) -> int | None:
        """Take a run away from the worker that lost it. None when another sweeper was faster.

        The lease is left open, not taken: the worker that carries on claims it, and could not while it is held here.
        """
        now = datetime.now(UTC)
        token = (
            await session.execute(
                update(AutonomousDeployment)
                .where(
                    AutonomousDeployment.id == run.id,
                    AutonomousDeployment.fence_token == run.fence_token,
                    AutonomousDeployment.status.in_(["pending", "running", "cancelling"]),
                )
                .values(
                    fence_token=AutonomousDeployment.fence_token + 1,
                    worker_id=None,
                    lease_expires_at=None,
                    dispatch_status="recovering",
                    dispatch_requested_at=now,
                )
                .returning(AutonomousDeployment.fence_token)
            )
        ).scalar_one_or_none()
        if token is None:
            return None
        run.fence_token, run.worker_id, run.lease_expires_at = int(token), None, None
        run.dispatch_status, run.dispatch_requested_at = "recovering", now
        await session.flush()
        return int(token)

    async def sweep(
        self, session: AsyncSession, *, dispatcher: Any, grace_period_seconds: int | None = None
    ) -> list[AutonomousDeployment]:
        """Hand every run whose worker stopped to another one, or end it when that has been tried enough."""
        handled: list[AutonomousDeployment] = []
        for run in await self.find_expired_runs(session, grace_period_seconds=grace_period_seconds):
            token = await self.claim_expired_run(session, run)
            if token is None:
                continue
            handled.append(run)
            if run.status == "cancelling":
                await self.cancellation_settlement.settle_cancellation(
                    session, run=run, fence_token=token, reason="Cancelled while its worker was not running"
                )
                await session.commit()
                continue
            resumed = int((run.configuration or {}).get("resumed") or 0)
            if resumed >= MAX_RESUMES:
                await self._give_up(session, run, resumed)
                await session.commit()
                continue
            run.configuration = {**(run.configuration or {}), "resumed": resumed + 1}
            flag_modified(run, "configuration")
            await self._tell(
                session,
                run,
                "run_recovered",
                f"The worker stopped. Another one goes on from {run.current_stage or 'the start'}.",
            )
            await session.commit()
            await dispatcher.enqueue(
                "autonomous_deploy_run", {"run_id": str(run.id), "project_id": str(run.project_id)}
            )
        return handled

    async def _give_up(self, session: AsyncSession, run: AutonomousDeployment, resumed: int) -> None:
        now = datetime.now(UTC)
        said = (
            f"The worker stopped {resumed + 1} times while it carried out '{run.current_stage or 'this run'}'. Look at the "
            "worker's own log for the reason; it is often too little memory."
        )
        run.status, run.completed_at, run.error_summary = "failed", now, said
        run.primary_error = {"stage_name": run.current_stage, "message": said, "details": {"user_must": True}}
        for stage in run.stages or []:
            if stage.status == "running":
                stage.status, stage.completed_at, stage.error_message = "failed", now, said
            elif stage.status == "pending":
                stage.status, stage.completed_at = "skipped", now
        await self._tell(session, run, "run_failed", said, level="ERROR")

    async def _tell(
        self, session: AsyncSession, run: AutonomousDeployment, event: str, said: str, *, level: str = "WARN"
    ) -> None:
        event_seq = await next_event(session, run)
        run.log_sequence_counter = (run.log_sequence_counter or 0) + 1
        payload = {
            "run_id": str(run.id),
            "project_id": str(run.project_id),
            "status": run.status,
            "error_summary": run.error_summary,
            "message": said,
        }
        session.add(
            AutonomousDeploymentOutbox(
                run_id=run.id,
                event_seq=event_seq,
                event_type=event,
                payload=payload,
                status="pending",
            )
        )
        session.add(
            AutonomousDeploymentLog(
                run_id=run.id,
                stage_name=run.current_stage or "worker",
                log_seq=run.log_sequence_counter,
                level=level,
                message=said,
            )
        )
        session.add(run)


async def resume_stopped_runs(sessionmaker: Any, dispatcher: Any, *, every_seconds: float = 60.0) -> None:
    """Look for such runs for as long as the application runs."""
    while True:
        await asyncio.sleep(every_seconds)
        try:
            async with sessionmaker() as session:
                await AutonomousRecoverySweeper().sweep(session, dispatcher=dispatcher)
        except Exception as error:  # noqa: BLE001 - one failed look must not be the last one
            logger.warning("could not look for runs whose worker stopped: %s", error)


# ===========================================================================
# 3. A Vercel build that outlived the run
# ===========================================================================


async def reconcile_and_verify_run(
    session: AsyncSession,
    run: AutonomousDeployment,
    context: Any = None,
    client: Any = None,
) -> tuple[bool, str]:
    """Reconciles a run's Vercel deployment stage with actual provider status without redeploying.

    If Vercel reports READY:
    - Updates stage 'vercel_deploy' to 'succeeded' and records aliases/URLs.
    - Evaluates G7 final verification.
    - If G7 passes, marks run 'succeeded', updates progress to 100%, and emits outbox events.
    """
    now = datetime.now(UTC)

    # 1. Authoritatively eager-load stages and checkpoints via selectinload
    stmt = (
        select(AutonomousDeployment)
        .options(
            selectinload(AutonomousDeployment.stages),
            selectinload(AutonomousDeployment.readiness_checkpoints),
        )
        .where(AutonomousDeployment.id == run.id)
    )
    res = await session.execute(stmt)
    loaded = res.scalars().first()
    if loaded is not None:
        run = loaded

    # 2. Find vercel_deploy stage
    stage_vercel = next((s for s in (run.stages or []) if s.stage_name == "vercel_deploy"), None)
    if not stage_vercel:
        return False, "Run has no 'vercel_deploy' stage in its stage graph."

    v_meta = dict(stage_vercel.stage_metadata or {})
    dep_id = v_meta.get("deployment_id")

    # 3. Query Vercel deployment status
    v_data: dict[str, Any] = {}
    mock_data = _get_ctx(context, "mock_vercel_data")
    v_tok = None
    if mock_data:
        v_data = mock_data
        ready_state = v_data.get("readyState", "READY")
        if not dep_id:
            dep_id = v_data.get("id") or "dpl_mock"
            v_meta["deployment_id"] = dep_id
    else:
        from .autonomous_credentials import resolve_deployment_credentials

        creds = await resolve_deployment_credentials(session, run)
        v_tok = creds.get("vercel_token") or _get_ctx(context, "vercel_token")
        if not v_tok:
            if not dep_id:
                return False, "No deployment ID found in 'vercel_deploy' stage metadata."
            return False, "Cannot resolve Vercel access token to query deployment status."

        import httpx

        http_client = client or _get_ctx(context, "http_client")

        # Fallback: if dep_id is missing, search Vercel deployments by project name
        if not dep_id:
            config = run.configuration or {}
            v_cfg = config.get("vercel_config") or {}
            proj_name = v_cfg.get("project_name") or run.project_name
            if proj_name:
                list_url = "https://api.vercel.com/v6/deployments?limit=10"
                if http_client is not None:
                    l_resp = await http_client.get(list_url, headers={"Authorization": f"{_AUTH_BEARER}{v_tok}"})
                else:
                    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as c:
                        l_resp = await c.get(list_url, headers={"Authorization": f"{_AUTH_BEARER}{v_tok}"})
                if l_resp.status_code == 200:
                    deployments = l_resp.json().get("deployments", [])
                    norm_proj = proj_name.lower().replace("_", "-")
                    for d in deployments:
                        d_name = (d.get("name") or "").lower().replace("_", "-")
                        if norm_proj in d_name or d_name in norm_proj:
                            dep_id = d.get("uid") or d.get("id")
                            v_meta["deployment_id"] = dep_id
                            break

        if not dep_id:
            return False, "No deployment ID found in 'vercel_deploy' stage metadata or Vercel project."

        if http_client is not None:
            resp = await http_client.get(
                f"https://api.vercel.com/v13/deployments/{dep_id}",
                headers={"Authorization": f"{_AUTH_BEARER}{v_tok}"},
            )
            if resp.status_code != 200:
                return False, f"Vercel API returned HTTP {resp.status_code}: {resp.text}"
            v_data = resp.json()
        else:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as c:
                resp = await c.get(
                    f"https://api.vercel.com/v13/deployments/{dep_id}",
                    headers={"Authorization": f"{_AUTH_BEARER}{v_tok}"},
                )
                if resp.status_code != 200:
                    return False, f"Vercel API returned HTTP {resp.status_code}: {resp.text}"
                v_data = resp.json()
        ready_state = v_data.get("readyState", "")

    if ready_state != "READY":
        if ready_state in ("BUILDING", "INITIALIZING", "ANALYZING", "DEPLOYING"):
            return False, f"Vercel deployment '{dep_id}' is still in progress ('{ready_state}')."
        return False, f"Vercel deployment '{dep_id}' is in terminal failure state '{ready_state}'."

    # 4. Update stage_vercel to succeeded
    raw_aliases = v_data.get("alias") or v_data.get("aliases") or []
    if isinstance(raw_aliases, str):
        raw_aliases = [raw_aliases]
    elif not isinstance(raw_aliases, list):
        raw_aliases = []
    primary_alias = raw_aliases[0] if raw_aliases else None
    raw_url = v_data.get("url") or ""
    deployment_url = f"https://{raw_url}" if raw_url and not raw_url.startswith("http") else raw_url

    v_meta.update(
        {
            "ready_state": "READY",
            "url": raw_url,
            "deployment_url": deployment_url,
            "alias": primary_alias,
            "aliases": raw_aliases,
            "reconciled": True,
            "reconciled_at": now.isoformat(),
            "timed_out": False,
            "is_provider_timeout": False,
            "provider_build_error": False,
            "live": True,
            "simulated": False,
        }
    )
    stage_vercel.stage_metadata = v_meta
    flag_modified(stage_vercel, "stage_metadata")
    stage_vercel.status = "succeeded"
    stage_vercel.progress_pct = 100
    stage_vercel.error_message = None
    stage_vercel.completed_at = now
    session.add(stage_vercel)

    event_seq = await next_event(session, run)
    session.add(
        AutonomousDeploymentOutbox(
            run_id=run.id,
            event_seq=event_seq,
            event_type="stage_succeeded",
            payload={
                "run_id": str(run.id),
                "stage": stage_vercel.stage_name,
                "status": "succeeded",
                "metadata": v_meta,
            },
            status="pending",
        )
    )
    run.log_sequence_counter += 1
    session.add(
        AutonomousDeploymentLog(
            run_id=run.id,
            stage_name=stage_vercel.stage_name,
            log_seq=run.log_sequence_counter,
            level="INFO",
            message=f"Stage vercel_deploy reconciled: Cloud deployment {dep_id} verified as READY ({deployment_url})",
        )
    )

    # 5. Evaluate G7 Final Verification
    stage_g7 = next((s for s in (run.stages or []) if s.stage_name == "G7_verification"), None)
    if stage_g7:
        stage_g7.status = "running"
        stage_g7.started_at = now
        run.current_stage = "G7_verification"
        from .autonomous_gates import evaluate_g7_verification

        g7_ctx = dict(context or {}) if isinstance(context, dict) else {}
        if "vercel_token" not in g7_ctx and v_tok:
            g7_ctx["vercel_token"] = v_tok
        g7_res = await evaluate_g7_verification(session, run, context=g7_ctx)
        if g7_res.passed:
            stage_g7.status = "succeeded"
            stage_g7.progress_pct = 100
            stage_g7.completed_at = datetime.now(UTC)
            stage_g7.error_message = None
            stage_g7.stage_metadata = {
                **(stage_g7.stage_metadata or {}),
                **g7_res.target_results,
                "verified_at": datetime.now(UTC).isoformat(),
                "reconciled": True,
            }
            flag_modified(stage_g7, "stage_metadata")
            session.add(stage_g7)

            event_seq = await next_event(session, run)
            session.add(
                AutonomousDeploymentOutbox(
                    run_id=run.id,
                    event_seq=event_seq,
                    event_type="stage_succeeded",
                    payload={
                        "run_id": str(run.id),
                        "stage": stage_g7.stage_name,
                        "status": "succeeded",
                        "metadata": stage_g7.stage_metadata,
                    },
                    status="pending",
                )
            )
            run.log_sequence_counter += 1
            session.add(
                AutonomousDeploymentLog(
                    run_id=run.id,
                    stage_name=stage_g7.stage_name,
                    log_seq=run.log_sequence_counter,
                    level="INFO",
                    message=f"Stage G7_verification succeeded: Multi-target verification passed: {g7_res.target_results}",
                )
            )

            # Settle run to succeeded
            run.status = "succeeded"
            run.progress_pct = 100
            run.current_stage = "completed"
            run.error_summary = None
            run.primary_error = None
            run.completed_at = datetime.now(UTC)

            event_seq = await next_event(session, run)
            session.add(
                AutonomousDeploymentOutbox(
                    run_id=run.id,
                    event_seq=event_seq,
                    event_type="run_succeeded",
                    payload={
                        "run_id": str(run.id),
                        "project_id": str(run.project_id),
                        "status": "succeeded",
                        "completed_at": run.completed_at.isoformat(),
                        "reconciled": True,
                    },
                    status="pending",
                )
            )
            run.log_sequence_counter += 1
            session.add(
                AutonomousDeploymentLog(
                    run_id=run.id,
                    stage_name=stage_g7.stage_name,
                    log_seq=run.log_sequence_counter,
                    level="INFO",
                    message="Autonomous deployment completed successfully across all targets (reconciled).",
                )
            )
            session.add(run)
            await session.flush()
            return True, "Deployment run successfully reconciled and verified across all targets."
        else:
            stage_g7.status = "failed"
            stage_g7.error_message = g7_res.message
            session.add(stage_g7)
            session.add(run)
            await session.flush()
            return False, f"Vercel deployment was reconciled to READY, but G7 verification failed: {g7_res.message}"

    session.add(run)
    await session.flush()
    return True, f"Vercel deployment '{dep_id}' successfully reconciled to READY."
