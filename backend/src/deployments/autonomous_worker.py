# SPDX-License-Identifier: Apache-2.0
"""Carries an automatic run from its first stage to its last, and survives losing the worker it runs on.

One worker holds a run at a time: it claims a lease with a rising token and renews it, and every change it makes is
refused once another worker has claimed the run. A stage that fails is diagnosed and repaired a few times
(`plan_delivery.py`) before the run ends as failed.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import set_committed_value
from src.core.logging import redact_secrets

from .alongside import Alongside
from .autonomous_credentials import resolve_deployment_credentials
from .autonomous_gates import (
    GateResult,
    _is_simulation_mode,
    stage_evaluator,
)
from .autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentOutbox,
    AutonomousDeploymentStage,
)
from .autonomous_outbox import AutonomousOutboxPublisher
from .autonomous_recovery import CancellationSettlement
from .autonomous_service import (
    STAGE_G7_VERIFICATION,
    AutonomousDeploymentService,
    next_event,
    plan_steps,
    what_happens,
)
from .plan_delivery import continue_from, leave_nothing_behind, may_repair, repair_failure, same_error, stored_variables
from .several_places import did_not_work, how_it_ended, remember_the_files, same_place_after, still_there, the_others

logger = logging.getLogger(__name__)

LEASE_DURATION_SECONDS: int = int(os.getenv("AUTONOMOUS_WORKER_LEASE_SECONDS", "300"))
HEARTBEAT_INTERVAL_SECONDS: int = int(os.getenv("AUTONOMOUS_WORKER_HEARTBEAT_SECONDS", "10"))

NON_CLAIMABLE_STATUSES: tuple[str, ...] = (
    "cancelling",
    "cancelled",
    "succeeded",
    "failed",
    "rolled_back",
)

CLAIMABLE_STATUSES: tuple[str, ...] = ("pending", "running")


def _primary_error(stage: AutonomousDeploymentStage, message: str, details: Any) -> dict[str, Any]:
    return {
        "stage_name": stage.stage_name,
        "gate_id": stage.gate_id,
        "message": (redact_secrets(message) if isinstance(message, str) else message) or "",
        "details": details,
    }


class WorkerFencingLostError(Exception):
    """Raised when an active worker loses its fencing token or lease custody."""

    pass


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


def calculate_progress(stages: Sequence[AutonomousDeploymentStage | dict[str, Any]]) -> int:
    """How far a run is, each stage counting the same. 100 only once the final verification has succeeded."""
    if not stages:
        return 0

    def read(stage: Any, name: str) -> Any:
        return stage.get(name) if isinstance(stage, dict) else getattr(stage, name, None)

    done = 0.0
    for stage in stages:
        status = read(stage, "status")
        if status == "succeeded":
            done += 100.0
        elif status != "skipped":
            done += max(0, min(int(read(stage, "progress_pct") or 0), 100))
    verified = any(read(s, "stage_name") == STAGE_G7_VERIFICATION and read(s, "status") == "succeeded" for s in stages)
    return 100 if verified else min(int(round(done / len(stages))), 99)


#: A renewal that cannot have the row at once gives up and is tried again at the next tick.
_LOCK_PATIENCE = "3s"


async def _be_brief(session: AsyncSession) -> None:
    if isinstance(session, AsyncSession):
        await session.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_PATIENCE}'"))


def _note_lease(run: Any, lease: datetime) -> None:
    """Remember a lease that was renewed in the database already. Assigning it would mark the object as changed, and its own
    session would write it once more and hold the row until its next commit, while the next renewal waits for that row."""
    if isinstance(run, AutonomousDeployment):
        set_committed_value(run, "lease_expires_at", lease)
    else:
        run.lease_expires_at = lease


@contextlib.asynccontextmanager
async def _heartbeat_session_context(session: AsyncSession, context: Any = None):
    """Provides an isolated database session for background heartbeat renewal.

    Prevents concurrency conflicts with the primary pipeline session and ensures
    heartbeat transactions are strictly bounded and commit immediately.
    """
    sm = _get_ctx(context, "sessionmaker")
    if sm is not None and callable(sm):
        async with sm() as hb_session:
            await _be_brief(hb_session)
            yield hb_session
        return

    bind = getattr(session, "bind", None)
    if bind is not None and hasattr(bind, "connect") and type(bind).__name__ == "AsyncEngine":
        hb_sm = async_sessionmaker(bind, expire_on_commit=False)
        async with hb_sm() as hb_session:
            await _be_brief(hb_session)
            yield hb_session
        return

    # In-memory test sessions (e.g. MockAsyncSession) without an AsyncEngine bind
    yield session


class PipelineHeartbeat:
    """Manages independent background lease renewals and ownership tracking for an active worker."""

    def __init__(
        self,
        worker: AutonomousWorker,
        session: AsyncSession,
        run_id: uuid.UUID,
        fence_token: int,
        context: Any = None,
        run: AutonomousDeployment | None = None,
        interval_seconds: float | None = None,
    ) -> None:
        self.worker = worker
        self.session = session
        self.run_id = run_id
        self.fence_token = fence_token
        self.context = context
        self.run = run
        self.interval_seconds = interval_seconds if interval_seconds is not None else float(HEARTBEAT_INTERVAL_SECONDS)
        self.stop_event = asyncio.Event()
        self.ownership_lost_event = asyncio.Event()
        self.heartbeat_error: Exception | None = None
        self.task: asyncio.Task | None = None
        self.last_renewal_at: datetime | None = None
        self.renewal_count: int = 0

    async def start(self) -> None:
        """Starts the background heartbeat loop."""
        if self.task is None or self.task.done():
            self.stop_event.clear()
            self.task = asyncio.create_task(self._run_loop(), name=f"heartbeat-{self.run_id}")

    async def stop(self) -> None:
        """Stops the background heartbeat loop cleanly."""
        self.stop_event.set()
        if self.task is not None:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def __aenter__(self) -> PipelineHeartbeat:
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.stop()

    def assert_ownership(self) -> None:
        """Asserts that the worker has not lost ownership or encountered lease expiration."""
        if self.ownership_lost_event.is_set():
            err_msg = (
                f"Worker fence lost for run {self.run_id} (fence_token={self.fence_token}): "
                "Lease expired or token superseded during background heartbeat renewal."
            )
            if self.heartbeat_error:
                err_msg += f" (Underlying error: {self.heartbeat_error})"
            raise WorkerFencingLostError(err_msg)

    async def pulse(self) -> None:
        """Explicit on-demand heartbeat pulse, safe to call during long-running I/O or cold starts."""
        self.assert_ownership()
        try:
            async with _heartbeat_session_context(self.session, self.context) as hb_session:
                renewed = await self.worker.heartbeat(
                    hb_session,
                    run_id=self.run_id,
                    fence_token=self.fence_token,
                )
                if renewed:
                    with contextlib.suppress(Exception):
                        await hb_session.commit()
                    self.renewal_count += 1
                    self.last_renewal_at = datetime.now(UTC)
                    if self.run is not None:
                        _note_lease(self.run, datetime.now(UTC) + timedelta(seconds=LEASE_DURATION_SECONDS))
                else:
                    self.heartbeat_error = WorkerFencingLostError(
                        f"Worker fence lost for run {self.run_id} (fence_token={self.fence_token}). "
                        "Lease expired or token superseded during manual pulse."
                    )
                    self.ownership_lost_event.set()
                    self.assert_ownership()
        except Exception as exc:
            if isinstance(exc, WorkerFencingLostError):
                raise
            logger.warning("Manual heartbeat pulse failed for run %s: %s", self.run_id, exc)

    async def _run_loop(self) -> None:
        """Routine heartbeat renewal loop running independently of pipeline stages."""
        while not self.stop_event.is_set():
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                pass
            if self.stop_event.is_set():
                break

            try:
                async with _heartbeat_session_context(self.session, self.context) as hb_session:
                    renewed = await self.worker.heartbeat(
                        hb_session,
                        run_id=self.run_id,
                        fence_token=self.fence_token,
                    )
                    if renewed:
                        with contextlib.suppress(Exception):
                            await hb_session.commit()
                        self.renewal_count += 1
                        self.last_renewal_at = datetime.now(UTC)
                        if self.run is not None:
                            _note_lease(self.run, datetime.now(UTC) + timedelta(seconds=LEASE_DURATION_SECONDS))
                    else:
                        logger.error(
                            "Heartbeat renewal rejected for run %s (fence_token=%s): Lease lost or token superseded.",
                            self.run_id,
                            self.fence_token,
                        )
                        self.heartbeat_error = WorkerFencingLostError(
                            f"Worker fence lost for run {self.run_id} (fence_token={self.fence_token}). "
                            "Lease expired or token superseded."
                        )
                        self.ownership_lost_event.set()
                        break
            except Exception as hb_err:
                logger.warning(
                    "Heartbeat renewal tick failed for run %s (fence_token=%s): %s",
                    self.run_id,
                    self.fence_token,
                    hb_err,
                )
                self.heartbeat_error = hb_err


class AutonomousWorker:
    """Execution worker implementing atomic lease claim, fencing token management,
    and stage state transitions for autonomous deployments.
    """

    def __init__(
        self,
        worker_id: str | None = None,
        session: AsyncSession | None = None,
        cancellation_settlement: CancellationSettlement | None = None,
    ) -> None:
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.session = session
        self.cancellation_settlement = cancellation_settlement or CancellationSettlement()

    calculate_progress = staticmethod(calculate_progress)

    def _resolve_session(self, first_arg: Any) -> tuple[AsyncSession, bool]:
        """Resolves whether first_arg is AsyncSession or whether to use self.session."""
        if hasattr(first_arg, "execute"):
            return first_arg, True
        if self.session is not None:
            return self.session, False
        raise ValueError(
            "AsyncSession must be provided either as first argument or bound in AutonomousWorker(session=...)"
        )

    async def claim_run(
        self,
        *args: Any,
        run_id: uuid.UUID | str | None = None,
        project_id: uuid.UUID | str | None = None,
        worker_id: str | None = None,
        **kwargs: Any,
    ) -> int | None:
        """Atomically claim ownership of an autonomous deployment run.

        Query Requirements:
        - Updates fence_token = fence_token + 1.
        - Updates worker_id = :worker_id.
        - Updates lease_expires_at = now() + 30s.
        - Updates dispatch_status = 'acknowledged'.
        - Run must be in ('pending', 'running') and NOT in terminal/cancelling states.
        - Run lease must be unassigned (NULL) or expired (< now()).

        Returns:
            New fence_token if successfully claimed, or None if claim failed.
        """
        # Resolve session and positional arguments
        session: AsyncSession
        rem_args: list[Any] = []
        if args:
            session, consumed = self._resolve_session(args[0])
            rem_args = list(args[1:]) if consumed else list(args)
        elif self.session is not None:
            session = self.session
        else:
            raise ValueError("AsyncSession must be provided.")

        if rem_args:
            if run_id is None and len(rem_args) >= 1:
                run_id = rem_args[0]
            if len(rem_args) >= 2:
                if worker_id is None and isinstance(rem_args[1], str) and len(rem_args) == 2:
                    worker_id = rem_args[1]
                elif project_id is None:
                    project_id = rem_args[1]
            if len(rem_args) >= 3 and worker_id is None:
                worker_id = rem_args[2]

        if run_id is None:
            run_id = kwargs.get("run_id")
        if project_id is None:
            project_id = kwargs.get("project_id")
        if worker_id is None:
            worker_id = kwargs.get("worker_id", self.worker_id)

        if run_id is None:
            raise ValueError("run_id is required to claim a run.")

        target_run_id = uuid.UUID(str(run_id)) if isinstance(run_id, str) else run_id
        target_proj_id = uuid.UUID(str(project_id)) if isinstance(project_id, str) and project_id else project_id
        target_worker_id = worker_id or self.worker_id

        now = datetime.now(UTC)
        new_lease = now + timedelta(seconds=LEASE_DURATION_SECONDS)

        conds = [
            AutonomousDeployment.id == target_run_id,
            AutonomousDeployment.status.in_(CLAIMABLE_STATUSES),
            AutonomousDeployment.status.not_in(NON_CLAIMABLE_STATUSES),
            or_(
                AutonomousDeployment.lease_expires_at.is_(None),
                AutonomousDeployment.lease_expires_at < now,
            ),
        ]
        if target_proj_id is not None:
            conds.append(AutonomousDeployment.project_id == target_proj_id)

        stmt = (
            update(AutonomousDeployment)
            .where(and_(*conds))
            .values(
                fence_token=AutonomousDeployment.fence_token + 1,
                worker_id=target_worker_id,
                lease_expires_at=new_lease,
                dispatch_status="acknowledged",
            )
            .returning(AutonomousDeployment.fence_token)
        )

        result = await session.execute(stmt)
        token: int | None
        if hasattr(result, "scalar_one_or_none"):
            token = result.scalar_one_or_none()
        elif hasattr(result, "scalars"):
            token = result.scalars().first()
        else:
            token = None

        if token is not None:
            await session.flush()
            return int(token)
        return None

    async def heartbeat(
        self,
        *args: Any,
        run_id: uuid.UUID | str | None = None,
        fence_token: int | None = None,
        **kwargs: Any,
    ) -> bool:
        """Extends lease_expires_at by 30 seconds WITHOUT incrementing fence_token.

        Requires:
        - fence_token == :fence_token
        - lease_expires_at > now()

        Returns:
            True if lease renewed, False if lease was lost or expired.
        """
        session: AsyncSession
        rem_args: list[Any] = []
        if args:
            session, consumed = self._resolve_session(args[0])
            rem_args = list(args[1:]) if consumed else list(args)
        elif self.session is not None:
            session = self.session
        else:
            raise ValueError("AsyncSession must be provided.")

        if rem_args:
            if run_id is None and len(rem_args) >= 1:
                run_id = rem_args[0]
            if fence_token is None and len(rem_args) >= 2:
                fence_token = rem_args[1]

        if run_id is None:
            run_id = kwargs.get("run_id")
        if fence_token is None:
            fence_token = kwargs.get("fence_token")

        if run_id is None or fence_token is None:
            raise ValueError("run_id and fence_token are required for heartbeat.")

        target_run_id = uuid.UUID(str(run_id)) if isinstance(run_id, str) else run_id
        now = datetime.now(UTC)
        new_lease = now + timedelta(seconds=LEASE_DURATION_SECONDS)

        stmt = (
            update(AutonomousDeployment)
            .where(
                AutonomousDeployment.id == target_run_id,
                AutonomousDeployment.fence_token == fence_token,
                AutonomousDeployment.lease_expires_at > now,
            )
            .values(
                lease_expires_at=new_lease,
            )
            .returning(AutonomousDeployment.id)
        )

        result = await session.execute(stmt)
        updated_id: Any | None
        if hasattr(result, "scalar_one_or_none"):
            updated_id = result.scalar_one_or_none()
        elif hasattr(result, "scalars"):
            updated_id = result.scalars().first()
        else:
            updated_id = None

        if updated_id is not None:
            id_map = getattr(session, "identity_map", None)
            if id_map is not None and hasattr(id_map, "values"):
                try:
                    vals = id_map.values()
                    if not inspect.iscoroutine(vals) and not hasattr(vals, "__await__"):
                        for obj in vals:
                            if isinstance(obj, AutonomousDeployment) and getattr(obj, "id", None) == target_run_id:
                                _note_lease(obj, new_lease)
                except Exception:
                    pass
            await session.flush()
            return True
        return False

    async def guarded_update(
        self,
        *args: Any,
        run_id: uuid.UUID | str | None = None,
        fence_token: int | None = None,
        values: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> int:
        """Executes an update on autonomous_deployments guarded by fence_token and active lease.

        Asserts:
        - fence_token == :fence_token AND lease_expires_at > now()

        Raises:
            WorkerFencingLostError: If 0 rows updated (lease expired or token superseded).

        Returns:
            Number of rows updated (normally 1).
        """
        session: AsyncSession
        rem_args: list[Any] = []
        if args:
            session, consumed = self._resolve_session(args[0])
            rem_args = list(args[1:]) if consumed else list(args)
        elif self.session is not None:
            session = self.session
        else:
            raise ValueError("AsyncSession must be provided.")

        if rem_args:
            if run_id is None and len(rem_args) >= 1:
                run_id = rem_args[0]
            if fence_token is None and len(rem_args) >= 2:
                fence_token = rem_args[1]
            if values is None and len(rem_args) >= 3:
                values = rem_args[2]

        if run_id is None:
            run_id = kwargs.get("run_id")
        if fence_token is None:
            fence_token = kwargs.get("fence_token")
        if values is None:
            values = kwargs.get("values")

        if run_id is None or fence_token is None:
            raise ValueError("run_id and fence_token are required for guarded_update.")

        target_run_id = uuid.UUID(str(run_id)) if isinstance(run_id, str) else run_id
        now = datetime.now(UTC)
        update_values = dict(values or {})

        stmt = (
            update(AutonomousDeployment)
            .where(
                AutonomousDeployment.id == target_run_id,
                AutonomousDeployment.fence_token == fence_token,
                AutonomousDeployment.lease_expires_at > now,
            )
            .values(**update_values)
            .returning(AutonomousDeployment.id)
        )

        result = await session.execute(stmt)
        updated: list[Any]
        if hasattr(result, "scalars"):
            updated = list(result.scalars().all())
        else:
            updated = []

        if not updated:
            raise WorkerFencingLostError(
                f"Worker fence lost for run {target_run_id} (fence_token={fence_token}). "
                "Lease expired or token superseded."
            )

        id_map = getattr(session, "identity_map", None)
        if id_map is not None and hasattr(id_map, "values"):
            try:
                vals = id_map.values()
                if not inspect.iscoroutine(vals) and not hasattr(vals, "__await__"):
                    for obj in vals:
                        if isinstance(obj, AutonomousDeployment) and getattr(obj, "id", None) == target_run_id:
                            col_keys = {c.key for c in type(obj).__table__.columns}
                            for k, v in update_values.items():
                                if k in col_keys:
                                    setattr(obj, k, v)
            except Exception:
                pass

        await session.flush()
        return len(updated)

    async def transition_stage(
        self,
        *args: Any,
        run_id: uuid.UUID | str | None = None,
        stage_name: str | None = None,
        fence_token: int | None = None,
        status: str | None = None,
        progress_pct: int = 0,
        metadata: dict[str, Any] | None = None,
        error_message: str | None = None,
        ends_run: bool = True,
        **kwargs: Any,
    ) -> AutonomousDeploymentStage:
        """Updates stage state, monotonic run progress, and emits transactional outbox event.

        Enforces:
        - Worker fencing guard (raises WorkerFencingLostError if lease lost).
        - Monotonic run progress recomputation across all stages.
        - Atomic outbox record emission in the same transaction.

        Returns:
            Updated AutonomousDeploymentStage entity.
        """
        session: AsyncSession
        rem_args: list[Any] = []
        if args:
            session, consumed = self._resolve_session(args[0])
            rem_args = list(args[1:]) if consumed else list(args)
        elif self.session is not None:
            session = self.session
        else:
            raise ValueError("AsyncSession must be provided.")

        if rem_args:
            if run_id is None and len(rem_args) >= 1:
                run_id = rem_args[0]
            if stage_name is None and len(rem_args) >= 2:
                stage_name = rem_args[1]
            if fence_token is None and len(rem_args) >= 3:
                fence_token = rem_args[2]
            if status is None and len(rem_args) >= 4:
                status = rem_args[3]

        if run_id is None:
            run_id = kwargs.get("run_id")
        if stage_name is None:
            stage_name = kwargs.get("stage_name")
        if fence_token is None:
            fence_token = kwargs.get("fence_token")
        if status is None:
            status = kwargs.get("status")
        if not progress_pct:
            progress_pct = kwargs.get("progress_pct", 0)
        if metadata is None:
            metadata = kwargs.get("metadata")
        if error_message is None:
            error_message = kwargs.get("error_message")

        if run_id is None or stage_name is None or fence_token is None or status is None:
            raise ValueError("run_id, stage_name, fence_token, and status are required.")

        target_run_id = uuid.UUID(str(run_id)) if isinstance(run_id, str) else run_id

        # 1. Assert worker fencing guard and update current_stage
        update_vals: dict[str, Any] = (
            {"current_stage": stage_name} if status != "skipped" else {"fence_token": fence_token}
        )
        await self.guarded_update(
            session,
            run_id=target_run_id,
            fence_token=fence_token,
            values=update_vals,
        )

        # 2. Fetch authoritative run with eager loaded stages
        stmt_run = (
            select(AutonomousDeployment)
            .options(selectinload(AutonomousDeployment.stages))
            .where(AutonomousDeployment.id == target_run_id)
        )
        res_run = await session.execute(stmt_run)
        run = res_run.scalars().first()
        if run is None:
            raise WorkerFencingLostError(f"Autonomous deployment '{target_run_id}' not found.")

        # 3. Locate target stage
        stage = next((s for s in run.stages if s.stage_name == stage_name), None)
        if stage is None:
            stmt_stage = select(AutonomousDeploymentStage).where(
                AutonomousDeploymentStage.run_id == target_run_id,
                AutonomousDeploymentStage.stage_name == stage_name,
            )
            res_stage = await session.execute(stmt_stage)
            stage = res_stage.scalars().first()
            if stage is None:
                raise ValueError(f"Stage '{stage_name}' not found for run {target_run_id}")

        # 4. Update stage state, progress, and timestamps
        now = datetime.now(UTC)
        stage.status = status
        stage.progress_pct = max(0, min(progress_pct, 100))

        if status == "running":
            if stage.started_at is None:
                stage.started_at = now
        elif status in ("succeeded", "failed", "cancelled", "rolled_back", "skipped"):
            if stage.started_at is None:
                stage.started_at = now
            stage.completed_at = now
            if status == "succeeded":
                stage.progress_pct = 100

        if metadata is not None:
            stage.stage_metadata = {**stage.stage_metadata, **metadata}
        if error_message is not None:
            stage.error_message = redact_secrets(error_message) if isinstance(error_message, str) else error_message

        # 5. Recompute monotonic run progress using strategy weights
        new_run_progress = self.calculate_progress(run.stages)
        run.progress_pct = max(run.progress_pct, new_run_progress)

        if status == "running" and run.status == "pending":
            run.status = "running"
            run.started_at = run.started_at or now
        elif status == "failed" and ends_run:
            run.status = "failed"
            run.error_summary = stage.error_message or f"Stage '{stage_name}' failed."
            run.completed_at = now
        elif stage_name == STAGE_G7_VERIFICATION and status == "succeeded" and not did_not_work(run.stages):
            run.status = "succeeded"
            run.progress_pct = 100
            run.completed_at = now

        # 6. Emit outbox event in the same transaction
        event_seq = await next_event(session, run)
        outbox = AutonomousDeploymentOutbox(
            run_id=run.id,
            event_seq=event_seq,
            event_type=f"stage_{status}",
            payload={
                "run_id": str(run.id),
                "stage_name": stage_name,
                "gate_id": stage.gate_id,
                "status": status,
                "progress_pct": stage.progress_pct,
                "run_progress_pct": run.progress_pct,
                "metadata": stage.stage_metadata,
                "error_message": stage.error_message,
            },
            status="pending",
        )
        session.add(outbox)
        session.add(stage)
        session.add(run)
        await session.flush()
        return stage

    async def check_cancellation(
        self,
        *args: Any,
        run_id: uuid.UUID | str | None = None,
        fence_token: int | None = None,
        **kwargs: Any,
    ) -> bool:
        """Checks if run has been transitioned to 'cancelling' or 'cancelled'.

        Raises:
            WorkerFencingLostError: If worker fence token does not match or lease expired.
        """
        session: AsyncSession
        rem_args: list[Any] = []
        if args:
            session, consumed = self._resolve_session(args[0])
            rem_args = list(args[1:]) if consumed else list(args)
        elif self.session is not None:
            session = self.session
        else:
            raise ValueError("AsyncSession must be provided.")

        if rem_args:
            if run_id is None and len(rem_args) >= 1:
                run_id = rem_args[0]
            if fence_token is None and len(rem_args) >= 2:
                fence_token = rem_args[1]

        if run_id is None:
            run_id = kwargs.get("run_id")
        if fence_token is None:
            fence_token = kwargs.get("fence_token")

        if run_id is None or fence_token is None:
            raise ValueError("run_id and fence_token are required for check_cancellation.")

        target_run_id = uuid.UUID(str(run_id)) if isinstance(run_id, str) else run_id
        now = datetime.now(UTC)

        stmt = (
            select(AutonomousDeployment)
            .options(selectinload(AutonomousDeployment.stages))
            .where(AutonomousDeployment.id == target_run_id)
            .execution_options(populate_existing=True)
        )
        result = await session.execute(stmt)
        run = result.scalars().first()
        if run is None:
            raise WorkerFencingLostError(f"Autonomous deployment '{target_run_id}' not found.")

        hb = kwargs.get("heartbeat") or _get_ctx(kwargs.get("context"), "_pipeline_heartbeat")
        if hb is not None and hasattr(hb, "assert_ownership"):
            hb.assert_ownership()

        if run.fence_token != fence_token:
            raise WorkerFencingLostError(
                f"Worker fence lost for run {target_run_id}: expected token {fence_token}, "
                f"current is {run.fence_token}."
            )

        if run.lease_expires_at is not None:
            lease = _normalize_datetime(run.lease_expires_at)
            if lease is not None and lease < now:
                raise WorkerFencingLostError(f"Worker lease expired for run {target_run_id} at {run.lease_expires_at}.")

        return run.status in ("cancelling", "cancelled")

    async def settle_cancellation(
        self,
        *args: Any,
        run_id: uuid.UUID | str | None = None,
        run: AutonomousDeployment | None = None,
        current_stage: str | AutonomousDeploymentStage | None = None,
        fence_token: int | None = None,
        reason: str | None = None,
        **kwargs: Any,
    ) -> AutonomousDeployment:
        """Settles cancellation cooperatively using CancellationSettlement."""
        session: AsyncSession
        if args:
            session, consumed = self._resolve_session(args[0])
            if consumed and len(args) > 1 and run_id is None:
                run_id = args[1]
        elif self.session is not None:
            session = self.session
        else:
            raise ValueError("AsyncSession must be provided.")

        return await self.cancellation_settlement.settle_cancellation(
            session,
            run=run,
            run_id=run_id,
            current_stage=current_stage,
            fence_token=fence_token,
            reason=reason,
            **kwargs,
        )

    async def run_pipeline(
        self,
        *args: Any,
        run_id: uuid.UUID | str | None = None,
        worker_id: str | None = None,
        context: Any = None,
        **kwargs: Any,
    ) -> AutonomousDeployment:
        """Executes the strategy-aware gate and stage pipeline for an autonomous deployment."""
        session: AsyncSession
        rem_args: list[Any] = []
        if args:
            session, consumed = self._resolve_session(args[0])
            rem_args = list(args[1:]) if consumed else list(args)
        elif self.session is not None:
            session = self.session
        else:
            raise ValueError("AsyncSession must be provided.")

        if rem_args and run_id is None:
            run_id = rem_args[0]
        if run_id is None:
            run_id = kwargs.get("run_id")
        if run_id is None:
            raise ValueError("run_id is required for run_pipeline.")

        return await run_pipeline(
            session,
            run_id=run_id,
            worker_id=worker_id or self.worker_id,
            context=context if context is not None else kwargs.get("context"),
            cancellation_settlement=self.cancellation_settlement,
            sessionmaker=kwargs.get("sessionmaker"),
        )

    async def execute_run(
        self,
        *args: Any,
        run_id: uuid.UUID | str | None = None,
        context: Any = None,
        **kwargs: Any,
    ) -> AutonomousDeployment:
        """Alias for run_pipeline for engine task execution."""
        return await self.run_pipeline(*args, run_id=run_id, context=context, **kwargs)


async def run_pipeline(
    session: AsyncSession,
    *,
    run_id: uuid.UUID | str,
    worker_id: str | None = None,
    context: Any = None,
    cancellation_settlement: CancellationSettlement | None = None,
    redis: Any | None = None,
    sessionmaker: Any | None = None,
) -> AutonomousDeployment:
    """Sequentially executes canonical gates and operational stages for an autonomous deployment run.

    Guarantees:
    - Worker fencing token claim and validation per execution epoch.
    - Routine heartbeat renewals before and after stage execution.
    - Periodic cooperative cancellation checks.
    - Stage transitions through running -> succeeded or failed.
    - Sanitized log appending using AutonomousDeploymentService.append_logs.
    - One stage for each delivery step of the plan (`autonomous_service.build_stage_graph`).
    - Pipeline halt on gate failure: marks stage 'failed', run 'failed',
      records error_summary and primary_error, leaving subsequent stages in 'pending'.
    - On full completion: marks run 'succeeded', progress_pct=100, completed_at=now().
    """
    target_run_id = uuid.UUID(str(run_id)) if isinstance(run_id, str) else run_id
    effective_worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    cancel_settler = cancellation_settlement or CancellationSettlement()
    worker = AutonomousWorker(
        worker_id=effective_worker_id,
        cancellation_settlement=cancel_settler,
    )
    service = AutonomousDeploymentService()

    # 1. Fetch authoritative run with eager-loaded stages
    stmt = (
        select(AutonomousDeployment)
        .options(selectinload(AutonomousDeployment.stages))
        .where(AutonomousDeployment.id == target_run_id)
    )
    result = await session.execute(stmt)
    run = result.scalars().first()
    if run is None:
        raise ValueError(f"Autonomous deployment '{target_run_id}' not found.")

    if run.status == "cancelling":
        return await cancel_settler.settle_cancellation(
            session,
            run=run,
            reason="Pipeline run status is cancelling",
        )

    if run.status in NON_CLAIMABLE_STATUSES:
        return run

    # Securely resolve credentials strictly scoped to run.created_by
    exec_ctx: dict[str, Any] = (
        dict(context) if isinstance(context, dict) else ({} if context is None else {"_raw_ctx": context})
    )
    try:
        resolved_creds = await resolve_deployment_credentials(session, run)
        if exec_ctx.get("github_token") is None and resolved_creds.get("github_token"):
            exec_ctx["github_token"] = resolved_creds["github_token"]
        if exec_ctx.get("vercel_token") is None and resolved_creds.get("vercel_token"):
            exec_ctx["vercel_token"] = resolved_creds["vercel_token"]
        if "credential_status" in resolved_creds:
            exec_ctx["credential_status"] = {
                **exec_ctx.get("credential_status", {}),
                **resolved_creds["credential_status"],
            }
    except Exception as exc:
        logger.debug("Credential resolution failed in worker: %s", exc)
    exec_ctx.setdefault("stored_variables", stored_variables)
    context = exec_ctx
    if sessionmaker is not None and isinstance(context, dict):
        context["sessionmaker"] = sessionmaker
    publisher = AutonomousOutboxPublisher()
    effective_redis = redis or exec_ctx.get("redis")
    if isinstance(context, dict):
        context["redis"] = effective_redis
        context["outbox_publisher"] = publisher

    async def _drain_outbox() -> None:
        if effective_redis is not None:
            with contextlib.suppress(Exception):
                await publisher.drain_run_events(session, effective_redis, target_run_id)

    # 2. Worker fencing claim / custody verification
    now = datetime.now(UTC)
    lease_norm = _normalize_datetime(run.lease_expires_at)
    lease_active = (
        run.worker_id == effective_worker_id and lease_norm is not None and lease_norm > now and run.fence_token > 0
    )

    if lease_active:
        fence_token = run.fence_token
    else:
        claimed_token = await worker.claim_run(
            session,
            run_id=target_run_id,
            worker_id=effective_worker_id,
        )
        if claimed_token is None:
            raise WorkerFencingLostError(
                f"Could not claim lease for run {target_run_id}: active lease held by another worker."
            )
        fence_token = claimed_token
        with contextlib.suppress(Exception):
            await session.commit()

    heartbeat_mgr = PipelineHeartbeat(
        worker=worker,
        session=session,
        run_id=target_run_id,
        fence_token=fence_token,
        context=context,
        run=run,
    )
    await heartbeat_mgr.start()
    if isinstance(context, dict):
        context["_pipeline_heartbeat"] = heartbeat_mgr
    alongside = Alongside()

    try:
        # 3. Initial cancellation check
        if await worker.check_cancellation(session, run_id=target_run_id, fence_token=fence_token):
            return await cancel_settler.settle_cancellation(
                session,
                run=run,
                fence_token=fence_token,
                reason="Pipeline cancelled cooperatively by worker",
            )

        # 4. Mark run running if currently pending
        if run.status == "pending":
            run.status = "running"
            run.started_at = run.started_at or datetime.now(UTC)
            await session.flush()
            await _drain_outbox()
            with contextlib.suppress(Exception):
                await session.commit()

        # 4b. Source Preparation Preflight Phase before G1 Blueprint Validation
        from .autonomous_source import prepare_source_workspace

        source_result = await prepare_source_workspace(
            session,
            run=run,
            worker=worker,
            fence_token=fence_token,
            service=service,
            redis=effective_redis,
            context=context,
        )
        with contextlib.suppress(Exception):
            await session.commit()
        if not source_result.passed:
            await _drain_outbox()
            with contextlib.suppress(Exception):
                await session.commit()
            return run

        # 4c. Initial Readiness Assessment (R0) Baseline before Gate Execution
        from .autonomous_gates import capture_authoritative_readiness_checkpoint
        from .readiness import resolve_workspace_path

        workspace_dir_val = (
            source_result.details.get("workspace_path")
            or (run.configuration or {}).get("source_preparation", {}).get("workspace_path")
            or _get_ctx(context, "workspace_dir")
            or _get_ctx(context, "workspace_path")
            or f".forgeops/snapshots/{run.id}"
        )
        ws_resolved = resolve_workspace_path(workspace_dir_val)
        if isinstance(context, dict):
            context["workspace_path"] = str(ws_resolved)
            context["workspace_dir"] = str(ws_resolved)

        r0_result = await capture_authoritative_readiness_checkpoint(
            session=session,
            run=run,
            checkpoint_type="initial_r0",
            assessment_version=1,
            reusable_dockerfile=None,
            workspace_path=ws_resolved,
            context=context,
        )
        with contextlib.suppress(Exception):
            await _drain_outbox()

        await service.append_logs(
            session,
            run_id=target_run_id,
            stage_name="initial_readiness",
            entries=[
                (
                    f"Before the deployment the project scores {r0_result.score} out of 100",
                    "INFO",
                )
            ],
            fence_token=fence_token,
        )
        with contextlib.suppress(Exception):
            await session.commit()

        # 5. Ensure stages are loaded and sorted by position
        stmt_stages = (
            select(AutonomousDeploymentStage)
            .where(AutonomousDeploymentStage.run_id == target_run_id)
            .order_by(AutonomousDeploymentStage.position.asc())
        )
        res_stages = await session.execute(stmt_stages)
        stages = list(res_stages.scalars().all())

        # 6. Execute stages sequentially
        stage_idx = 0
        stage_errors: dict[str, list[str]] = {}
        first_error: dict[str, Any] | None = None

        async def begins(stage_name: str) -> None:
            await worker.transition_stage(
                session,
                run_id=target_run_id,
                stage_name=stage_name,
                fence_token=fence_token,
                status="running",
                progress_pct=10,
            )
            await service.append_logs(
                session,
                run_id=target_run_id,
                stage_name=stage_name,
                entries=[what_happens(stage_name, (run.configuration or {}).get("plan_steps"))],
                fence_token=fence_token,
            )

        while stage_idx < len(stages):
            heartbeat_mgr.assert_ownership()
            stage = stages[stage_idx]
            # Skip stages already succeeded or skipped, and a place that did not work while others are still to come
            if stage.status in ("succeeded", "skipped") or stage in did_not_work(stages):
                stage_idx += 1
                continue

            # Cancellation check before stage start
            if await worker.check_cancellation(session, run_id=target_run_id, fence_token=fence_token):
                await alongside.stop()  # first, because both write to the run
                return await cancel_settler.settle_cancellation(
                    session,
                    run=run,
                    current_stage=stage,
                    fence_token=fence_token,
                    reason="Pipeline cancelled cooperatively by worker",
                )

            # Routine heartbeat before stage
            await worker.heartbeat(session, run_id=target_run_id, fence_token=fence_token)

            # Vercel builds on its own computers, so it begins with the first place.
            if (
                (beside := alongside.candidate(stages, stage_idx)) is not None
                and isinstance(context, dict)
                and context.get("sessionmaker") is not None
                and not (run.configuration or {}).get("stage_delays")
                and not _is_simulation_mode(session, run, context)
                and await still_there(session, run, beside) is None
            ):
                await begins(beside.stage_name)
                await session.commit()
                alongside.start(target_run_id, context, stage_evaluator(beside.stage_name, beside.gate_id))

            # Transition stage to running
            await worker.transition_stage(
                session,
                run_id=target_run_id,
                stage_name=stage.stage_name,
                fence_token=fence_token,
                status="running",
                progress_pct=10,
            )
            await _drain_outbox()

            if (there := await still_there(session, run, stage)) is not None:
                await service.append_logs(
                    session,
                    run_id=target_run_id,
                    stage_name=stage.stage_name,
                    entries=["Nothing has changed since the last try, and this worked then. It stays as it is."],
                    fence_token=fence_token,
                )
                await worker.transition_stage(
                    session,
                    run_id=target_run_id,
                    stage_name=stage.stage_name,
                    fence_token=fence_token,
                    status="succeeded",
                    progress_pct=100,
                    metadata=there,
                )
                await _drain_outbox()
                with contextlib.suppress(Exception):
                    await session.commit()
                stage_idx += 1
                continue

            # Append stage start log
            await service.append_logs(
                session,
                run_id=target_run_id,
                stage_name=stage.stage_name,
                entries=[what_happens(stage.stage_name, (run.configuration or {}).get("plan_steps"))],
                fence_token=fence_token,
            )
            with contextlib.suppress(Exception):
                await session.commit()

            # Check cancellation right before evaluator execution
            if await worker.check_cancellation(session, run_id=target_run_id, fence_token=fence_token):
                await alongside.stop()  # first, because both write to the run
                return await cancel_settler.settle_cancellation(
                    session,
                    run=run,
                    current_stage=stage,
                    fence_token=fence_token,
                    reason="Pipeline cancelled cooperatively by worker",
                )

            try:
                # Apply configured operational stage delay if requested
                cfg = run.configuration or {}
                delays = cfg.get("stage_delays") or {}
                stg_delay = float(delays.get(stage.stage_name, 0.0))
                if stg_delay > 0:
                    remaining = stg_delay
                    while remaining > 0:
                        sleep_chunk = min(remaining, 1.0)
                        await asyncio.sleep(sleep_chunk)
                        remaining -= sleep_chunk
                        await worker.heartbeat(session, run_id=target_run_id, fence_token=fence_token)

                # Locate stage or gate evaluator
                context["stage_name"] = stage.stage_name
                evaluator = stage_evaluator(stage.stage_name, stage.gate_id)

                if alongside.has(stage.stage_name):
                    # Nothing is held while it is waited for: the other session writes to the same run.
                    await session.commit()
                    result = await alongside.result(
                        lambda: worker.check_cancellation(session, run_id=target_run_id, fence_token=fence_token)
                    )
                    await session.refresh(stage)
                    await session.refresh(run)
                elif evaluator is not None:
                    if inspect.iscoroutinefunction(evaluator):
                        result = await evaluator(session, run, context)
                    else:
                        res = evaluator(session, run, context)
                        if inspect.iscoroutine(res):
                            result = await res
                        else:
                            result = res
                else:
                    result = GateResult(
                        gate_id=stage.gate_id or "",
                        passed=True,
                        status="succeeded",
                        message=f"Stage {stage.stage_name} completed",
                    )
            except Exception as exc:
                logger.exception("Unexpected exception evaluating stage %s: %s", stage.stage_name, exc)
                with contextlib.suppress(Exception):
                    await session.rollback()
                result = GateResult(
                    gate_id=stage.gate_id or "",
                    passed=False,
                    status="failed",
                    message=f"Stage {stage.stage_name} failed with internal error: {str(exc)}",
                )

            # Immediate heartbeat refresh on session to ensure active lease for state transition or recovery
            with contextlib.suppress(Exception):
                await worker.heartbeat(session, run_id=target_run_id, fence_token=fence_token)

            stage_passed = getattr(result, "overall_passed", getattr(result, "passed", False))
            details = getattr(result, "details", {})
            message = getattr(result, "message", "")

            if stage_passed:
                if isinstance(details, dict) and "deployment_receipt" in details:
                    run.configuration = {
                        **(run.configuration or {}),
                        "deployment_receipt": details["deployment_receipt"],
                    }
                    session.add(run)
                # Append success log
                await service.append_logs(
                    session,
                    run_id=target_run_id,
                    stage_name=stage.stage_name,
                    entries=[(message, "INFO")],
                    fence_token=fence_token,
                )
                # Transition stage to succeeded
                await worker.transition_stage(
                    session,
                    run_id=target_run_id,
                    stage_name=stage.stage_name,
                    fence_token=fence_token,
                    status="succeeded",
                    progress_pct=100,
                    metadata=details,
                )
                await _drain_outbox()
                # Heartbeat after successful stage
                await worker.heartbeat(session, run_id=target_run_id, fence_token=fence_token)
                with contextlib.suppress(Exception):
                    await session.commit()
                stage_idx += 1
                if stage.stage_name == "G2_artifact" and run.strategy != "plan" and plan_steps(run):
                    stages = await service.adopt_plan(session, run)
            else:
                # A failure is diagnosed from its exact output and repaired, a few times. What only a person can do ends
                # the run with that said. A provider still building, or a user who cancelled, is not a failure to repair.
                cfg = run.configuration or {}
                still_building = stage.stage_name in ("vercel_deploy", "github_release") and (
                    bool(details.get("is_provider_timeout"))
                    or bool(details.get("timed_out"))
                    or details.get("ready_state") in ("BUILDING", "INITIALIZING", "ANALYZING", "DEPLOYING")
                )
                cancelled = bool(details.get("cancelled") or details.get("cancelled_by_operator")) or getattr(
                    run, "status", None
                ) in ("cancelling", "cancelled")
                errors: list[str] = stage_errors.setdefault(stage.stage_name, [])
                error = same_error(message, details)
                repairable = (
                    bool(cfg.get("enable_ai_recovery", True))
                    and stage.stage_name not in ("G1_blueprint", "G2_artifact")
                    and not still_building
                    and not cancelled
                    and not _is_simulation_mode(session, run, context)
                    and may_repair(errors, error)
                )
                if repairable:
                    errors.append(error)
                    heartbeat_mgr.assert_ownership()
                    repair = await repair_failure(
                        session,
                        run,
                        stage=stage.stage_name,
                        details=dict(details) if isinstance(details, dict) else {},
                        message=message or f"Stage '{stage.stage_name}' failed.",
                        workspace_path=resolve_workspace_path(workspace_dir_val),
                        context=context,
                    )
                    heartbeat_mgr.assert_ownership()
                    event_seq = await next_event(session, run)
                    session.add(
                        AutonomousDeploymentOutbox(
                            run_id=run.id,
                            event_seq=event_seq,
                            event_type="recovery_attempted",
                            payload={
                                "run_id": str(run.id),
                                "stage_name": stage.stage_name,
                                "iteration": len(errors),
                                "status": "repaired" if repair.retry else "stopped",
                                "root_cause": repair.diagnosis.get("cause"),
                                "operator_message": repair.message,
                            },
                            status="pending",
                        )
                    )
                    await session.flush()
                    await _drain_outbox()
                    if repair.retry:
                        await capture_authoritative_readiness_checkpoint(
                            session=session,
                            run=run,
                            checkpoint_type="recovery_recheck",
                            assessment_version=sum(len(one) for one in stage_errors.values()),
                            workspace_path=resolve_workspace_path(workspace_dir_val),
                            context=context,
                        )
                        run.primary_error = None
                        await service.append_logs(
                            session,
                            run_id=target_run_id,
                            stage_name=stage.stage_name,
                            entries=[
                                (
                                    "Repaired. Trying again: "
                                    f"{what_happens(stage.stage_name, (run.configuration or {}).get('plan_steps'))} "
                                    f"(repair {len(errors)})",
                                    "INFO",
                                )
                            ],
                            fence_token=fence_token,
                        )
                        with contextlib.suppress(Exception):
                            await session.commit()
                        # Whatever had been delivered from a file that is different now is delivered again first.
                        changed = [str(c["path"]) for c in repair.diagnosis.get("changes") or []]
                        if changed:
                            await alongside.files_changed()
                        stage_idx = continue_from(run, stages, stage_idx, changed)
                        for again in stages[stage_idx:]:
                            if again.status == "succeeded":
                                again.status = "pending"
                        continue
                    message = f"{message.rstrip('. ')}. {repair.message}".strip()
                    details = {**(details if isinstance(details, dict) else {}), "diagnosis": repair.diagnosis}

                if not cancelled and not _is_simulation_mode(session, run, context):
                    left = await leave_nothing_behind(session, run, stage=stage.stage_name, context=context)
                    message = f"{message.rstrip()} {left}".strip() if left else message
                    heartbeat_mgr.assert_ownership()

                # Append failure log
                await service.append_logs(
                    session,
                    run_id=target_run_id,
                    stage_name=stage.stage_name,
                    entries=[(message, "ERROR")],
                    fence_token=fence_token,
                )
                if not cancelled and (others := the_others(run, stages, stage)):
                    # One place that does not work is no reason to keep the project from the others.
                    if first_error is None:
                        first_error = _primary_error(stage, message, details)
                    await worker.transition_stage(
                        session,
                        run_id=target_run_id,
                        stage_name=stage.stage_name,
                        fence_token=fence_token,
                        status="failed",
                        progress_pct=stage.progress_pct,
                        metadata=details,
                        error_message=message,
                        ends_run=False,
                    )
                    for later in same_place_after(run, stages, stage):
                        await worker.transition_stage(
                            session,
                            run_id=target_run_id,
                            stage_name=later.stage_name,
                            fence_token=fence_token,
                            status="skipped",
                            progress_pct=0,
                            metadata={"prerequisite_failed": stage.stage_name},
                            error_message=f"Skipped: prerequisite '{stage.stage_name}' failed",
                        )
                    run.primary_error = None
                    if any(one.status in ("pending", "waiting") for one in others):
                        await service.append_logs(
                            session,
                            run_id=target_run_id,
                            stage_name=stage.stage_name,
                            entries=[("This place did not work. The others go on.", "WARN")],
                            fence_token=fence_token,
                        )
                    await _drain_outbox()
                    with contextlib.suppress(Exception):
                        await session.commit()
                    stage_idx += 1
                    continue

                # Transition stage to failed
                await worker.transition_stage(
                    session,
                    run_id=target_run_id,
                    stage_name=stage.stage_name,
                    fence_token=fence_token,
                    status="failed",
                    progress_pct=stage.progress_pct,
                    metadata=details,
                    error_message=message,
                )
                # Mark run failed and record primary error
                fail_now = datetime.now(UTC)
                run.status = "failed"
                run.primary_error = first_error or _primary_error(stage, message, details)
                redacted_msg = redact_secrets(message) if isinstance(message, str) else message
                run.error_summary = redacted_msg or f"Stage '{stage.stage_name}' failed."
                if first_error is not None:
                    run.error_summary = how_it_ended(run, stages)
                await remember_the_files(session, run)
                run.completed_at = fail_now

                # Settle all subsequent unexecuted stages as skipped
                for downstream in stages:
                    if downstream.position > stage.position and downstream.status in ("pending", "waiting"):
                        downstream.status = "skipped"
                        downstream.error_message = f"Skipped: prerequisite '{stage.stage_name}' failed"
                        downstream.completed_at = fail_now
                        downstream.progress_pct = 0
                        downstream_meta = {
                            "prerequisite_failed": stage.stage_name,
                            "skipped_at": fail_now.isoformat(),
                        }
                        downstream.stage_metadata = {**(downstream.stage_metadata or {}), **downstream_meta}
                        await worker.transition_stage(
                            session,
                            run_id=target_run_id,
                            stage_name=downstream.stage_name,
                            fence_token=fence_token,
                            status="skipped",
                            progress_pct=0,
                            metadata=downstream_meta,
                            error_message=downstream.error_message,
                        )

                event_seq = await next_event(session, run)
                outbox = AutonomousDeploymentOutbox(
                    run_id=run.id,
                    event_seq=event_seq,
                    event_type="run_failed",
                    payload={
                        "run_id": str(run.id),
                        "project_id": str(run.project_id),
                        "status": "failed",
                        "progress_pct": run.progress_pct,
                        "current_stage": stage.stage_name,
                        "error_summary": run.error_summary,
                        "completed_at": fail_now.isoformat(),
                    },
                    status="pending",
                )
                session.add(outbox)
                await session.flush()
                await _drain_outbox()

                await session.flush()
                with contextlib.suppress(Exception):
                    await session.commit()
                # Pipeline stops immediately; subsequent stages remain pending
                return run

        # 7. Full completion: mark run succeeded, progress_pct=100, completed_at=now()
        finish_now = datetime.now(UTC)
        partly = bool(did_not_work(stages))
        run.status = "failed" if partly else "succeeded"
        run.progress_pct = 100
        if run.completed_at is None:
            run.completed_at = finish_now
        if partly:
            run.error_summary = how_it_ended(run, stages)
            run.primary_error = first_error
            await remember_the_files(session, run)

        event_seq = await next_event(session, run)
        outbox = AutonomousDeploymentOutbox(
            run_id=run.id,
            event_seq=event_seq,
            event_type="run_failed" if partly else "run_succeeded",
            payload={
                "run_id": str(run.id),
                "project_id": str(run.project_id),
                "status": str(run.status),
                "progress_pct": 100,
                "completed_at": finish_now.isoformat(),
            },
            status="pending",
        )
        session.add(outbox)
        await session.flush()
        await _drain_outbox()
        with contextlib.suppress(Exception):
            await session.commit()
        return run
    finally:
        await alongside.stop()
        await heartbeat_mgr.stop()
