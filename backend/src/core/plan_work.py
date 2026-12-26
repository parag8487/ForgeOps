# SPDX-License-Identifier: Apache-2.0
"""Work on a plan that belongs to the plan and not to a browser tab.

One piece of work at a time: it is claimed, it shows a sign of life while it goes on, and whoever opens the page again sees
that it does. Closing the page ends the reading and not the work.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Coroutine
from typing import Any, Final

from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .db import apply_tenant_context
from .errors import problem
from .plan_store import GONE_AFTER_SECONDS
from .sse import SSE_MEDIA_TYPE

#: How often the work says that it is still going on, well inside `GONE_AFTER_SECONDS`.
SIGN_OF_LIFE_SECONDS: float = 10.0
KEEP_ALIVE_SECONDS: Final = 10.0


async def claim(session: AsyncSession, *, plan_id: uuid.UUID, label: str) -> None:
    """Take the plan for this work, and commit. Refuses while somebody else is working on it."""
    claimed = (
        await session.execute(
            text(
                "UPDATE deployment_plans SET working = :label, working_since = now(), problem = NULL WHERE id = :id "
                "AND (working IS NULL OR working_since < now() - make_interval(secs => :stale)) RETURNING id"
            ),
            {"label": label, "id": plan_id, "stale": GONE_AFTER_SECONDS},
        )
    ).first()
    if claimed is None:
        raise problem("plan-not-ready", detail="The engineer is already working on this plan. Wait for that to finish.")
    await session.commit()


async def release(session: AsyncSession, *, plan_id: uuid.UUID, label: str) -> None:
    await session.execute(
        text("UPDATE deployment_plans SET working = NULL, working_since = NULL WHERE id = :id AND working = :label"),
        {"id": plan_id, "label": label},
    )
    await session.commit()


@contextlib.asynccontextmanager
async def signs_of_life(sessionmaker: Any, *, plan_id: uuid.UUID, label: str) -> AsyncIterator[None]:
    """Without one for a while, the process that did the work is gone, and the plan is free again."""

    async def show() -> None:
        while True:
            await asyncio.sleep(SIGN_OF_LIFE_SECONDS)
            with contextlib.suppress(SQLAlchemyError, OSError):
                async with sessionmaker() as own:
                    await apply_tenant_context(own)
                    await own.execute(
                        text("UPDATE deployment_plans SET working_since = now() WHERE id = :id AND working = :label"),
                        {"id": plan_id, "label": label},
                    )
                    await own.commit()

    alive = asyncio.create_task(show())
    try:
        yield
    finally:
        alive.cancel()


def respond(app_state: Any, queue: asyncio.Queue[bytes | None], work: Coroutine[Any, Any, None]) -> StreamingResponse:
    """Start `work` on its own, and stream what it puts into the queue until that is None."""
    tasks: set[asyncio.Task[None]] = getattr(app_state, "engineer_tasks", None) or set()
    app_state.engineer_tasks = tasks
    task = asyncio.create_task(work)
    tasks.add(task)
    task.add_done_callback(tasks.discard)

    async def frames() -> AsyncGenerator[bytes]:
        while True:
            try:
                frame = await asyncio.wait_for(queue.get(), timeout=KEEP_ALIVE_SECONDS)
            except TimeoutError:
                yield b": keep-alive\n\n"
                continue
            if frame is None:
                return
            yield frame

    # Proxy buffering turns a working stream into one that arrives all at once at the end.
    return StreamingResponse(
        frames(), media_type=SSE_MEDIA_TYPE, headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )
