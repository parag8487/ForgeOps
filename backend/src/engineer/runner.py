# SPDX-License-Identifier: Apache-2.0
"""Runs one piece of the engineer's thinking in the background and streams it to whoever is watching.

The work belongs to the plan and not to the browser tab: closing the page neither stops it nor loses the answer. The
plan row says what is in progress, so a reopened page can pick it up.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from fastapi import Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.db import apply_tenant_context
from ..core.errors import ProblemException
from ..core.plan_store import PlanState, load_plan, update_plan
from ..core.plan_work import claim, respond, signs_of_life
from ..core.sse import SSEEventType, format_event
from .service import EngineerError

logger = logging.getLogger(__name__)


class Stream:
    """The watcher: the model's thoughts and the engineer's notes, as `progress` frames."""

    def __init__(self, plan_id: uuid.UUID | None = None) -> None:
        self._base = {} if plan_id is None else {"plan_id": str(plan_id)}
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def send(self, event: SSEEventType, data: dict[str, Any]) -> None:
        self.queue.put_nowait(format_event(event, {**self._base, **data}).encode("utf-8"))

    async def thought(self, text: str) -> None:
        self.send(SSEEventType.PROGRESS, {"state": "thinking", "text": text})

    async def note(self, text: str) -> None:
        self.send(SSEEventType.PROGRESS, {"state": "note", "text": text})

    async def token(self, text: str) -> None:
        self.send(SSEEventType.TOKEN, {"text": text})

    def respond(self, app_state: Any, work: Coroutine[Any, Any, None]) -> StreamingResponse:
        """Start `work` on its own, and stream what it sends until it puts None in the queue."""
        return respond(app_state, self.queue, work)


#: One piece of work: it may read the database through the factory it is given, and returns the plan fields to store.
Job = Callable[[PlanState, Stream], Awaitable[dict[str, Any]]]


async def run_and_stream(
    request: Request,
    session: AsyncSession,
    *,
    plan: PlanState,
    label: str,
    job: Job,
    present: Callable[[PlanState], dict[str, Any]],
) -> StreamingResponse:
    """Claim the plan, start `job`, and stream it. Refuses when the engineer is already working on this plan."""
    await claim(session, plan_id=plan.id, label=label)

    stream = Stream(plan.id)
    stream.send(SSEEventType.STATUS, {"state": label})
    sessionmaker = request.app.state.sessionmaker

    async def store(fields: dict[str, Any]) -> PlanState:
        async with sessionmaker() as own:
            await apply_tenant_context(own)
            await update_plan(own, plan_id=plan.id, **fields, working=None, working_since=None)
            await own.commit()
            stored = await load_plan(own, plan_id=plan.id)
        assert stored is not None
        return stored

    async def work() -> None:
        try:
            async with signs_of_life(sessionmaker, plan_id=plan.id, label=label):
                fields = await job(plan, stream)
            stored = await store({**fields, "problem": None})
            stream.send(SSEEventType.COMPLETE, {"state": "done", "plan": present(stored)})
        except EngineerError as error:
            await store({"problem": str(error)})
            stream.send(SSEEventType.ERROR, {"state": "engineer_failed", "detail": str(error)})
        except ProblemException as error:
            detail = error.problem.detail or error.problem.title
            await store({"problem": detail})
            stream.send(SSEEventType.ERROR, {"state": "refused", "detail": detail})
        except Exception:
            logger.exception("engineer: %s failed for plan %s", label, plan.id)
            detail = "Something went wrong inside ForgeOps while the engineer was working. The details are in the server log."
            await store({"problem": detail})
            stream.send(SSEEventType.ERROR, {"state": "internal_error", "detail": detail})
        finally:
            stream.queue.put_nowait(None)

    return stream.respond(request.app.state, work())
