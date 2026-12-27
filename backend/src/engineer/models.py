# SPDX-License-Identifier: Apache-2.0
"""The `deployment_plans` table. `core/plan_store.py` reads and writes it; see there for what each field means."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from ..core.plan_store import PLAN_MODES, PLAN_STAGES


def _one_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _json(name: str, empty: str) -> Any:
    return Field(default=None, sa_column=Column(name, JSONB, nullable=False, server_default=text(f"'{empty}'::jsonb")))


class DeploymentPlan(SQLModel, table=True):
    __tablename__ = "deployment_plans"
    __table_args__ = (
        CheckConstraint(_one_of("mode", PLAN_MODES), name="ck_deployment_plans_mode"),
        CheckConstraint(_one_of("stage", PLAN_STAGES), name="ck_deployment_plans_stage"),
        Index("ix_deployment_plans_project_id_created_at", "project_id", "created_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(
        sa_column=Column("project_id", Uuid, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    )
    tenant_id: uuid.UUID | None = Field(default=None, index=True)
    created_by: uuid.UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    mode: str = Field(max_length=16)
    stage: str = Field(max_length=16)
    endpoint_id: str | None = Field(default=None, max_length=100)
    fingerprint: str = Field(max_length=64)
    #: What the user said they want, before the engineer asked anything.
    wish: str = Field(default="", sa_column=Column("wish", Text, nullable=False, server_default=""))
    readiness: dict = _json("readiness", "{}")
    understanding: dict | None = Field(default=None, sa_column=Column("understanding", JSONB, nullable=True))
    questions: list = _json("questions", "[]")
    settled: list = _json("settled", "[]")
    answers: dict = _json("answers", "{}")
    files: list = _json("files", "[]")
    delivery: list = _json("delivery", "[]")
    left_out: list = _json("left_out", "[]")
    brief: str | None = Field(default=None, sa_column=Column("brief", Text, nullable=True))
    brief_edited: bool = Field(default=False, sa_column_kwargs={"server_default": text("false")})
    drafts: dict = _json("drafts", "{}")
    history: list = _json("history", "[]")
    usage: dict = _json("usage", "{}")
    #: False for a plan that is made as if nothing had been learned yet, to compare the two.
    lessons: bool = Field(default=True, sa_column_kwargs={"server_default": text("true")})
    #: What the engineer is doing right now, and since when; NULL when nothing is in progress.
    working: str | None = Field(default=None, max_length=32)
    working_since: datetime | None = Field(
        default=None, sa_column=Column("working_since", DateTime(timezone=True), nullable=True)
    )
    problem: str | None = Field(default=None, sa_column=Column("problem", Text, nullable=True))
    #: The newest run that wrote this plan's files. No foreign key: the run points at the plan, and a cycle would
    #: make neither row deletable.
    generation_run_id: uuid.UUID | None = Field(default=None)
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()))
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()))


class EngineerJob(SQLModel, table=True):
    """What the engineer does for somebody, step by step. `jobs.py` reads and writes it."""

    __tablename__ = "engineer_jobs"
    __table_args__ = (
        CheckConstraint(
            _one_of("status", ("proposed", "running", "paused", "done", "stopped", "failed")),
            name="ck_engineer_jobs_status",
        ),
        Index("ix_engineer_jobs_user", "user_id", "created_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    tenant_id: uuid.UUID | None = Field(default=None)
    user_id: uuid.UUID | None = Field(default=None, foreign_key="users.id", ondelete="CASCADE")
    project_id: uuid.UUID | None = Field(default=None, foreign_key="projects.id", ondelete="SET NULL")
    goal: str = Field(sa_column=Column("goal", Text, nullable=False))
    question: str = Field(default="", sa_column=Column("question", Text, nullable=False, server_default=""))
    status: str = Field(max_length=16)
    document: dict = Field(sa_column=Column("document", JSONB, nullable=False))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()))
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()))
