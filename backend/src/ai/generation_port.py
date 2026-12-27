# SPDX-License-Identifier: Apache-2.0
"""The `ArtifactModelPort` implementation: `ModelRouter` behind `src.core`'s seam (design §2.2.1).

`src/generation/` must not import `src.ai` — the ban is re-asserted by parsing in
`scripts/chokepoint_graph.py`, so it cannot be silenced with a lint ignore. This is the adapter on
the routing side of `core/model_port.py`: it holds the router, the tier and the model identifier,
and answers the one question a domain has.

It also owns the ONE translation between the two `served_from` vocabularies. `TieredSemanticCache`
reports `L1_exact`/`L2_semantic` and `ModelRouter` reports `endpoint`, while
`generation_runs.served_from` has a CHECK constraint over `l1`/`l2`/`provider`. Translating at the
persistence call site instead would put the mapping next to a string literal in an INSERT, which is
how a run ends with the database refusing `L1_exact` after everything else succeeded.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from typing import Any

from ..core.model_port import ModelCompletion, TokenSink
from ..secrets.redaction import RedactedPrompt
from .limits import ModelLimits
from .routing.endpoints import CompletionRequest
from .routing.router import ModelRouter, RoutingOutcome
from .routing.tiers import ModelTier, TierConfig

logger = logging.getLogger(__name__)

#: Routing's vocabulary on the left, the database's on the right.
_TO_SERVED_FROM: dict[str, str] = {
    "L1_exact": "l1",
    "L2_semantic": "l2",
    "endpoint": "provider",
}


class RoutedArtifactModel:
    """One tier of the six-tier cascade, presented as a single model a domain can call."""

    def __init__(
        self,
        *,
        router: ModelRouter,
        tier: ModelTier,
        model: str,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        pinned_endpoint_id: str | None = None,
        pinned_provider: str | None = None,
        think_briefly: bool = False,
    ) -> None:
        self._router = router
        self._think_briefly = think_briefly
        #: Set by whoever composes the application. It tells people about a limit that is reached.
        self.limits: ModelLimits | None = None
        #: Until when a model that could not answer is asked after the others: for whole tasks, and for questions.
        self._resting: dict[bool, dict[str, float]] = {True: {}, False: {}}
        self._tier = tier
        self._model = model
        self._pinned_endpoint_id = pinned_endpoint_id
        self._pinned_provider = pinned_provider
        # ZERO, not 0.1, and the previous comment is why: it already said "the same request twice
        # should produce the same answer". At 0.1 that is false. Sampling with a non-zero temperature
        # is still sampling — a user who submitted an identical prompt twice got a different NUMBER OF
        # FILES and different contents, which is exactly the promise the comment was making and the
        # value was breaking.
        #
        # Nothing is lost by removing it. Generated artifacts are judged by a DETERMINISTIC gate, so
        # sampling variety cannot produce a better outcome — only a different one, and a different one
        # costs a repair attempt when it fails. Greedy decoding also makes the L1 exact-match cache
        # actually useful: an identical prompt becomes a cache hit rather than a fresh run that happens
        # to disagree with the last.
        #
        # THIS DOES NOT MAKE GENERATION BIT-EXACT, and claiming so would be overselling it. Two things
        # still vary: the retrieval context is part of the prompt, so re-scanning a changed tree changes
        # the request and correctly misses the cache; and a provider may batch requests differently
        # between calls, which perturbs floating-point reduction order. What zero removes is the
        # variation this code chooses.
        self._temperature = temperature
        self._max_tokens = max_tokens

    @property
    def tier_name(self) -> str:
        # A pinned run records its PROVIDER in `generation_runs.tier`: it did not route through a tier.
        return self._pinned_provider or self._tier.value

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def pinned_endpoint_id(self) -> str | None:
        return self._pinned_endpoint_id

    def pinned_to(self, endpoint_id: str, *, think_briefly: bool = False) -> RoutedArtifactModel:
        """A port that calls `endpoint_id` and nothing else -- no cascade, no cache.

        Raises `KeyError` for an endpoint the tier configuration does not declare, so the route can answer
        422 before a run row exists.

        The cache is bypassed for pinned runs (see `complete`) because an operator who chose a provider is
        asking that provider; a hit would answer without calling it and the run could not prove the choice
        was honoured.

        GEMINI GETS ITS WHOLE OUTPUT BUDGET. Gemini 3.x reasons before answering and its reasoning tokens
        count against `maxOutputTokens`; at Ollama's 4096 a multi-file artifact set was cut off mid-file.
        """
        descriptor = self._router._tier_config.endpoints[endpoint_id]
        max_tokens = 65_536 if descriptor.protocol.value == "google_native" else self._max_tokens
        port = RoutedArtifactModel(
            router=self._router,
            tier=self._tier,
            model=descriptor.model,
            temperature=self._temperature,
            max_tokens=max_tokens,
            pinned_endpoint_id=endpoint_id,
            pinned_provider=descriptor.provider,
            think_briefly=think_briefly,
        )
        port.limits = self.limits
        return port

    def first_available(self, endpoint_ids: Sequence[str], *, for_a_question: bool = False) -> FirstAvailableModel:
        """These endpoints in order, the next asked only when the one before it could not answer.

        `for_a_question`: somebody looks at the screen until the first word appears. Measured on 27 December 2026 with a
        whole project in the prompt, a model that was free began after 4 seconds, and the overloaded ones not within 75.
        """
        ports = [self.pinned_to(endpoint_id, think_briefly=for_a_question) for endpoint_id in endpoint_ids]
        resting = self._resting[for_a_question]
        if not for_a_question:
            return FirstAvailableModel(ports, resting=resting)
        return FirstAvailableModel(
            ports, resting=resting, patience_seconds=4.0, stall_seconds=15.0, think_seconds=45.0, grace_seconds=3.0
        )

    def endpoint_choices(self, extra_endpoint_ids: list[str]) -> list[dict[str, Any]]:
        """What the Manual Generation page may offer: this tier's own chain, then each listed endpoint.

        An extra endpoint is reported with `available` from the registry -- an adapter exists AND its
        credential resolves -- and the reason when it is not, so the page can say "no Gemini key configured"
        rather than silently omitting the option. Unknown ids are skipped: they name nothing to offer.
        """
        config = self._router._tier_config
        registry = self._router._registry
        primary = self.primary_endpoint_descriptor
        choices: list[dict[str, Any]] = [
            {
                "endpoint_id": None,
                "provider": getattr(primary, "provider", "self_hosted"),
                "model": self._model,
                "protocol": getattr(getattr(primary, "protocol", None), "value", None),
                "available": True,
                "reason": None,
                "default": True,
            }
        ]
        for eid in extra_endpoint_ids:
            descriptor = config.endpoints.get(eid)
            if descriptor is None:
                continue
            availability = registry.get_availability(eid)
            choices.append(
                {
                    "endpoint_id": eid,
                    "provider": descriptor.provider,
                    "model": descriptor.model,
                    "protocol": descriptor.protocol.value,
                    "available": bool(availability and availability.available),
                    "reason": availability.reason if availability else "not registered",
                    "default": False,
                }
            )
        return choices

    @property
    def primary_endpoint_descriptor(self) -> Any:
        if self._pinned_endpoint_id is not None:
            return self._router._tier_config.endpoints.get(self._pinned_endpoint_id)
        chain = self._router._tier_config.tiers.get(self._tier)
        if chain is None:
            return None
        return self._router._tier_config.endpoints.get(chain.primary)

    async def ensure_ready(
        self,
        *,
        warmup_timeout_seconds: float = 360.0,
        heartbeat_callback: Any = None,
    ) -> None:
        """Warms up self-hosted / Ollama endpoints before streaming generation."""
        descriptor = self.primary_endpoint_descriptor
        if descriptor is None:
            return
        base_url = str(descriptor.base_url or "").lower()
        if "11434" in base_url or "ollama" in base_url or getattr(descriptor, "provider", "") == "ollama":
            from ..core.ollama_readiness import ensure_ollama_model_ready

            await ensure_ollama_model_ready(
                descriptor.base_url,
                self._model,
                warmup_timeout_seconds=warmup_timeout_seconds,
                heartbeat_callback=heartbeat_callback,
            )

    async def complete(
        self,
        *,
        prompt: RedactedPrompt,
        on_token: TokenSink | None = None,
        may_serve_from_cache: bool = True,
        store_in_cache: bool = True,
        json_output: bool = False,
        json_schema: dict[str, Any] | None = None,
        on_thought: TokenSink | None = None,
    ) -> ModelCompletion:
        """Route one completion, streaming to `on_token` when the endpoint supports it."""
        request = CompletionRequest(
            model=self._model,
            messages=[{"role": "user", "content": str(prompt)}],
            temperature=self._temperature,
            max_tokens=self._max_tokens,
            json_output=json_output,
            json_schema=json_schema,
            think_briefly=self._think_briefly,
        )
        try:
            result = await self._router.complete(
                tier=self._tier,
                request=request,
                prompt=prompt,
                on_token=on_token,
                may_serve_from_cache=may_serve_from_cache and self._pinned_endpoint_id is None,
                store_in_cache=store_in_cache,
                only_endpoint=self._pinned_endpoint_id,
                **({"on_thought": on_thought} if on_thought is not None else {}),
            )
        except Exception as exc:  # noqa: BLE001 - reported as a failed completion, not a crash
            # The router classifies per-endpoint failures into attempt records; an exception
            # escaping it is a fault in the call itself. Reported as `ok=False` because the caller
            # is a bounded retry loop with a template fallback behind it — raising here would turn
            # a degraded provider into a failed request.
            return ModelCompletion(
                ok=False,
                failure_reasons=(f"the model call raised {type(exc).__name__}: {str(exc)[:200]}",),
            )

        if result.outcome is not RoutingOutcome.OK or not result.content:
            reasons = tuple(
                f"endpoint {attempt.endpoint_id} -> {attempt.result}"
                + (f" ({attempt.reason})" if attempt.reason else "")
                for attempt in result.attempts
            )
            if self.limits is not None and any("quota_exceeded" in reason for reason in reasons):
                await self.limits.heard(reasons)
            return ModelCompletion(
                ok=False,
                failure_reasons=reasons or ("every endpoint in the tier chain was skipped or unavailable",),
            )

        if self.limits is not None and result.endpoint_id:
            await self.limits.answered(result.endpoint_id)
        return ModelCompletion(
            ok=True,
            # `provider` is the default rather than an error for an unrecognised routing value: a
            # completion that came back with content came from somewhere, and the safe reading is
            # the one that does NOT claim a cache served it.
            served_from=_TO_SERVED_FROM.get(result.served_from or "", "provider"),
            content=result.content,
            endpoint_id=result.endpoint_id,
            usage=result.usage,
            streamed=result.streamed,
            # `length` is the OpenAI spelling and `max_tokens` Gemini's.
            truncated=(result.finish_reason or "") in {"length", "max_tokens"},
        )

    async def remember(self, *, prompt: RedactedPrompt, content: str) -> None:
        """Cache an ACCEPTED answer.

        The params must match the ones `complete` used or the key differs and the entry is never found --
        which would fail silently as a permanent cache miss, so they are built by the same expression
        rather than restated.
        """
        await self._router.remember(
            model=self._model,
            prompt=prompt,
            params=self._cache_params(),
            content=content,
        )

    def _cache_params(self) -> dict[str, object]:
        """The cache-key params. ONE definition, used by both the lookup and the store."""
        return {"temperature": self._temperature, "max_tokens": self._max_tokens}


class FirstAvailableModel:
    """Several hosted models presented as one, for a request that did not pick a model.

    One that is silent for a while keeps its place in the provider's queue while the next one is asked as well: whoever
    begins first answers, and the others are stopped. One that begins and then falls silent, or that thinks on and on, goes
    on in the background. When it ends first after all, its answer counts, and when another one is quicker, one that was
    silent gets a moment more: it was asked first because it is the better one, and its work is paid for. A model that
    answered is asked first from then on. One that could not, or was silent until another one answered, is asked after the
    others for some minutes, also by the requests that follow. A model the user picked never goes through here.
    """

    def __init__(
        self,
        ports: Sequence[RoutedArtifactModel],
        *,
        patience_seconds: float = 40.0,
        stall_seconds: float = 60.0,
        think_seconds: float = 120.0,
        grace_seconds: float = 30.0,
        resting: dict[str, float] | None = None,
        rest_seconds: float = 300.0,
    ) -> None:
        if not ports:
            raise ValueError("at least one model is needed")
        self._resting = {} if resting is None else resting
        self._rest = rest_seconds
        now = time.monotonic()
        self._ports = sorted(ports, key=lambda port: self._resting.get(port.pinned_endpoint_id or "", 0.0) > now)
        #: How long a model may say nothing at all, not even a thought, before another one is asked as well.
        self._patience = patience_seconds
        #: How long one that writes its answer may pause.
        self._stall = stall_seconds
        #: How long one may think before it writes, aloud or in silence. A large task takes the better ones over a minute.
        self._think = think_seconds
        #: How much longer than a quicker one a better one may take that had begun before it.
        self._grace = grace_seconds

    @property
    def tier_name(self) -> str:
        return self._ports[0].tier_name

    @property
    def model_name(self) -> str:
        return self._ports[0].model_name

    @property
    def pinned_endpoint_id(self) -> str | None:
        return None

    def pinned_to(self, endpoint_id: str) -> RoutedArtifactModel:
        return self._ports[0].pinned_to(endpoint_id)

    def endpoint_choices(self, extra_endpoint_ids: list[str]) -> list[dict[str, Any]]:
        return self._ports[0].endpoint_choices(extra_endpoint_ids)

    def _let_rest(self, port: RoutedArtifactModel) -> None:
        self._resting[port.pinned_endpoint_id or ""] = time.monotonic() + self._rest

    async def complete(self, **request: Any) -> ModelCompletion:
        waiting, reasons = list(self._ports), []
        asked: dict[asyncio.Future[ModelCompletion], RoutedArtifactModel] = {}
        speaker: RoutedArtifactModel | None = None
        begun = asyncio.Event()
        clock = asyncio.get_running_loop().time
        last_word = began = clock()
        rank = {port: place for place, port in enumerate(self._ports)}
        has_begun: set[RoutedArtifactModel] = set()
        writing: set[RoutedArtifactModel] = set()
        musing: set[RoutedArtifactModel] = set()
        sinks = {name: request[name] for name in ("on_token", "on_thought") if request.get(name) is not None}
        # Without a sink there is nothing to hear, so only a whole answer counts, and that takes longer.
        patience = self._patience if sinks else self._patience * 2

        def heard_from(port: RoutedArtifactModel, name: str, sink: TokenSink) -> TokenSink:
            async def heard(text: str) -> None:
                nonlocal speaker, last_word, began
                if name == "on_token":
                    writing.add(port)
                elif port in musing:
                    return
                if speaker is None:
                    speaker, began = port, clock()
                    has_begun.add(port)
                    begun.set()
                if speaker is port:
                    last_word = clock()
                    await sink(text)

            return heard

        def ask_next() -> None:
            port = waiting.pop(0)
            own = {name: heard_from(port, name, sink) for name, sink in sinks.items()}
            asked[asyncio.ensure_future(port.complete(**{**request, **own}))] = port

        ask_next()
        try:
            while asked:
                sign = asyncio.ensure_future(begun.wait())
                listening = {*asked} if speaker is not None else {*asked, sign}
                limit, until = None, 0.0
                if waiting and speaker is None:
                    limit = patience
                elif waiting:
                    until = last_word + self._stall if speaker in writing else began + self._think
                    limit = max(until - clock(), 0.0)
                done, _ = await asyncio.wait(listening, timeout=limit, return_when=asyncio.FIRST_COMPLETED)
                sign.cancel()
                if speaker is not None and waiting and not done and clock() >= until:
                    if speaker not in writing and clock() - last_word < self._stall:
                        musing.add(speaker)
                        if (think := sinks.get("on_thought")) is not None:
                            await think(
                                "\n\n**This does not come to an end, so I am asking another model as well.**\n\n"
                            )
                    speaker = None
                    begun.clear()
                for call in [c for c, port in asked.items() if speaker not in (None, port) and port not in has_begun]:
                    call.cancel()
                    overtaken = asked.pop(call)
                    if speaker is not None and rank[overtaken] < rank[speaker]:
                        self._let_rest(overtaken)
                ended = [call for call in done if call in asked]
                for call in ended:
                    port, result = asked.pop(call), call.result()
                    if result.ok and result.content:
                        silent = has_begun - musing
                        better = {c for c, other in asked.items() if other in silent and rank[other] < rank[port]}
                        if better:
                            in_time, _ = await asyncio.wait(better, timeout=self._grace)
                            for one in sorted(in_time, key=lambda c: rank[asked[c]]):
                                if one.result().ok and one.result().content:
                                    port, result = asked[one], one.result()
                                    break
                        self._ports.remove(port)
                        self._ports.insert(0, port)
                        self._resting.pop(port.pinned_endpoint_id or "", None)
                        return result
                    self._let_rest(port)
                    reasons += result.failure_reasons
                    logger.info(
                        "%s did not answer: %s", port.pinned_endpoint_id, "; ".join(result.failure_reasons)[:300]
                    )
                    if port is speaker:
                        speaker = None
                        begun.clear()
                if speaker is None and waiting and (ended or not done):
                    ask_next()
            return ModelCompletion(ok=False, failure_reasons=tuple(reasons) or ("no model returned an answer",))
        finally:
            for call in asked:
                call.cancel()

    def put_last(self) -> None:
        """The model that answered last did not answer usefully, so another one is asked first the next time."""
        self._ports.append(self._ports.pop(0))

    async def remember(self, *, prompt: RedactedPrompt, content: str) -> None:
        await self._ports[0].remember(prompt=prompt, content=content)


def build_artifact_model(
    *,
    router: ModelRouter | None,
    tier_config: TierConfig | None,
    tier_name: str,
    max_tokens: int = 4096,
) -> RoutedArtifactModel | None:
    """Compose the port from what the lifespan already built, or `None` if it cannot.

    `None` rather than an exception, and that is a configuration statement: a deployment with no
    router runs generation's template path and records `served_from='template'`, which is a true
    row. Refusing to compose would turn a degraded configuration into an outage on a surface that
    still works.

    THE MODEL IDENTIFIER COMES FROM THE TIER'S PRIMARY ENDPOINT
    `CompletionRequest.model` is what goes in the provider's request body, so naming a model the
    endpoint does not serve produces 404 `model "..." not found` — a failure that reads like a
    routing fault. `/api/v1/ai/complete` passes the TIER NAME as the model, which works only for a
    provider that ignores the field.

    The known limit, stated: a cascade that falls through to a secondary serving something else
    would send that secondary the primary's model id. That is inherent in routing one identifier
    through a chain of heterogeneous endpoints, and it is why the self-hosted chain — where every
    entry is the same local server — is the configured default for generation.
    """
    if router is None or tier_config is None:
        return None
    try:
        tier = ModelTier(tier_name)
    except ValueError:
        # `Settings.generation_tier` is a `Literal` over the six tier names, so reaching here means
        # the configuration and the enum disagree — a code defect rather than an operator's.
        return None
    chain = tier_config.tiers.get(tier)
    if chain is None:
        return None
    descriptor = tier_config.endpoints.get(chain.primary)
    if descriptor is None or not descriptor.model.strip():
        return None
    return RoutedArtifactModel(router=router, tier=tier, model=descriptor.model, max_tokens=max_tokens)
