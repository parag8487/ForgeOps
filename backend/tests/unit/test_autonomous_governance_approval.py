# SPDX-License-Identifier: Apache-2.0
"""An automatic run may approve the files of its own plan and nothing else, and goes on only when they are in place."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.core.errors import ProblemException, problem
from src.deployments import autonomous_governance
from src.deployments.autonomous_governance import (
    ApprovalScopeError,
    MaterializationError,
    approve_and_materialize_generation_change_set,
)

DOCKERFILE = "FROM node:22-slim\nCMD ['node', 'server.js']\n"


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)

    def mappings(self) -> _Rows:
        return self

    def scalars(self) -> _Rows:
        return self

    def scalar_one_or_none(self) -> Any:
        return self.first()


class _Session:
    """Answers the few statements the approval asks. `statuses` is what the change set becomes, one per look."""

    def __init__(self, change_set: dict[str, Any] | None, items: dict[str, str], statuses: list[str]) -> None:
        self.change_set = change_set
        self.items = [{"file_path": path, "action": "create", "new_content": body} for path, body in items.items()]
        self.statuses = statuses
        self.updates: list[str] = []

    def add(self, entity: Any) -> None: ...

    async def flush(self) -> None: ...

    async def commit(self) -> None: ...

    async def execute(self, statement: Any, params: Any = None, **_: Any) -> _Rows:
        sql = str(getattr(statement, "text", statement))
        if sql.startswith("UPDATE change_sets"):
            self.updates.append(sql)
        elif sql.startswith("SELECT status FROM change_sets"):
            return _Rows([self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]])
        elif "FROM change_sets" in sql:
            return _Rows([self.change_set] if self.change_set else [])
        elif "FROM change_items" in sql:
            return _Rows(self.items)
        elif "FROM audit_events" in sql:
            return _Rows(["the disk is full"])
        return _Rows([])


class _Case:
    def __init__(self, tmp_path: Path) -> None:
        self.workspace = tmp_path / "app"
        self.change_set = {
            "id": uuid.uuid4(),
            "project_id": uuid.uuid4(),
            "tenant_id": uuid.uuid4(),
            "status": "pending_approval",
            "version": 2,
            "origin": "generation",
            "generation_run_id": uuid.uuid4(),
        }
        self.asked = dict(self.change_set)
        self.items = {"Dockerfile": DOCKERFILE}
        self.allowed = ["Dockerfile"]
        self.statuses = ["applying", "applied"]
        self.missing = False
        self.chokepoint = MagicMock(approve=AsyncMock())
        self.run_id, self.user_id = uuid.uuid4(), uuid.uuid4()
        self.session: _Session

    async def approve(self, **options: Any) -> None:
        self.session = _Session(None if self.missing else self.change_set, self.items, self.statuses)
        await approve_and_materialize_generation_change_set(
            self.session,  # type: ignore[arg-type]
            chokepoint=self.chokepoint,
            change_set_id=self.asked["id"],
            generation_run_id=self.asked["generation_run_id"],
            run_id=self.run_id,
            project_id=self.asked["project_id"],
            tenant_id=self.asked["tenant_id"],
            initiating_user_id=self.user_id,
            workspace_dir=self.workspace,
            allowed_files=self.allowed,
            **options,
        )


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Case:
    monkeypatch.setattr(autonomous_governance.asyncio, "sleep", AsyncMock())
    return _Case(tmp_path)


async def test_a_change_set_that_does_not_exist_is_not_approved(case: _Case) -> None:
    case.missing = True
    with pytest.raises(ApprovalScopeError, match="not found"):
        await case.approve()


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("project_id", uuid.uuid4(), "does not match run project"),
        ("tenant_id", uuid.uuid4(), "does not match run tenant"),
        ("generation_run_id", uuid.uuid4(), "does not match current run"),
        ("origin", "manual", "is not 'generation'"),
        ("status", "applied", "is not 'pending_approval'"),
    ],
)
async def test_a_change_set_from_anywhere_else_is_not_approved(
    case: _Case, column: str, value: Any, reason: str
) -> None:
    case.change_set[column] = value
    with pytest.raises(ApprovalScopeError, match=reason):
        await case.approve()
    case.chokepoint.approve.assert_not_awaited()


async def test_a_file_the_plan_does_not_name_is_not_approved(case: _Case) -> None:
    case.items["k8s/deployment.yaml"] = "apiVersion: apps/v1\n"
    with pytest.raises(ApprovalScopeError, match="does not name: k8s/deployment.yaml"):
        await case.approve()
    case.chokepoint.approve.assert_not_awaited()


async def test_the_files_are_approved_by_the_service_account_and_put_in_place(case: _Case) -> None:
    await case.approve(needs_agent=True)

    assert (case.workspace / "Dockerfile").read_bytes() == DOCKERFILE.encode()
    assert [p.name for p in case.workspace.rglob("*")] == ["Dockerfile"], "nothing nobody asked for is written"
    call = case.chokepoint.approve.await_args.kwargs
    assert call["change_set_id"] == case.change_set["id"] and call["expected_version"] == 2
    assert call["principal"].kind == "service" and call["principal"].tenant_id == case.change_set["tenant_id"]
    comment = json.loads(call["comment"])
    assert comment["autonomous_run_id"] == str(case.run_id) and comment["initiating_user_id"] == str(case.user_id)
    assert comment["files"] == ["Dockerfile"]


async def test_a_file_that_is_already_there_is_left_alone(case: _Case) -> None:
    case.workspace.mkdir()
    existing = case.workspace / "Dockerfile"
    existing.write_bytes(DOCKERFILE.replace("\n", "\r\n").encode())
    await case.approve()
    assert b"\r\n" in existing.read_bytes(), "the agent wrote it the way this computer writes files"


async def test_a_path_outside_the_project_is_refused(case: _Case) -> None:
    case.items, case.allowed = {"../../etc/passwd": "bad"}, ["../../etc/passwd"]
    with pytest.raises(MaterializationError, match="Path traversal attempt"):
        await case.approve()


async def test_the_reason_an_agent_could_not_write_the_files_is_reported(case: _Case) -> None:
    case.statuses = ["applying", "applying", "rolled_back"]
    with pytest.raises(MaterializationError, match="the disk is full"):
        await case.approve(needs_agent=True)
    assert not case.workspace.exists()


async def test_an_agent_that_is_away_stops_only_a_run_that_needs_it(case: _Case) -> None:
    case.chokepoint.approve.side_effect = problem("device-not-connected", detail="device has no live agent session")
    case.statuses = ["approved"]
    with pytest.raises(MaterializationError, match="not connected"):
        await case.approve(needs_agent=True)
    assert not case.workspace.exists()

    await case.approve(needs_agent=False)
    assert (case.workspace / "Dockerfile").read_text(encoding="utf-8") == DOCKERFILE
    assert case.session.updates, "the change set is settled, because no agent will do it"


async def test_any_other_refusal_ends_the_run(case: _Case) -> None:
    case.chokepoint.approve.side_effect = problem("policy-denied", detail="a policy forbids this file")
    with pytest.raises(ProblemException, match="Policy denied"):
        await case.approve()
    assert not case.workspace.exists()
