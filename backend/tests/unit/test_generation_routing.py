# SPDX-License-Identifier: Apache-2.0
"""A run through the real router: which provider wrote the files, and what is recorded when none could.

The transport is `httpx.MockTransport`, a substitution at the wire. Everything above it is the production path: the
writing service, the model port, the router with its breakers, and the adapter that reads the provider's stream.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable

import httpx
import pytest
from src.ai.generation_port import build_artifact_model
from src.ai.routing.breaker import CircuitBreaker
from src.ai.routing.cache import TieredSemanticCache
from src.ai.routing.endpoints import EndpointRegistry
from src.ai.routing.keys import EnvKeyResolver
from src.ai.routing.router import ModelRouter
from src.ai.routing.tiers import EndpointDescriptor, EndpointProtocol, ModelTier, TierChain, TierConfig
from src.core.model_port import SERVED_FROM as PORT_SERVED_FROM
from src.core.plan_contract import PlannedFile
from src.core.project_dossier import ProjectFile, build_dossier
from src.core.sse import SSEEventType
from src.generation.models import SERVED_FROM
from src.generation.service import GenerationOutcome, GenerationService, WritingOrder

pytestmark = pytest.mark.asyncio

MODEL = "test-coder"
FILES = {"ops/limits.json": '{\n  "memory": "256m"\n}\n', "ops/ports.yaml": "web: 8000\n"}
#: What a provider sends back: the files as the writer is told to send them, and nothing canned about either.
GOOD_OUTPUT = "".join(f"<<<FILE {path}>>>\n{body}<<<END>>>\n" for path, body in FILES.items())
CLEAN_REVIEW = json.dumps({"findings": []})

ORDER = WritingOrder(
    brief="## Goal\nRun the checkout service.",
    files=tuple(PlannedFile(path=path, purpose="p") for path in FILES),
    dossier=build_dossier(name="checkout", files=[ProjectFile("main.py", 11, "h", "print('hi')")]),
)


class _Redis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> bytes | None:
        value = self.store.get(key)
        return value.encode("utf-8") if value is not None else None

    async def set(self, key: str, value: str | bytes, *, ex: int | None = None) -> bool:
        self.store[key] = value.decode("utf-8") if isinstance(value, bytes) else value
        return True

    async def hset(self, name: str, key: str, value: str | bytes) -> int:
        return 1

    async def hgetall(self, name: str) -> dict[str, str]:
        return {}


def _sse_for(text: str, *, chunk: int = 64) -> bytes:
    """Split `text` into provider frames, so the deltas the service sees come off a wire."""
    frames = [
        {"model": MODEL, "choices": [{"index": 0, "delta": {"content": text[i : i + chunk]}}]}
        for i in range(0, len(text), chunk)
    ]
    body = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
    return (body + "data: [DONE]\n\n").encode("utf-8")


def answering(files: str = GOOD_OUTPUT) -> Callable[[httpx.Request], httpx.Response]:
    """The files when files are asked for, and a clean review when they are reviewed."""

    def handler(request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)["messages"][0]["content"]
        return httpx.Response(200, content=_sse_for(files if "<<<FILE" in asked else CLEAN_REVIEW))

    return handler


def _service(handler: Callable[[httpx.Request], httpx.Response], redis: _Redis | None = None) -> GenerationService:
    descriptor = EndpointDescriptor(
        id="local",
        provider="self_hosted",
        model=MODEL,
        protocol=EndpointProtocol.OPENAI_COMPATIBLE,
        base_url="http://local.invalid/v1",
        key_ref=None,
    )
    config = TierConfig(tiers={ModelTier.SELF_HOSTED: TierChain(primary="local")}, endpoints={"local": descriptor})
    router = ModelRouter(
        tier_config=config,
        registry=EndpointRegistry.from_config(config, http=httpx.AsyncClient(transport=httpx.MockTransport(handler))),
        cache=TieredSemanticCache(redis=redis or _Redis()),
        breakers={"local": CircuitBreaker()},
        key_resolver=EnvKeyResolver(),
    )
    model = build_artifact_model(router=router, tier_config=config, tier_name=ModelTier.SELF_HOSTED.value)
    assert model is not None
    return GenerationService(model=model, sleep=_no_wait)


async def _no_wait(_seconds: float) -> None:
    return None


async def _run(service: GenerationService) -> tuple[GenerationOutcome, list[str], list[dict[str, object]]]:
    outcome = GenerationOutcome(run_id=uuid.uuid4())
    frames = [frame async for frame in service.write(ORDER, outcome=outcome)]
    events = [frame.split("\n", 1)[0].removeprefix("event: ") for frame in frames]
    return outcome, events, [json.loads(frame.split("\ndata: ", 1)[1].rstrip("\n")) for frame in frames]


class TestTheProviderWroteTheFiles:
    async def test_the_files_are_the_providers_bytes_and_the_row_says_so(self) -> None:
        outcome, events, _ = await _run(_service(answering()))
        assert {f.path: f.content for f in outcome.files} == FILES
        assert (outcome.served_from, outcome.endpoint_id, outcome.tier) == ("provider", "local", "self_hosted")
        assert set(events) <= {e.value for e in SSEEventType}
        assert outcome.attempts[0]["verdict"] == "passed" and outcome.attempts[0]["files"] == list(FILES)

    async def test_the_page_sees_each_file_as_it_is_written(self) -> None:
        _, events, payloads = await _run(_service(answering()))
        shown: dict[str, str] = {}
        for event, data in zip(events, payloads, strict=True):
            if event == SSEEventType.TOKEN.value:
                shown[str(data["path"])] = shown.get(str(data["path"]), "") + str(data["text"])
        assert shown == FILES

    async def test_the_same_run_twice_asks_the_provider_twice(self) -> None:
        """A file is written for the project as it is now. An answer from a cache was written for another one."""
        asked: list[httpx.Request] = []

        def counting(request: httpx.Request) -> httpx.Response:
            asked.append(request)
            return answering()(request)

        redis = _Redis()
        await _run(_service(counting, redis))
        once = len(asked)
        outcome, _, _ = await _run(_service(counting, redis))
        assert len(asked) == 2 * once and outcome.served_from == "provider"
        assert redis.store == {}


class TestNoProviderAnswered:
    async def test_the_run_fails_with_the_providers_reason_and_delivers_nothing(self) -> None:
        outcome, events, _ = await _run(_service(lambda _r: httpx.Response(401, json={"error": "bad key"})))
        assert outcome.status == "failed" and outcome.files == [] and outcome.drafts == {}
        assert outcome.served_from == "pending"
        assert outcome.failure_reason
        assert outcome.attempts[-1]["verdict"] == "no_answer" and outcome.attempts[-1]["seconds"] >= 0
        assert SSEEventType.TOKEN.value not in events

    async def test_an_answer_with_no_files_in_it_is_asked_for_again_and_then_reported(self) -> None:
        outcome, _, _ = await _run(_service(answering("Sure, I would add a Dockerfile.")))
        assert outcome.status == "failed" and outcome.files == []
        assert [a["verdict"] for a in outcome.attempts] == ["refused"] * 3
        assert "did not write this file" in (outcome.failure_reason or "")


@pytest.mark.parametrize("bad", [0, -1, 4, 10])
async def test_an_out_of_range_attempt_count_is_refused(bad: int) -> None:
    """The bound is a CHECK on `generation_runs.iterations_used` and Property Q-08. This is where it is refused."""
    with pytest.raises(ValueError, match="max_attempts"):
        GenerationService(model=None, max_attempts=bad)  # type: ignore[arg-type]


async def test_every_origin_a_port_can_report_can_be_stored() -> None:
    """The two lists are in different domains. A value the port reports and the database refuses would fail a good run."""
    assert set(PORT_SERVED_FROM) <= set(SERVED_FROM)
