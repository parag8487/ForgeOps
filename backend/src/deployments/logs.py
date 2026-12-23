# SPDX-License-Identifier: Apache-2.0
"""Live deployment logs over SSE. §2.2's `log` event type.

The agent already publishes `command.progress` on a per-command Redis channel; what was missing was a way
for a browser to reach one deployment's stream. `change_sets.command_id` (revision `0026`) supplies the
correlation, and this route subscribes to that channel and re-emits each frame as a `log` event.

An SSE stream is a VIEW, never a source of truth: the deployment's real state is its row, so a dropped
frame costs a smoother log and nothing else. That is why this route never writes anything.

The stream ENDS when the deployment settles, and says which way it settled. A stream that hung open after
a deployment finished would leave a spinner running over a completed rollout.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncGenerator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal, visible_project
from ..core.db import get_session
from ..core.errors import problem
from ..core.sse import SSE_MEDIA_TYPE, SSEEventType, format_event

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/deployments",
    tags=["deployments"],
    dependencies=[Depends(require_principal), Depends(visible_project)],
)

#: Must match `websocket.hub._PROGRESS_CHANNEL`. Duplicated rather than imported because `hub` is a
#: transport and a route importing it would invert the dependency; the two are held together by
#: `test_deployment_logs.py`, which asserts the strings are equal.
PROGRESS_CHANNEL = "forgeops:sse:command:{command_id}"

#: How often a silent deployment is asked whether it has ended, and how often a proxy is shown that the stream lives. A
#: deployment can be silent for minutes while an image pulls.
_LOOK_SECONDS = 2.0
_KEEP_ALIVE_SECONDS = 15.0

#: The whole stream's bound, longer than the agent's own limit for a deployment.
_MAX_STREAM_SECONDS = 60 * 60

#: A deployment in one of these has not ended.
_OPEN = frozenset({"planning", "pending_approval", "applying"})


async def _deployment_row(session: AsyncSession, project_id: uuid.UUID, deployment_id: uuid.UUID) -> Any:
    result = await session.execute(
        text(
            "SELECT d.id, d.status, d.change_set_id, coalesce(c.command_id, d.command_id) AS command_id "
            "FROM deployments d LEFT JOIN change_sets c ON c.id = d.change_set_id "
            "WHERE d.id = :id AND d.project_id = :project"
        ),
        {"id": deployment_id, "project": project_id},
    )
    return result.mappings().first()


@router.get(
    "/{deployment_id}/logs",
    response_class=StreamingResponse,
    responses={200: {"content": {SSE_MEDIA_TYPE: {}}}},
    summary="Live deployment output as SSE `log` events",
)
async def deployment_logs(
    project_id: uuid.UUID,
    deployment_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> StreamingResponse:
    """Stream one deployment's agent output.

    Refuses before opening a stream when the deployment has not been delivered: a stream that opened on a
    `pending_approval` deployment would show an empty log, and an operator would read that as "the
    deployment is doing nothing" rather than "a human has not approved it yet".
    """
    row = await _deployment_row(session, project_id, deployment_id)
    if row is None:
        raise problem(
            "deployment-absent",
            detail=f"no deployment {deployment_id} belongs to project {project_id}",
        )
    command_id = row["command_id"]
    if not command_id:
        raise problem(
            "deployment-invalid",
            detail=(
                f"deployment {deployment_id} is {row['status']} and has not been delivered to an agent, "
                "so it has no output yet. An empty stream would read as 'nothing is happening' rather "
                "than 'this is waiting'."
            ),
        )

    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        raise problem(
            "dependency-unavailable",
            detail="no Redis client is composed, so agent progress cannot be subscribed to",
        )

    sessionmaker = request.app.state.sessionmaker
    await session.commit()  # gives the request's connection back; the stream outlives this function

    async def status_now() -> str:
        """Read in a session of its own: this stream may stay open for most of an hour."""
        async with sessionmaker() as own:
            current = await _deployment_row(own, project_id, deployment_id)
        return str(current["status"]) if current else "unknown"

    async def stream() -> AsyncGenerator[bytes]:
        def frame(event: SSEEventType, data: Any) -> bytes:
            return format_event(event, data).encode()

        pubsub = redis.pubsub()
        await pubsub.subscribe(PROGRESS_CHANNEL.format(command_id=command_id))
        # First, so a client that connects in the middle knows where it joined.
        status = await status_now()
        yield frame(SSEEventType.STATUS, {"deployment_id": str(deployment_id), "status": status})
        loop = asyncio.get_running_loop()
        started = looked = shown = loop.time()
        try:
            while status in _OPEN and loop.time() - started < _MAX_STREAM_SECONDS:
                if await request.is_disconnected():
                    return
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=_LOOK_SECONDS)
                if message is not None:
                    raw = message.get("data")
                    try:
                        payload = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
                    except (TypeError, ValueError):
                        yield frame(SSEEventType.ERROR, {"detail": "an unreadable progress frame arrived"})
                        continue
                    yield frame(SSEEventType.LOG, payload.get("data", payload))
                    shown = loop.time()
                elif loop.time() - shown > _KEEP_ALIVE_SECONDS:
                    # A comment, because a keep-alive that looked like output would put blank lines in the log.
                    yield b": keep-alive\n\n"
                    shown = loop.time()
                if message is None or loop.time() - looked > _LOOK_SECONDS:
                    status, looked = await status_now(), loop.time()
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe()
                await pubsub.close()
        if status not in _OPEN:
            yield frame(SSEEventType.COMPLETE, {"deployment_id": str(deployment_id), "status": status})

    return StreamingResponse(
        stream(),
        media_type=SSE_MEDIA_TYPE,
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
