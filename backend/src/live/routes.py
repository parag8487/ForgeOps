# SPDX-License-Identifier: Apache-2.0
"""`GET /api/v1/live`: what changes in the caller's organisation, as it happens.

    status    {"state": "listening"}          once, when the first picture was taken
    progress  {"changes": [{"topic", "id", "project_id", "gone", "say"}]}

A change says that something is different and never what it is, so the page asks for it the usual way and with the usual
rights. `say` is a sentence for the user, made of facts by the server itself. No model is asked, so it is there in the
second in which it is true.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Mapping
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError

from ..auth.dependencies import require_principal
from ..auth.principal import Principal
from ..core.live_picture import Rows, compare, take
from ..core.sse import SSE_MEDIA_TYPE, SSEEventType, format_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["live"], dependencies=[Depends(require_principal)])

#: How often everything is looked at while somebody listens. Nothing is looked at while nobody does.
LOOK_SECONDS: Final = 1.0
#: How long the last picture is kept when the last page has gone. A page that is loaded again compares with it, so what
#: happened in between is told and not lost.
LINGER_SECONDS: Final = 10.0
KEEP_ALIVE_SECONDS: Final = 15.0
#: A stream ends after this long, and the page opens another one with the login it has then.
STREAM_SECONDS: Final = 600.0


class Watch:
    """One look a second for a whole organisation, however many pages are open."""

    def __init__(self, sessionmaker: Any) -> None:
        self._sessionmaker = sessionmaker
        self._listeners: dict[uuid.UUID | None, set[asyncio.Queue[bytes | None]]] = {}
        self._tasks: dict[uuid.UUID | None, asyncio.Task[None]] = {}

    def listen(self, tenant_id: uuid.UUID | None) -> asyncio.Queue[bytes | None]:
        queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=200)
        self._listeners.setdefault(tenant_id, set()).add(queue)
        if (task := self._tasks.get(tenant_id)) is None or task.done():
            self._tasks[tenant_id] = asyncio.create_task(self._look(tenant_id), name="live-watch")
        else:  # the others have their first picture already, and this one compares with the same
            queue.put_nowait(format_event(SSEEventType.STATUS, {"state": "listening"}).encode())
        return queue

    def leave(self, tenant_id: uuid.UUID | None, queue: asyncio.Queue[bytes | None]) -> None:
        self._listeners.get(tenant_id, set()).discard(queue)

    async def close(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        for queues in self._listeners.values():
            for queue in queues:
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(None)

    def _tell(self, tenant_id: uuid.UUID | None, event: SSEEventType, data: Mapping[str, Any]) -> None:
        frame = format_event(event, data).encode()
        for queue in list(self._listeners.get(tenant_id, ())):
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                # Nobody reads there any more, or far too slowly. That page starts anew and asks for everything.
                self.leave(tenant_id, queue)
                queue.get_nowait()
                queue.put_nowait(None)

    async def _look(self, tenant_id: uuid.UUID | None) -> None:
        before: dict[str, Rows] | None = None
        heard = time.monotonic()
        while self._listeners.get(tenant_id) or time.monotonic() - heard < LINGER_SECONDS:
            began = time.monotonic()
            if not self._listeners.get(tenant_id):
                await asyncio.sleep(0.05)
                continue
            heard = began
            try:
                async with self._sessionmaker() as session:
                    now = await take(session, tenant_id=tenant_id)
            except (SQLAlchemyError, OSError) as error:
                logger.warning("live: the database could not be looked at: %s", type(error).__name__)
                await asyncio.sleep(5)
                continue
            if before is None:
                self._tell(tenant_id, SSEEventType.STATUS, {"state": "listening"})
            elif changes := compare(before, now):
                self._tell(tenant_id, SSEEventType.PROGRESS, {"changes": [one.as_json() for one in changes]})
            before = now
            # A database that needs long for it is not asked more often than it can bear.
            await asyncio.sleep(max(LOOK_SECONDS, 4 * (time.monotonic() - began)))


@router.get("/live", summary="What changes, as it happens", response_class=StreamingResponse)
async def live(request: Request, principal: Annotated[Principal, Depends(require_principal)]) -> StreamingResponse:
    watch: Watch = request.app.state.live_watch
    tenant = principal.tenant_id

    async def frames() -> AsyncGenerator[bytes]:
        queue = watch.listen(tenant)
        ends = time.monotonic() + STREAM_SECONDS
        try:
            while (left := ends - time.monotonic()) > 0:
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=min(KEEP_ALIVE_SECONDS, left))
                except TimeoutError:
                    yield b": keep-alive\n\n"
                    continue
                if frame is None:
                    return
                yield frame
        finally:
            watch.leave(tenant, queue)

    return StreamingResponse(
        frames(), media_type=SSE_MEDIA_TYPE, headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )
