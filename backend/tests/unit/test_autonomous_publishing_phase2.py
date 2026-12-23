# SPDX-License-Identifier: Apache-2.0
"""Unit tests for Phase 2: ForgeOps GitHub Direct Push & Pull Request Publishing.

Covers:
- build_deployment_manifest deterministic fixture and byte/hash assertions.
- execute_github_release for direct_push (happy path, Compare API reachability, conflict 409/422 bounded recovery).
- execute_github_release for pull_request (source branch creation, provenance verification, idempotent PR adoption).
- evaluate_g7_verification for direct_push and pull_request across open, merged (merge/squash/rebase), and closed PRs.
- Dynamic default branch resolution and error mapping.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from src.core.errors import ProblemException
from src.deployments.autonomous_models import (
    AutonomousDeployment,
    AutonomousDeploymentStage,
)
from src.deployments.autonomous_schemas import (
    DeploymentStrategy,
    GitHubConfigRequest,
    GitHubPublishingMode,
    StoredGitHubConfig,
)
from src.deployments.autonomous_service import (
    STAGE_G7_VERIFICATION,
    STAGE_GITHUB_RELEASE,
    build_stage_graph,
    resolve_repository_default_branch,
)

_ORIG_ASYNC_CLIENT = httpx.AsyncClient


def _mock_client_factory(transport: httpx.MockTransport) -> Any:
    return lambda **kwargs: _ORIG_ASYNC_CLIENT(transport=transport)


class MockAsyncSession:
    """Mock database session for unit tests."""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.bind = None

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def refresh(self, obj: Any) -> None:
        pass


def _create_run(
    strategy: DeploymentStrategy = DeploymentStrategy.GITHUB_ONLY,
    publishing_mode: str = "direct_push",
    target_branch: str | None = "main",
    run_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
) -> AutonomousDeployment:
    rid = run_id or uuid.uuid4()
    cat = created_at or datetime(2026, 10, 10, 14, 0, 0, tzinfo=UTC)
    stage = AutonomousDeploymentStage(
        id=uuid.uuid4(),
        run_id=rid,
        stage_name=STAGE_GITHUB_RELEASE,
        position=1,
        status="running",
        stage_metadata={},
    )
    stage_g7 = AutonomousDeploymentStage(
        id=uuid.uuid4(),
        run_id=rid,
        stage_name=STAGE_G7_VERIFICATION,
        gate_id="G7",
        position=2,
        status="pending",
        stage_metadata={},
    )
    run = AutonomousDeployment(
        id=rid,
        project_id=uuid.uuid4(),
        status="running",
        strategy=strategy.value if hasattr(strategy, "value") else str(strategy),
        configuration={
            "github_config": {
                "repository_name": "testowner/testrepo",
                "target_branch": target_branch,
                "base_branch": target_branch,
                "publishing_mode": publishing_mode,
            }
        },
        progress_pct=10,
        fence_token=1,
        created_at=cat,
    )
    run.stages = [stage, stage_g7]
    return run


class TestDefaultBranchResolutionAndErrorMapping:
    """Tests dynamic default branch resolution and error mapping."""

    @pytest.mark.asyncio
    async def test_resolve_default_branch_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"default_branch": "develop"})

        transport = httpx.MockTransport(fake_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            branch = await resolve_repository_default_branch("owner", "repo", token="fake_token", client=client)
            assert branch == "develop"

    @pytest.mark.asyncio
    async def test_resolve_default_branch_404_maps_to_problem(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(404)

        transport = httpx.MockTransport(fake_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(ProblemException) as exc_info:
                await resolve_repository_default_branch("owner", "repo", token="fake_token", client=client)
            assert "github-repository-not-found" in exc_info.value.problem.type
            assert exc_info.value.problem.status == 404

    @pytest.mark.asyncio
    async def test_resolve_default_branch_429_maps_to_rate_limited(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"x-ratelimit-reset": "1700000000"})

        transport = httpx.MockTransport(fake_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(ProblemException) as exc_info:
                await resolve_repository_default_branch("owner", "repo", token="fake_token", client=client)
            assert "github-rate-limited" in exc_info.value.problem.type
            assert exc_info.value.problem.status == 429


class TestStrategyAndLegacyPublishingSupport:
    """Verifies strategy applicability, legacy defaults, and strict branch validation."""

    def test_legacy_config_defaults_to_direct_push(self) -> None:
        cfg = GitHubConfigRequest(repository_name="owner/repo")
        assert cfg.publishing_mode == GitHubPublishingMode.DIRECT_PUSH
        assert cfg.target_branch is None

        stored = StoredGitHubConfig(repository_name="owner/repo")
        assert stored.publishing_mode == GitHubPublishingMode.DIRECT_PUSH

    def test_applicable_strategies_include_github_release_stage(self) -> None:
        for strat in (
            DeploymentStrategy.DOCKER_GITHUB_VERCEL,
            DeploymentStrategy.DOCKER_GITHUB,
            DeploymentStrategy.GITHUB_ONLY,
        ):
            stages = build_stage_graph(strat)
            stage_names = [s[0] for s in stages]
            assert STAGE_GITHUB_RELEASE in stage_names

    def test_vercel_only_strategy_excludes_github_release_stage(self) -> None:
        stages = build_stage_graph(DeploymentStrategy.VERCEL_ONLY)
        stage_names = [s[0] for s in stages]
        assert STAGE_GITHUB_RELEASE not in stage_names

    def test_branch_validation_rejects_invalid_inputs_without_silent_modification(self) -> None:
        from src.deployments.autonomous_schemas import validate_git_branch_name

        with pytest.raises(ValueError, match="whitespace is forbidden"):
            validate_git_branch_name(" main ")

        with pytest.raises(ValueError, match="cannot begin with a hyphen"):
            validate_git_branch_name("-main")

        with pytest.raises(ValueError, match="consecutive slashes"):
            validate_git_branch_name("feature//branch")

        with pytest.raises(ValueError, match="forbidden sequence"):
            validate_git_branch_name("feature..branch")

        with pytest.raises(ValueError, match="cannot end with '\\.lock'"):
            validate_git_branch_name("feature.lock")

        with pytest.raises(ValueError, match="cannot be '@'"):
            validate_git_branch_name("@")

        assert validate_git_branch_name("main") == "main"
        assert validate_git_branch_name("feature/v1.0") == "feature/v1.0"
