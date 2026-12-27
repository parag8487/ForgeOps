# SPDX-License-Identifier: Apache-2.0
"""The port a domain uses to reach a model, so no domain has to import `src.ai` (design §2.2.1).

WHY THIS MODULE EXISTS
----------------------
`src/generation/` has to reach `ModelRouter` — §1.5's whole pipeline is six-tier routing — and it
must not import `src.ai`. The cross-domain ban is not decorative: `scripts/chokepoint_graph.py`
re-asserts it by PARSING the tree, precisely because a per-file `["TID251"]` in `pyproject.toml`
suppresses the whole rule and would also unban §2.2.1's private surface (finding 55). So the
first version of the generation wiring imported `ai.routing.router` directly and the parse check
failed it, correctly.

`src/core` is what every domain may depend on, so the SEAM lives here: a Protocol describing what
generation needs from a model, and a result type carrying what it gets back. `src/ai` implements
it (`ai/generation_port.py`), `main.py` composes it, and `src/generation` names only this module.
That is the arrangement that keeps the monolith extractable (§5.2) — generation could be lifted
out with this file and no knowledge of how routing works.

WHY THE PORT SPEAKS `provider`/`l1`/`l2` AND NOT `endpoint`/`L1_exact`/`L2_semantic`
-----------------------------------------------------------------------------------
`TieredSemanticCache` reports `L1_exact` and `ModelRouter` reports `endpoint`; `generation_runs`
carries a CHECK constraint over `l1`, `l2` and `provider`. Two vocabularies, and the translation
has to happen exactly once or a run ends with the database refusing `L1_exact` after everything
else succeeded. It happens in the adapter, and `SERVED_FROM` below is the port's declared output
so the two ends have one written contract rather than a convention.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..secrets.redaction import RedactedPrompt

#: Called once per content delta as a completion arrives.
#:
#: A callback rather than an async iterator because a streaming call has two results — the deltas
#: and the assembled response with its usage counts. See `ai/routing/endpoints.py::TokenSink`, which
#: this mirrors; the duplication is deliberate, because the point of the port is that a domain need
#: not name anything in `src.ai`.
TokenSink = Callable[[str], Awaitable[None]]

#: Every value `ModelCompletion.served_from` may carry.
#:
#: A SUBSET of `generation.models.SERVED_FROM`, which also has `template` (no model involved) and
#: `pending` (no outcome yet) — neither of which a model port can produce. Asserted in
#: `tests/unit/test_generation_routing.py`, so a value added here without a migration fails a test
#: rather than a database write at the end of a run.
SERVED_FROM: tuple[str, ...] = ("provider", "l1", "l2")


@dataclass(frozen=True, slots=True)
class ModelCompletion:
    """What one trip through the port produced.

    `ok=False` carries `failure_reasons` rather than raising, because the caller is a bounded
    retry loop that has to put the reason into the next prompt (§11.5). An exception would make
    "the provider is down" and "the provider answered something unusable" the same event, and the
    second is repairable.
    """

    ok: bool
    #: One of `SERVED_FROM`. Meaningless when `ok` is False.
    served_from: str = ""
    content: str | None = None
    #: Which endpoint answered, for `generation_runs.endpoint_id`. `None` on a cache hit, because
    #: no endpoint was called.
    endpoint_id: str | None = None
    #: Provider-reported token counts, or `None` when nothing was called — a cache hit cost no
    #: tokens, and reporting the original call's usage against it would inflate NFR-04's evidence
    #: every time the cache did its job.
    usage: dict[str, int] | None = None
    #: True when the content reached the sink as it was produced rather than in one piece.
    streamed: bool = False
    #: True when the provider stopped at its output limit. The content is then a PREFIX of an answer, and a
    #: prefix of a file reads exactly like a file.
    truncated: bool = False
    #: Why it failed, in the words the caller can quote back to the model.
    failure_reasons: tuple[str, ...] = field(default_factory=tuple)


#: Failures that will be exactly the same a minute from now: a wrong key, a missing model, a spent daily quota.
_LASTING_FAILURES: tuple[str, ...] = (
    "invalid_credential",
    "model_unavailable",
    "quota_exceeded",
    "bad_request",
    "unknown_endpoint",
)
#: Failures that usually pass on their own.
_PASSING_FAILURES: tuple[str, ...] = ("provider_unavailable", "network_error", "timeout", "timed out")
_RETRY_AFTER = re.compile(r"retry after (\d+)s")


def wait_before_retry(reasons: Sequence[str], turn: int) -> float | None:
    """Seconds to wait before the same call may succeed, or None when repeating it cannot help.

    Each reason is one model's. As long as one of them may still answer, the ones that cannot do not matter.
    """
    hopeful = [reason for reason in reasons if not any(category in reason for category in _LASTING_FAILURES)]
    if reasons and not hopeful:
        return None
    joined = " ".join(hopeful)
    if "rate_limited" in joined:
        stated = _RETRY_AFTER.search(joined)
        return min(float(stated.group(1)) + 1 if stated else 20.0 * turn, 65.0)
    if any(category in joined.lower() for category in _PASSING_FAILURES):
        return min(4.0 * 2 ** (turn - 1), 32.0)
    # Something unrecognised: worth one more try, not a minute of them.
    return 2.0 if turn == 1 else None


#: How a failure begins when the model did answer, but never with what was asked for.
UNUSABLE = "no usable JSON answer"
#: The first one found is told, so what passes on its own stands before what does not.
_REMEDIES = (
    (
        UNUSABLE,
        "The AI model answered several times, and none of the answers could be used. Try again. If it happens again, choose another model.",
    ),
    ("invalid_credential", "The AI provider rejected its API key. Replace the key on the Models page and try again."),
    (
        "no credential is configured",
        "No API key is saved for this AI provider. Add one on the Models page, or choose another model.",
    ),
    (
        "provider_unavailable",
        "The AI provider is overloaded right now. Try again in a minute, or choose another model.",
    ),
    ("rate_limited", "The AI provider is limiting how often it can be called. Wait a minute and try again."),
    (
        "quota_exceeded",
        "The limit of your AI key is reached. Wait until it resets, use another key on the Models page, or choose another model.",
    ),
    ("model_unavailable", "The AI provider does not offer this model. Choose another model."),
)


_ALLOWANCE = re.compile(r"daily limit of (\d+) requests.*?returns in (\d+) hours", re.S)


@dataclass(frozen=True, slots=True)
class SpentLimit:
    """One model that has used up what its key allows. The numbers are None when the provider does not name them."""

    model: str
    requests: int | None = None
    hours: int | None = None


def spent_limits(reasons: Sequence[str]) -> list[SpentLimit]:
    found: dict[str, SpentLimit] = {}
    for reason in re.split(r"(?=endpoint \S+ -> )", "; ".join(reasons)):
        named = re.match(r"endpoint (\S+) -> ", reason)
        if named is None or "quota_exceeded" not in reason:
            continue
        numbers = _ALLOWANCE.search(reason)
        limit = SpentLimit(named[1], *(int(n) for n in numbers.groups())) if numbers else SpentLimit(named[1])
        found[named[1]] = limit
    return list(found.values())


def limit_in_words(spent: Sequence[SpentLimit]) -> str:
    """The AI key's limit, said so that nobody takes it for a slow provider. Empty when none is reached."""
    if not spent:
        return ""
    names = [one.model for one in spent]
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    known = next((one for one in spent if one.requests and one.hours), None)
    numbers = (
        f" ({known.requests} requests a day for each model with a free key, back in about {known.hours} hours)"
        if known
        else ""
    )
    return f"The limit of your AI key is reached for {listed}{numbers}."


def waiting_in_words(seconds: float, reasons: str) -> str:
    """Why it waits: a limit of the key, or a provider that is really busy."""
    spent = limit_in_words(spent_limits([reasons]))
    again = f"Trying again in {seconds:.0f} seconds."
    if "rate_limited" in reasons:
        return f"{spent} The key's limit for one minute is reached{' for the others' if spent else ''}. {again}".strip()
    return f"{spent} The other models are busy. {again}" if spent else f"The AI provider is busy. {again}"


def plain_reason(failure: str | None) -> str:
    """A provider failure in words that name the remedy.

    Several models may have been asked, each with a reason of its own. The one that passes is the one worth telling, and
    a spent allowance is told with its numbers, because nothing else explains why tomorrow is different.
    """
    text = failure or "The AI model returned nothing."
    said = next((remedy for category, remedy in _REMEDIES if category in text), None)
    if allowance := _ALLOWANCE.search(text):
        limit, hours = allowance.groups()
        spent = (
            f"The limit of your AI key is reached. Google allows {limit} requests a day for each model with a free key, and today's are used up. They return "
            f"in about {hours} hours. With billing switched on for the key there is no such limit."
        )
        said = spent if said is None or "limit of your AI key" in said else f"{said} {spent}"
    return said or text


@runtime_checkable
class ArtifactModelPort(Protocol):
    """A configured model a domain can ask for one completion.

    Deliberately narrow. It does NOT expose a tier chain, a breaker, a cache or an endpoint
    registry: those are routing concerns, and a domain that could name them would be coupled to
    how routing works rather than to the fact that it happens. `tier_name` is present only because
    `generation_runs.tier` records it and an SSE `progress` frame reports it.
    """

    @property
    def tier_name(self) -> str: ...

    @property
    def pinned_endpoint_id(self) -> str | None:
        """The one endpoint this port may call, or None when it routes through its tier's chain.

        Exposed because a domain must behave differently for an operator's explicit choice: a pinned run
        that fails is reported as failed with the provider's reason, never papered over with a template or
        another provider's answer.
        """
        ...

    def pinned_to(self, endpoint_id: str) -> ArtifactModelPort:
        """A port that calls `endpoint_id` only. Raises `KeyError` for an undeclared endpoint."""
        ...

    def endpoint_choices(self, extra_endpoint_ids: list[str]) -> list[dict[str, Any]]:
        """The default chain plus each listed endpoint, with whether it can be called and why not."""
        ...

    async def complete(
        self,
        *,
        prompt: RedactedPrompt,
        on_token: TokenSink | None = None,
        # The caller declaring whether a cached answer is acceptable FOR THIS CALL. A domain that
        # retries its own work must say so: otherwise the second call is served the entry the first
        # one wrote, and the run records a provenance no cache held when it began. This is the one
        # routing fact a domain legitimately knows and the router cannot see -- two attempts of one
        # run and two separate runs are indistinguishable from inside the router -- which is why it
        # is on this otherwise deliberately narrow port.
        may_serve_from_cache: bool = True,
        # Whether this answer is fit to keep. A caller whose output faces a validation gate AFTER
        # this returns does not know yet, and must pass False -- otherwise a rejected artifact is
        # cached and every later run with the same prompt is served the known-bad one, failing the
        # gate again and burning its whole attempt budget. Such a caller calls `remember` on the
        # content it accepted.
        store_in_cache: bool = True,
        # Ask for a JSON document instead of prose. The adapter knows how its provider spells that.
        json_output: bool = False,
        # The document's JSON Schema, for a provider that can be held to one.
        json_schema: dict[str, Any] | None = None,
        # Receives the model's reasoning summary as it is produced, where the provider offers one. Separate
        # from `on_token` because reasoning is shown to a person and must never reach an artifact parser.
        on_thought: TokenSink | None = None,
    ) -> ModelCompletion: ...

    async def remember(self, *, prompt: RedactedPrompt, content: str) -> None:
        """Keep `content` as the cached answer for `prompt`.

        Separated from `complete` so that WHAT WAS PRODUCED and WHAT WAS ACCEPTED can differ, which for
        any caller with a validation gate they always do. This does not widen the port towards routing:
        it still names no tier, breaker or endpoint, and a caller cannot ask which cache tier was
        written or read one back.
        """
        ...
