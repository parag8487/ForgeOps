# SPDX-License-Identifier: Apache-2.0
"""The automatic worker's own connection to the API: every part of an answer arrives when it is sent."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from src.auth.dependencies import PRINCIPAL_STATE_ATTR
from src.auth.models import UserRole
from src.auth.principal import Principal
from src.deployments import worker_app
from src.deployments.worker_app import create_worker_asgi_client

pytestmark = pytest.mark.asyncio

OWNER = Principal.for_user(
    user_id=uuid.uuid4(), subject="user:owner", email="owner@example.com", role=UserRole.DEVELOPER, tenant_id=None
)


async def test_a_stream_is_read_while_the_app_is_still_writing_it() -> None:
    app, more = FastAPI(), asyncio.Event()

    @app.post("/work")
    async def work() -> StreamingResponse:
        async def lines() -> Any:
            yield "one"
            await more.wait()
            yield "two"

        return StreamingResponse(lines())

    async with create_worker_asgi_client(app, OWNER) as client, asyncio.timeout(5):
        async with client.stream("POST", "/work") as response:
            parts = response.aiter_text()
            assert await anext(parts) == "one"
            more.set()
            assert await anext(parts) == "two"


async def test_leaving_a_stream_early_ends_it_in_the_app() -> None:
    app, ended = FastAPI(), asyncio.Event()

    @app.get("/endless")
    async def endless() -> StreamingResponse:
        async def lines() -> Any:
            try:
                while True:
                    yield "tick"
                    await asyncio.sleep(0.01)
            finally:
                ended.set()

        return StreamingResponse(lines())

    async with create_worker_asgi_client(app, OWNER) as client, asyncio.timeout(5):
        async with client.stream("GET", "/endless") as response:
            assert await anext(response.aiter_text()) == "tick"
        assert ended.is_set()


async def test_an_ordinary_call_carries_its_body_and_the_runs_owner() -> None:
    app = FastAPI()

    @app.put("/echo", status_code=202)
    async def echo(request: Request) -> dict[str, Any]:
        owner = getattr(request.state, PRINCIPAL_STATE_ATTR)
        return {"got": await request.json(), "query": request.query_params["q"], "as": owner.subject}

    async with create_worker_asgi_client(app, OWNER) as client:
        response = await client.put("/echo", params={"q": "a b"}, json={"x": [1, "é"]})

    assert response.status_code == 202
    assert response.json() == {"got": {"x": [1, "é"]}, "query": "a b", "as": "user:owner"}


async def test_an_app_that_breaks_answers_like_a_server_and_never_hangs() -> None:
    app = FastAPI()

    @app.get("/broken")
    async def broken() -> None:
        raise RuntimeError("the database is gone")

    @app.get("/half")
    async def half() -> StreamingResponse:
        async def lines() -> Any:
            yield "first"
            raise RuntimeError("the model is gone")

        return StreamingResponse(lines())

    async def silent(scope: Any, receive: Any, send: Any) -> None:
        return None

    async with create_worker_asgi_client(app, OWNER) as client, asyncio.timeout(5):
        assert (await client.get("/broken")).status_code == 500
        assert (await client.get("/half")).text == "first"
    async with create_worker_asgi_client(silent, OWNER) as client, asyncio.timeout(5):  # type: ignore[arg-type]
        with pytest.raises(httpx.TransportError, match="no answer"):
            await client.get("/")


async def test_the_worker_can_build_the_app_it_works_with(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every other test hands a run its app, so nobody noticed that the worker could not build one: no automatic
    deployment ever got past its first second outside the tests."""
    entered: list[Any] = []

    @contextlib.asynccontextmanager
    async def started(app: Any) -> AsyncIterator[None]:
        entered.append(app)
        yield

    monkeypatch.setattr("src.main.lifespan", started)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://nobody@localhost/none")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:1/0")
    try:
        app = await worker_app.get_or_create_worker_app()
        assert entered == [app]
        assert await worker_app.get_or_create_worker_app() is app, "one app for the life of the worker"
    finally:
        await worker_app.shutdown_worker_app()
