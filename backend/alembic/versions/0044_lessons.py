# SPDX-License-Identifier: Apache-2.0
"""What a repair that worked teaches other projects.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-27

Two new tables and one column with a default. Nothing that exists is changed, and an installation without lessons works as
before.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    now = sa.text("now()")
    op.create_table(
        "lessons",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("rule_digest", sa.String(length=64), nullable=False),
        sa.Column("terms", postgresql.JSONB(), nullable=False),
        sa.Column("file_kind", sa.String(length=16), nullable=False),
        sa.Column("sign", sa.Text(), nullable=False, server_default=""),
        sa.Column("must_have", sa.Text(), nullable=False, server_default=""),
        sa.Column("must_not_have", sa.Text(), nullable=False, server_default=""),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("as_rule", sa.String(length=16), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
    )
    op.create_index(
        "ix_lessons_unique_rule",
        "lessons",
        ["tenant_id", "rule_digest"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_table(
        "lesson_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("lesson_id", sa.Uuid(), sa.ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.CheckConstraint(
            "kind IN ('proven', 'given', 'helped', 'came_back', 'misled', 'objected')", name="ck_lesson_events_kind"
        ),
    )
    op.create_index("ix_lesson_events_once", "lesson_events", ["lesson_id", "plan_id", "kind"], unique=True)
    op.create_index("ix_lesson_events_plan", "lesson_events", ["plan_id"])
    op.add_column(
        "deployment_plans", sa.Column("lessons", sa.Boolean(), nullable=False, server_default=sa.text("true"))
    )


def downgrade() -> None:
    op.drop_column("deployment_plans", "lessons")
    op.drop_table("lesson_events")
    op.drop_table("lessons")
