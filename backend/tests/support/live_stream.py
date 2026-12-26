# SPDX-License-Identifier: Apache-2.0
"""Reads a server-sent stream while it is still open. httpx's ASGI transport waits for the end of a response first."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit


class LiveStream:
    def __init__(self) -> None:
        self.status = 0
        self.frames: list[tuple[str, Any]] = []
        self.ended = asyncio.Event()
        self.left = asyncio.Event()
        self._changed = asyncio.Event()
        self._text = ""

    async def send(self, message: Any) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
        elif message["type"] == "http.response.body":
            self._text += message.get("body", b"").decode()
            *whole, self._text = self._text.split("\n\n")
            for block in whole:
                lines = [line.partition(": ") for line in block.splitlines() if not line.startswith(":")]
                data = "\n".join(value for name, _, value in lines if name == "data")
                if data:
                    event = next((value for name, _, value in lines if name == "event"), "message")
                    self.frames += [(event, json.loads(data))]
            self._changed.set()

    async def until(self, count: int, within: float = 10) -> list[tuple[str, Any]]:
        """Wait until `count` frames have arrived."""
        async with asyncio.timeout(within):
            while len(self.frames) < count:
                self._changed.clear()
                await self._changed.wait()
        return self.frames


@contextlib.asynccontextmanager
async def live(app: Any, path: str, *, send: Any = None) -> AsyncIterator[LiveStream]:
    """Open `path` the way a browser does, with `send` as what is posted to it, and leave it when the block ends."""
    stream, url, asked = LiveStream(), urlsplit(path), False
    posted = b"" if send is None else json.dumps(send).encode()

    async def receive() -> dict[str, Any]:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": posted, "more_body": False}
        await stream.left.wait()
        return {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET" if send is None else "POST",
        "scheme": "http",
        "path": url.path,
        "raw_path": url.path.encode(),
        "root_path": "",
        "query_string": url.query.encode(),
        "headers": [(b"host", b"test"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
        "state": {},
    }

    async def run() -> None:
        try:
            await app(scope, receive, stream.send)
        finally:
            stream.ended.set()

    task = asyncio.create_task(run())
    try:
        yield stream
    finally:
        stream.left.set()
        with contextlib.suppress(TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
