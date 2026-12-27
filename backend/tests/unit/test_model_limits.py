# SPDX-License-Identifier: Apache-2.0
"""When the limit of an AI key is reached, that is said, and not that a provider is busy."""

from __future__ import annotations

from typing import Any

import pytest
from src.ai.limits import ModelLimits
from src.core.model_port import SpentLimit, plain_reason, spent_limits, waiting_in_words

SPENT = "endpoint gemini-3.8-flash -> error (quota_exceeded: the daily limit of 20 requests is used up and returns in 9 hours)"
ALSO = SPENT.replace("3.8", "3.6")
BUSY = "endpoint gemini-2.5-flash -> error (provider_unavailable: overloaded)"
MINUTE = "endpoint gemini-2.5-flash -> error (rate_limited: retry after 40s. too many)"


def test_the_limit_is_read_from_what_the_provider_said() -> None:
    assert spent_limits([SPENT, BUSY, ALSO]) == [
        SpentLimit("gemini-3.8-flash", 20, 9),
        SpentLimit("gemini-3.6-flash", 20, 9),
    ]
    assert spent_limits(["endpoint x -> error (quota_exceeded: You exceeded your quota)"]) == [SpentLimit("x")]
    assert spent_limits([BUSY, "no model returned an answer"]) == []


@pytest.mark.parametrize(
    ("reasons", "said"),
    [
        (
            f"{SPENT}; {ALSO}; {BUSY}",
            "The limit of your AI key is reached for gemini-3.8-flash and gemini-3.6-flash (20 requests a day for each model "
            "with a free key, back in about 9 hours). The other models are busy. Trying again in 57 seconds.",
        ),
        (BUSY, "The AI provider is busy. Trying again in 57 seconds."),
        (MINUTE, "The key's limit for one minute is reached. Trying again in 57 seconds."),
    ],
)
def test_a_wait_says_what_it_waits_for(reasons: str, said: str) -> None:
    assert waiting_in_words(57, reasons) == said


def test_the_end_of_all_models_is_said_with_what_to_do() -> None:
    said = plain_reason(f"{SPENT}; {ALSO}")
    assert said.startswith("The limit of your AI key is reached. Google allows 20 requests a day") and "9 hours" in said
    assert "another key on the Models page" in plain_reason("endpoint x -> error (quota_exceeded: no more)")


class Redis:
    def __init__(self) -> None:
        self.kept: dict[bytes, str] = {}

    async def hset(self, _: str, name: str, value: str) -> None:
        self.kept[name.encode()] = value

    async def hdel(self, _: str, name: str) -> None:
        self.kept.pop(name.encode(), None)

    async def expire(self, *_: Any) -> None: ...

    async def delete(self, _: str) -> None:
        self.kept.clear()

    async def hgetall(self, _: str) -> dict[bytes, str]:
        return self.kept


async def test_a_limit_is_remembered_until_the_model_answers_or_the_key_changes() -> None:
    limits = ModelLimits(Redis())
    await limits.heard([SPENT, ALSO, BUSY])
    assert [(one["model"], one["requests"], bool(one["back_at"])) for one in await limits.reached()] == [
        ("gemini-3.6-flash", 20, True),
        ("gemini-3.8-flash", 20, True),
    ]
    await limits.answered("gemini-3.8-flash")
    assert [one["model"] for one in await limits.reached()] == ["gemini-3.6-flash"]
    await limits.forget()
    assert await limits.reached() == []


async def test_no_redis_is_no_reason_to_stop() -> None:
    limits = ModelLimits(object())
    await limits.heard([SPENT])
    await limits.answered("x")
    await limits.forget()
    assert await limits.reached() == []
