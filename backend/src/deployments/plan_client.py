# SPDX-License-Identifier: Apache-2.0
"""How the automatic worker uses the engineer: over the same endpoints the browser uses.

Automatic mode has no planning of its own. When the user planned the deployment on the page, the worker writes the files
of that plan. When they left everything to the engineer, the worker walks the same steps and takes the recommendations.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..core.sse import SSEEventType

#: Between two events of a stream. A keep-alive arrives every ten seconds, so silence this long is a dead connection.
_SILENCE_SECONDS = 300.0


class PlanStepError(RuntimeError):
    """A step of the plan failed. The message is the engineer's own, and is what the run reports."""


@dataclass(slots=True)
class WrittenFiles:
    run_id: uuid.UUID
    #: None when every file was already in the project exactly as written.
    change_set_id: uuid.UUID | None
    files: list[str] = field(default_factory=list)
    notes: list[dict[str, str]] = field(default_factory=list)


class PlanClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        pulse: Callable[[], Any] | None = None,
        say: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._client = client
        self._pulse = pulse
        self._say = say

    async def decide_everything(
        self, project_id: uuid.UUID, *, wish: str, endpoint_id: str | None = None, lessons: bool = True
    ) -> dict[str, Any]:
        """A whole plan made from the engineer's recommendations, for a run the user did not plan."""
        plan = await self._call(
            "POST",
            f"/projects/{project_id}/plans",
            {"mode": "automatic", "wish": wish, "endpoint_id": endpoint_id, "lessons": lessons},
        )
        path = f"/plans/{plan['id']}"
        await self._stream(f"{path}/consult")
        await self._call("PUT", f"{path}/answers", {"answers": {}, "decide_for_me": True})
        plan = (await self._stream(f"{path}/files"))["plan"]
        plan = await self._call(
            "PUT", f"{path}/files", {"files": [{"path": f["path"], "include": f["include"]} for f in plan["files"]]}
        )
        if any(f["include"] for f in plan["files"]):
            plan = (await self._stream(f"{path}/prompt"))["plan"]
        return plan

    async def scan(self, project_id: uuid.UUID) -> None:
        """Have the agent read the project again, where the project is. The same as the Scan button."""
        await self._call("POST", f"/projects/{project_id}/scan?timeout_seconds=900")

    async def read(self, plan_id: uuid.UUID | str) -> dict[str, Any]:
        return await self._call("GET", f"/plans/{plan_id}")

    async def write(self, plan_id: uuid.UUID | str, *, repair: bool = False) -> WrittenFiles:
        """Write the plan's files, or only the ones the newest diagnosis names."""
        done = await self._stream("/generation/runs", {"plan_id": str(plan_id), "repair": repair})
        change_set = done.get("change_set_id")
        return WrittenFiles(
            run_id=uuid.UUID(done["run_id"]),
            change_set_id=uuid.UUID(change_set) if change_set else None,
            files=list(done.get("files") or []),
            notes=list(done.get("notes") or []),
        )

    async def environment(self, project_id: uuid.UUID) -> str:
        """The project's first environment. A project that has none gets one, because a delivery is recorded in one. It
        does not ask for a confirmation: starting the run was the decision, and the user set up nothing stricter."""
        found = (await self._call("GET", f"/projects/{project_id}/environments"))["environments"]
        if not found:
            found = [
                await self._call(
                    "POST",
                    f"/projects/{project_id}/environments",
                    {"name": "development", "kind": "development", "requires_approval": False},
                )
            ]
        return str(found[0]["id"])

    async def deploy(self, project_id: uuid.UUID, *, environment_id: str, plan_id: str, step: int) -> dict[str, Any]:
        """Start one step of the plan, through the same endpoint as the deploy button."""
        return await self._call(
            "POST",
            f"/projects/{project_id}/deployments",
            {
                "environment_id": str(environment_id),
                "plan_id": str(plan_id),
                "step": step,
                "auto_approve": True,
                "health_timeout_seconds": 300,
            },
        )

    async def deployment(self, project_id: uuid.UUID, deployment_id: str) -> dict[str, Any]:
        await self._beat()
        return await self._call("GET", f"/projects/{project_id}/deployments/{deployment_id}")

    async def remove_leftovers(self, project_id: uuid.UUID, deployment_id: str, *, environment: str) -> dict[str, Any]:
        """Take down what a deployment had made that never worked."""
        return await self._call(
            "POST",
            f"/projects/{project_id}/deployments/{deployment_id}/take-down",
            {"confirm": environment, "leftover": True},
        )

    async def diagnose(
        self, project_id: uuid.UUID, *, run_id: uuid.UUID, deployment_id: str | None = None
    ) -> dict[str, Any]:
        """The newest diagnosis for a failure of `run_id`, and the plan it was added to.

        With a deployment, the agent's own report of it is read. That is the most exact account there is.
        """
        failure = {"autonomous_run_id": str(run_id)} | ({"deployment_id": str(deployment_id)} if deployment_id else {})
        plan = (await self._stream(f"/projects/{project_id}/fix", failure))["plan"]
        return {"plan": plan, "diagnosis": plan["history"][-1]}

    # ── transport ─────────────────────────────────────────────────────────────

    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        response = await self._client.request(method, f"/api/v1{path}", json=body)
        if response.status_code >= 400:
            raise PlanStepError(_detail(response.content, response.status_code))
        return dict(response.json())

    async def _stream(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """The payload of the stream's `complete` event. An `error` event, or no ending at all, is a failure."""
        async with self._client.stream(
            "POST",
            f"/api/v1{path}",
            json=body,
            headers={"Accept": "text/event-stream"},
            timeout=httpx.Timeout(_SILENCE_SECONDS, connect=10.0),
        ) as response:
            if response.status_code >= 400:
                raise PlanStepError(_detail(await response.aread(), response.status_code))
            buffer = ""
            async for chunk in response.aiter_text():
                await self._beat()
                buffer += chunk
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    if (event := _event(block)) is None:
                        continue
                    name, data = event
                    if name == SSEEventType.COMPLETE:
                        return data
                    if name == SSEEventType.ERROR:
                        raise PlanStepError(str(data.get("detail") or "the engineer could not finish this step"))
                    if (line := _line(name, data)) and self._say is not None:
                        await self._say(line)
        raise PlanStepError("the connection to the engineer ended before the step was finished")

    async def _beat(self) -> None:
        if self._pulse is None:
            return
        with contextlib.suppress(Exception):
            result = self._pulse()
            if inspect.isawaitable(result):
                await result


def _event(block: str) -> tuple[str, dict[str, Any]] | None:
    fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
    if "event" not in fields or "data" not in fields:
        return None
    try:
        return fields["event"], dict(json.loads(fields["data"]))
    except ValueError as error:
        raise PlanStepError("the engineer's answer could not be read") from error


def _line(name: str, data: dict[str, Any]) -> str | None:
    """What a run's log shows of an event: the steps, the headings of the thinking, and what the checks found."""
    if name == SSEEventType.PROGRESS:
        state = data.get("state")
        if state == "note":
            return str(data.get("text"))
        if state == "thinking":
            headings = re.findall(r"\*\*(.+?)\*\*", str(data.get("text") or ""))
            return f"Thinking: {'; '.join(headings)}" if headings else None
        if state == "writing":
            return f"Writing {', '.join(data.get('files') or [])} (attempt {data.get('attempt')} of {data.get('max_attempts')})"
        if state == "reviewing":
            return "A second engineer is reviewing the files"
        if state == "provider_busy_retrying":
            return str(
                data.get("said") or f"The AI provider is busy. Trying again in {data.get('wait_seconds')} seconds."
            )
    if name == SSEEventType.VALIDATION:
        found = [*(data.get("findings") or []), *(data.get("advice") or [])]
        return "The files passed every check" if not found else "To correct: " + "; ".join(str(f) for f in found)
    return None


def _detail(body: bytes, status: int) -> str:
    try:
        parsed = json.loads(body)
        return str(parsed.get("detail") or parsed.get("title") or f"HTTP {status}")
    except (ValueError, AttributeError):
        return f"HTTP {status}"
