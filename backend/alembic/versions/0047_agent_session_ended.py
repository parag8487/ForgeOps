# SPDX-License-Identifier: Apache-2.0
"""When the connection of an agent ended.

Revision ID: 0047
Revises: 0046
Create Date: 2027-01-02

Whether an agent is connected was guessed from the age of its last report, so one that had just been closed looked connected
for a while, and one whose report came late looked gone although it was there. Empty for every agent that is there already.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("agent_devices", sa.Column("session_ended_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_devices", "session_ended_at")
