# SPDX-License-Identifier: Apache-2.0
"""The automatic worker walks the same steps as the page, and reports a failure in the engineer's own words."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from src.deployments.plan_client import PlanClient, PlanStepError

PROJECT, PLAN, RUN, CHANGES = (uuid.uuid4() for _ in range(4))


def _sse(*events: tuple[str, dict[str, Any]]) -> httpx.Response:
    body = ": keep-alive\n\n" + "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events)
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def _client(answer: Callable[[httpx.Request], httpx.Response], **options: Any) -> PlanClient:
    return PlanClient(httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://t"), **options)


async def test_an_unplanned_run_takes_every_recommendation_through_the_same_endpoints() -> None:
    calls: list[tuple[str, str, Any]] = []
    plan = {"id": str(PLAN), "files": [{"path": "Dockerfile", "include": True}]}

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path.removeprefix("/api/v1"), json.loads(request.content or b"null")))
        if request.method == "POST" and not request.url.path.endswith("/plans"):
            return _sse(("complete", {"plan": plan}))
        return httpx.Response(200, json=plan)

    assert (await _client(answer).decide_everything(PROJECT, wish="run it here"))["id"] == str(PLAN)
    assert [(m, p) for m, p, _ in calls] == [
        ("POST", f"/projects/{PROJECT}/plans"),
        ("POST", f"/plans/{PLAN}/consult"),
        ("PUT", f"/plans/{PLAN}/answers"),
        ("POST", f"/plans/{PLAN}/files"),
        ("PUT", f"/plans/{PLAN}/files"),
        ("POST", f"/plans/{PLAN}/prompt"),
    ]
    assert calls[0][2]["mode"] == "automatic" and calls[0][2]["wish"] == "run it here"
    assert calls[2][2]["decide_for_me"] is True


async def test_writing_reports_the_change_set_and_what_happened_on_the_way() -> None:
    said: list[str] = []
    beats: list[int] = []

    async def say(line: str) -> None:
        said.append(line)

    done = {"run_id": str(RUN), "change_set_id": str(CHANGES), "files": ["Dockerfile"], "notes": []}
    response = _sse(
        ("progress", {"state": "writing", "files": ["Dockerfile"], "attempt": 1, "max_attempts": 3}),
        ("progress", {"state": "thinking", "text": "**Reading the port**\n\nIt is 4100."}),
        ("token", {"text": "FROM"}),
        ("validation", {"findings": ["Dockerfile: no lockfile"], "advice": []}),
        ("complete", done),
    )
    written = await _client(lambda _r: response, say=say, pulse=lambda: beats.append(1)).write(PLAN)
    assert (written.run_id, written.change_set_id, written.files) == (RUN, CHANGES, ["Dockerfile"])
    assert said == [
        "Writing Dockerfile (attempt 1 of 3)",
        "Thinking: Reading the port",
        "To correct: Dockerfile: no lockfile",
    ]
    assert beats


@pytest.mark.parametrize(
    ("response", "said"),
    [
        (_sse(("error", {"detail": "The AI provider rejected its API key."})), "API key"),
        (_sse(("progress", {"state": "writing"})), "ended before"),
        (httpx.Response(409, json={"detail": "Pair an agent first"}), "Pair an agent first"),
    ],
)
async def test_a_step_that_fails_says_why(response: httpx.Response, said: str) -> None:
    with pytest.raises(PlanStepError, match=said):
        await _client(lambda _r: response).write(PLAN)


async def test_a_run_that_changed_nothing_has_no_change_set() -> None:
    written = await _client(lambda _r: _sse(("complete", {"run_id": str(RUN), "change_set_id": None}))).write(PLAN)
    assert written.change_set_id is None


async def test_a_diagnosis_comes_with_the_plan_it_belongs_to() -> None:
    plan = {"id": str(PLAN), "history": [{"cause": "old"}, {"cause": "new"}]}
    found = await _client(lambda _r: _sse(("complete", {"plan": plan}))).diagnose(PROJECT, run_id=RUN)
    assert found["diagnosis"]["cause"] == "new" and found["plan"]["id"] == str(PLAN)
