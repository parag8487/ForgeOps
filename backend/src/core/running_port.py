# SPDX-License-Identifier: Apache-2.0
"""What a deployment is and how it is doing, for whoever has to think about it and may not import the domain that knows."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.principal import Principal


@dataclass(frozen=True, slots=True)
class Running:
    plan_id: uuid.UUID | None
    environment: str
    #: `aws`, `docker`, `compose`, `kubernetes`, ...
    kind: str
    title: str
    status: str
    since: str
    files: tuple[str, ...]
    #: What the agent reported when it was made, with what was planned and what it costs.
    report: dict[str, Any]
    #: What the agent sees now, or why it could not look.
    now: dict[str, Any] = field(default_factory=dict)
    unseen: str = ""


@runtime_checkable
class RunningPort(Protocol):
    async def facts(
        self,
        session: AsyncSession,
        *,
        principal: Principal,
        project_id: uuid.UUID,
        deployment_id: uuid.UUID,
        bill: bool,
    ) -> Running:
        """The deployment as it is now. `bill` also reads what it really cost, for which AWS charges a cent."""
        ...
