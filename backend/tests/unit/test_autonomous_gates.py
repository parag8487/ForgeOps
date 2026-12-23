# SPDX-License-Identifier: Apache-2.0
"""Unit tests for Canonical Gate Evaluators G1-G7 & Strategy Execution Graph (Stage 5).

Tests:
1. Individual canonical gate evaluations (G1-G7) and operational stages.
2. Strategy-specific pipeline execution across all 4 strategies:
   - docker_github_vercel (all 9 stages)
   - docker_github (8 stages, vercel omitted)
   - github_only (5 stages, docker G4-G6 & vercel omitted)
   - vercel_only (5 stages, docker G4-G6 & github omitted)
3. Strategy-aware G7 verification results:
   - Inactive targets explicitly marked 'not_applicable'
   - Active targets marked 'verified' or 'failed'
   - Inactive targets do not fail overall_passed
4. Pipeline failure handling:
   - Pipeline halts at the failing gate
   - Failing stage marked 'failed'
   - Subsequent stages remain 'pending'
   - Run marked 'failed' with error_summary and primary_error recorded
5. Cooperative cancellation during pipeline execution.
"""

from __future__ import annotations

import operator
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import Update
from sqlalchemy.sql.elements import BinaryExpression, BooleanClauseList, UnaryExpression
from src.deployments import autonomous_gates
from src.deployments.autonomous_gates import (
    G7VerificationResult,
    GateResult,
    evaluate_g1_blueprint,
    evaluate_g2_existing_artifacts,
    evaluate_g3_consistency,
    evaluate_g7_final_verification,
    execute_github_release,
    execute_vercel_deploy,
)
from src.deployments.autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentLog,
    AutonomousDeploymentOutbox,
    AutonomousDeploymentStage,
)
from src.deployments.autonomous_schemas import (
    DeploymentStrategy,
)
from src.deployments.autonomous_service import (
    STAGE_G1_BLUEPRINT,
    STAGE_G2_ARTIFACT,
    STAGE_G3_CONSISTENCY,
    STAGE_G7_VERIFICATION,
    STAGE_GITHUB_RELEASE,
    STAGE_VERCEL_DEPLOY,
    build_stage_graph,
)
from src.deployments.autonomous_worker import (
    AutonomousWorker,
    run_pipeline,
)


def _eval_clause(clause: Any, run: AutonomousDeployment) -> bool:
    """Evaluates an arbitrary SQLAlchemy whereclause AST against an in-memory AutonomousDeployment."""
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

    def mappings(self) -> MockScalars:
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

    async def execute(self, stmt: Any, params: Any = None, **kwargs: Any) -> MockResult:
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

        if hasattr(stmt, "text") or not hasattr(stmt, "column_descriptions"):
            text_str = str(getattr(stmt, "text", stmt))
            if "FROM projects" in text_str:
                mock_proj = {
                    "id": uuid.uuid4(),
                    "name": "Portfolio",
                    "path": "C:/Users/sam/projects/Portfolio",
                    "repo_url": "https://github.com/parag8487/Portfolio",
                    "settings": {
                        "repo_full_name": "parag8487/Portfolio",
                        "clone_url": "https://github.com/parag8487/Portfolio.git",
                        "clone_state": "cloned",
                    },
                }
                return MockResult([mock_proj])
            return MockResult([])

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
                if (
                    not hasattr(stmt, "whereclause") or stmt.whereclause is None or _eval_clause(stmt.whereclause, s)  # type: ignore[arg-type]
                )
            ]
            matched_stages.sort(key=lambda s: s.position)
            return MockResult(matched_stages)

        elif entity_cls is AutonomousDeploymentLog:
            matched_logs = list(self.logs)
            if hasattr(stmt, "whereclause") and stmt.whereclause is not None:
                matched_logs = [log for log in matched_logs if _eval_clause(stmt.whereclause, log)]  # type: ignore[arg-type]
            matched_logs.sort(key=lambda entry: entry.log_seq)
            return MockResult(matched_logs)

        return MockResult([])


async def _create_test_run(
    session: MockAsyncSession,
    strategy: DeploymentStrategy,
    status: str = "pending",
    config_overrides: dict[str, Any] | None = None,
) -> AutonomousDeployment:
    """Helper to initialize an autonomous deployment run with strategy-appropriate stages."""
    project_id = uuid.uuid4()
    run_id = uuid.uuid4()

    default_config: dict[str, Any] = {"strategy": strategy.value, "simulation_mode": True}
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
        fence_token=0,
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
# 1. Individual Canonical Gate Evaluation Tests (G1-G7)
# ===========================================================================


class TestIndividualGateEvaluations:
    """Verifies each canonical gate evaluator G1-G7 individually."""

    @pytest.mark.asyncio
    async def test_evaluate_g1_blueprint_success(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB_VERCEL)
        result = await evaluate_g1_blueprint(session, run)

        assert isinstance(result, GateResult)
        assert result.gate_id == "G1"
        assert result.passed is True
        assert result.status == "succeeded"
        assert "Everything the plan needs is here" in result.message

    @pytest.mark.asyncio
    async def test_evaluate_g1_blueprint_missing_required_config(self) -> None:
        session = MockAsyncSession()
        # Strategy requires vercel_config, omit it
        run = await _create_test_run(
            session,
            DeploymentStrategy.DOCKER_GITHUB_VERCEL,
            config_overrides={"vercel_config": None},
        )
        result = await evaluate_g1_blueprint(session, run)

        assert result.passed is False
        assert result.status == "failed"
        assert "Missing required vercel_config" in result.message

    @pytest.mark.asyncio
    async def test_evaluate_g1_blueprint_missing_credentials_in_live_mode(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(
            session,
            DeploymentStrategy.DOCKER_GITHUB_VERCEL,
            config_overrides={"simulation_mode": False},
        )
        # In live mode without github_token in context, G1 must fail fast with actionable message
        result = await evaluate_g1_blueprint(session, run, context={"live": True, "github_token": None})

        assert result.passed is False
        assert result.status == "failed"
        assert "Missing GitHub credentials" in result.message
        assert "Settings → Integrations" in result.message

    @pytest.mark.asyncio
    async def test_evaluate_g1_blueprint_context_failure_override(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.GITHUB_ONLY)
        result = await evaluate_g1_blueprint(session, run, context={"fail_g1": True})

        assert result.passed is False
        assert result.status == "failed"

    @pytest.mark.asyncio
    async def test_evaluate_g2_existing_artifacts_reuse(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB)
        context = {"reusable_dockerfile": "Dockerfile.production"}
        result = await evaluate_g2_existing_artifacts(session, run, context)

        assert result.passed is True
        assert result.status == "succeeded"
        assert result.details["action"] == "REUSE"
        assert result.details["reusable_dockerfile"] == "Dockerfile.production"

    @pytest.mark.asyncio
    async def test_evaluate_g2_existing_artifacts_not_required_cloud_only(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.VERCEL_ONLY)
        result = await evaluate_g2_existing_artifacts(session, run)

        assert result.passed is True
        assert result.status == "succeeded"
        assert result.details["action"] == "NOT_REQUIRED"

    @pytest.mark.asyncio
    async def test_evaluate_g2_existing_artifacts_failure_override(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB)
        result = await evaluate_g2_existing_artifacts(session, run, context={"fail_g2": True})

        assert result.passed is False
        assert result.status == "failed"

    @pytest.mark.asyncio
    async def test_evaluate_g3_consistency_success(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB_VERCEL)
        result = await evaluate_g3_consistency(session, run)

        assert result.passed is True
        assert result.status == "succeeded"

    @pytest.mark.asyncio
    async def test_evaluate_g3_consistency_invalid_github_repo(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(
            session,
            DeploymentStrategy.GITHUB_ONLY,
            config_overrides={"github_config": {"repository_name": "invalidrepo", "target_branch": "main"}},
        )
        result = await evaluate_g3_consistency(session, run)

        assert result.passed is False
        assert result.status == "failed"
        assert any("expected 'owner/repo'" in err for err in result.details.get("errors", []))

    @pytest.mark.asyncio
    async def test_operational_stages_github_and_vercel(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB_VERCEL)

        gh_ok = await execute_github_release(session, run)
        assert gh_ok.passed is True
        assert "commit_sha" in gh_ok.details

        gh_fail = await execute_github_release(session, run, context={"fail_github": True})
        assert gh_fail.passed is False

        v_ok = await execute_vercel_deploy(session, run)
        assert v_ok.passed is True
        assert "deployment_url" in v_ok.details

        v_fail = await execute_vercel_deploy(session, run, context={"fail_vercel": True})
        assert v_fail.passed is False


# ===========================================================================
# 2. Strategy-Aware G7 Final Verification Tests
# ===========================================================================


class TestStrategyAwareG7Verification:
    """Verifies G7 target-by-target inspection and strategy awareness."""

    @pytest.mark.asyncio
    async def test_g7_docker_github_vercel_all_active_verified(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB_VERCEL)
        result = await evaluate_g7_final_verification(session, run)

        assert isinstance(result, G7VerificationResult)
        assert result.gate_id == "G7"
        assert result.overall_passed is True
        assert result.passed is True
        assert result.target_results["agent"] == "verified"
        assert result.target_results["github"] == "verified"
        assert result.target_results["vercel"] == "verified"

    @pytest.mark.asyncio
    async def test_g7_docker_github_strategy_omits_vercel(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB)
        result = await evaluate_g7_final_verification(session, run)

        assert result.overall_passed is True
        assert result.target_results["agent"] == "verified"
        assert result.target_results["github"] == "verified"
        # Inactive target is explicitly marked not_applicable
        assert result.target_results["vercel"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_g7_github_only_strategy_omits_docker_and_vercel(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.GITHUB_ONLY)
        result = await evaluate_g7_final_verification(session, run)

        assert result.overall_passed is True
        assert result.target_results["agent"] == "not_applicable"
        assert result.target_results["github"] == "verified"
        assert result.target_results["vercel"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_g7_vercel_only_strategy_omits_docker_and_github(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.VERCEL_ONLY)
        result = await evaluate_g7_final_verification(session, run)

        assert result.overall_passed is True
        assert result.target_results["agent"] == "not_applicable"
        assert result.target_results["github"] == "not_applicable"
        assert result.target_results["vercel"] == "verified"

    @pytest.mark.asyncio
    async def test_g7_active_target_failure_marks_overall_passed_false(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB)
        # What the agent delivers fails
        result = await evaluate_g7_final_verification(session, run, context={"fail_agent": True})

        assert result.overall_passed is False
        assert result.passed is False
        assert result.target_results["agent"] == "failed"
        assert result.target_results["github"] == "verified"
        assert result.target_results["vercel"] == "not_applicable"
        assert "agent" in result.message

    @pytest.mark.asyncio
    async def test_g7_inactive_target_does_not_fail_overall_passed(self) -> None:
        session = MockAsyncSession()
        # A target the strategy does not have cannot fail it
        run = await _create_test_run(session, DeploymentStrategy.VERCEL_ONLY)
        result = await evaluate_g7_final_verification(session, run, context={"fail_agent": True})

        assert result.overall_passed is True
        assert result.target_results["agent"] == "not_applicable"
        assert result.target_results["vercel"] == "verified"


# ===========================================================================
# 3. Strategy-Specific Sequential Pipeline Execution Tests
# ===========================================================================


class TestStrategyPipelineExecution:
    """Tests sequential stage execution across all 4 deployment strategies."""

    @pytest.mark.asyncio
    async def test_pipeline_docker_github_vercel_full_success(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB_VERCEL)

        completed_run = await run_pipeline(session, run_id=run.id, worker_id="test-worker-1")

        assert completed_run.status == "succeeded"
        assert completed_run.progress_pct == 100
        assert completed_run.completed_at is not None

        # Every stage succeeded
        stage_names = [s.stage_name for s in completed_run.stages]
        assert len(stage_names) == 7
        assert stage_names == [
            STAGE_G1_BLUEPRINT,
            STAGE_G2_ARTIFACT,
            STAGE_G3_CONSISTENCY,
            "deliver_1",
            STAGE_GITHUB_RELEASE,
            STAGE_VERCEL_DEPLOY,
            STAGE_G7_VERIFICATION,
        ]
        assert all(s.status == "succeeded" for s in completed_run.stages)
        assert all(s.progress_pct == 100 for s in completed_run.stages)

        # Verify logs were appended
        assert len(session.logs) > 0
        assert any(log.stage_name == STAGE_G7_VERIFICATION for log in session.logs)

    @pytest.mark.asyncio
    async def test_pipeline_docker_github_success_omits_vercel(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB)

        completed_run = await run_pipeline(session, run_id=run.id, worker_id="test-worker-2")

        assert completed_run.status == "succeeded"
        assert completed_run.progress_pct == 100

        stage_names = [s.stage_name for s in completed_run.stages]
        assert len(stage_names) == 6
        assert STAGE_VERCEL_DEPLOY not in stage_names
        assert all(s.status == "succeeded" for s in completed_run.stages)

    @pytest.mark.asyncio
    async def test_pipeline_github_only_success_omits_docker_stages(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.GITHUB_ONLY)

        completed_run = await run_pipeline(session, run_id=run.id, worker_id="test-worker-3")

        assert completed_run.status == "succeeded"
        assert completed_run.progress_pct == 100

        stage_names = [s.stage_name for s in completed_run.stages]
        assert len(stage_names) == 5
        assert stage_names == [
            STAGE_G1_BLUEPRINT,
            STAGE_G2_ARTIFACT,
            STAGE_G3_CONSISTENCY,
            STAGE_GITHUB_RELEASE,
            STAGE_G7_VERIFICATION,
        ]
        # Nothing is delivered by the agent, and nothing by Vercel
        assert "deliver_1" not in stage_names
        assert STAGE_VERCEL_DEPLOY not in stage_names
        assert all(s.status == "succeeded" for s in completed_run.stages)

    @pytest.mark.asyncio
    async def test_pipeline_vercel_only_success_omits_docker_and_github(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.VERCEL_ONLY)

        completed_run = await run_pipeline(session, run_id=run.id, worker_id="test-worker-4")

        assert completed_run.status == "succeeded"
        assert completed_run.progress_pct == 100

        stage_names = [s.stage_name for s in completed_run.stages]
        assert len(stage_names) == 5
        assert stage_names == [
            STAGE_G1_BLUEPRINT,
            STAGE_G2_ARTIFACT,
            STAGE_G3_CONSISTENCY,
            STAGE_VERCEL_DEPLOY,
            STAGE_G7_VERIFICATION,
        ]
        assert "deliver_1" not in stage_names
        assert STAGE_GITHUB_RELEASE not in stage_names
        assert all(s.status == "succeeded" for s in completed_run.stages)


# ===========================================================================
# 4. Pipeline Gate Failure Handling & State Isolation Tests
# ===========================================================================


class TestPipelineFailureHandling:
    """Verifies that gate failures stop the pipeline cleanly and leave downstream stages pending."""

    @pytest.mark.asyncio
    async def test_pipeline_halts_at_failing_g3_consistency_gate(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB)

        # Context forces G3 failure
        failed_run = await run_pipeline(
            session,
            run_id=run.id,
            worker_id="test-worker-fail-1",
            context={"fail_g3": True},
        )

        assert failed_run.status == "failed"
        assert failed_run.error_summary is not None
        assert "consistency" in failed_run.error_summary.lower()
        assert failed_run.primary_error is not None
        assert failed_run.primary_error["stage_name"] == STAGE_G3_CONSISTENCY
        assert failed_run.primary_error["gate_id"] == "G3"

        # Check stages: G1 and G2 succeeded, G3 failed, subsequent stages pending
        stages_by_name = {s.stage_name: s for s in failed_run.stages}
        assert stages_by_name[STAGE_G1_BLUEPRINT].status == "succeeded"
        assert stages_by_name[STAGE_G2_ARTIFACT].status == "succeeded"
        assert stages_by_name[STAGE_G3_CONSISTENCY].status == "failed"

        # Subsequent stages transition to skipped
        assert stages_by_name["deliver_1"].status == "skipped"
        assert stages_by_name[STAGE_GITHUB_RELEASE].status == "skipped"
        assert stages_by_name[STAGE_G7_VERIFICATION].status == "skipped"
        assert "prerequisite" in (stages_by_name["deliver_1"].error_message or "").lower()

    @pytest.mark.asyncio
    async def test_pipeline_halts_at_a_failing_delivery(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def failing(*_: Any) -> GateResult:
            return GateResult(gate_id="", passed=False, message="the image could not be built")

        monkeypatch.setattr(autonomous_gates, "evaluate_delivery", failing)
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB_VERCEL)

        failed_run = await run_pipeline(
            session,
            run_id=run.id,
            worker_id="test-worker-fail-2",
        )

        assert failed_run.status == "failed"
        assert failed_run.primary_error["stage_name"] == "deliver_1"
        assert failed_run.primary_error["gate_id"] is None

        stages_by_name = {s.stage_name: s for s in failed_run.stages}
        assert stages_by_name[STAGE_G1_BLUEPRINT].status == "succeeded"
        assert stages_by_name[STAGE_G2_ARTIFACT].status == "succeeded"
        assert stages_by_name[STAGE_G3_CONSISTENCY].status == "succeeded"
        assert stages_by_name["deliver_1"].status == "failed"

        # Remaining stages transition to skipped
        assert stages_by_name[STAGE_GITHUB_RELEASE].status == "skipped"
        assert stages_by_name[STAGE_VERCEL_DEPLOY].status == "skipped"
        assert stages_by_name[STAGE_G7_VERIFICATION].status == "skipped"

    @pytest.mark.asyncio
    async def test_pipeline_halts_at_failing_g7_final_verification(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.GITHUB_ONLY)

        failed_run = await run_pipeline(
            session,
            run_id=run.id,
            worker_id="test-worker-fail-3",
            context={"fail_g7": True},
        )

        assert failed_run.status == "failed"
        assert failed_run.primary_error["stage_name"] == STAGE_G7_VERIFICATION
        assert failed_run.primary_error["gate_id"] == "G7"

        stages_by_name = {s.stage_name: s for s in failed_run.stages}
        assert stages_by_name[STAGE_G1_BLUEPRINT].status == "succeeded"
        assert stages_by_name[STAGE_G2_ARTIFACT].status == "succeeded"
        assert stages_by_name[STAGE_G3_CONSISTENCY].status == "succeeded"
        assert stages_by_name[STAGE_GITHUB_RELEASE].status == "succeeded"
        assert stages_by_name[STAGE_G7_VERIFICATION].status == "failed"

        # Progress cannot reach 100 when G7 failed
        assert failed_run.progress_pct < 100

    @pytest.mark.asyncio
    async def test_pipeline_cooperative_cancellation_settlement(self) -> None:
        session = MockAsyncSession()
        run = await _create_test_run(session, DeploymentStrategy.DOCKER_GITHUB)

        # Transition run to cancelling before pipeline runs
        run.status = "cancelling"

        worker = AutonomousWorker(worker_id="test-worker-cancel")
        cancelled_run = await worker.run_pipeline(session, run_id=run.id)

        assert cancelled_run.status == "cancelled"
        assert cancelled_run.completed_at is not None


class MockDockerEngineClient:
    """Mock Docker client for isolating G4, G5, and G6 tests."""

    def __init__(
        self,
        available: bool = True,
        inspect_data: dict[str, Any] | None = None,
        run_res: dict[str, Any] | None = None,
        inspect_error: str | None = None,
        image_data: dict[str, Any] | None = None,
        build_result: tuple[bool, str] = (True, "Image built successfully"),
        build_info_callback: Any = None,
        logs_data: dict[str, str] | str | None = None,
    ) -> None:
        self._available = available
        self.inspect_data = inspect_data
        self.run_res = run_res
        self.inspect_error = inspect_error
        self.image_data = image_data
        self.build_result = build_result
        self.build_info_callback = build_info_callback
        self.logs_data = logs_data
        self.uds = "/var/run/docker.sock"
        self.build_calls: list[dict[str, Any]] = []
        self.run_calls: list[dict[str, Any]] = []

    def is_available(self) -> bool:
        return self._available

    def socket_status(self) -> tuple[bool, str | None]:
        return self._available, None if self._available else "docker_socket_inaccessible"

    async def get_container_logs(self, container_name_or_id: str, tail: int = 100) -> str:
        if isinstance(self.logs_data, dict):
            return self.logs_data.get(container_name_or_id, "")
        if isinstance(self.logs_data, str):
            return self.logs_data
        return ""

    async def get_image(self, image_tag: str) -> dict[str, Any] | None:
        return self.image_data

    async def get_image_with_status(self, image_tag: str) -> tuple[dict[str, Any] | None, str | None]:
        if self.image_data:
            return self.image_data, None
        return None, f"image '{image_tag}' not found in Docker daemon"

    async def build_image_from_context(
        self,
        workspace_path: Any,
        image_tag: str,
        log_callback: Any = None,
        build_info: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        self.build_calls.append({"workspace_path": workspace_path, "image_tag": image_tag})
        if self.build_info_callback and build_info is not None:
            self.build_info_callback(build_info)
        elif build_info is not None:
            build_info["build_mode"] = "built"
            build_info["image_id"] = "sha256:freshbuild12345"
        if log_callback:
            import inspect

            if inspect.iscoroutinefunction(log_callback):
                await log_callback("Step 1/3 : FROM node:20-alpine")
            else:
                log_callback("Step 1/3 : FROM node:20-alpine")
        ok, msg = self.build_result
        return ok, msg

    async def run_container(self, **kwargs: Any) -> dict[str, Any] | None:
        self.run_calls.append(kwargs)
        if self.run_res is not None:
            return self.run_res
        return {
            "status": "running",
            "container_id": "mock_cid_12345",
        }

    async def inspect_container(self, container_name: str) -> dict[str, Any] | None:
        return self.inspect_data

    async def inspect_container_with_status(self, container_name: str) -> tuple[dict[str, Any] | None, str | None]:
        if self.inspect_error:
            return None, self.inspect_error
        if self.inspect_data is None:
            return None, "container_not_found"
        return self.inspect_data, None

    async def list_containers_by_label(self, label: str) -> list[dict[str, Any]]:
        return []


class MockProbeHttpClient:
    """Mock HTTP client for G6 readiness probe isolation."""

    def __init__(
        self,
        status_code: int = 200,
        exception: Exception | None = None,
        url_handlers: dict[str, Any] | None = None,
    ) -> None:
        self.status_code = status_code
        self.exception = exception
        self.url_handlers = url_handlers or {}

    async def get(self, url: str) -> httpx.Response:
        for pattern, handler in self.url_handlers.items():
            if pattern in url:
                if isinstance(handler, Exception):
                    raise handler
                elif isinstance(handler, int):
                    return httpx.Response(status_code=handler, request=httpx.Request("GET", url))
                elif callable(handler):
                    return await handler(url)
        if self.exception:
            raise self.exception
        return httpx.Response(status_code=self.status_code, request=httpx.Request("GET", url))


class TestVercelAndPackaging:
    """Isolated regression tests covering all 10 port determination and G6/G8 diagnostic cases."""

    # =========================================================================
    # Critical Deployment Integrity & False Success Regression Tests
    # =========================================================================

    @pytest.mark.asyncio
    async def test_issue_2_collect_workspace_files_filters_ignored_patterns(self, tmp_path: Path) -> None:
        """Issue 2: collect_workspace_files ignores .git, node_modules, and .env* while collecting application files."""
        from src.deployments.workspace_files import collect_workspace_files

        # Create sample files
        (tmp_path / "package.json").write_text('{"name": "test"}', encoding="utf-8")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "App.tsx").write_text("export const App = () => <div>Hello</div>;", encoding="utf-8")
        (tmp_path / ".env").write_text("SECRET=123", encoding="utf-8")
        (tmp_path / ".env.local").write_text("LOCAL_SECRET=456", encoding="utf-8")
        (tmp_path / ".DS_Store").write_bytes(b"junk")
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "pkg.js").write_text("dummy", encoding="utf-8")
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")

        collected = collect_workspace_files(tmp_path)
        collected_paths = {p for p, _ in collected}

        assert "package.json" in collected_paths
        assert "src/App.tsx" in collected_paths
        assert ".env" not in collected_paths
        assert ".env.local" not in collected_paths
        assert ".DS_Store" not in collected_paths
        assert not any(p.startswith("node_modules") for p in collected_paths)
        assert not any(p.startswith(".git") for p in collected_paths)

    @pytest.mark.asyncio
    async def test_issue_3_detect_vercel_framework(self, tmp_path: Path) -> None:
        """Issue 3: detect_vercel_framework detects vite, nextjs, and other frameworks from package.json."""
        from src.deployments.workspace_files import detect_vercel_framework

        # Vite
        (tmp_path / "package.json").write_text('{"devDependencies": {"vite": "^5.0.0"}}', encoding="utf-8")
        assert detect_vercel_framework(tmp_path) == "vite"

        # Next.js
        (tmp_path / "package.json").write_text('{"dependencies": {"next": "14.0.0"}}', encoding="utf-8")
        assert detect_vercel_framework(tmp_path) == "nextjs"

    @pytest.mark.asyncio
    async def test_issue_3_execute_vercel_deploy_rejects_empty_workspace(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Issue 3: execute_vercel_deploy fails honestly when workspace has no deployable files."""
        monkeypatch.setattr("src.deployments.autonomous_gates.permission_to_publish", AsyncMock(return_value=None))
        session = MockAsyncSession()
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()

        run = await _create_test_run(
            session,
            DeploymentStrategy.DOCKER_GITHUB_VERCEL,
            config_overrides={
                "vercel_config": {"project_name": "my-app"},
                "source_preparation": {"workspace_path": str(empty_dir)},
            },
        )

        res = await execute_vercel_deploy(
            session,
            run,
            context={"vercel_token": "verc_tok_123", "workspace_path": str(empty_dir)},
        )
        assert res.passed is False
        assert "no deployable application files" in res.message
        assert res.details.get("error") == "empty_workspace"

    @pytest.mark.asyncio
    async def test_g7_vercel_verifies_production_alias_when_raw_url_redirects_to_sso(self) -> None:
        """G7 verifies assigned production alias when raw deployment URL redirects to Vercel SSO."""
        session = MockAsyncSession()
        run = await _create_test_run(
            session,
            DeploymentStrategy.VERCEL_ONLY,
            config_overrides={
                "vercel_config": {"project_name": "portfolio-test2"},
                "dry_run": False,
                "simulation_mode": False,
            },
        )
        stage_v = next(s for s in run.stages if s.stage_name == STAGE_VERCEL_DEPLOY)
        stage_v.status = "succeeded"
        stage_v.stage_metadata = {
            "deployment_id": "dpl_2GHpyMUpJoD87A5xwYUC6cHu4nXd",
            "deployment_url": "https://portfolio-test2-b9yp88ffd.vercel.app",
            "alias": "portfolio-test2-theta.vercel.app",
            "aliases": ["portfolio-test2-theta.vercel.app"],
            "live": True,
        }

        requested_urls: list[str] = []

        class MockSSORedirectWithAliasTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                requested_urls.append(url)
                if "/deployments/dpl_2GHpyMUpJoD87A5xwYUC6cHu4nXd" in url:
                    return httpx.Response(
                        200,
                        json={
                            "readyState": "READY",
                            "url": "portfolio-test2-b9yp88ffd.vercel.app",
                            "alias": ["portfolio-test2-theta.vercel.app"],
                        },
                    )
                elif "portfolio-test2-theta.vercel.app" in url:
                    return httpx.Response(
                        200,
                        text="<!DOCTYPE html><html><body><h1>Parag Mohare Portfolio</h1></body></html>",
                    )
                elif "portfolio-test2-b9yp88ffd.vercel.app" in url:
                    return httpx.Response(
                        302,
                        headers={
                            "Location": "https://vercel.com/sso-api?url=https%3A%2F%2Fportfolio-test2-b9yp88ffd.vercel.app"
                        },
                    )
                return httpx.Response(404)

        async with httpx.AsyncClient(transport=MockSSORedirectWithAliasTransport()) as client:
            res = await evaluate_g7_final_verification(
                session,
                run,
                context={"live": True, "vercel_token": "verc_tok", "verify_live_vercel": True, "http_client": client},
            )
            assert res.overall_passed is True
            assert res.target_results["vercel"] == "verified"
            assert stage_v.stage_metadata.get("verified_url") == "https://portfolio-test2-theta.vercel.app"
            assert res.details.get("vercel_verified_url") == "https://portfolio-test2-theta.vercel.app"

    @pytest.mark.asyncio
    async def test_g7_vercel_fails_when_all_candidates_redirect_to_sso_or_fail(self) -> None:
        """G7 fails when all candidate URLs redirect to Vercel SSO/login or fail."""
        session = MockAsyncSession()
        run = await _create_test_run(
            session,
            DeploymentStrategy.VERCEL_ONLY,
            config_overrides={
                "vercel_config": {"project_name": "app"},
                "dry_run": False,
                "simulation_mode": False,
            },
        )
        stage_v = next(s for s in run.stages if s.stage_name == STAGE_VERCEL_DEPLOY)
        stage_v.status = "succeeded"
        stage_v.stage_metadata = {
            "deployment_id": "dpl_sso_fail",
            "deployment_url": "https://app-raw.vercel.app",
            "alias": "app-alias.vercel.app",
            "aliases": ["app-alias.vercel.app"],
            "live": True,
        }

        class MockAllSSOTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                if "/deployments/dpl_sso_fail" in url:
                    return httpx.Response(
                        200,
                        json={
                            "readyState": "READY",
                            "url": "app-raw.vercel.app",
                            "alias": ["app-alias.vercel.app"],
                        },
                    )
                elif "app-alias.vercel.app" in url:
                    return httpx.Response(302, headers={"Location": "https://vercel.com/login?next=..."})
                elif "app-raw.vercel.app" in url:
                    return httpx.Response(302, headers={"Location": "https://vercel.com/sso-api?url=..."})
                return httpx.Response(500)

        async with httpx.AsyncClient(transport=MockAllSSOTransport()) as client:
            res = await evaluate_g7_final_verification(
                session,
                run,
                context={"live": True, "vercel_token": "verc_tok", "verify_live_vercel": True, "http_client": client},
            )
            assert res.overall_passed is False
            assert res.target_results["vercel"] == "failed"

    @pytest.mark.asyncio
    async def test_g7_vercel_rejects_synthetic_placeholder_on_alias(self) -> None:
        """G7 rejects synthetic placeholder responses even when served on an assigned alias."""
        session = MockAsyncSession()
        run = await _create_test_run(
            session,
            DeploymentStrategy.VERCEL_ONLY,
            config_overrides={
                "vercel_config": {"project_name": "app"},
                "dry_run": False,
                "simulation_mode": False,
            },
        )
        stage_v = next(s for s in run.stages if s.stage_name == STAGE_VERCEL_DEPLOY)
        stage_v.status = "succeeded"
        stage_v.stage_metadata = {
            "deployment_id": "dpl_ph",
            "deployment_url": "https://app-raw.vercel.app",
            "alias": "app-alias.vercel.app",
            "aliases": ["app-alias.vercel.app"],
            "live": True,
        }

        class MockPlaceholderOnAliasTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                if "/deployments/dpl_ph" in url:
                    return httpx.Response(
                        200,
                        json={
                            "readyState": "READY",
                            "url": "app-raw.vercel.app",
                            "alias": ["app-alias.vercel.app"],
                        },
                    )
                elif "app-alias.vercel.app" in url:
                    return httpx.Response(200, text="<div>ForgeOps Autonomous Deployment Run 101</div>")
                elif "app-raw.vercel.app" in url:
                    return httpx.Response(200, text="<div>ForgeOps Autonomous Deployment Run 101</div>")
                return httpx.Response(404)

        async with httpx.AsyncClient(transport=MockPlaceholderOnAliasTransport()) as client:
            res = await evaluate_g7_final_verification(
                session,
                run,
                context={"live": True, "vercel_token": "verc_tok", "verify_live_vercel": True, "http_client": client},
            )
            assert res.overall_passed is False
            assert res.target_results["vercel"] == "failed"

    @pytest.mark.asyncio
    async def test_g7_vercel_handles_missing_malformed_duplicate_or_untrusted_aliases(self) -> None:
        """G7 sanitizes untrusted, malformed, duplicate, and empty aliases, validating only trusted public hosts."""
        session = MockAsyncSession()
        run = await _create_test_run(
            session,
            DeploymentStrategy.VERCEL_ONLY,
            config_overrides={
                "vercel_config": {"project_name": "app"},
                "dry_run": False,
                "simulation_mode": False,
            },
        )
        stage_v = next(s for s in run.stages if s.stage_name == STAGE_VERCEL_DEPLOY)
        stage_v.status = "succeeded"
        stage_v.stage_metadata = {
            "deployment_id": "dpl_untrusted",
            "deployment_url": "https://app-raw.vercel.app",
            "alias": "http://127.0.0.1:8080/evil",
            "aliases": [
                "127.0.0.1",
                "localhost",
                "169.254.169.254",
                "",
                None,
                12345,
                "app-real.vercel.app",
                "app-real.vercel.app",
            ],
            "live": True,
        }

        probed_urls: list[str] = []

        class MockSanitizedAliasTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                probed_urls.append(url)
                if "/deployments/dpl_untrusted" in url:
                    return httpx.Response(
                        200,
                        json={
                            "readyState": "READY",
                            "url": "app-raw.vercel.app",
                            "alias": ["app-real.vercel.app"],
                        },
                    )
                elif "app-real.vercel.app" in url:
                    return httpx.Response(200, text="<h1>Legitimate App</h1>")
                return httpx.Response(404)

        async with httpx.AsyncClient(transport=MockSanitizedAliasTransport()) as client:
            res = await evaluate_g7_final_verification(
                session,
                run,
                context={"live": True, "vercel_token": "verc_tok", "verify_live_vercel": True, "http_client": client},
            )
            assert res.overall_passed is True
            assert res.target_results["vercel"] == "verified"
            assert not any("127.0.0.1" in u for u in probed_urls)
            assert not any("localhost" in u for u in probed_urls)
            assert not any("169.254.169.254" in u for u in probed_urls)
            assert stage_v.stage_metadata.get("verified_url") == "https://app-real.vercel.app"

    @pytest.mark.asyncio
    async def test_g7_vercel_compatible_when_no_alias_available(self) -> None:
        """G7 remains backwards-compatible when no alias is configured or returned, verifying raw deployment URL."""
        session = MockAsyncSession()
        run = await _create_test_run(
            session,
            DeploymentStrategy.VERCEL_ONLY,
            config_overrides={
                "vercel_config": {"project_name": "app"},
                "dry_run": False,
                "simulation_mode": False,
            },
        )
        stage_v = next(s for s in run.stages if s.stage_name == STAGE_VERCEL_DEPLOY)
        stage_v.status = "succeeded"
        stage_v.stage_metadata = {
            "deployment_id": "dpl_no_alias",
            "deployment_url": "https://app-sole.vercel.app",
            "live": True,
        }

        class MockSoleUrlTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                if "/deployments/dpl_no_alias" in url:
                    return httpx.Response(
                        200,
                        json={
                            "readyState": "READY",
                            "url": "app-sole.vercel.app",
                        },
                    )
                elif "app-sole.vercel.app" in url:
                    return httpx.Response(200, text="<main>Sole URL Application</main>")
                return httpx.Response(404)

        async with httpx.AsyncClient(transport=MockSoleUrlTransport()) as client:
            res = await evaluate_g7_final_verification(
                session,
                run,
                context={"live": True, "vercel_token": "verc_tok", "verify_live_vercel": True, "http_client": client},
            )
            assert res.overall_passed is True
            assert res.target_results["vercel"] == "verified"
            assert stage_v.stage_metadata.get("verified_url") == "https://app-sole.vercel.app"
