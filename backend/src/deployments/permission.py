# SPDX-License-Identifier: Apache-2.0
"""The organisation's own rules in the middle of a run: what the server publishes itself, and waiting for a person's yes."""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.models import UserRole
from ..auth.principal import Principal
from ..core.errors import ProblemException
from .github_publish import PublishError

if TYPE_CHECKING:
    from .autonomous_models import AutonomousDeployment

#: How long a run waits for somebody among the approvals.
WAIT_SECONDS: Final = 60 * 60
_PERMISSION: Final = "permission"


async def answer_of_a_person(
    session: AsyncSession,
    change_set_id: uuid.UUID,
    *,
    alive: Callable[[], Awaitable[Any]] | None = None,
    seconds: float = WAIT_SECONDS,
) -> str:
    """The status of a change set once somebody has looked at it, or `pending_approval` when nobody did in time."""
    deadline, pause = time.monotonic() + seconds, 0.3
    while True:
        # A new transaction each time, or this would keep reading the state from before the answer.
        await session.commit()
        status = str(
            (
                await session.execute(text("SELECT status FROM change_sets WHERE id = :id"), {"id": change_set_id})
            ).scalar_one()
        )
        if status != "pending_approval" or time.monotonic() > deadline:
            return status
        if alive is not None:
            await alive()
        await asyncio.sleep(pause)
        pause = min(pause * 1.5, 5.0)


async def permission_to_publish(
    session: AsyncSession, run: AutonomousDeployment, context: Any, *, stage: str, operation: str, target: str
) -> uuid.UUID | None:
    """Ask the rules before the server commits to GitHub or deploys to Vercel. An agent's commands are asked about on their way.

    Raises `PublishError` with the reason when a rule is against it, or when nobody agrees. Returns the change set somebody
    agreed to, for `published`, and None when nobody had to.
    """
    from .plan_delivery import _ctx, _tenant, log
    from .worker_app import get_or_create_worker_app

    entry = next((s for s in (run.stages or []) if s.stage_name == stage), None)
    asked = (getattr(entry, "stage_metadata", None) or {}).get(_PERMISSION)
    pulse = getattr(_ctx(context, "_pipeline_heartbeat"), "pulse", None)
    if asked is None:
        chokepoint = _ctx(context, "chokepoint")
        if chokepoint is None:
            app = _ctx(context, "app") or await get_or_create_worker_app()
            chokepoint = app.state.governance_chokepoint
        environment = (
            await session.execute(
                text("SELECT name FROM environments WHERE project_id = :p AND id = CAST(:e AS uuid)"),
                {"p": run.project_id, "e": (run.configuration or {}).get("environment_id")},
            )
        ).scalar_one_or_none()
        try:
            submission = await chokepoint.permit(
                session,
                project_id=run.project_id,
                principal=Principal.for_user(
                    user_id=run.created_by,
                    subject=f"user:{run.created_by}",
                    email="autonomous-deploy@forgeops.internal",
                    role=UserRole.DEVELOPER,
                    tenant_id=await _tenant(session, run.project_id),
                ),
                operation=operation,
                target=target,
                environment_name=environment,
            )
        except ProblemException as refusal:
            raise PublishError(str(refusal.problem.detail or refusal), user_must=True) from refusal
        if submission.change_set_id is None:
            return None
        asked = str(submission.change_set_id)
        if entry is not None:
            # A run that is carried on by another worker, or tried again, does not ask a second time.
            entry.stage_metadata = {**(entry.stage_metadata or {}), _PERMISSION: asked}
        await session.commit()
        because = submission.details.get("because", "a rule asks for it")
        await log(session, run, context, stage, f"Waiting for a yes among the approvals: {because}.", "WARN")
    change_set_id = uuid.UUID(str(asked))
    status = await answer_of_a_person(session, change_set_id, alive=pulse)
    if status not in ("approved", "applied"):
        said = "Nobody agreed to it in time" if status == "pending_approval" else "It was turned down"
        raise PublishError(f"{said}, so nothing was published to {target}.", user_must=True)
    return change_set_id


async def published(session: AsyncSession, change_set_id: uuid.UUID | None) -> None:
    """What somebody agreed to is done."""
    if change_set_id is not None:
        with contextlib.suppress(Exception):
            await session.execute(
                text("UPDATE change_sets SET status = 'applied' WHERE id = :id AND status = 'approved'"),
                {"id": change_set_id},
            )
            await session.commit()
