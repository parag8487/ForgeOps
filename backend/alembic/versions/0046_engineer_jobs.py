# SPDX-License-Identifier: Apache-2.0
"""What the engineer does for somebody, step by step.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-27

One new table. Nothing that exists is changed. A job outlives its project, because deleting one can be a job.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    now = sa.text("now()")
    op.create_table(
        "engineer_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("document", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.CheckConstraint(
            "status IN ('proposed', 'running', 'paused', 'done', 'stopped', 'failed')", name="ck_engineer_jobs_status"
        ),
    )
    op.create_index("ix_engineer_jobs_user", "engineer_jobs", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_table("engineer_jobs")
