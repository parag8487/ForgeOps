# SPDX-License-Identifier: Apache-2.0
"""AWS accounts, the place an environment has in them, and infrastructure plans that wait for their yes.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-23

`cloud_accounts` is an account ForgeOps may work in: how the agent signs in, and what was seen there. An environment keeps
which account and which region it is in, because a second deployment somewhere else would be a second copy and not an update.

A deployment of infrastructure is worked out first (`planning`), then shown with what it costs (`planned`), and only then
carried out. `deployments.command_id` finds the deployment a plan belongs to when the agent answers. `change_sets.result` is
what the agent answered to an action, which until now nobody could read again.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | None = None
depends_on: str | None = None

_OPERATIONS = (
    "changeset.apply",
    "repository.clone",
    "deployment.apply_manifests",
    "docker.container_action",
    "docker.image_action",
    "kubernetes.workload_action",
    "devtools.run",
    "iac.apply",
    "argocd.app_action",
    "tools.install",
    "aws.sign_in",
    "aws.prepare",
    "aws.action",
)
_STATUSES = (
    "planning",
    "planned",
    "pending_approval",
    "applying",
    "applied",
    "degraded",
    "failed",
    "rolled_back",
    "discarded",
)


def _one_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{value}'" for value in values) + ")"


def upgrade() -> None:
    op.create_table(
        "cloud_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("profile", sa.String(128), nullable=True),
        sa.Column("role_arn", sa.String(512), nullable=True),
        sa.Column("external_id", sa.String(256), nullable=True),
        sa.Column("access_key_id", sa.String(128), nullable=True),
        sa.Column("sealed", sa.LargeBinary(), nullable=True),
        sa.Column("account", sa.String(16), nullable=False, server_default=""),
        sa.Column("region", sa.String(32), nullable=True),
        sa.Column("state_bucket", sa.String(80), nullable=True),
        sa.Column("state_region", sa.String(32), nullable=True),
        sa.Column("seen", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("provider IN ('aws')", name="ck_cloud_accounts_provider"),
        sa.CheckConstraint("kind IN ('browser', 'profile', 'key')", name="ck_cloud_accounts_kind"),
        # A key without its secret signs nothing, and a secret nobody asked for has no business here.
        sa.CheckConstraint("(kind = 'key') = (sealed IS NOT NULL)", name="ck_cloud_accounts_sealed_only_for_keys"),
    )
    op.create_index("ix_cloud_accounts_tenant_id", "cloud_accounts", ["tenant_id"])
    op.create_index("ix_cloud_accounts_created_by", "cloud_accounts", ["created_by"])

    op.add_column("environments", sa.Column("cloud_account_id", sa.Uuid(), nullable=True))
    op.add_column("environments", sa.Column("cloud_region", sa.String(32), nullable=True))
    op.create_foreign_key(
        "fk_environments_cloud_account_id",
        "environments",
        "cloud_accounts",
        ["cloud_account_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("deployments", sa.Column("command_id", sa.String(64), nullable=True))
    op.create_index("ix_deployments_command_id", "deployments", ["command_id"])
    op.drop_constraint("ck_deployments_status", "deployments", type_="check")
    op.create_check_constraint("ck_deployments_status", "deployments", _one_of("status", _STATUSES))

    op.add_column("change_sets", sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.drop_constraint("ck_change_sets_operation", "change_sets", type_="check")
    op.create_check_constraint("ck_change_sets_operation", "change_sets", _one_of("operation", _OPERATIONS))


def downgrade() -> None:
    # The two lists stay wide, for the reason 0025 gives: a row that already uses a value would have to be deleted.
    op.drop_column("change_sets", "result")
    op.drop_index("ix_deployments_command_id", table_name="deployments")
    op.drop_column("deployments", "command_id")
    op.drop_constraint("fk_environments_cloud_account_id", "environments", type_="foreignkey")
    op.drop_column("environments", "cloud_region")
    op.drop_column("environments", "cloud_account_id")
    op.drop_table("cloud_accounts")
