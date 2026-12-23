# SPDX-License-Identifier: Apache-2.0
"""Integration tests for G2 gate canonical generation and automated approval."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from src.deployments.autonomous_gates import evaluate_g2_existing_artifacts
from src.deployments.autonomous_models import AutonomousDeployment


class MockScalars:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def first(self) -> Any | None:
        return self._items[0] if self._items else None

    def all(self) -> list[Any]:
        return list(self._items)


class MockResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalars(self) -> MockScalars:
        return MockScalars(self._items)

    def mappings(self) -> MockScalars:
        return MockScalars(self._items)

    def scalar_one_or_none(self) -> Any | None:
        return self._items[0] if self._items else None


class MockDbSession:
    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {}

    async def execute(self, stmt: Any, params: Any = None, **kwargs: Any) -> MockResult:
        sql = str(getattr(stmt, "text", stmt))
        if "FROM projects" in sql:
            return MockResult([{"id": uuid.uuid4(), "tenant_id": uuid.uuid4()}])
        return MockResult([])


@pytest.mark.asyncio
async def test_g2_reuses_verified_workspace_artifacts(tmp_path: Path):
    (tmp_path / "Dockerfile").write_text("FROM node:20-alpine\nEXPOSE 3000\n", encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text("services:\n  app:\n    build: .\n", encoding="utf-8")

    run = AutonomousDeployment(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
        strategy="docker_only",
    )
    context = {"workspace_path": str(tmp_path)}
    session = MockDbSession()

    result = await evaluate_g2_existing_artifacts(session, run, context=context)
    assert result.passed is True
    assert result.gate_id == "G2"
    assert result.details.get("action") == "REUSE"
