# SPDX-License-Identifier: Apache-2.0
"""Which model answers: the one the user picked and no other, or the first configured hosted model that can."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from src.ai.generation_port import FirstAvailableModel
from src.core.errors import ProblemException
from src.core.model_choice import choose_model, everyday_model, model_choices, question_model
from src.core.model_port import ModelCompletion
from src.secrets.redaction import create_redacted_prompt


class _Port:
    tier_name = "google"

    def __init__(self, name: str, *results: ModelCompletion) -> None:
        self.model_name = name
        self.pinned_endpoint_id = name
        self._results = list(results)
        self.calls = 0

    async def complete(self, **_: Any) -> ModelCompletion:
        self.calls += 1
        return self._results.pop(0) if len(self._results) > 1 else self._results[0]


OK = ModelCompletion(ok=True, served_from="provider", content="hi", endpoint_id="b")
BUSY = ModelCompletion(ok=False, failure_reasons=("a: provider_unavailable: HTTP 503",))


async def test_the_next_model_answers_when_the_first_is_overloaded_and_is_then_preferred() -> None:
    first, second = _Port("a", BUSY), _Port("b", OK)
    model = FirstAvailableModel([first, second])  # type: ignore[list-item]
    assert (await model.complete(prompt=create_redacted_prompt("x"))).content == "hi"
    assert model.model_name == "b"
    await model.complete(prompt=create_redacted_prompt("x"))
    assert (first.calls, second.calls) == (1, 2)


async def test_when_none_can_answer_every_reason_is_reported() -> None:
    model = FirstAvailableModel(
        [_Port("a", BUSY), _Port("b", ModelCompletion(ok=False, failure_reasons=("b: quota_exceeded",)))]
    )  # type: ignore[list-item]
    result = await model.complete(prompt=create_redacted_prompt("x"))
    assert not result.ok
    assert "provider_unavailable" in " ".join(result.failure_reasons) and "quota_exceeded" in " ".join(
        result.failure_reasons
    )


class _Base:
    """The composed port, as `main.py` leaves it on the application state."""

    model_name = "local"
    pinned_endpoint_id = None

    def __init__(self, available: set[str]) -> None:
        self._available = available

    def endpoint_choices(self, ids: list[str]) -> list[dict[str, Any]]:
        local = {
            "endpoint_id": None,
            "provider": "self_hosted",
            "model": "local",
            "available": True,
            "reason": None,
            "default": True,
        }
        return [local] + [
            {
                "endpoint_id": i,
                "provider": "google",
                "model": i,
                "available": i in self._available,
                "reason": None if i in self._available else "no Google key is configured",
                "default": False,
            }
            for i in ids
        ]

    def pinned_to(self, endpoint_id: str) -> str:
        return f"pinned:{endpoint_id}"

    def first_available(self, ids: list[str], *, for_a_question: bool = False) -> str:
        return f"{'quickest' if for_a_question else 'first'} of:{','.join(ids)}"


def _state(available: set[str], defaults: str = "g1,g2") -> SimpleNamespace:
    settings = SimpleNamespace(generation_selectable_endpoints="g1,g2,g3", generation_default_endpoints=defaults)
    return SimpleNamespace(settings=settings, artifact_model=_Base(available))


def test_no_choice_means_the_hosted_models_in_order_and_never_the_local_one() -> None:
    assert choose_model(_state({"g1", "g2"}), None) == "first of:g1,g2"
    assert choose_model(_state({"g2"}), None) == "first of:g2"


def test_without_a_key_the_user_is_told_to_add_one_instead_of_getting_the_local_model() -> None:
    with pytest.raises(ProblemException) as refusal:
        choose_model(_state(set()), None)
    assert refusal.value.problem.status == 422
    assert "Models page" in (refusal.value.problem.detail or "")


def test_a_chosen_model_is_the_only_one_called() -> None:
    assert choose_model(_state({"g1", "g3"}), "g3") == "pinned:g3"
    for unusable in ("g2", "not-listed"):
        with pytest.raises(ProblemException):
            choose_model(_state({"g1"}), unusable)


def test_an_installation_that_removes_the_hosted_defaults_uses_its_own_tier() -> None:
    state = _state(set(), defaults="")
    assert choose_model(state, None) is state.artifact_model


def test_small_things_have_models_of_their_own() -> None:
    """A remark on every page would otherwise use up the twenty requests a day a free key has for a plan."""
    state = _state({"g1", "small"})
    state.settings.everyday_endpoints = "small,g2"
    assert everyday_model(state) == "first of:small"
    assert choose_model(state, None) == "first of:g1"
    state.settings.everyday_endpoints = "g2"
    assert everyday_model(state) == "first of:g1", "without one of them, what there is answers"
    assert everyday_model(_state(set())) is None


def test_the_page_is_offered_the_hosted_models_and_why_one_cannot_be_used() -> None:
    choices = model_choices(_state({"g2"}))
    assert [c["endpoint_id"] for c in choices] == [None, "g1", "g2", "g3"]
    assert choices[0]["default"] and choices[0]["available"] and choices[0]["provider"] == "google"
    assert "no Google key" in choices[1]["reason"]
    assert not any(c["provider"] == "self_hosted" for c in choices)


async def test_a_model_that_shows_no_sign_of_life_is_left_for_the_next_one() -> None:
    class Silent(_Port):
        async def complete(self, **_: Any) -> ModelCompletion:
            self.calls += 1
            await asyncio.sleep(30)
            raise AssertionError("it should have been cancelled")

    class Slow(_Port):
        """Says something early and takes its time, which is a model at work and not a dead one."""

        async def complete(self, *, on_thought: Any = None, **_: Any) -> ModelCompletion:
            await on_thought("hm")
            await asyncio.sleep(0.15)
            return OK

    async def seen(text: str) -> None:
        thoughts.append(text)

    thoughts: list[str] = []
    model = FirstAvailableModel([Silent("a", BUSY), Slow("b", OK)], patience_seconds=0.05)  # type: ignore[list-item]
    result = await model.complete(prompt=create_redacted_prompt("x"), on_thought=seen)
    assert result.content == "hi" and thoughts == ["hm"] and model.model_name == "b"


async def test_the_last_model_is_waited_for() -> None:
    class Late(_Port):
        async def complete(self, **_: Any) -> ModelCompletion:
            await asyncio.sleep(0.1)
            return OK

    model = FirstAvailableModel([Late("a", OK)], patience_seconds=0.01)  # type: ignore[list-item]
    assert (await model.complete(prompt=create_redacted_prompt("x"))).content == "hi"


def test_a_question_goes_to_the_models_for_questions() -> None:
    state = _state({"g1", "g2", "g3"})
    state.settings.question_endpoints = "g1,g3,g2"
    assert question_model(state) == "quickest of:g1,g3,g2"
    assert question_model(_state({"g2"})) == "quickest of:g2", "without a list of its own, the usual models"
    state = _state({"g1"}, defaults="")
    state.settings.question_endpoints = "g1"
    assert question_model(state) is state.artifact_model, "an installation without hosted models stays without them"
    with pytest.raises(ProblemException):
        question_model(_state(set()))


async def test_one_that_was_overloaded_is_not_asked_first_again_for_a_while() -> None:
    """On 27 December 2026 three questions in a row each waited for the same overloaded model."""
    resting: dict[str, float] = {}
    first, second = _Port("a", BUSY), _Port("b", OK)
    for _ in range(3):  # every question is a request of its own
        model = FirstAvailableModel([first, second], resting=resting)  # type: ignore[list-item]
        assert (await model.complete(prompt=create_redacted_prompt("x"))).content == "hi"
    assert (first.calls, second.calls) == (1, 3)
    resting["a"] = 0.0
    model = FirstAvailableModel([first, second], resting=resting)  # type: ignore[list-item]
    await model.complete(prompt=create_redacted_prompt("x"))
    assert first.calls == 2, "after a while it gets another chance"


async def test_one_that_was_silent_while_another_answered_rests_too() -> None:
    resting: dict[str, float] = {}
    silent, quick = _Speaker("a", 5.0), _Speaker("b", 0.0)
    for _ in range(2):
        result, _said = await _heard(silent, quick, resting=resting)
        assert result.content == "from b"
    assert (silent.calls, quick.calls) == (1, 2)


async def test_when_all_of_them_rest_they_are_still_asked() -> None:
    port = _Port("a", BUSY, OK)
    resting: dict[str, float] = {}
    for expected in (False, True):
        model = FirstAvailableModel([port], resting=resting)  # type: ignore[list-item]
        assert (await model.complete(prompt=create_redacted_prompt("x"))).ok is expected
    assert resting == {}, "one that answers has rested enough"


class _Speaker(_Port):
    """Is quiet for a while, says one word, and ends."""

    def __init__(self, name: str, quiet: float, work: float = 0.0) -> None:
        super().__init__(
            name, ModelCompletion(ok=True, served_from="provider", content=f"from {name}", endpoint_id=name)
        )
        self.quiet, self.work, self.stopped = quiet, work, False

    async def complete(self, *, on_token: Any = None, **_: Any) -> ModelCompletion:
        self.calls += 1
        try:
            await asyncio.sleep(self.quiet)
            if on_token is not None:
                await on_token(self.model_name)
            await asyncio.sleep(self.work)
        except asyncio.CancelledError:
            self.stopped = True
            raise
        return self._results[0]


async def _heard(*ports: _Port, **options: Any) -> tuple[ModelCompletion, list[str]]:
    said: list[str] = []

    async def listen(text: str) -> None:
        said.append(text)

    model = FirstAvailableModel(ports, **{"patience_seconds": 0.05, "grace_seconds": 0.05, **options})  # type: ignore[arg-type]
    result = await model.complete(prompt=create_redacted_prompt("x"), on_token=listen)
    await asyncio.sleep(0)  # a cancelled call notices it on the next turn of the loop
    return result, said


async def test_a_slow_model_may_still_win_after_a_second_one_was_asked() -> None:
    """Google can keep a request in a queue for minutes. Whoever begins first answers, and only that one is heard."""
    slow, slower = _Speaker("a", 0.1, work=0.2), _Speaker("b", 0.2)
    result, said = await _heard(slow, slower)
    assert result.content == "from a" and said == ["a"]
    assert slower.calls == 1 and slower.stopped, "what the others do is stopped, because it costs money"


async def test_nobody_else_is_asked_while_the_first_one_is_at_work() -> None:
    first, second = _Speaker("a", 0.0, work=0.2), _Speaker("b", 0.0)
    result, _ = await _heard(first, second)
    assert result.content == "from a" and second.calls == 0


async def test_one_that_falls_silent_in_the_middle_does_not_keep_everybody_waiting() -> None:
    """Seen live: a model thought aloud for a minute and then said nothing more for as long as anybody listened."""
    stuck, other = _Speaker("a", 0.0, work=30.0), _Speaker("b", 0.0)
    async with asyncio.timeout(5):
        result, said = await _heard(stuck, other, stall_seconds=0.05)
    assert result.content == "from b" and said == ["a", "b"] and stuck.stopped

    recovers, unneeded = _Speaker("a", 0.0, work=0.1), _Speaker("b", 0.2, work=0.2)
    result, _ = await _heard(recovers, unneeded, stall_seconds=0.05)
    assert result.content == "from a" and unneeded.stopped, "it kept its place, and came to an end after all"


async def test_work_that_was_begun_is_not_thrown_away() -> None:
    """Seen live: the better model thought in silence for a minute, a quick one began, and the better answer was stopped
    seconds before its end."""
    better, quick = _Speaker("a", 0.0, work=0.2), _Speaker("b", 0.0, work=5.0)
    result, said = await _heard(better, quick, stall_seconds=0.05)
    assert result.content == "from a" and said == ["a", "b"] and quick.stopped

    better, quick = _Speaker("a", 0.0, work=0.3), _Speaker("b", 0.0, work=0.05)
    result, _ = await _heard(better, quick, stall_seconds=0.05, grace_seconds=2.0)
    assert result.content == "from a", "the better one gets a moment more"
    result, _ = await _heard(_Speaker("a", 0.0, work=30.0), quick, stall_seconds=0.05, grace_seconds=0.05)
    assert result.content == "from b", "and no more than that"


async def test_one_that_thinks_in_silence_is_left_alone() -> None:
    """Seen live: a minute without a sign, in five of six large tasks, and then a good answer. Meanwhile three others had
    been asked for nothing, each time, out of twenty requests a day."""

    class Ponders(_Speaker):
        async def complete(self, *, on_thought: Any = None, on_token: Any = None, **_: Any) -> ModelCompletion:
            await on_thought("Reading the project.")
            return await super().complete(on_token=on_token)

    async def ignore(_: str) -> None: ...

    ponders, other = Ponders("a", 0.2), _Speaker("b", 0.0)
    model = FirstAvailableModel([ponders, other], stall_seconds=0.05, think_seconds=2.0)  # type: ignore[list-item]
    result = await model.complete(prompt=create_redacted_prompt("x"), on_thought=ignore, on_token=ignore)
    assert result.content == "from a" and other.calls == 0


async def test_one_that_only_thinks_and_never_writes_gets_company() -> None:
    """Seen live: "I am trapped in a monotonous cycle, unable to break out of this verification loop.\" """

    class Muses(_Speaker):
        async def complete(self, *, on_thought: Any = None, on_token: Any = None, **_: Any) -> ModelCompletion:
            self.calls += 1
            try:
                while True:
                    await on_thought("hm")
                    await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                self.stopped = True
                raise

    thoughts: list[str] = []

    async def think(text: str) -> None:
        thoughts.append(text)

    async def ignore(_: str) -> None: ...

    muses, other = Muses("a", 0.0), _Speaker("b", 0.1)
    model = FirstAvailableModel([muses, other], think_seconds=0.05)  # type: ignore[list-item]
    async with asyncio.timeout(5):
        result = await model.complete(prompt=create_redacted_prompt("x"), on_thought=think, on_token=ignore)
    await asyncio.sleep(0)
    assert result.content == "from b" and muses.stopped
    assert any("another model" in said for said in thoughts), "whoever watches is told"


async def test_one_that_writes_is_given_all_the_time_it_needs() -> None:
    first, second = _Speaker("a", 0.0, work=0.2), _Speaker("b", 0.0)
    result, _ = await _heard(first, second, think_seconds=0.05)
    assert result.content == "from a" and second.calls == 0


async def test_one_that_breaks_off_is_followed_by_the_next() -> None:
    broken = _Speaker("a", 0.0)
    broken._results = [BUSY]
    result, said = await _heard(broken, _Speaker("b", 0.0))
    assert result.content == "from b" and said == ["a", "b"]


async def test_after_an_unusable_answer_the_others_are_asked_first() -> None:
    first, second = _Port("a", OK), _Port("b", OK)
    model = FirstAvailableModel([first, second])  # type: ignore[list-item]
    await model.complete(prompt=create_redacted_prompt("x"))
    model.put_last()
    await model.complete(prompt=create_redacted_prompt("x"))
    assert (first.calls, second.calls) == (1, 1)
