# SPDX-License-Identifier: Apache-2.0
"""Structured answers, visible thinking and truncation, at the provider boundary.

Driven through `httpx.MockTransport`, so the adapter, the router and the port are all real and only the
network is substituted.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest
from src.ai.generation_port import RoutedArtifactModel
from src.ai.routing.endpoints import EndpointRegistry
from src.ai.routing.router import ModelRouter
from src.ai.routing.tiers import EndpointDescriptor, EndpointProtocol, ModelTier, TierChain, TierConfig
from src.core.model_port import plain_reason, wait_before_retry
from src.core.plan_contract import ConsultationAnswer
from src.secrets.redaction import create_redacted_prompt


class _NoCache:
    async def lookup(self, **_: object) -> None:
        return None

    async def store(self, **_: object) -> None:
        return None


class _Keys:
    def resolve(self, key_ref: str) -> object:
        class _Value:
            def get_secret_value(self) -> str:
                return "test-credential"

        return _Value()


def _port(
    handler: Callable[[httpx.Request], httpx.Response],
    protocol: EndpointProtocol,
    *,
    thinking: str | None = None,
    model: str = "model-x",
) -> RoutedArtifactModel:
    descriptor = EndpointDescriptor(
        id="under-test",
        provider="google" if protocol is EndpointProtocol.GOOGLE_NATIVE else "self_hosted",
        model=model,
        protocol=protocol,
        base_url="https://provider.test",
        key_ref="google" if protocol is EndpointProtocol.GOOGLE_NATIVE else None,
        thinking_level=thinking,
    )
    config = TierConfig(
        tiers={ModelTier.SELF_HOSTED: TierChain(primary="under-test")}, endpoints={"under-test": descriptor}
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    keys = _Keys()
    router = ModelRouter(
        tier_config=config,
        registry=EndpointRegistry.from_config(config, http=http, key_resolver=keys),
        cache=_NoCache(),  # type: ignore[arg-type]
        breakers={},
        key_resolver=keys,  # type: ignore[arg-type]
    )
    return RoutedArtifactModel(router=router, tier=ModelTier.SELF_HOSTED, model="model-x")


def _sse(*frames: dict[str, object]) -> httpx.Response:
    body = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def _gemini(*parts: dict[str, object], finish: str = "STOP") -> dict[str, object]:
    return {"candidates": [{"content": {"parts": list(parts)}, "finishReason": finish}]}


async def test_a_json_request_asks_gemini_for_json() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=_gemini({"text": '{"ok": true}'}))

    result = await _port(handler, EndpointProtocol.GOOGLE_NATIVE).complete(
        prompt=create_redacted_prompt("q"), json_output=True
    )

    assert result.content == '{"ok": true}'
    assert seen[0]["generationConfig"]["responseMimeType"] == "application/json"  # type: ignore[index]


SCHEMA = {
    "title": "Answer",
    "type": "object",
    "properties": {
        "title": {"type": "string", "title": "Title", "maxLength": 80, "default": ""},
        "parts": {"type": "array", "maxItems": 5, "items": {"$ref": "#/$defs/Part"}},
    },
    "required": ["title"],
    "$defs": {"Part": {"type": "object", "properties": {"kind": {"enum": ["a", "b"], "type": "string"}}}},
}


async def test_gemini_is_held_to_the_shape_and_not_bothered_with_what_it_ignores() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["generationConfig"])
        return httpx.Response(200, json=_gemini({"text": "{}"}))

    port = _port(handler, EndpointProtocol.GOOGLE_NATIVE)
    await port.complete(prompt=create_redacted_prompt("q"), json_output=True, json_schema=SCHEMA)
    assert seen[0]["responseJsonSchema"] == {
        "type": "object",
        # A field may be called "title". Only the keyword of that name goes.
        "properties": {"title": {"type": "string"}, "parts": {"type": "array", "items": {"$ref": "#/$defs/Part"}}},
        "required": ["title"],
        "$defs": {"Part": {"type": "object", "properties": {"kind": {"enum": ["a", "b"], "type": "string"}}}},
    }


@pytest.mark.parametrize("streamed", [False, True])
async def test_a_schema_gemini_finds_too_complex_is_left_away_and_not_sent_again(streamed: bool) -> None:
    seen: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        with_schema = "responseJsonSchema" in json.loads(request.content)["generationConfig"]
        seen.append(with_schema)
        if with_schema:
            return httpx.Response(400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "x"}})
        frame = _gemini({"text": "{}"})
        return _sse(frame) if streamed else httpx.Response(200, json=frame)

    async def ignore(_: str) -> None: ...

    options = {"on_token": ignore} if streamed else {}
    port = _port(handler, EndpointProtocol.GOOGLE_NATIVE)
    for asked, expected in (("q", [True, False]), ("another", [True, False, False])):
        result = await port.complete(
            prompt=create_redacted_prompt(asked), json_output=True, json_schema=SCHEMA, **options
        )
        assert result.ok and seen == expected


def test_no_topic_of_a_consultation_nests_more_than_gemini_can_hold() -> None:
    """Measured on 2026-12-23: with an object for `settled`, or a line number in the evidence, the schema was refused."""
    definitions = ConsultationAnswer.model_json_schema()["$defs"]
    assert definitions["TopicAnswer"]["properties"]["settled"]["type"] == "string"
    assert set(definitions["Evidence"]["properties"]) == {"path", "quote"}


@pytest.mark.parametrize("finish", ["", "OTHER", "RECITATION"])
async def test_an_answer_that_breaks_off_is_a_failure_and_not_a_short_answer(finish: str) -> None:
    async def ignore(_: str) -> None: ...

    result = await _port(
        lambda _: _sse(_gemini({"text": '{"understanding": {"summary": "This pro'}, finish=finish)),
        EndpointProtocol.GOOGLE_NATIVE,
    ).complete(prompt=create_redacted_prompt("q"), on_token=ignore)
    assert not result.ok and "broke off" in " ".join(result.failure_reasons)


async def test_an_error_in_the_middle_of_an_answer_is_told_with_its_reason() -> None:
    """The stream has begun with 200 by then, so the reason is only in it. It says whether waiting would help."""

    async def ignore(_: str) -> None: ...

    begun = _gemini({"text": "FROM no"}, finish="")
    busy = {"error": {"code": 503, "message": "The model is overloaded.", "status": "UNAVAILABLE"}}
    result = await _port(lambda _: _sse(begun, busy), EndpointProtocol.GOOGLE_NATIVE).complete(
        prompt=create_redacted_prompt("q"), on_token=ignore
    )
    assert not result.ok and "The model is overloaded." in " ".join(result.failure_reasons)


async def test_a_json_request_asks_an_openai_compatible_server_for_json() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})

    await _port(handler, EndpointProtocol.OPENAI_COMPATIBLE).complete(
        prompt=create_redacted_prompt("q"), json_output=True
    )

    assert seen[0]["response_format"] == {"type": "json_object"}


async def test_an_ordinary_request_is_unchanged() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=_gemini({"text": "hello"}))

    await _port(handler, EndpointProtocol.GOOGLE_NATIVE).complete(prompt=create_redacted_prompt("q"))

    config = seen[0]["generationConfig"]
    assert "responseMimeType" not in config and "thinkingConfig" not in config  # type: ignore[operator]


async def test_an_operator_decides_how_hard_a_model_thinks() -> None:
    """The preview of Gemini 3 thinks at its highest level unless told otherwise, and takes minutes for one file."""
    seen: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["generationConfig"]["thinkingConfig"])
        answer = _gemini({"text": "hello"})
        return _sse(answer) if "stream" in request.url.path else httpx.Response(200, json=answer)

    async def ignore(_: str) -> None: ...

    port = _port(handler, EndpointProtocol.GOOGLE_NATIVE, thinking="medium")
    await port.complete(prompt=create_redacted_prompt("q"))
    await port.complete(prompt=create_redacted_prompt("q"), on_token=ignore, on_thought=ignore)
    assert seen == [{"thinkingLevel": "medium"}, {"thinkingLevel": "medium", "includeThoughts": True}]


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gemini-3.8-flash", {"thinkingLevel": "low"}),
        ("gemini-3.5-flash-lite", None),
        ("gemini-2.5-flash", None),
    ],
)
async def test_nobody_waits_long_for_the_thoughts_about_a_question(model: str, expected: object) -> None:
    """The lite ones think even less by themselves, and Gemini 2.5 refuses a request with a thinking level."""
    seen: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["generationConfig"].get("thinkingConfig"))
        return httpx.Response(200, json=_gemini({"text": "hello"}))

    port = _port(handler, EndpointProtocol.GOOGLE_NATIVE, model=model)
    await port.first_available(["under-test"], for_a_question=True).complete(prompt=create_redacted_prompt("q"))
    await port.first_available(["under-test"]).complete(prompt=create_redacted_prompt("q"))
    assert seen == [expected, None]


async def test_what_a_question_learned_about_a_model_does_not_change_a_plan() -> None:
    port = _port(lambda _: httpx.Response(503, json={}), EndpointProtocol.GOOGLE_NATIVE)
    question = port.first_available(["under-test"], for_a_question=True)
    assert not (await question.complete(prompt=create_redacted_prompt("q"))).ok
    assert port._resting[True] and not port._resting[False]


async def test_thoughts_reach_their_own_sink_and_never_the_answer() -> None:
    """The reasoning is shown to the operator; it must not be spliced into a generated file."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["generationConfig"]["thinkingConfig"] == {"includeThoughts": True}
        return _sse(
            _gemini({"text": "Reading package.json", "thought": True}, finish=""),
            _gemini({"text": "FROM node"}),
        )

    tokens: list[str] = []
    thoughts: list[str] = []

    async def on_token(text: str) -> None:
        tokens.append(text)

    async def on_thought(text: str) -> None:
        thoughts.append(text)

    result = await _port(handler, EndpointProtocol.GOOGLE_NATIVE).complete(
        prompt=create_redacted_prompt("q"), on_token=on_token, on_thought=on_thought
    )

    assert thoughts == ["Reading package.json"]
    assert tokens == ["FROM node"]
    assert result.content == "FROM node"


@pytest.mark.parametrize(("finish", "truncated"), [("MAX_TOKENS", True), ("STOP", False)])
async def test_an_answer_cut_off_by_the_output_limit_says_so(finish: str, truncated: bool) -> None:
    """A half-written file parses as a whole one, so the caller has to be told it was cut off."""

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_gemini({"text": "partial"}, finish=finish))

    result = await _port(handler, EndpointProtocol.GOOGLE_NATIVE).complete(prompt=create_redacted_prompt("q"))

    assert result.truncated is truncated


@pytest.mark.parametrize(
    ("quota_id", "delay", "expected"),
    [
        ("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "27s", "rate_limited"),
        ("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "27s", "quota_exceeded"),
        ("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "3600s", "quota_exceeded"),
    ],
)
async def test_a_per_minute_limit_is_told_apart_from_a_spent_daily_quota(
    quota_id: str, delay: str, expected: str
) -> None:
    body = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "message": "You exceeded your current quota.",
            "details": [
                {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota_id}]},
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
            ],
        }
    }
    port = _port(lambda _request: httpx.Response(429, json=body), EndpointProtocol.GOOGLE_NATIVE)
    result = await port.pinned_to("under-test").complete(prompt=create_redacted_prompt("hi"))
    assert not result.ok
    assert expected in " ".join(result.failure_reasons)
    if expected == "rate_limited":
        assert wait_before_retry(result.failure_reasons, 1) == 29.0
    else:
        assert wait_before_retry(result.failure_reasons, 1) is None


async def test_a_spent_allowance_is_told_with_its_numbers() -> None:
    """What Google answers to a free key after twenty requests. "Quota exceeded" alone explains nothing to anybody."""
    violation = {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "20"}
    body = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "message": "You exceeded your current quota.",
            "details": [{"violations": [violation]}, {"retryDelay": "59871s"}],
        }
    }
    port = _port(lambda _request: httpx.Response(429, json=body), EndpointProtocol.GOOGLE_NATIVE)
    result = await port.complete(prompt=create_redacted_prompt("hi"))
    said = plain_reason("; ".join(result.failure_reasons))
    assert "20 requests a day for each model" in said and "in about 17 hours" in said and "billing" in said


def test_one_model_that_may_still_answer_is_worth_waiting_for() -> None:
    """Two spent allowances used to end everything although the third model had only broken off."""
    spent = "endpoint a -> error (quota_exceeded: HTTP 429 the daily limit of 20 requests is used up and returns in 17 hours)"
    busy = "endpoint c -> error (provider_unavailable: HTTP 503 high demand)"
    broke_off = "endpoint c -> malformed_response (the answer broke off (finishReason=absent))"
    assert wait_before_retry((spent, spent), 1) is None
    assert wait_before_retry((spent, spent, busy), 1) == 4.0
    assert wait_before_retry((spent, broke_off), 1) == 2.0
    said = plain_reason("; ".join((spent, busy)))
    assert said.startswith("The AI provider is overloaded right now.") and "20 requests a day" in said
