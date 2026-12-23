# SPDX-License-Identifier: Apache-2.0
"""A model's answer becomes data, or a stated failure. It never becomes a guess."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field
from src.core.model_port import ModelCompletion, plain_reason
from src.core.plan_contract import ConsultationAnswer, FileProposal
from src.core.structured_output import ask_structured, shape_of

from tests import synthetic_secrets


class Answer(BaseModel):
    port: int
    why: str = Field(min_length=3)


class ScriptedModel:
    """Answers in order, and keeps every prompt it was given."""

    tier_name = "scripted"
    pinned_endpoint_id = "scripted"

    def __init__(self, *answers: str | ModelCompletion) -> None:
        self._answers = list(answers)
        self.prompts: list[str] = []
        self.options: list[dict[str, Any]] = []

    async def complete(self, *, prompt: str, **options: Any) -> ModelCompletion:
        self.prompts.append(str(prompt))
        self.options.append(options)
        answer = self._answers.pop(0)
        if options.get("on_thought") is not None:
            await options["on_thought"]("looking at the port")
        if isinstance(answer, ModelCompletion):
            return answer
        return ModelCompletion(
            ok=True, served_from="provider", content=answer, usage={"prompt_tokens": 10, "completion_tokens": 5}
        )


async def test_a_valid_answer_is_returned_as_the_type_asked_for() -> None:
    model = ScriptedModel('{"port": 8000, "why": "uvicorn binds it"}')
    result = await ask_structured(model, instruction="Which port?", schema=Answer)
    assert result.value == Answer(port=8000, why="uvicorn binds it")
    assert result.attempts == 1
    assert model.options[0]["json_output"] is True
    assert '"port"' in model.prompts[0]  # the shape is stated in the instruction
    assert result.usage == {"prompt_tokens": 10, "completion_tokens": 5}


async def test_fences_and_prose_around_the_document_are_tolerated() -> None:
    model = ScriptedModel('Here you are:\n```json\n{"port": 1, "why": "yes"}\n```\nDone.')
    assert (await ask_structured(model, instruction="q", schema=Answer)).value == Answer(port=1, why="yes")


async def test_a_wrong_answer_is_asked_again_with_the_exact_complaint() -> None:
    model = ScriptedModel('{"port": "eighty", "why": "x"}', '{"port": 80, "why": "nginx"}')
    result = await ask_structured(model, instruction="q", schema=Answer)
    assert result.value == Answer(port=80, why="nginx")
    assert result.attempts == 2
    assert "port" in model.prompts[1] and "integer" in model.prompts[1]
    assert '"eighty"' in model.prompts[1]  # it is shown what it said
    assert result.usage == {"prompt_tokens": 20, "completion_tokens": 10}


async def test_a_rule_the_shape_cannot_express_is_enforced_the_same_way() -> None:
    def check(answer: Answer) -> Sequence[str]:
        return [] if answer.port != 22 else ["port 22 is SSH, which this project does not serve"]

    model = ScriptedModel('{"port": 22, "why": "guess"}', '{"port": 443, "why": "tls"}')
    result = await ask_structured(model, instruction="q", schema=Answer, check=check)
    assert result.value is not None and result.value.port == 443
    assert "port 22 is SSH" in model.prompts[1]


async def test_an_answer_cut_off_by_the_output_limit_is_not_parsed_as_a_whole_one() -> None:
    cut = ModelCompletion(ok=True, served_from="provider", content='{"port": 8000, "why": "uvic', truncated=True)
    model = ScriptedModel(cut, '{"port": 8000, "why": "short"}')
    result = await ask_structured(model, instruction="q", schema=Answer)
    assert result.value is not None
    assert "cut off" in model.prompts[1]


async def test_it_gives_up_with_the_reason_and_no_value() -> None:
    model = ScriptedModel("no", "still no", "never")
    result = await ask_structured(model, instruction="q", schema=Answer, attempts=3)
    assert result.value is None
    assert result.attempts == 3
    assert "JSON" in (result.failure or "")


async def test_a_provider_that_refuses_is_not_asked_three_times() -> None:
    model = ScriptedModel(ModelCompletion(ok=False, failure_reasons=("gemini: invalid_credential",)))
    result = await ask_structured(model, instruction="q", schema=Answer)
    assert result.value is None
    assert result.attempts == 1
    assert "invalid_credential" in (result.failure or "")


async def test_a_busy_provider_is_waited_for() -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    model = ScriptedModel(
        ModelCompletion(ok=False, failure_reasons=("gemini: provider_unavailable (503 high demand)",)),
        '{"port": 1, "why": "yes"}',
    )
    result = await ask_structured(model, instruction="q", schema=Answer, sleep=sleep)
    assert result.value is not None
    assert waits and waits[0] > 0


async def test_thinking_reaches_the_watcher_and_not_the_answer() -> None:
    seen: list[str] = []

    async def on_thought(text: str) -> None:
        seen.append(text)

    model = ScriptedModel('{"port": 1, "why": "yes"}')
    result = await ask_structured(model, instruction="q", schema=Answer, on_thought=on_thought)
    assert seen == ["looking at the port"]
    assert result.value == Answer(port=1, why="yes")


async def test_a_secret_in_the_instruction_never_leaves() -> None:
    model = ScriptedModel('{"port": 1, "why": "yes"}')
    await ask_structured(model, instruction=f"token {synthetic_secrets.github_token()}", schema=Answer)
    assert synthetic_secrets.github_token() not in model.prompts[0]


async def test_keys_without_quotes_and_a_comma_too_many_are_put_right() -> None:
    """Written by Gemini 2.5 Flash. The part that was valid JSON used to be taken for the whole answer."""
    model = ScriptedModel('{"why": "it says: port, {in: words},", port: 8000, }')
    result = await ask_structured(model, instruction="q", schema=Answer)
    assert result.value == Answer(port=8000, why="it says: port, {in: words},") and result.attempts == 1

    class Nested(BaseModel):
        first: Answer
        second: Answer

    nested = ScriptedModel('{"first": {"port": 1, "why": "yes"}, "second": {port: 2, why: "yes"}}')
    found = (await ask_structured(nested, instruction="q", schema=Nested)).value
    assert found is not None and (found.first.port, found.second.port) == (1, 2)


async def test_a_model_whose_answer_was_no_use_is_not_the_first_to_be_asked_again() -> None:
    moved: list[int] = []

    class Several(ScriptedModel):
        def put_last(self) -> None:
            moved.append(len(self.prompts))

    model = Several("nonsense", '{"port": 1, "why": "yes"}')
    assert (await ask_structured(model, instruction="q", schema=Answer)).value is not None
    assert moved == [1]


async def test_the_user_is_not_shown_the_models_broken_json() -> None:
    result = await ask_structured(ScriptedModel("{}", "{}", "{}"), instruction="q", schema=Answer)
    assert result.failure and "Field required" in result.failure  # for the log
    said = plain_reason(result.failure)
    assert "Field required" not in said and "choose another model" in said


class _Part(BaseModel):
    kind: Literal["a", "b"]
    size: int | None = Field(default=None, ge=1, le=9)


class _Whole(BaseModel):
    title: str = Field(max_length=80, description="What it is called.")
    parts: list[_Part] = Field(min_length=1, max_length=5)
    note: str = ""


def test_the_shape_of_an_answer_is_sketched_the_way_a_person_would() -> None:
    """A raw JSON Schema led a model into an endless loop about whether `_Ask.only_if` may be null."""
    assert (
        shape_of(_Whole.model_json_schema())
        == """type Part = {
  "kind": "a" | "b"
  "size"?: integer | null  // from 1 to 9
}

{
  "title": string  // What it is called. At most 80 characters.
  "parts": Part[]  // 1 to 5 of them.
  "note"?: string
}"""
    )


def test_no_field_gets_lost_in_the_sketch() -> None:
    for schema in (ConsultationAnswer.model_json_schema(), FileProposal.model_json_schema()):
        sketch = shape_of(schema)
        names = {n for node in [schema, *schema["$defs"].values()] for n in node.get("properties", {})}
        assert not {n for n in names if f'"{n}": ' not in sketch and f'"{n}"?: ' not in sketch}
        assert "$" not in sketch and "_Ask" not in sketch
        assert len(sketch) < len(json.dumps(schema)) * 0.75


async def _no_wait(_seconds: float) -> None:
    return None


async def test_a_nearly_right_answer_goes_back_to_the_same_model_and_an_unusable_one_does_not() -> None:
    """Seen live: a good plan with three details missing was handed to a smaller model to correct, which lost a fourth."""

    class Several(ScriptedModel):
        handed_on = 0

        def put_last(self) -> None:
            self.handed_on += 1

    good = '{"port": 80, "why": "the default"}'
    nearly = Several('{"port": 1, "why": "because"}', good)
    await ask_structured(
        nearly, instruction="x", schema=Answer, check=lambda a: ["not that port"] if a.port == 1 else [], sleep=_no_wait
    )
    assert nearly.handed_on == 0
    for unusable in ("I would say eighty.", '{"port": "eighty"}'):
        model = Several(unusable, good)
        assert (await ask_structured(model, instruction="x", schema=Answer, sleep=_no_wait)).value is not None
        assert model.handed_on == 1
