# SPDX-License-Identifier: Apache-2.0
"""A run's gate sequence, its readiness checkpoints and its fencing, against a real database.

Diagnosing and repairing a failed delivery is proved in `tests/integration/test_automatic_runs.py`, because it needs the
engineer's routes, governance and an agent to answer.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from src.deployments import autonomous_gates
from src.deployments.autonomous_gates import (
    GateResult,
    receipt_key,
)
from src.deployments.autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentOutbox,
    AutonomousDeploymentStage,
    ReadinessCheckpoint,
)
from src.deployments.autonomous_schemas import DeploymentStrategy
from src.deployments.autonomous_service import (
    STAGE_G1_BLUEPRINT,
    STAGE_G7_VERIFICATION,
    build_stage_graph,
)
from src.deployments.autonomous_worker import (
    AutonomousWorker,
    WorkerFencingLostError,
    run_pipeline,
)

pytestmark = [pytest.mark.mandatory]


def _build_test_pg_url() -> str | None:
    """The database these tests may WRITE to, or None to skip.

    NEVER A DEFAULT. This used to fall back to `forgeops` on 127.0.0.1:15432 -- the developer's LIVE stack --
    and the worker under test commits, so the fixture's rollback could not undo it: every local run left
    `test-project-*` rows in the user's real project list (eight on 2026-10-15, four more on 2026-11-02).
    CI sets DATABASE_URL to its own throwaway service; locally, point FORGEOPS_TEST_DATABASE_URL at a
    disposable database.
    """
    if direct := os.getenv("DATABASE_URL"):
        if "@localhost" in direct or "@127.0.0.1" in direct:
            return direct
    return os.getenv("FORGEOPS_TEST_DATABASE_URL") or None


TEST_PG_URL = _build_test_pg_url()


@pytest.fixture
async def pg_session():
    """AsyncSession connected to PostgreSQL container, rolled back cleanly after each test."""
    if TEST_PG_URL is None:
        pytest.skip("set DATABASE_URL (CI) or FORGEOPS_TEST_DATABASE_URL to a DISPOSABLE database to run this")
    engine = create_async_engine(TEST_PG_URL, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        trans = await session.begin()
        try:
            yield session
        finally:
            if trans.is_active:
                await trans.rollback()
    await engine.dispose()


async def _create_test_run_in_pg(
    session: AsyncSession,
    *,
    strategy: DeploymentStrategy = DeploymentStrategy.DOCKER_GITHUB_VERCEL,
    configuration: dict[str, Any] | None = None,
) -> AutonomousDeployment:
    """Creates a real AutonomousDeployment with stages in the PostgreSQL test container."""
    user_id = (await session.execute(text("SELECT id FROM users LIMIT 1"))).scalar()
    if user_id is None:
        user_id = uuid.uuid4()
        await session.execute(
            text(
                "INSERT INTO users (id, idp_subject, email, name, role, is_active, created_at, updated_at) "
                "VALUES (:uid, :sub, :email, 'Test User', 'admin', true, now(), now())"
            ),
            {"uid": user_id, "sub": f"sub-{user_id.hex[:8]}", "email": f"test-{user_id.hex[:8]}@forgeops.local"},
        )
    project_id = uuid.uuid4()
    await session.execute(
        text("INSERT INTO projects (id, name, path) VALUES (:id, :name, :path) ON CONFLICT (id) DO NOTHING"),
        {
            "id": project_id,
            "name": f"test-project-{project_id.hex[:8]}",
            "path": f"/tmp/test-project-{project_id.hex[:8]}",
        },
    )
    run_id = uuid.uuid4()

    run = AutonomousDeployment(
        id=run_id,
        project_id=project_id,
        status="pending",
        strategy=strategy.value if hasattr(strategy, "value") else str(strategy),
        configuration=configuration or {},
        payload_hash=hashlib.sha256(str(run_id).encode()).hexdigest(),
        created_by=user_id,
        outbox_sequence_counter=0,
    )
    session.add(run)
    await session.flush([run])

    # Build and insert stages
    specs = build_stage_graph(strategy)
    stages: list[AutonomousDeploymentStage] = []
    for pos, (stg_name, gate_id) in enumerate(specs, start=1):
        stage = AutonomousDeploymentStage(
            id=uuid.uuid4(),
            run_id=run_id,
            stage_name=stg_name,
            position=pos,
            gate_id=gate_id,
            status="pending",
            progress_pct=0,
            stage_metadata={},
        )
        session.add(stage)
        stages.append(stage)

    await session.flush(stages)
    stmt = (
        select(AutonomousDeployment)
        .options(selectinload(AutonomousDeployment.stages))
        .where(AutonomousDeployment.id == run_id)
    )
    res = await session.execute(stmt)
    return res.scalars().first()


# ---------------------------------------------------------------------------
# 1. Full Gate Sequence with R0, Physical G2 Synthesis, R1, and G7 Receipt
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_gate_sequence_with_readiness_checkpoints(
    pg_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A simulated run goes through every gate, records R0 and R1, signs a receipt, and writes nothing."""
    workspace = tmp_path / "app"
    workspace.mkdir(parents=True, exist_ok=True)
    pkg_json = workspace / "package.json"
    pkg_json.write_text(
        json.dumps(
            {
                "name": "full-gate-app",
                "dependencies": {"express": "^4.19.0"},
                "scripts": {"start": "node index.js"},
            }
        ),
        encoding="utf-8",
    )
    (workspace / "index.js").write_text("console.log('App running');\n", encoding="utf-8")
    (workspace / ".env.example").write_text("PORT=8080\n", encoding="utf-8")

    run_config = {
        "simulation_mode": True,
        "source_preparation": {"workspace_path": str(workspace)},
        "github_config": {"repository_name": "owner/repo", "target_branch": "main"},
        "vercel_config": {"project_name": "full-gate-app"},
    }

    run = await _create_test_run_in_pg(
        pg_session,
        strategy=DeploymentStrategy.DOCKER_GITHUB_VERCEL,
        configuration=run_config,
    )

    completed_run = await run_pipeline(
        pg_session,
        run_id=run.id,
        worker_id="test-worker-full-seq",
        context={
            "workspace_dir": str(workspace),
            "simulation_mode": True,
        },
    )

    # 1. Pipeline reached terminal success
    assert completed_run.status == "succeeded"
    assert completed_run.progress_pct == 100
    assert completed_run.completed_at is not None

    # 2. A simulation changes nothing, and says so
    assert sorted(p.name for p in workspace.iterdir()) == [".env.example", "index.js", "package.json"]
    g2 = next(s for s in completed_run.stages if s.stage_name == "G2_artifact")
    assert g2.stage_metadata["action"] == "SIMULATED"

    # 3. Checkpoints persisted in PostgreSQL database
    stmt = (
        select(ReadinessCheckpoint)
        .where(ReadinessCheckpoint.run_id == run.id)
        .order_by(ReadinessCheckpoint.assessment_version)
    )
    res = await pg_session.execute(stmt)
    checkpoints = res.scalars().all()

    cp_types = [c.checkpoint_type for c in checkpoints]
    assert "initial_r0" in cp_types
    assert "post_generation_r1" in cp_types

    r0_cp = next(c for c in checkpoints if c.checkpoint_type == "initial_r0")
    assert r0_cp.score is not None
    assert r0_cp.status == "completed"

    r1_cp = next(c for c in checkpoints if c.checkpoint_type == "post_generation_r1")
    assert r1_cp.score == r0_cp.score, "nothing was written, so nothing improved"
    assert r1_cp.status == "completed"

    # 4. G7 generated and signed HMAC-SHA256 deployment receipt
    receipt = (completed_run.configuration or {}).get("deployment_receipt")
    assert receipt is not None
    assert receipt["run_id"] == str(run.id)
    assert "agent" in receipt["verified_targets"]
    assert "github" in receipt["verified_targets"]
    assert "vercel" in receipt["verified_targets"]
    assert "signature" in receipt

    # Signed with this installation's own secret, and not with something that can be read in the source.
    body = json.dumps({k: v for k, v in receipt.items() if k != "signature"}, sort_keys=True).encode("utf-8")
    assert receipt["signature"] == hmac.new(receipt_key(), body, hashlib.sha256).hexdigest()
    monkeypatch.delenv("DEPLOYMENT_RECEIPT_SECRET_KEY", raising=False)
    monkeypatch.setattr(autonomous_gates, "get_settings", lambda: SimpleNamespace(envelope_pepper=SecretStr("another")))
    assert receipt["signature"] != hmac.new(receipt_key(), body, hashlib.sha256).hexdigest()

    # 5. All stages succeeded
    for stage in completed_run.stages:
        assert stage.status == "succeeded"


# ---------------------------------------------------------------------------
# 2. A failure in a simulated run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_simulated_failure_ends_the_run_and_is_not_repaired(
    pg_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Nothing was delivered, so there is nothing to diagnose. What came after the failure is skipped, not left pending."""
    workspace = tmp_path / "app-unrec"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "package.json").write_text(json.dumps({"name": "bad-app"}), encoding="utf-8")

    run_config = {
        "simulation_mode": True,
        "enable_ai_recovery": True,
        "source_preparation": {"workspace_path": str(workspace)},
        "github_config": {"repository_name": "owner/repo", "target_branch": "main"},
        "vercel_config": {"project_name": "bad-app"},
    }

    run = await _create_test_run_in_pg(
        pg_session,
        strategy=DeploymentStrategy.DOCKER_GITHUB_VERCEL,
        configuration=run_config,
    )

    calls = {"count": 0}

    async def _failing_delivery(session, r, ctx):
        calls["count"] += 1
        return GateResult(
            gate_id="",
            passed=False,
            status="failed",
            message="Application build crashed: SyntaxError in src/index.ts",
            details={
                "command": "npm run build",
                "exit_code": 1,
                "stderr": "SyntaxError: Unexpected token '(' in src/index.ts:14:2",
                "error_classification": "APPLICATION_CODE",
            },
        )

    monkeypatch.setattr(autonomous_gates, "evaluate_delivery", _failing_delivery)
    failed_run = await run_pipeline(
        pg_session,
        run_id=run.id,
        worker_id="test-worker-simulated-failure",
        context={
            "workspace_dir": str(workspace),
            "simulation_mode": True,
        },
    )

    # 1. Pipeline failed immediately without retry loop
    assert failed_run.status == "failed"
    assert calls["count"] == 1  # Exactly 1 call, zero retries

    # 2. Primary error recorded accurately
    assert failed_run.primary_error is not None
    assert failed_run.primary_error["stage_name"] == "deliver_1"
    assert "SyntaxError" in failed_run.primary_error["message"]

    # 3. Downstream stages settled as skipped
    stages_by_name = {s.stage_name: s for s in failed_run.stages}
    assert stages_by_name["deliver_1"].status == "failed"
    assert stages_by_name[STAGE_G7_VERIFICATION].status == "skipped"

    # 4. Outbox recorded run_failed
    stmt_outbox = select(AutonomousDeploymentOutbox).where(
        AutonomousDeploymentOutbox.run_id == run.id,
        AutonomousDeploymentOutbox.event_type == "run_failed",
    )
    res_outbox = await pg_session.execute(stmt_outbox)
    fail_outbox = res_outbox.scalar_one_or_none()
    assert fail_outbox is not None
    assert fail_outbox.payload["status"] == "failed"


# ---------------------------------------------------------------------------
# 3. Worker Fencing Preemption
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fencing_token_preempts_stale_worker(pg_session: AsyncSession):
    """Verifies that when a run's lease is preempted by a new worker (fence_token incremented):
    - Any subsequent write by the stale worker raises WorkerFencingLostError immediately.
    - Prevents split-brain state mutations and rogue outbox emissions.
    """
    run = await _create_test_run_in_pg(pg_session)

    worker = AutonomousWorker()

    # 1. Worker A claims the run (token = 1)
    token_a = await worker.claim_run(pg_session, run_id=run.id, worker_id="worker-a")
    assert token_a == 1

    # 2. Force lease expiration on database record
    expired_time = datetime.now(UTC) - timedelta(seconds=60)
    await pg_session.execute(
        text("UPDATE autonomous_deployments SET lease_expires_at = :exp WHERE id = :id"),
        {"exp": expired_time, "id": run.id},
    )

    # 3. Worker B preempts and claims run (token = 2)
    token_b = await worker.claim_run(pg_session, run_id=run.id, worker_id="worker-b")
    assert token_b == 2

    # 4. Worker A attempts a guarded transition using stale token_a (1)
    with pytest.raises(WorkerFencingLostError) as exc_info:
        await worker.transition_stage(
            pg_session,
            run_id=run.id,
            stage_name=STAGE_G1_BLUEPRINT,
            fence_token=token_a,
            status="running",
        )

    assert "Worker fence lost" in str(exc_info.value) or "token superseded" in str(exc_info.value)
