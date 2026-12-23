# SPDX-License-Identifier: Apache-2.0
"""Cancelling a run, and carrying on with one whose worker stopped."""

from __future__ import annotations

import asyncio
import operator
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Update
from sqlalchemy.sql.elements import BinaryExpression, BooleanClauseList, UnaryExpression
from src.deployments.autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentLog,
    AutonomousDeploymentOutbox,
    AutonomousDeploymentStage,
)
from src.deployments.autonomous_recovery import (
    MAX_RESUMES,
    AutonomousRecoverySweeper,
    CancellationSettlement,
    resume_stopped_runs,
)
from src.deployments.autonomous_schemas import (
    DeploymentStrategy,
)
from src.deployments.autonomous_service import (
    STAGE_G1_BLUEPRINT,
    build_stage_graph,
)
from src.deployments.autonomous_worker import (
    AutonomousWorker,
)

# ===========================================================================
# In-Memory SQLAlchemy Test Harness
# ===========================================================================


def _eval_clause(clause: Any, run: Any) -> bool:
    """Evaluates an arbitrary SQLAlchemy whereclause AST against an entity."""
    if clause is None:
        return True

    if hasattr(clause, "element") and not isinstance(clause, UnaryExpression):
        return _eval_clause(clause.element, run)

    if isinstance(clause, BooleanClauseList):
        if clause.operator is operator.or_:
            return any(_eval_clause(c, run) for c in clause.clauses)
        return all(_eval_clause(c, run) for c in clause.clauses)

    if isinstance(clause, BinaryExpression):
        left_name = getattr(clause.left, "name", None)
        run_val = getattr(run, left_name, None) if left_name else None
        right = clause.right
        val = getattr(right, "value", right)
        op_name = getattr(clause.operator, "__name__", "")

        if "is_not" in op_name:
            return run_val is not None
        if "is_" in op_name or op_name == "is":
            return run_val is None
        if "not_in" in op_name or "notin" in op_name:
            val_items = getattr(right, "value", right)
            return run_val not in val_items
        if "in_op" in op_name or "in_" in op_name:
            val_items = getattr(right, "value", right)
            return run_val in val_items

        if isinstance(run_val, datetime) and isinstance(val, datetime):
            if run_val.tzinfo is None and val.tzinfo is not None:
                run_val = run_val.replace(tzinfo=UTC)
            elif run_val.tzinfo is not None and val.tzinfo is None:
                val = val.replace(tzinfo=UTC)

        try:
            return bool(clause.operator(run_val, val))
        except Exception:
            return False

    if isinstance(clause, UnaryExpression):
        s = str(clause)
        if "IS NULL" in s:
            col_name = getattr(clause.element, "name", None)
            return getattr(run, col_name, None) is None
        if "IS NOT NULL" in s:
            col_name = getattr(clause.element, "name", None)
            return getattr(run, col_name, None) is not None

    return True


class MockScalars:
    """Mock scalars collection matching SQLAlchemy CursorResult."""

    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def first(self) -> Any | None:
        return self._items[0] if self._items else None

    def all(self) -> list[Any]:
        return list(self._items)


class MockResult:
    """Mock SQLAlchemy execution result."""

    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalars(self) -> MockScalars:
        return MockScalars(self._items)

    def scalar_one_or_none(self) -> Any | None:
        return self._items[0] if self._items else None

    def scalar(self) -> Any | None:
        return self._items[0] if self._items else None

    @property
    def rowcount(self) -> int:
        return len(self._items)


class MockAsyncSession:
    """In-memory AsyncSession supporting Select, Update, returning, and child relationships."""

    def __init__(self) -> None:
        self.runs: dict[uuid.UUID, AutonomousDeployment] = {}
        self.stages: list[AutonomousDeploymentStage] = []
        self.logs: list[AutonomousDeploymentLog] = []
        self.outbox: list[AutonomousDeploymentOutbox] = []

    def add(self, entity: Any) -> None:
        if isinstance(entity, AutonomousDeployment):
            self.runs[entity.id] = entity
        elif isinstance(entity, AutonomousDeploymentStage):
            if entity not in self.stages:
                self.stages.append(entity)
        elif isinstance(entity, AutonomousDeploymentLog):
            if entity not in self.logs:
                self.logs.append(entity)
        elif isinstance(entity, AutonomousDeploymentOutbox):
            if entity not in self.outbox:
                self.outbox.append(entity)

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def execute(self, stmt: Any) -> MockResult:
        if isinstance(stmt, Update) or (hasattr(stmt, "is_update") and stmt.is_update):
            matching_runs: list[AutonomousDeployment] = []
            for run in self.runs.values():
                if _eval_clause(stmt.whereclause, run):
                    matching_runs.append(run)

            for run in matching_runs:
                for k, v in stmt._values.items():
                    col_name = k.name
                    if isinstance(v, BinaryExpression):
                        left_name = getattr(v.left, "name", col_name)
                        left_val = getattr(run, left_name)
                        right_val = getattr(v.right, "value", v.right)
                        new_val = v.operator(left_val, right_val)
                    elif hasattr(v, "value"):
                        new_val = v.value
                    else:
                        new_val = v
                    setattr(run, col_name, new_val)

            if getattr(stmt, "_returning", None):
                return_col = stmt._returning[0]
                ret_vals = [getattr(r, return_col.name) for r in matching_runs]
                return MockResult(ret_vals)

            return MockResult([r.id for r in matching_runs])

        entity_cls = stmt.column_descriptions[0]["type"]

        if entity_cls is AutonomousDeployment:
            candidates = list(self.runs.values())
            for r in candidates:
                if not r.stages:
                    r.stages = [s for s in self.stages if s.run_id == r.id]
                    r.stages.sort(key=lambda s: s.position)

            matched = [r for r in candidates if _eval_clause(stmt.whereclause, r)]
            return MockResult(matched)

        elif entity_cls is AutonomousDeploymentStage:
            matched_stages = [
                s
                for s in self.stages
                if (not hasattr(stmt, "whereclause") or stmt.whereclause is None or _eval_clause(stmt.whereclause, s))
            ]
            matched_stages.sort(key=lambda s: s.position)
            return MockResult(matched_stages)

        elif entity_cls is AutonomousDeploymentLog:
            matched_logs = list(self.logs)
            if hasattr(stmt, "whereclause") and stmt.whereclause is not None:
                matched_logs = [log for log in matched_logs if _eval_clause(stmt.whereclause, log)]
            matched_logs.sort(key=lambda entry: entry.log_seq)
            return MockResult(matched_logs)

        elif entity_cls is AutonomousDeploymentOutbox:
            matched_outbox = [
                o
                for o in self.outbox
                if (not hasattr(stmt, "whereclause") or stmt.whereclause is None or _eval_clause(stmt.whereclause, o))
            ]
            return MockResult(matched_outbox)

        return MockResult([])


async def _create_test_run(
    session: MockAsyncSession,
    strategy: DeploymentStrategy = DeploymentStrategy.DOCKER_GITHUB_VERCEL,
    status: str = "pending",
    fence_token: int = 0,
    lease_expires_at: datetime | None = None,
    worker_id: str | None = None,
    config_overrides: dict[str, Any] | None = None,
) -> AutonomousDeployment:
    """Helper to initialize an autonomous deployment run with strategy-appropriate stages."""
    project_id = uuid.uuid4()
    run_id = uuid.uuid4()

    default_config: dict[str, Any] = {"strategy": strategy.value}
    if strategy in (
        DeploymentStrategy.DOCKER_GITHUB_VERCEL,
        DeploymentStrategy.DOCKER_GITHUB,
        DeploymentStrategy.GITHUB_ONLY,
    ):
        default_config["github_config"] = {
            "repository_name": "forgeops/test-repo",
            "target_branch": "main",
            "commit_message": "Automated deployment by ForgeOps",
        }
    if strategy in (DeploymentStrategy.DOCKER_GITHUB_VERCEL, DeploymentStrategy.VERCEL_ONLY):
        default_config["vercel_config"] = {
            "project_name": "forgeops-app",
            "production_deploy": True,
        }
    if strategy in (DeploymentStrategy.DOCKER_GITHUB_VERCEL, DeploymentStrategy.DOCKER_GITHUB):
        default_config["docker_config"] = {
            "port_bindings": {"8080": 8080},
            "container_name": "forgeops-test-cnt",
        }

    if config_overrides:
        default_config.update(config_overrides)

    run = AutonomousDeployment(
        id=run_id,
        project_id=project_id,
        status=status,
        strategy=strategy.value,
        configuration=default_config,
        progress_pct=0,
        payload_hash="dummy_hash_for_testing",
        created_by=uuid.uuid4(),
        dispatch_status="pending",
        fence_token=fence_token,
        lease_expires_at=lease_expires_at,
        worker_id=worker_id,
        log_sequence_counter=0,
        outbox_sequence_counter=1,
    )
    session.add(run)

    stage_defs = build_stage_graph(strategy)
    stages: list[AutonomousDeploymentStage] = []
    for pos, (s_name, g_id) in enumerate(stage_defs, start=1):
        st = AutonomousDeploymentStage(
            id=uuid.uuid4(),
            run_id=run.id,
            stage_name=s_name,
            gate_id=g_id,
            position=pos,
            status="pending",
            progress_pct=0,
            stage_metadata={},
        )
        session.add(st)
        stages.append(st)

    run.stages = stages
    await session.flush()
    return run


# ===========================================================================
# Mock Subprocess Helper
# ===========================================================================


class MockProcess:
    """Mock subprocess tracking terminate, kill, and exit state."""

    def __init__(self, exits_on_terminate: bool = True) -> None:
        self.pid = 9999
        self.exits_on_terminate = exits_on_terminate
        self.terminated = False
        self.killed = False
        self.returncode: int | None = None

    def terminate(self) -> None:
        self.terminated = True
        if self.exits_on_terminate:
            self.returncode = -15  # SIGTERM

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9  # SIGKILL

    def poll(self) -> int | None:
        return self.returncode

    async def wait(self) -> int:
        if self.exits_on_terminate and self.terminated:
            return -15
        if self.killed:
            return -9
        # Stubborn process: simulate hanging
        await asyncio.sleep(10.0)
        return 0


# ===========================================================================
# 1. Subprocess Cancellation Settlement Tests
# ===========================================================================


class TestCancellationSettlement:
    """Verifies cooperative child process tracking, graceful SIGTERM, SIGKILL escalation,
    and terminal cancelled status settlement.
    """

    @pytest.mark.asyncio
    async def test_graceful_sigterm_cancellation(self) -> None:
        """When child process exits cleanly upon SIGTERM, kill() is never invoked."""
        session = MockAsyncSession()
        run = await _create_test_run(session, status="running")
        settler = CancellationSettlement()

        proc = MockProcess(exits_on_terminate=True)
        settler.register_process(run.id, proc)

        assert proc in settler.get_active_processes(run.id)

        # Settle cancellation
        cancelled_run = await settler.settle_cancellation(
            session,
            run=run,
            grace_period_seconds=1.0,
            reason="User cancelled pipeline",
        )

        # Assert process signals
        assert proc.terminated is True
        assert proc.killed is False
        assert proc.returncode == -15

        # Assert run state
        assert cancelled_run.status == "cancelled"
        assert cancelled_run.completed_at is not None
        assert cancelled_run.error_summary == "User cancelled pipeline"

        # Assert outbox event
        outbox_events = [o for o in session.outbox if o.run_id == run.id and o.event_type == "run_cancelled"]
        assert len(outbox_events) == 1
        assert outbox_events[0].payload["status"] == "cancelled"

        # Process list should be cleared
        assert settler.get_active_processes(run.id) == []

    @pytest.mark.asyncio
    async def test_escalation_to_sigkill_when_process_hangs(self) -> None:
        """When child process ignores SIGTERM, settlement escalates to SIGKILL after grace period."""
        session = MockAsyncSession()
        run = await _create_test_run(session, status="running")
        settler = CancellationSettlement()

        # Stubborn process does not exit on terminate
        stubborn_proc = MockProcess(exits_on_terminate=False)
        settler.register_process(run.id, stubborn_proc)

        # Settle with tiny grace period for fast test execution
        cancelled_run = await settler.settle_cancellation(
            session,
            run=run,
            grace_period_seconds=0.05,
            reason="Timeout exceeded",
        )

        assert stubborn_proc.terminated is True
        assert stubborn_proc.killed is True
        assert stubborn_proc.returncode == -9

        assert cancelled_run.status == "cancelled"
        assert cancelled_run.completed_at is not None

    @pytest.mark.asyncio
    async def test_cancels_active_asyncio_tasks(self) -> None:
        """Registered asyncio tasks are cleanly cancelled during settlement."""
        session = MockAsyncSession()
        run = await _create_test_run(session, status="running")
        settler = CancellationSettlement()

        async def _long_running_task() -> None:
            await asyncio.sleep(60.0)

        task = asyncio.create_task(_long_running_task())
        settler.register_task(run.id, task)

        await settler.settle_cancellation(session, run=run)
        await asyncio.sleep(0)

        # Task was cancelled
        cancelling = task.cancelling() if hasattr(task, "cancelling") else False
        assert task.cancelled() or cancelling or task.done()
        try:
            await task
        except asyncio.CancelledError:
            pass

    @pytest.mark.asyncio
    async def test_settles_running_stages_to_cancelled(self) -> None:
        """Any stages currently running are marked cancelled with completed_at set."""
        session = MockAsyncSession()
        run = await _create_test_run(session, status="running")
        settler = CancellationSettlement()

        g1_stage = next(s for s in run.stages if s.stage_name == STAGE_G1_BLUEPRINT)
        g1_stage.status = "running"
        g1_stage.started_at = datetime.now(UTC)

        await settler.settle_cancellation(
            session,
            run=run,
            current_stage=g1_stage,
        )

        assert g1_stage.status == "cancelled"
        assert g1_stage.completed_at is not None
        assert run.status == "cancelled"

    @pytest.mark.asyncio
    async def test_pipeline_integration_with_cancellation_settlement(self) -> None:
        """Worker pipeline cooperatively terminates active processes and settles on cancellation."""
        session = MockAsyncSession()
        run = await _create_test_run(session, status="cancelling")

        worker = AutonomousWorker(worker_id="test-cancel-worker")
        proc = MockProcess(exits_on_terminate=True)
        worker.cancellation_settlement.register_process(run.id, proc)

        cancelled_run = await worker.run_pipeline(session, run_id=run.id)

        assert proc.terminated is True
        assert cancelled_run.status == "cancelled"
        assert cancelled_run.completed_at is not None


# ===========================================================================
# 2. Compensation Rollback Tests
# ===========================================================================


# ===========================================================================
# 3. Autonomous Recovery Sweeper Tests
# ===========================================================================


class _Dispatcher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(self, task: str, payload: dict[str, Any]) -> None:
        self.sent.append((task, payload))


async def _stopped(session: MockAsyncSession, **state: Any) -> AutonomousDeployment:
    """A run whose worker has not been heard of for ninety seconds."""
    lost = {"status": "running", "fence_token": 1, "worker_id": "gone"} | state
    return await _create_test_run(session, lease_expires_at=datetime.now(UTC) - timedelta(seconds=90), **lost)


class TestRunsWhoseWorkerStopped:
    async def test_another_worker_carries_on_and_can_claim_the_run(self) -> None:
        session, dispatcher = MockAsyncSession(), _Dispatcher()
        run = await _stopped(session)
        run.current_stage = "deliver_1"
        assert [r.id for r in await AutonomousRecoverySweeper().sweep(session, dispatcher=dispatcher)] == [run.id]

        assert dispatcher.sent == [
            ("autonomous_deploy_run", {"run_id": str(run.id), "project_id": str(run.project_id)})
        ]
        assert run.fence_token == 2, "whatever the old worker still tries is refused"
        assert run.lease_expires_at is None and run.worker_id is None, "a lease held here would lock the new worker out"
        assert run.status == "running" and run.configuration["resumed"] == 1
        event = next(o for o in session.outbox if o.event_type == "run_recovered")
        assert "goes on from deliver_1" in event.payload["message"]

    async def test_a_run_that_was_never_picked_up_is_sent_again(self) -> None:
        session, dispatcher = MockAsyncSession(), _Dispatcher()
        run = await _create_test_run(session, status="running", fence_token=0, lease_expires_at=None, worker_id=None)
        run.dispatch_requested_at = datetime.now(UTC) - timedelta(seconds=90)
        await AutonomousRecoverySweeper().sweep(session, dispatcher=dispatcher)
        assert len(dispatcher.sent) == 1
        await AutonomousRecoverySweeper().sweep(session, dispatcher=dispatcher)
        assert len(dispatcher.sent) == 1, "it was only just sent, so it is given time"

    async def test_a_run_that_stops_every_worker_is_ended(self) -> None:
        session, dispatcher = MockAsyncSession(), _Dispatcher()
        run = await _stopped(session)
        run.current_stage, run.stages[0].status = run.stages[0].stage_name, "running"
        run.configuration = {**run.configuration, "resumed": MAX_RESUMES}
        await AutonomousRecoverySweeper().sweep(session, dispatcher=dispatcher)
        assert dispatcher.sent == [] and run.status == "failed" and "stopped 4 times" in run.error_summary
        assert run.stages[0].status == "failed" and {s.status for s in run.stages[1:]} == {"skipped"}

    async def test_a_run_that_was_being_cancelled_is_cancelled(self) -> None:
        session, dispatcher = MockAsyncSession(), _Dispatcher()
        run = await _stopped(session, status="cancelling")
        await AutonomousRecoverySweeper().sweep(session, dispatcher=dispatcher)
        assert run.status == "cancelled" and dispatcher.sent == []

    async def test_a_living_worker_and_a_finished_run_are_left_alone(self) -> None:
        session, dispatcher, now = MockAsyncSession(), _Dispatcher(), datetime.now(UTC)
        for seconds in (20, -15):
            await _create_test_run(session, status="running", lease_expires_at=now + timedelta(seconds=seconds))
        for status in ("succeeded", "failed", "cancelled", "rolled_back"):
            await _create_test_run(session, status=status, lease_expires_at=now - timedelta(seconds=120))
        assert await AutonomousRecoverySweeper().sweep(session, dispatcher=dispatcher) == []

    async def test_one_failed_look_is_not_the_last_one(self) -> None:
        looks = 0

        def broken() -> Any:
            nonlocal looks
            looks += 1
            raise ConnectionError("the database is restarting")

        task = asyncio.create_task(resume_stopped_runs(broken, _Dispatcher(), every_seconds=0))
        while looks < 3:
            await asyncio.sleep(0)
        task.cancel()
