# SPDX-License-Identifier: Apache-2.0
"""Reading and writing the stored plan. In `core` because three domains share the row and may not import each other."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Final, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .plan_contract import Answer, DeliveryStep, LeftOut, PlannedFile, Question, Settled, Understanding
from .project_dossier import project_fingerprint

PLAN_MODES: Final[tuple[str, ...]] = ("manual", "automatic")
#: How far a plan has come. Each stage needs the one before it, which is why the prompt cannot be written first.
PLAN_STAGES: Final[tuple[str, ...]] = ("created", "consulted", "answered", "proposed", "chosen", "briefed", "generated")

_JSON_COLUMNS: Final = frozenset(
    {
        "readiness",
        "understanding",
        "questions",
        "settled",
        "answers",
        "files",
        "delivery",
        "left_out",
        "drafts",
        "history",
        "usage",
    }
)
_PLAIN_COLUMNS: Final = frozenset(
    {
        "stage",
        "endpoint_id",
        "fingerprint",
        "brief",
        "brief_edited",
        "working",
        "working_since",
        "problem",
        "generation_run_id",
        "mode",
    }
)
#: Whoever works on a plan shows a sign of life every few seconds. Without one for this long, their process is gone.
GONE_AFTER_SECONDS: Final = 45
# The age is measured by the database, which wrote it. The clocks of two machines need not agree.
_COLUMNS: Final = (
    f"(working IS NOT NULL AND working_since > now() - interval '{GONE_AFTER_SECONDS} seconds') AS at_work, "
    "id, project_id, tenant_id, created_by, mode, stage, endpoint_id, fingerprint, wish, readiness, understanding, questions, settled, "
    "answers, files, delivery, left_out, brief, brief_edited, drafts, history, usage, working, working_since, problem, "
    "generation_run_id, lessons, created_at, updated_at"
)


class PlanState(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    tenant_id: uuid.UUID | None = None
    created_by: uuid.UUID | None = None
    mode: Literal["manual", "automatic"] = "manual"
    stage: Literal["created", "consulted", "answered", "proposed", "chosen", "briefed", "generated"] = "created"
    endpoint_id: str | None = None
    #: The project's fingerprint when the plan was made, without the plan's own files. See `is_for_this_code`.
    fingerprint: str = ""
    #: What the user said they want, before the engineer asked anything.
    wish: str = ""
    readiness: dict[str, Any] = Field(default_factory=dict)
    understanding: Understanding | None = None
    questions: list[Question] = Field(default_factory=list)
    settled: list[Settled] = Field(default_factory=list)
    answers: dict[str, Answer] = Field(default_factory=dict)
    files: list[PlannedFile] = Field(default_factory=list)
    delivery: list[DeliveryStep] = Field(default_factory=list)
    left_out: list[LeftOut] = Field(default_factory=list)
    brief: str | None = None
    brief_edited: bool = False
    #: Files already written and accepted by the checks, kept so a retry rewrites only what was wrong.
    drafts: dict[str, str] = Field(default_factory=dict)
    #: Failures that were diagnosed for this plan, oldest first, so the same fix is not tried twice.
    history: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)
    working: str | None = None
    working_since: datetime | None = None
    #: Whether that work is still being done. A server that was stopped in the middle leaves `working` behind.
    at_work: bool = False
    problem: str | None = None
    generation_run_id: uuid.UUID | None = None
    #: Whether what earlier deployments taught is used for this plan.
    lessons: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def reached(self, stage: str) -> bool:
        return PLAN_STAGES.index(self.stage) >= PLAN_STAGES.index(stage)


def _plan(row: Any) -> PlanState:
    data = {key: value for key, value in dict(row).items() if value is not None}
    return PlanState.model_validate(data)


async def load_plan(session: AsyncSession, *, plan_id: uuid.UUID) -> PlanState | None:
    row = (
        (await session.execute(text(f"SELECT {_COLUMNS} FROM deployment_plans WHERE id = :id"), {"id": plan_id}))
        .mappings()
        .first()
    )  # noqa: S608
    return _plan(row) if row is not None else None


async def list_plans(session: AsyncSession, *, project_id: uuid.UUID, limit: int = 20) -> list[PlanState]:
    rows = (
        await session.execute(
            text(f"SELECT {_COLUMNS} FROM deployment_plans WHERE project_id = :p ORDER BY created_at DESC LIMIT :n"),  # noqa: S608
            {"p": project_id, "n": max(1, min(limit, 100))},
        )
    ).mappings()
    return [_plan(row) for row in rows]


async def create_plan(session: AsyncSession, plan: PlanState) -> PlanState:
    await session.execute(
        text(
            "INSERT INTO deployment_plans (id, project_id, tenant_id, created_by, mode, stage, endpoint_id, fingerprint, wish, lessons, readiness) "
            "VALUES (:id, :project_id, :tenant_id, :created_by, :mode, :stage, :endpoint_id, :fingerprint, :wish, :lessons, CAST(:readiness AS jsonb))"
        ),
        {
            **plan.model_dump(
                include={
                    "id",
                    "project_id",
                    "tenant_id",
                    "created_by",
                    "mode",
                    "stage",
                    "endpoint_id",
                    "fingerprint",
                    "wish",
                    "lessons",
                }
            ),
            "readiness": json.dumps(plan.readiness),
        },
    )
    stored = await load_plan(session, plan_id=plan.id)
    assert stored is not None
    return stored


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return value


async def is_for_this_code(session: AsyncSession, plan: PlanState) -> bool:
    """Whether the project is still the one the plan was made for. The files the plan writes itself are no change."""
    own = {file.path for file in plan.files}
    return plan.fingerprint == await project_fingerprint(session, project_id=plan.project_id, without=own)


async def update_plan(session: AsyncSession, *, plan_id: uuid.UUID, **fields: Any) -> None:
    """Write the named fields. An unknown name is a programming error, not a silent no-op."""
    if "files" in fields:
        plan = await load_plan(session, plan_id=plan_id)
        if plan is not None and await is_for_this_code(session, plan):
            own = {file.path for file in fields["files"]}
            fields["fingerprint"] = await project_fingerprint(session, project_id=plan.project_id, without=own) or ""
    unknown = set(fields) - _JSON_COLUMNS - _PLAIN_COLUMNS
    if unknown:
        raise ValueError(f"not plan columns: {sorted(unknown)}")
    if not fields:
        return
    assignments = ", ".join(
        f"{name} = CAST(:{name} AS jsonb)" if name in _JSON_COLUMNS else f"{name} = :{name}" for name in fields
    )
    values = {name: json.dumps(_jsonable(value)) if name in _JSON_COLUMNS else value for name, value in fields.items()}
    await session.execute(
        text(f"UPDATE deployment_plans SET {assignments}, updated_at = now() WHERE id = :id"),  # noqa: S608
        {**values, "id": plan_id},
    )
