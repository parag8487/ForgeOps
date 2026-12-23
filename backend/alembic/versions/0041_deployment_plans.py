# SPDX-License-Identifier: Apache-2.0
"""Deployment plans: one plan for manual and automatic mode, and what each run and deployment did with it.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-22

Manual and automatic mode decided separately what to generate and how to deliver it, so the same project got different
files depending on which button was pressed. `deployment_plans` is the one place both decide in.

`generation_runs.plan_id` says which plan a run wrote files for. `deployments.plan_id` and `deployments.delivery` say
which plan is being delivered and by which step, so a failure can be diagnosed with the decisions that led to it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | None = None
depends_on: str | None = None


def _json(name: str, empty: str) -> sa.Column:
    return sa.Column(
        name, postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text(f"'{empty}'::jsonb")
    )


def upgrade() -> None:
    op.create_table(
        "deployment_plans",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("endpoint_id", sa.String(100), nullable=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("wish", sa.Text(), nullable=False, server_default=""),
        _json("readiness", "{}"),
        sa.Column("understanding", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        _json("questions", "[]"),
        _json("settled", "[]"),
        _json("answers", "{}"),
        _json("files", "[]"),
        _json("delivery", "[]"),
        _json("left_out", "[]"),
        sa.Column("brief", sa.Text(), nullable=True),
        sa.Column("brief_edited", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _json("drafts", "{}"),
        _json("history", "[]"),
        _json("usage", "{}"),
        sa.Column("working", sa.String(32), nullable=True),
        sa.Column("working_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("generation_run_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("mode IN ('manual', 'automatic')", name="ck_deployment_plans_mode"),
        sa.CheckConstraint(
            "stage IN ('created', 'consulted', 'answered', 'proposed', 'chosen', 'briefed', 'generated')",
            name="ck_deployment_plans_stage",
        ),
    )
    op.create_index("ix_deployment_plans_project_id_created_at", "deployment_plans", ["project_id", "created_at"])
    op.create_index("ix_deployment_plans_tenant_id", "deployment_plans", ["tenant_id"])
    for table in ("generation_runs", "deployments"):
        op.add_column(table, sa.Column("plan_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(
            f"fk_{table}_plan_id", table, "deployment_plans", ["plan_id"], ["id"], ondelete="SET NULL"
        )
        op.create_index(f"ix_{table}_plan_id", table, ["plan_id"])
    op.add_column("deployments", sa.Column("delivery", postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column("deployments", "delivery")
    for table in ("deployments", "generation_runs"):
        op.drop_index(f"ix_{table}_plan_id", table_name=table)
        op.drop_constraint(f"fk_{table}_plan_id", table, type_="foreignkey")
        op.drop_column(table, "plan_id")
    op.drop_table("deployment_plans")
