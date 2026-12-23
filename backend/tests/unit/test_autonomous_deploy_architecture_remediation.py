# SPDX-License-Identifier: Apache-2.0
"""G2 refuses to write files for a source it does not have, and says where the files it uses came from."""

from __future__ import annotations

import asyncio
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from src.deployments.autonomous_gates import (
    evaluate_g2_existing_artifacts,
)
from src.deployments.autonomous_models import AutonomousDeployment
from src.deployments.autonomous_schemas import DeploymentStrategy
from src.deployments.autonomous_worker import (
    AutonomousWorker,
    PipelineHeartbeat,
)

from tests.unit.test_autonomous_gates import MockAsyncSession

pytestmark = [pytest.mark.mandatory]


class StubRows:
    """Mock result set implementing scalar and iterable row protocols."""

    def __init__(
        self,
        scalar_val: Any = None,
        rows: list[Any] | None = None,
        mappings_list: list[dict[str, Any]] | None = None,
    ) -> None:
        self._scalar = scalar_val
        self._rows = rows or []
        self._mappings = mappings_list or []

    def scalar(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def scalars(self) -> StubRows:
        return self

    def first(self) -> Any:
        return self._mappings[0] if self._mappings else (self._rows[0] if self._rows else None)

    def mappings(self) -> StubRows:
        return self

    def __iter__(self):
        return iter(self._rows)

    def all(self) -> list[Any]:
        return self._rows


class LiveSessionStub:
    """Session stub simulating a real database session to trigger live G2 validation logic."""

    def __init__(
        self,
        *,
        file_tree_count: int = 10,
        project_name: str = "test-project",
        paths: list[str] | None = None,
        contents: dict[str, str] | None = None,
    ) -> None:
        self.file_tree_count = file_tree_count
        self.project_name = project_name
        self.paths = paths or []
        self.contents = contents or {}
        self.committed = False

    async def get(self, model_cls: Any, pk: Any) -> Any:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> StubRows:
        stmt_text = str(getattr(stmt, "text", stmt))
        if "count(*)" in stmt_text and "file_tree" in stmt_text:
            return StubRows(scalar_val=self.file_tree_count, rows=[(self.file_tree_count,)])
        if "SELECT path FROM file_tree" in stmt_text:
            return StubRows(rows=[(p,) for p in self.paths])
        if "SELECT f.path, c.content FROM file_contents" in stmt_text:
            return StubRows(rows=[(p, c) for p, c in self.contents.items()])
        if "FROM projects" in stmt_text or "SELECT name FROM projects" in stmt_text:
            return StubRows(
                scalar_val=self.project_name,
                mappings_list=[{"name": self.project_name, "path": "/test", "settings": {}}],
            )
        if "SELECT inventory FROM analysis_reports" in stmt_text:
            return StubRows(scalar_val={})
        return StubRows(scalar_val=1)

    async def commit(self) -> None:
        self.committed = True

    async def flush(self) -> None:
        pass


def _create_test_run(
    project_id: uuid.UUID,
    strategy: DeploymentStrategy = DeploymentStrategy.DOCKER_GITHUB,
    source_prep_status: str = "source_ready",
    workspace_path: str = "",
) -> AutonomousDeployment:
    run_id = uuid.uuid4()
    return AutonomousDeployment(
        id=run_id,
        project_id=project_id,
        status="running",
        strategy=strategy,
        configuration={
            "strategy": strategy.value,
            "simulation_mode": False,
            "source_preparation": {
                "status": source_prep_status,
                "workspace_path": workspace_path,
            },
        },
    )


# Scenario 1: G2 prerequisite - Fails before generation when canonical index is missing or empty
@pytest.mark.asyncio
async def test_g2_prerequisite_fails_when_canonical_index_missing() -> None:
    project_id = uuid.uuid4()
    with tempfile.TemporaryDirectory() as tmp_dir:
        ws = Path(tmp_dir)
        (ws / "main.py").write_text("print('test')", encoding="utf-8")

        session = LiveSessionStub(file_tree_count=0)
        run = _create_test_run(project_id, workspace_path=str(ws))

        res = await evaluate_g2_existing_artifacts(
            session,  # type: ignore[arg-type]
            run,
            context={"is_live": True, "force_source_prep_check": True},
        )
        assert res.passed is False
        assert res.status == "failed"
        assert res.details.get("error") == "canonical_index_missing"
        assert "no codebase index exists in file_tree" in res.message


# Scenario 2: G2 prerequisite - Fails when source preparation status is not 'source_ready'
@pytest.mark.asyncio
async def test_g2_prerequisite_fails_when_source_prep_not_ready() -> None:
    project_id = uuid.uuid4()
    with tempfile.TemporaryDirectory() as tmp_dir:
        ws = Path(tmp_dir)
        (ws / "main.py").write_text("print('test')", encoding="utf-8")

        session = LiveSessionStub(file_tree_count=10)
        run = _create_test_run(project_id, source_prep_status="cloning", workspace_path=str(ws))

        res = await evaluate_g2_existing_artifacts(
            session,  # type: ignore[arg-type]
            run,
            context={"is_live": True, "force_source_prep_check": True},
        )
        assert res.passed is False
        assert res.status == "failed"
        assert res.details.get("error") == "source_prep_not_ready"
        assert "source_ready" in res.message


# Scenario 3: G2 prerequisite - Fails when workspace directory does not exist or is empty
@pytest.mark.asyncio
async def test_g2_prerequisite_fails_when_workspace_missing_or_empty() -> None:
    project_id = uuid.uuid4()
    session = LiveSessionStub(file_tree_count=10)

    # Sub-case A: Non-existent workspace path
    run_missing = _create_test_run(
        project_id,
        workspace_path=f"C:/non_existent_path_{uuid.uuid4().hex}",
    )
    res_missing = await evaluate_g2_existing_artifacts(
        session,  # type: ignore[arg-type]
        run_missing,
        context={"is_live": True, "force_source_prep_check": True},
    )
    assert res_missing.passed is False
    assert res_missing.status == "failed"
    assert res_missing.details.get("error") == "workspace_missing_on_disk"

    # Sub-case B: Empty workspace directory
    with tempfile.TemporaryDirectory() as tmp_dir:
        empty_ws = Path(tmp_dir)
        run_empty = _create_test_run(project_id, workspace_path=str(empty_ws))
        res_empty = await evaluate_g2_existing_artifacts(
            session,  # type: ignore[arg-type]
            run_empty,
            context={"is_live": True, "force_source_prep_check": True},
        )
        assert res_empty.passed is False
        assert res_empty.status == "failed"
        assert res_empty.details.get("error") == "workspace_missing_on_disk"


# Scenario 10: Worker lease heartbeat and fencing tokens remain preserved
@pytest.mark.asyncio
async def test_worker_lease_fencing_preserved() -> None:
    session = MockAsyncSession()
    worker = AutonomousWorker(worker_id="worker-1")
    now = datetime.now(UTC)

    run = AutonomousDeployment(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        status="running",
        fence_token=1,
        worker_id="worker-1",
        lease_expires_at=now + timedelta(seconds=0.30),
    )
    # Register run in MockAsyncSession
    session.runs[run.id] = run
    initial_lease = run.lease_expires_at

    heartbeat_mgr = PipelineHeartbeat(
        worker=worker,
        session=session,  # type: ignore[arg-type]
        run_id=run.id,
        fence_token=1,
        run=run,
        interval_seconds=0.03,
    )

    await heartbeat_mgr.start()
    try:
        # Sleep to allow heartbeat renewals to run
        await asyncio.sleep(0.12)
        assert heartbeat_mgr.renewal_count >= 1
        assert run.lease_expires_at > initial_lease
        assert heartbeat_mgr.ownership_lost_event.is_set() is False
        heartbeat_mgr.assert_ownership()
    finally:
        await heartbeat_mgr.stop()
