# SPDX-License-Identifier: Apache-2.0
"""What is still there of a deployment. Several parts of the product ask this, and it has to be the same answer."""

from __future__ import annotations

import uuid
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

#: SQL over `deployments d`: it left something behind that may run and cost. One that stopped in the middle of being made
#: did as well, and one that took everything down did not.
LEFT_SOMETHING: Final = (
    "((d.status IN ('applied', 'degraded') OR (d.status = 'failed' AND d.report ->> 'phase' IN "
    "('infrastructure apply', 'infrastructure state', 'start', 'website'))) "
    "AND NOT (d.status = 'applied' AND coalesce((d.delivery ->> 'destroy')::boolean, false)))"
)

#: SQL over `environments e`: something of it is in AWS and costs money there, whether it works or not.
RUNS_IN_AWS: Final = (
    "EXISTS (SELECT 1 FROM deployments d WHERE d.environment_id = e.id AND d.delivery ->> 'cloud' = 'aws' "
    f"AND (d.status = 'applying' OR {LEFT_SOMETHING}) AND NOT EXISTS (SELECT 1 FROM deployments g "
    "WHERE g.environment_id = e.id AND g.created_at > d.created_at AND g.status = 'applied' "
    "AND (g.delivery ->> 'destroy')::boolean))"
)


async def in_aws(session: AsyncSession, *, project_id: uuid.UUID, environment_id: uuid.UUID | None = None) -> list[str]:
    """The environments of a project that have something in AWS. Forgetting one would leave its costs without an owner."""
    rows = await session.execute(
        text(
            "SELECT e.name FROM environments e WHERE e.project_id = :p "  # noqa: S608
            f"AND e.id = coalesce(CAST(:e AS uuid), e.id) AND {RUNS_IN_AWS} ORDER BY e.position"
        ),
        {"p": project_id, "e": environment_id},
    )
    return [str(name) for name in rows.scalars()]
