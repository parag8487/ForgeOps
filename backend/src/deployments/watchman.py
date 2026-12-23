# SPDX-License-Identifier: Apache-2.0
"""Keeps looking at what runs in AWS after the deployment is done, for as long as an agent is there to look through.

Most things do not break while they are deployed. They break on a Tuesday night, when a disk is full or a certificate has
run out. What is seen twice in a row to be out of order is told to the people it concerns, and the deployment's page says
what is wrong with the last words of the program, so the engineer can start from there. When it works again, that is noticed
as well.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.models import UserRole
from ..auth.principal import Principal
from ..core.db import apply_tenant_context
from ..core.deployed import LEFT_SOMETHING
from ..core.errors import ProblemException
from .live import look
from .service import DeploymentRecord
from .settler import DeploymentSettler

logger = logging.getLogger(__name__)

#: Between two rounds. Whoever has to be woken is woken after the second one that finds the same.
_EVERY_SECONDS: Final = 300.0
_ROUND: Final = "forgeops:watch:round"
_SEEN_SICK: Final = "forgeops:watch:sick:{deployment}"


def out_of_order(now: Mapping[str, Any]) -> dict[str, Any] | None:
    """What does not work, the way a failed deployment reports it. None when nothing is wrong, nobody can say yet, or somebody
    has paused it."""
    if now.get("paused"):
        return None
    wrong = [p for p in now.get("parts") or [] if p.get("healthy") is False]
    silent = now.get("silent")
    if not wrong and not silent:
        return None
    told = [f"{p.get('name')}: {p.get('detail') or p.get('state')}" for p in wrong]
    if silent:
        told += [f"{now.get('address')} does not answer: {silent}"]
    return {
        "phase": "running",
        "error": "\n".join(told),
        "logs": {str(p.get("name")): str(p["evidence"]) for p in wrong if p.get("evidence")},
        "workloads": [
            {"kind": p.get("type"), "name": p.get("name"), "ready": p.get("healthy") is True, "detail": p.get("detail")}
            for p in now.get("parts") or []
        ],
    }


class Watchman:
    def __init__(
        self,
        *,
        sessionmaker: Any,
        redis: Any,
        settler: DeploymentSettler,
        environments: Any,
        chokepoint: Callable[[], Any],
    ) -> None:
        self._sessionmaker = sessionmaker
        self._redis = redis
        self._settler = settler
        self._environments = environments
        self._chokepoint = chokepoint

    async def run(self) -> None:
        """A round now and then, for as long as the process lives. Of several servers one makes each round."""
        while True:
            await asyncio.sleep(_EVERY_SECONDS)
            try:
                if await self._redis.set(_ROUND, "1", nx=True, ex=int(_EVERY_SECONDS * 0.8)):
                    await self.round()
            except Exception:  # noqa: BLE001 - the next round may work again
                logger.warning("watchman: a round could not be made", exc_info=True)

    async def round(self) -> int:
        """Look at everything once. Returns how many deployments changed for better or worse."""
        async with self._sessionmaker() as session:
            await apply_tenant_context(session)
            ids = (await session.execute(text(_WATCHED))).scalars().all()
        changed = 0
        for deployment_id in ids:
            try:
                async with self._sessionmaker() as session:
                    await apply_tenant_context(session)
                    changed += await self._visit(session, deployment_id)
                    await session.commit()
            except ProblemException as refused:
                # A login that has run out, an agent that has just gone. It says nothing about the deployment.
                logger.info("watchman: %s could not be looked at: %s", deployment_id, refused.problem.detail)
            except Exception:  # noqa: BLE001 - one of them must not keep the others from being looked at
                logger.warning("watchman: looking at %s failed", deployment_id, exc_info=True)
        return changed

    async def _visit(self, session: AsyncSession, deployment_id: uuid.UUID) -> bool:
        record = await self._settler.deployments.read(session, deployment_id=deployment_id)
        principal = await _whoever_asked(session, record)
        known = await self._environments.list_for_project(session, project_id=record.project_id)
        environment = next((one for one in known if one.id == record.environment_id), None)
        if principal is None or environment is None:
            return False
        wrong = out_of_order(await look(self._chokepoint(), session, principal, record=record, environment=environment))
        key = _SEEN_SICK.format(deployment=deployment_id)
        if wrong is None:
            await self._redis.delete(key)
            if record.status != "degraded" or (record.report or {}).get("phase") != "running":
                return False  # it works, or its deployment itself failed, which only another one puts right
            await self._settler.works_again(session, record=record)
            return True
        if record.status == "degraded":
            return False
        if await self._redis.set(key, "1", nx=True, ex=int(_EVERY_SECONDS * 3)):
            return False  # once can be a container that is being replaced
        await self._settler.stopped_working(session, record=record, report=wrong)
        return True


#: What is there now of each thing in AWS, while nothing is on its way there and the project's agent is connected.
_WATCHED: Final = (
    "WITH newest AS (SELECT DISTINCT ON (d.environment_id, d.manifests ->> 0) d.id, d.status, d.environment_id, d.project_id, "
    "coalesce((d.delivery ->> 'destroy')::boolean, false) AS removes FROM deployments d "
    f"WHERE d.delivery ->> 'cloud' = 'aws' AND ({LEFT_SOMETHING} OR d.status = 'applied') "
    "ORDER BY d.environment_id, d.manifests ->> 0, d.created_at DESC) "
    "SELECT n.id FROM newest n WHERE n.status IN ('applied', 'degraded') AND NOT n.removes "
    "AND NOT EXISTS (SELECT 1 FROM deployments o WHERE o.environment_id = n.environment_id AND o.status IN ('planning', 'applying')) "
    "AND EXISTS (SELECT 1 FROM agent_devices a WHERE a.project_id = n.project_id AND a.status = 'active' "
    "AND a.last_seen > now() - interval '90 seconds')"
)


async def _whoever_asked(session: AsyncSession, record: DeploymentRecord) -> Principal | None:
    """The user the deployment belongs to. Governance knows no nameless one, not even for looking."""
    row = (
        await session.execute(
            text(
                "SELECT u.id, u.idp_subject, u.email, p.tenant_id FROM deployments d JOIN projects p ON p.id = d.project_id "
                "JOIN users u ON u.id = d.requested_by AND u.is_active WHERE d.id = :id"
            ),
            {"id": record.id},
        )
    ).first()
    if row is None:
        return None
    return Principal.for_user(
        user_id=row.id, subject=row.idp_subject, email=row.email, role=UserRole.DEVELOPER, tenant_id=row.tenant_id
    )
