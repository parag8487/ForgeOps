# SPDX-License-Identifier: Apache-2.0
"""The `cloud_accounts` table. `accounts.py` reads and writes it; this is what `alembic check` compares."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, DateTime, LargeBinary, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class CloudAccount(SQLModel, table=True):
    """One account ForgeOps may work in, for the person who connected it and their organisation."""

    __tablename__ = "cloud_accounts"
    __table_args__ = (
        CheckConstraint("provider IN ('aws')", name="ck_cloud_accounts_provider"),
        CheckConstraint("kind IN ('browser', 'profile', 'key')", name="ck_cloud_accounts_kind"),
        CheckConstraint("(kind = 'key') = (sealed IS NOT NULL)", name="ck_cloud_accounts_sealed_only_for_keys"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    tenant_id: uuid.UUID | None = Field(default=None, index=True)
    created_by: uuid.UUID | None = Field(default=None, foreign_key="users.id", index=True, ondelete="SET NULL")
    provider: str = Field(max_length=16)
    name: str = Field(max_length=120)
    #: `browser` is AWS's own sign-in page, `profile` a login that is on the agent's computer, `key` an access key.
    kind: str = Field(max_length=16)
    profile: str | None = Field(default=None, max_length=128)
    role_arn: str | None = Field(default=None, max_length=512)
    external_id: str | None = Field(default=None, max_length=256)
    access_key_id: str | None = Field(default=None, max_length=128)
    #: The secret half of a key, sealed. Nothing else is ever stored of a login.
    sealed: bytes | None = Field(default=None, sa_column=Column("sealed", LargeBinary(), nullable=True))
    #: AWS's number of the account.
    account: str = Field(
        default="",
        max_length=16,
        sa_column_kwargs={"server_default": text("''")},
    )
    region: str | None = Field(default=None, max_length=32)
    state_bucket: str | None = Field(default=None, max_length=80)
    state_region: str | None = Field(default=None, max_length=32)
    #: What the agent saw there last: who it is, the regions, the domains, everything AWS lists. See `cloud.Account` in Go.
    seen: dict[str, Any] | None = Field(default=None, sa_column=Column("seen", JSONB, nullable=True))
    seen_at: datetime | None = Field(default=None, sa_column=Column("seen_at", DateTime(timezone=True), nullable=True))
    problem: str | None = Field(default=None, sa_column=Column("problem", Text, nullable=True))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()))
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()))
