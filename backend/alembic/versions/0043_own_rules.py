# SPDX-License-Identifier: Apache-2.0
"""The rules an organisation writes itself count from now on.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-23

Until now the text of a stored policy decided nothing: only its parameters did. One without parameters had no effect at all,
so it is switched off here instead of beginning to block deployments on the day of an update. Whoever wrote it sees it on
the Policies page and can switch it on.

`description` says in plain words what a rule does. `template_id` goes, because there are no templates any more. A bundle
holds ForgeOps' own rules and nothing of a project, so there is one for the whole installation. `change_sets` learns the two
things the server does itself, which can now wait for an approval like everything else.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | None = None
depends_on: str | None = None

_BEFORE = (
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
_BY_THE_SERVER = ("github.publish", "vercel.deploy")


def _operations(values: tuple[str, ...]) -> None:
    op.drop_constraint("ck_change_sets_operation", "change_sets", type_="check")
    listed = ", ".join(f"'{value}'" for value in values)
    op.create_check_constraint("ck_change_sets_operation", "change_sets", f"operation IN ({listed})")


def upgrade() -> None:
    op.add_column("policies", sa.Column("description", sa.Text(), nullable=False, server_default=""))
    op.drop_column("policies", "template_id")
    op.execute("UPDATE policies SET enabled = false WHERE parameters = '{}'::jsonb")
    op.execute("UPDATE policy_bundles SET active = false WHERE project_id IS NOT NULL")
    _operations(_BEFORE + _BY_THE_SERVER)


def downgrade() -> None:
    # The older version has no name for these, and a row of one would keep the constraint from being made.
    op.execute("DELETE FROM change_sets WHERE operation IN ('github.publish', 'vercel.deploy')")
    _operations(_BEFORE)
    op.add_column("policies", sa.Column("template_id", sa.String(length=64), nullable=True))
    op.drop_column("policies", "description")
