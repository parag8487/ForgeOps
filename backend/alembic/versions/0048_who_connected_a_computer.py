# SPDX-License-Identifier: Apache-2.0
"""Who connected a computer.

Revision ID: 0048
Revises: 0047
Create Date: 2027-01-02

A computer can be handed over to another project from the website. Only the person who connected it may do that, and nothing had
kept who it was. Empty for every agent that is there already: those are handed over after they were connected once more.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "agent_devices",
        sa.Column("paired_by", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("agent_devices", "paired_by")
