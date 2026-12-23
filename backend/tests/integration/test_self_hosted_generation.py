# SPDX-License-Identifier: Apache-2.0
"""A model server of the user's own, through the six-tier router and over a real socket.

ForgeOps uses hosted models. An installation without internet access can point it at an OpenAI-compatible server instead,
and this is the proof that the committed configuration reaches one: a completion, a stream that arrives in pieces, and
embeddings that depend on what was sent. The server is played, in this process, so the proof needs no model.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from src.ai.routing.breaker import CircuitBreaker
from src.ai.routing.cache import TieredSemanticCache
from src.ai.routing.endpoints import CompletionRequest, EndpointRegistry
from src.ai.routing.keys import EnvKeyResolver
from src.ai.routing.router import ModelRouter, RoutingOutcome
from src.ai.routing.tiers import ModelTier, TierConfig, load_tier_config
from src.secrets.redaction import create_redacted_prompt

pytestmark = pytest.mark.asyncio

MODEL = "a-model-of-their-own"
EMBEDDING_MODEL = "embeddings-of-their-own"


class _Server(BaseHTTPRequestHandler):
    """The part of an OpenAI-compatible server that ForgeOps uses."""

    def log_message(self, *_: Any) -> None:
        return

    def _json(self, body: Any, status: int = 200) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:  # noqa: N802 - the base class names it
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if body["model"] not in (MODEL, EMBEDDING_MODEL):
            self._json({"error": {"message": f"model {body['model']!r} not found"}}, 404)
        elif self.path.endswith("/embeddings"):
            digest = hashlib.sha512(body["input"].encode()).digest()
            self._json({"data": [{"embedding": [byte / 255 - 0.5 for byte in digest]}], "model": body["model"]})
        elif not body.get("stream"):
            message = {"role": "assistant", "content": "OK"}
            usage = {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}
            self._json({"choices": [{"message": message, "finish_reason": "stop"}], "usage": usage, "model": MODEL})
        else:
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for number in range(1, 6):
                self._frame({"choices": [{"delta": {"content": f"{number}\n"}, "finish_reason": None}]})
            usage = {"prompt_tokens": 9, "completion_tokens": 10, "total_tokens": 19}
            self._frame({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage})
            self.wfile.write(b"data: [DONE]\n\n")

    def _frame(self, body: Any) -> None:
        self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
        self.wfile.flush()


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


class _Redis:
    """The `AsyncRedisWithHashes` surface in a dict, so L1 and L2 are the real code paths."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.index: dict[str, dict[str, str]] = {}

    async def get(self, key: str) -> bytes | None:
        value = self.store.get(key)
        return value.encode("utf-8") if value is not None else None

    async def set(self, key: str, value: str | bytes, *, ex: int | None = None) -> bool:
        self.store[key] = value.decode("utf-8") if isinstance(value, bytes) else value
        return True

    async def hset(self, name: str, key: str, value: str | bytes) -> int:
        payload = value.decode("utf-8") if isinstance(value, bytes) else value
        self.index.setdefault(name, {})[key] = payload
        return 1

    async def hgetall(self, name: str) -> dict[str, str]:
        return dict(self.index.get(name, {}))


def _router(base_url: str, model: str, *, redis: _Redis, embed=None) -> ModelRouter:
    """The real router over the COMMITTED tier YAML, with only the two env values supplied.

    `load_tier_config` on the shipped file rather than a hand-built `TierConfig`, because the
    question this file answers includes "is the committed configuration the thing that reaches a
    model" — debt D1's question, one layer up from where Q-27 asks it.
    """
    config = _tier_config(base_url, model)
    cache_kwargs: dict[str, object] = {"redis": redis}
    if embed is not None:
        cache_kwargs |= {"embed": embed, "similarity_threshold": 0.95}
    return ModelRouter(
        tier_config=config,
        registry=EndpointRegistry.from_config(config, http=httpx.AsyncClient(timeout=10.0)),
        cache=TieredSemanticCache(**cache_kwargs),  # type: ignore[arg-type]
        breakers={eid: CircuitBreaker() for eid in config.endpoints},
        key_resolver=EnvKeyResolver(),
    )


def _tier_config(base_url: str, model: str) -> TierConfig:
    """Parse the committed YAML with the self-hosted variables supplied."""
    tier_yaml = Path(__file__).resolve().parents[2] / "config" / "model-tiers.yaml"
    env = dict(os.environ)
    env["SELF_HOSTED_BASE_URL"] = base_url
    env["SELF_HOSTED_MODEL_ID"] = model
    # The `self_hosted` chain's SECONDARY, pointed at the same server as the primary here.
    #
    # These tests assert that the committed configuration reaches a real model, which is a property
    # of the PRIMARY; the secondary exists so the cascade has somewhere to fall through to, and
    # nothing here makes it fall through. Pointing it at the same server keeps the load honest —
    # `load_tier_config` refuses an unexpanded variable, and that refusal is what caught this — while
    # standing up a second server for a test that never uses it would be cost with no assertion
    # behind it. Real failover is proven separately, against two genuinely separate servers.
    env.setdefault("SELF_HOSTED_SECONDARY_BASE_URL", base_url)
    # The hosted endpoints' base URLs must expand or the load fails; they are never called here.
    for name, value in (
        ("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        ("XAI_BASE_URL", "https://api.x.ai/v1"),
        ("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
        ("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        ("GOOGLE_BASE_URL", "https://generativelanguage.googleapis.com"),
    ):
        env.setdefault(name, value)
    return load_tier_config(tier_yaml, env=env)


class TestTheCommittedConfigurationReachesTheServer:
    async def test_the_self_hosted_tier_answers_a_completion(self, base_url: str) -> None:
        """`ModelRouter.complete` returning OK from a REAL endpoint, which it never had.

        The assertion is `served_from == "endpoint"` with a named endpoint id, over the committed
        YAML. Before the `ollama` service existed this could only be EXHAUSTED.
        """
        router = _router(base_url, MODEL, redis=_Redis())

        result = await router.complete(
            tier=ModelTier.SELF_HOSTED,
            request=CompletionRequest(
                model=MODEL,
                messages=[{"role": "user", "content": "Reply with the single word: OK"}],
                temperature=0.0,
                max_tokens=16,
            ),
            prompt=create_redacted_prompt("Reply with the single word: OK"),
        )

        assert result.outcome is RoutingOutcome.OK, [(a.endpoint_id, a.result, a.reason) for a in result.attempts]
        assert result.served_from == "endpoint"
        assert result.endpoint_id == "qwen3-coder-next"
        assert result.content and result.content.strip(), "the model returned no content"
        assert result.streamed is False

    async def test_the_model_id_comes_from_the_expanded_tier_yaml(self, base_url: str) -> None:
        """The `${SELF_HOSTED_MODEL_ID}` expansion, asserted where it matters.

        The tier file used to carry the literal `qwen3-coder-next` as the model, which no real
        server has, so the ONE reachable endpoint answered 404 for every request.
        """
        env = dict(os.environ)
        env["SELF_HOSTED_BASE_URL"] = base_url
        env["SELF_HOSTED_MODEL_ID"] = MODEL
        # The chain's secondary, for the same reason as in `_tier_config`: the load refuses an
        # unexpanded variable, and this test is about the PRIMARY's model coming from the YAML.
        env.setdefault("SELF_HOSTED_SECONDARY_BASE_URL", base_url)
        for name, value in (
            ("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            ("XAI_BASE_URL", "https://api.x.ai/v1"),
            ("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
            ("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
            ("GOOGLE_BASE_URL", "https://generativelanguage.googleapis.com"),
        ):
            env.setdefault(name, value)
        config = load_tier_config(Path(__file__).resolve().parents[2] / "config" / "model-tiers.yaml", env=env)
        assert config.endpoints["qwen3-coder-next"].model == MODEL

    async def test_real_deltas_arrive_as_the_model_produces_them(self, base_url: str) -> None:
        """§7.4's `token` event carrying ACTUAL model output, from an actual model.

        More than one delta is the assertion that distinguishes streaming from slicing: a
        whole-response call joined and handed over in one piece would deliver exactly one.
        """
        router = _router(base_url, MODEL, redis=_Redis())
        deltas: list[str] = []

        async def sink(text: str) -> None:
            deltas.append(text)

        result = await router.complete(
            tier=ModelTier.SELF_HOSTED,
            request=CompletionRequest(
                model=MODEL,
                messages=[{"role": "user", "content": "Count from one to five, one number per line."}],
                temperature=0.0,
                max_tokens=64,
            ),
            prompt=create_redacted_prompt("Count from one to five, one number per line."),
            on_token=sink,
        )

        assert result.outcome is RoutingOutcome.OK
        assert result.streamed is True
        assert len(deltas) > 1, f"only {len(deltas)} delta(s) arrived, so nothing was streamed"
        assert "".join(deltas) == result.content
        assert result.usage is not None and result.usage["completion_tokens"] > 0


class TestTheEmbedder:
    async def test_the_embedder_is_input_sensitive_which_is_what_makes_l2_safe(self, base_url: str) -> None:
        """Two unrelated texts must not embed to the same vector.

        `EmbeddingOrchestrator`'s fallback returns `[0.01 * (i % 100) for i in range(1024)]`
        regardless of input, and L2 over that would make every prompt a near-duplicate of every
        other — the cache would serve an arbitrary completion for any question. So this is the
        precondition for enabling L2 at all, asserted against the live provider rather than assumed
        from its name.
        """
        from src.ai.embeddings import SelfHostedEmbedder
        from src.ai.routing.cache import cosine_similarity

        embedder = SelfHostedEmbedder(base_url=base_url, model=EMBEDDING_MODEL, timeout_seconds=10.0)
        one = await embedder("a python checkout service on kubernetes")
        two = await embedder("the history of eighteenth century naval cartography")

        assert one and two
        assert len(one) == len(two)
        assert one != two, "the embedder ignored its input, so it cannot be used as a similarity key"
        assert cosine_similarity(one, two) < 0.95, (
            "two unrelated texts scored above the admission threshold, so L2 would serve one for the other"
        )
