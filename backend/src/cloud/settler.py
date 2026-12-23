# SPDX-License-Identifier: Apache-2.0
"""Keeps where the state is, once the agent has made the bucket for it."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .accounts import CloudAccounts


class CloudSettler:
    def __init__(self, accounts: CloudAccounts) -> None:
        self._accounts = accounts

    async def settle(
        self, session: AsyncSession, *, change_set_id: uuid.UUID, succeeded: bool, report: Mapping[str, Any] | None
    ) -> None:
        account_id = (
            await session.execute(
                text(
                    "SELECT operation_args ->> 'account_ref' FROM change_sets WHERE id = :id AND operation = 'aws.prepare'"
                ),
                {"id": change_set_id},
            )
        ).scalar_one_or_none()
        if account_id and succeeded and report:
            await self._accounts.prepared(
                session,
                account_id=uuid.UUID(account_id),
                state_bucket=str(report["state_bucket"]),
                state_region=str(report["state_region"]),
            )
