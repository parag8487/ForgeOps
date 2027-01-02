# SPDX-License-Identifier: Apache-2.0
"""Which of the things on a computer belong to one project.

The agent reports everything Docker has, and a computer holds more than one project: others, the user's own containers, and
often ForgeOps itself. On the page of a project only its own may be shown, because there is a button to remove them.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.deployed import GONE, LEFT_SOMETHING


def stack_of_folder(path: str) -> str:
    """The name Docker Compose gives the stack of a folder when nobody names it."""
    last = re.split(r"[\\/]+", path.rstrip("\\/"))[-1].lower()
    return re.sub(r"[^a-z0-9_-]", "", last).lstrip("_-")


async def deployed_here(session: AsyncSession, *, project_id: uuid.UUID) -> tuple[list[dict[str, Any]], str]:
    """Everything of a project that was ever put into Docker, the newest first, and the name its own stack would have."""
    rows = await session.execute(
        text(
            "SELECT d.id::text AS id, e.name AS environment, d.report, "  # noqa: S608
            f"({LEFT_SOMETHING} AND NOT {GONE}) AS there FROM deployments d JOIN environments e ON e.id = d.environment_id "
            "WHERE d.project_id = :p AND d.delivery ->> 'kind' IN ('docker', 'compose') ORDER BY d.created_at DESC"
        ),
        {"p": project_id},
    )
    path = await session.scalar(text("SELECT path FROM projects WHERE id = :p"), {"p": project_id})
    return [dict(row) for row in rows.mappings()], stack_of_folder(str(path or ""))


def only_its_own(
    inventory: Mapping[str, Any], deployments: Sequence[Mapping[str, Any]], folder_stack: str
) -> dict[str, Any]:
    """The inventory without what belongs to somebody else. A container names the deployment that has to be taken down for it."""
    by_name: dict[str, Mapping[str, Any]] = {}
    by_stack: dict[str, Mapping[str, Any]] = {}
    for one in deployments:
        report = one["report"] or {}
        if stack := report.get("stack"):
            by_stack.setdefault(str(stack), one)
            continue
        for workload in report.get("workloads") or []:
            if name := workload.get("name"):
                by_name.setdefault(str(name), one)

    containers = []
    for container in inventory.get("containers") or []:
        stack, name = container.get("compose_project"), str(container.get("name"))
        if stack:
            deployment = by_stack.get(str(stack))
            if deployment is None and stack != folder_stack:
                continue
        else:
            # While a new version starts, the one before it is kept under this name.
            deployment = by_name.get(name) or by_name.get(name.removesuffix("-previous"))
            if deployment is None:
                continue
        taken_down_with = (
            {"id": deployment["id"], "environment": deployment["environment"]}
            if deployment and deployment["there"]
            else None
        )
        containers.append({**container, "deployment": taken_down_with})

    stacks = {*by_stack, *(str(c["compose_project"]) for c in containers if c.get("compose_project"))}
    repositories = {f"forgeops/{name}" for name in by_name} | {_repository(str(c.get("image"))) for c in containers}
    for one in deployments:
        # The versions that are kept to go back to have names of their own.
        repositories |= {_repository(str(image)) for image in ((one["report"] or {}).get("images") or {}).values()}
    begins = (*(f"{name}-" for name in by_name), *(f"{stack}_" for stack in stacks))

    def built_for_it(repository: str) -> bool:
        return repository in repositories or any(repository.startswith(f"{stack}-") for stack in stacks)

    def named_after_it(one: Mapping[str, Any]) -> bool:
        return bool(begins) and str(one.get("name")).startswith(begins)

    return {
        **inventory,
        "containers": containers,
        "images": [one for one in inventory.get("images") or [] if built_for_it(str(one.get("repository")))],
        "volumes": [one for one in inventory.get("volumes") or [] if named_after_it(one)],
        "networks": [one for one in inventory.get("networks") or [] if named_after_it(one)],
    }


def _repository(image: str) -> str:
    """`registry:5000/app:v1` is a version of `registry:5000/app`."""
    image = image.split("@", 1)[0]
    head, colon, tag = image.rpartition(":")
    return head if colon and "/" not in tag else image
