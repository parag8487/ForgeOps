# SPDX-License-Identifier: Apache-2.0
"""Runs one piece of the engineer's thinking in the background and streams it to whoever is watching.

The work belongs to the plan and not to the browser tab: closing the page neither stops it nor loses the answer. The
plan row says what is in progress, so a reopened page can pick it up.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from typing import Any, Final

from fastapi import Request
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.db import apply_tenant_context
from ..core.errors import ProblemException, problem
from ..core.plan_store import GONE_AFTER_SECONDS, PlanState, load_plan, update_plan
from ..core.sse import SSE_MEDIA_TYPE, SSEEventType, format_event
from .service import EngineerError

logger = logging.getLogger(__name__)

#: How often the work says that it is still going on, well inside `GONE_AFTER_SECONDS`.
SIGN_OF_LIFE_SECONDS: float = 10.0
_KEEP_ALIVE_SECONDS: Final = 10.0


class Stream:
    """The watcher: the model's thoughts and the engineer's notes, as `progress` frames."""

    def __init__(self, plan_id: uuid.UUID | None = None) -> None:
        self._base = {} if plan_id is None else {"plan_id": str(plan_id)}
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()

    def send(self, event: SSEEventType, data: dict[str, Any]) -> None:
        self.queue.put_nowait(format_event(event, {**self._base, **data}))

    async def thought(self, text: str) -> None:
        self.send(SSEEventType.PROGRESS, {"state": "thinking", "text": text})

    async def note(self, text: str) -> None:
        self.send(SSEEventType.PROGRESS, {"state": "note", "text": text})

    async def token(self, text: str) -> None:
        self.send(SSEEventType.TOKEN, {"text": text})

    def respond(self, app_state: Any, work: Coroutine[Any, Any, None]) -> StreamingResponse:
        """Start `work` on its own, and stream what it sends until it puts None in the queue."""
        tasks: set[asyncio.Task[None]] = getattr(app_state, "engineer_tasks", None) or set()
        app_state.engineer_tasks = tasks
        task = asyncio.create_task(work)
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return StreamingResponse(
            self._frames(), media_type=SSE_MEDIA_TYPE, headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    async def _frames(self) -> AsyncGenerator[bytes]:
        while True:
            try:
                frame = await asyncio.wait_for(self.queue.get(), timeout=_KEEP_ALIVE_SECONDS)
            except TimeoutError:
                yield b": keep-alive\n\n"
                continue
            if frame is None:
                return
            yield frame.encode("utf-8")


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
    claimed = (
        await session.execute(
            text(
                "UPDATE deployment_plans SET working = :label, working_since = now(), problem = NULL WHERE id = :id "
                "AND (working IS NULL OR working_since < now() - make_interval(secs => :stale)) RETURNING id"
            ),
            {"label": label, "id": plan.id, "stale": GONE_AFTER_SECONDS},
        )
    ).first()
    if claimed is None:
        raise problem("plan-not-ready", detail="The engineer is already working on this plan. Wait for that to finish.")
    await session.commit()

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

    async def show_life() -> None:
        while True:
            await asyncio.sleep(SIGN_OF_LIFE_SECONDS)
            with contextlib.suppress(SQLAlchemyError, OSError):
                async with sessionmaker() as own:
                    await apply_tenant_context(own)
                    await own.execute(
                        text("UPDATE deployment_plans SET working_since = now() WHERE id = :id AND working = :label"),
                        {"id": plan.id, "label": label},
                    )
                    await own.commit()

    async def work() -> None:
        alive = asyncio.create_task(show_life())
        try:
            stored = await store({**await job(plan, stream), "problem": None})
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
            alive.cancel()
            stream.queue.put_nowait(None)

    return stream.respond(request.app.state, work())
