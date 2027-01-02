# SPDX-License-Identifier: Apache-2.0
"""What the engineer says when the computer is connected, and works for another project."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from src.engineer.abilities import projects

PROJECT, DEVICE = uuid.uuid4(), uuid.uuid4()


class Ctx:
    """As much of a job as this step looks at."""

    def __init__(self) -> None:
        self.kept: dict[str, Any] = {}
        self.words: dict[str, str] = {}
        self.session, self.user_id, self.tenant_id, self.project = None, uuid.uuid4(), None, PROJECT
        self.path, self.connected = f"/projects/{PROJECT}", False

    def word(self, key: str) -> str:
        return self.words.get(key, "")

    async def agent_connected(self) -> bool:
        return self.connected

    async def one(self, query: str, **_: Any) -> Any:
        if "FROM projects WHERE" in query:
            return SimpleNamespace(name="Shop", path="C:\\work\\shop")
        return SimpleNamespace(agent_version="0.3.0")


@pytest.fixture
def theirs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    found = {
        "device_id": DEVICE,
        "project_id": uuid.uuid4(),
        "project_name": "Portfolio",
        "platform": "windows",
        "busy": False,
    }

    async def look(*_: Any, **__: Any) -> dict[str, Any] | None:
        return found if found["device_id"] else None

    monkeypatch.setattr(projects, "computer_in_use", look)
    return found


async def test_it_asks_and_hands_it_over(theirs: dict[str, Any]) -> None:
    ctx: Any = Ctx()
    asked = await projects._connect_agent(ctx)
    assert asked.kind == "ask" and "works for Portfolio at the moment" in asked.say
    assert [label for _, label in asked.choices] == ["Yes, work for Shop", "Take another computer", "Stop"]

    ctx.words["computer"] = "switch"
    done = await projects._connect_agent(ctx)
    [call] = done.calls
    assert (call.method, call.path, call.body) == ("POST", f"/projects/{PROJECT}/computer", {"device_id": str(DEVICE)})
    theirs["device_id"] = None
    assert (await projects._connect_agent(ctx)).kind == "wait"
    ctx.connected = True
    assert (await projects._connect_agent(ctx)).kind == "done"


async def test_the_command_is_still_there_when_it_does_not_come_back(theirs: dict[str, Any]) -> None:
    ctx: Any = Ctx()
    ctx.words["computer"] = "switch"
    await projects._connect_agent(ctx)
    kinds = [(await projects._connect_agent(ctx)).kind for _ in range(projects._ROUNDS_TO_COME_BACK + 1)]
    assert kinds == ["wait"] * projects._ROUNDS_TO_COME_BACK + ["user"]


@pytest.mark.parametrize("change", [{"busy": True}, {"device_id": None}, None])
async def test_otherwise_it_gives_the_command(theirs: dict[str, Any], change: dict[str, Any] | None) -> None:
    ctx: Any = Ctx()
    if change is None:
        ctx.words["computer"] = "command"  # they want another computer
    else:
        theirs.update(change)
    now = await projects._connect_agent(ctx)
    assert now.kind == "user" and now.pair is not None
    assert now.pair["version"] == "0.3.0" and now.pair["folder"] == "C:\\work\\shop"
