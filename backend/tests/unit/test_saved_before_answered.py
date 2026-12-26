# SPDX-License-Identifier: Apache-2.0
"""Whoever is told that something was saved can read it at once.

Seen on GitHub: a plan was made, the page asked for its next step 14 milliseconds later, and was told "forbidden", which is what
the server says about something it cannot see. The answer had gone out before the plan was in the database.
"""

from __future__ import annotations

from typing import Annotated, Any

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from src.core.db import SaveBeforeAnswering, get_session

#: At the top, because FastAPI looks up the names of annotations here.
Db = Annotated[Any, Depends(get_session)]


class Session:
    """Writes down what happens to it."""

    def __init__(self, happened: list[str], fails: bool) -> None:
        self.happened, self.fails = happened, fails

    async def __aenter__(self) -> Session:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def commit(self) -> None:
        if self.fails:
            raise RuntimeError("the database is full")
        self.happened.append("saved")

    async def rollback(self) -> None:
        self.happened.append("undone")


async def _asked(path: str, *, fails: bool = False) -> tuple[int, list[str]]:
    happened: list[str] = []
    app = FastAPI()
    app.state.sessionmaker = lambda: Session(happened, fails)
    app.add_middleware(SaveBeforeAnswering)

    @app.post("/thing")
    async def make(_session: Db) -> dict[str, str]:
        return {"made": "yes"}

    @app.post("/refused")
    async def refuse(_session: Db) -> None:
        raise HTTPException(409)

    @app.post("/stream")
    async def stream(_session: Db) -> StreamingResponse:
        async def lines() -> Any:
            happened.append("still working")
            yield "data: x\n\n"

        return StreamingResponse(lines(), media_type="text/event-stream")

    async def watched(scope: Any, receive: Any, send: Any) -> None:
        async def seen(message: Any) -> None:
            if message["type"] == "http.response.start":
                happened.append(f"answered {message['status']}")
            await send(message)

        await app(scope, receive, seen)

    transport = httpx.ASGITransport(app=watched, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return (await client.post(path)).status_code, happened


async def test_it_is_saved_first_and_said_afterwards() -> None:
    status, happened = await _asked("/thing")
    assert status == 200 and happened[:2] == ["saved", "answered 200"]


async def test_nobody_is_told_that_something_was_saved_when_it_was_not() -> None:
    status, happened = await _asked("/thing", fails=True)
    assert status == 500 and "answered 200" not in happened and "saved" not in happened


@pytest.mark.parametrize("path", ["/refused"])
async def test_what_was_refused_is_undone_and_not_saved(path: str) -> None:
    status, happened = await _asked(path)
    assert status == 409 and "saved" not in happened and "undone" in happened


async def test_a_stream_keeps_its_transaction_while_it_works() -> None:
    """What it reads belongs to one organisation, and that is set for one transaction."""
    _, happened = await _asked("/stream")
    assert happened == ["answered 200", "still working", "saved"]
