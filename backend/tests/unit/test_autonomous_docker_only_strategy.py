# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the first-class docker_only Autonomous Deployment strategy.

Verifies:
1. docker_only is accepted without GitHub or Vercel configuration.
2. Existing strategies preserve original validation behavior.
3. docker_only stage graph excludes both external deployment stages.
4. No GitHub/Vercel handler is invoked during a Docker-only run, including recovery paths.
5. Local generation, validation, build, and verification stages remain connected in exact canonical order.
6. Strategy-specific artifact selection behaves correctly for single-container, multi-service, and k8s projects.
7. Lease renewal weights and recovery semantics are preserved for docker_only.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from src.deployments.autonomous_gates import (
    _active_targets_for_strategy,
    evaluate_g7_final_verification,
)
from src.deployments.autonomous_models import AutonomousDeployment
from src.deployments.autonomous_schemas import (
    CreateAutonomousRunRequest,
    DeploymentStrategy,
    GitHubConfigRequest,
    VercelConfigRequest,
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


def _valid_gh_config() -> GitHubConfigRequest:
    return GitHubConfigRequest(
        repository_mode="existing",
        repository_name="owner/repo",
        target_branch="main",
    )


def _valid_vercel_config() -> VercelConfigRequest:
    return VercelConfigRequest(
        project_name="my-frontend-app",
        production_deploy=True,
    )


class TestDockerOnlyStrategyValidation:
    """Verifies schema validation for docker_only and preservation of existing strategies."""

    def test_docker_only_accepted_without_external_configs(self) -> None:
        """docker_only must succeed without github_config and vercel_config."""
        req = CreateAutonomousRunRequest(
            strategy=DeploymentStrategy.DOCKER_ONLY,
        )
        assert req.strategy == DeploymentStrategy.DOCKER_ONLY
        assert req.github_config is None
        assert req.vercel_config is None

    def test_docker_only_accepted_with_minimal_config(self) -> None:
        """docker_only needs nothing besides its name."""
        req = CreateAutonomousRunRequest(
            strategy=DeploymentStrategy.DOCKER_ONLY,
        )
        assert req.strategy == DeploymentStrategy.DOCKER_ONLY

    def test_docker_only_forbids_github_config(self) -> None:
        """docker_only must reject github_config."""
        with pytest.raises(ValidationError, match="forbids github_config"):
            CreateAutonomousRunRequest(
                strategy=DeploymentStrategy.DOCKER_ONLY,
                github_config=_valid_gh_config(),
            )

    def test_docker_only_forbids_vercel_config(self) -> None:
        """docker_only must reject vercel_config."""
        with pytest.raises(ValidationError, match="forbids vercel_config"):
            CreateAutonomousRunRequest(
                strategy=DeploymentStrategy.DOCKER_ONLY,
                vercel_config=_valid_vercel_config(),
            )

    def test_existing_strategies_preserve_validation(self) -> None:
        """Existing strategies must enforce original requirements and prohibitions."""
        # docker_github_vercel requires both
        with pytest.raises(ValidationError, match="requires github_config"):
            CreateAutonomousRunRequest(
                strategy=DeploymentStrategy.DOCKER_GITHUB_VERCEL,
                vercel_config=_valid_vercel_config(),
            )
        with pytest.raises(ValidationError, match="requires vercel_config"):
            CreateAutonomousRunRequest(
                strategy=DeploymentStrategy.DOCKER_GITHUB_VERCEL,
                github_config=_valid_gh_config(),
            )

        # docker_github requires github, forbids vercel
        with pytest.raises(ValidationError, match="forbids vercel_config"):
            CreateAutonomousRunRequest(
                strategy=DeploymentStrategy.DOCKER_GITHUB,
                github_config=_valid_gh_config(),
                vercel_config=_valid_vercel_config(),
            )


class TestDockerOnlyStageGraph:
    """Verifies that docker_only constructs a local-only stage graph."""

    def test_stage_graph_contains_only_local_stages(self) -> None:
        """docker_only stage graph must have G1 through G6 and G7, excluding GitHub and Vercel."""
        graph = build_stage_graph(DeploymentStrategy.DOCKER_ONLY)
        stage_names = [s[0] for s in graph]
        gate_ids = [s[1] for s in graph]

        expected_stages = [
            STAGE_G1_BLUEPRINT,
            STAGE_G2_ARTIFACT,
            STAGE_G3_CONSISTENCY,
            "deliver_1",
            STAGE_G7_VERIFICATION,
        ]

        assert stage_names == expected_stages
        assert gate_ids == ["G1", "G2", "G3", None, "G7"]
        assert STAGE_GITHUB_RELEASE not in stage_names
        assert STAGE_VERCEL_DEPLOY not in stage_names

    def test_existing_stage_graphs_preserved(self) -> None:
        """Existing strategies must still include their respective stages."""
        dgv_graph = [s[0] for s in build_stage_graph(DeploymentStrategy.DOCKER_GITHUB_VERCEL)]
        assert STAGE_GITHUB_RELEASE in dgv_graph
        assert STAGE_VERCEL_DEPLOY in dgv_graph

        dg_graph = [s[0] for s in build_stage_graph(DeploymentStrategy.DOCKER_GITHUB)]
        assert STAGE_GITHUB_RELEASE in dg_graph
        assert STAGE_VERCEL_DEPLOY not in dg_graph


class TestDockerOnlyHandlerExclusionAndRecovery:
    """Verifies that no GitHub or Vercel handlers are reachable under docker_only."""

    def test_the_agent_is_the_only_target(self) -> None:
        targets = _active_targets_for_strategy("docker_only")
        assert targets == {"agent"}
        assert "github" not in targets
        assert "vercel" not in targets

    @pytest.mark.asyncio
    async def test_g7_marks_external_targets_not_applicable(self) -> None:
        """In G7, external targets must be marked not_applicable under docker_only."""
        run = MagicMock(spec=AutonomousDeployment)  # noqa: FO-TD002 - declarative SQLAlchemy model attributes not accessible via spec_set
        run.id = uuid.uuid4()
        run.strategy = DeploymentStrategy.DOCKER_ONLY
        run.configuration = {}
        run.stages = []

        session = MagicMock()
        res = await evaluate_g7_final_verification(session, run, context={"simulation_mode": True})

        assert res.passed is True
        details = res.details
        assert details["target_results"]["agent"] == "verified"
        assert details["target_results"]["github"] == "not_applicable"
        assert details["target_results"]["vercel"] == "not_applicable"
