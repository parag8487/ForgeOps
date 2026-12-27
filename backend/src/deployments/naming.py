# SPDX-License-Identifier: Apache-2.0
"""What a project is called where names are shared: in an AWS account, and on Cloudflare Pages.

ForgeOps itself knows a project by its id. Outside, resources are named after the project, and two projects may have one
name. Without a difference the second would write over the first, and taking one down would remove the other's images.
"""

from __future__ import annotations

import re
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


async def outside_name(session: AsyncSession, project_id: uuid.UUID) -> str:
    """The project's name outside. It never changes once something was deployed under it, whatever becomes of other projects."""
    kept = await session.scalar(
        text(
            "SELECT coalesce(d.delivery ->> 'named', p.name) FROM deployments d JOIN projects p ON p.id = d.project_id "
            "WHERE d.project_id = :p AND (d.delivery ->> 'named' IS NOT NULL OR d.delivery ->> 'cloud' = 'aws') "
            "ORDER BY d.created_at DESC LIMIT 1"
        ),
        {"p": project_id},
    )
    if kept is not None:
        return str(kept)
    own = str(await session.scalar(text("SELECT name FROM projects WHERE id = :p"), {"p": project_id}))
    others = await session.execute(
        text(
            "SELECT o.name FROM projects o JOIN projects p ON p.id = :p AND o.id <> p.id "
            "AND o.tenant_id IS NOT DISTINCT FROM p.tenant_id"
        ),
        {"p": project_id},
    )
    if slug(own) in {slug(str(name)) for name in others.scalars()}:
        return f"{own}-{str(project_id)[:8]}"
    return own
