# SPDX-License-Identifier: Apache-2.0
"""Worker ASGI Application and Internal Client Provider.

Provides a thread-safe, concurrency-safe singleton FastAPI app instance for the ARQ
worker execution context. Manages application lifespan and internal request authorization
in process, without global dependency overrides or shared session conflicts.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
from fastapi import FastAPI

from ..auth.dependencies import PRINCIPAL_STATE_ATTR
from ..auth.principal import Principal

logger = logging.getLogger(__name__)

_worker_app: FastAPI | None = None
_worker_lifespan_cm: Any = None
_worker_lock = asyncio.Lock()

#: How long an app may take to finish after its answer has been read or abandoned.
_FINISH_SECONDS = 30.0


async def get_or_create_worker_app() -> FastAPI:
    """Lazily constructs and initializes the FastAPI application within the worker process.

    Enters the application lifespan exactly once so that state resources (such as
    governance chokepoint, model router, and semantic cache) are fully initialized.
    """
    global _worker_app, _worker_lifespan_cm

    if _worker_app is not None:
        return _worker_app

    async with _worker_lock:
        if _worker_app is not None:
            return _worker_app

        from src.main import create_app, lifespan

        app = create_app()
        cm = lifespan(app)
        await cm.__aenter__()
        _worker_lifespan_cm = cm
        _worker_app = app
        logger.info("Worker ASGI application initialized with active lifespan")
        return _worker_app


async def shutdown_worker_app() -> None:
    """Closes the worker ASGI application lifespan cleanly."""
    global _worker_app, _worker_lifespan_cm

    async with _worker_lock:
        if _worker_lifespan_cm is not None:
            try:
                await _worker_lifespan_cm.__aexit__(None, None, None)
            except Exception as exc:
                logger.warning("Error during worker application lifespan shutdown: %s", exc)
            _worker_lifespan_cm = None
        _worker_app = None


class _LiveBody(httpx.AsyncByteStream):
    def __init__(self, parts: asyncio.Queue[bytes | None], close: Callable[[], Awaitable[None]]) -> None:
        self._parts = parts
        self._close = close

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while (part := await self._parts.get()) is not None:
            yield part

    async def aclose(self) -> None:
        await self._close()


class LiveASGITransport(httpx.AsyncBaseTransport):
    """Calls an ASGI app in this process and hands over each part of its answer when it is sent.

    `httpx.ASGITransport` waits for the whole answer, so a run would show the engineer's thinking only once it is over.
    """

    def __init__(self, app: Any) -> None:
        self._app = app

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body: bytes | None = await request.aread()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": request.method,
            "headers": [(name.lower(), value) for name, value in request.headers.raw],
            "scheme": request.url.scheme,
            "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query,
            "server": (request.url.host, request.url.port),
            "client": ("127.0.0.1", 0),
            "root_path": "",
        }
        started: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        parts: asyncio.Queue[bytes | None] = asyncio.Queue()
        over = asyncio.Event()

        async def receive() -> dict[str, Any]:
            nonlocal body
            if body is not None:
                message, body = {"type": "http.request", "body": body, "more_body": False}, None
                return message
            await over.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                started.set_result(message)
            elif message["type"] == "http.response.body":
                if message.get("body"):
                    parts.put_nowait(message["body"])
                if not message.get("more_body"):
                    over.set()
                    parts.put_nowait(None)

        async def answer() -> None:
            try:
                await self._app(scope, receive, send)
            except Exception as error:  # noqa: BLE001 - a server that breaks ends the connection, it does not stop its caller
                logger.warning("%s %s failed: %s", request.method, request.url.path, error)
            finally:
                parts.put_nowait(None)
                if not started.done():
                    started.set_exception(httpx.RemoteProtocolError("the app gave no answer", request=request))

        call = asyncio.create_task(answer())

        async def finish() -> None:
            over.set()
            _, unfinished = await asyncio.wait({call}, timeout=_FINISH_SECONDS)
            if unfinished:
                call.cancel()

        try:
            first = await started
        except BaseException:
            call.cancel()
            with contextlib.suppress(BaseException):
                started.exception()
            raise
        return httpx.Response(first["status"], headers=first.get("headers", []), stream=_LiveBody(parts, finish))


def create_worker_asgi_client(
    app: FastAPI,
    principal: Principal,
    timeout_seconds: float = 300.0,
) -> httpx.AsyncClient:
    """Creates an httpx.AsyncClient that calls the app in process, with request-scoped principal injection.

    Injects the specified Principal directly into the ASGI scope state for each request,
    satisfying require_principal and TenantContextMiddleware without global dependency
    overrides or concurrency crosstalk.
    """

    async def auth_asgi_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            if "state" not in scope:
                scope["state"] = {}
            scope["state"][PRINCIPAL_STATE_ATTR] = principal
        await app(scope, receive, send)

    return httpx.AsyncClient(
        transport=LiveASGITransport(auth_asgi_app),
        base_url="http://testserver",
        timeout=httpx.Timeout(timeout_seconds, connect=10.0),
    )
