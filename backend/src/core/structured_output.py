# SPDX-License-Identifier: Apache-2.0
"""Ask a model for data and get either a validated value or the reason there is none.

A wrong answer is asked for again with the exact complaint, because a model told only "invalid" guesses at what to
change. A busy provider is waited for. A refusal that will not change in the next minute is reported at once.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from ..secrets.redaction import create_redacted_prompt
from .model_port import UNUSABLE, ArtifactModelPort, ModelCompletion, TokenSink, wait_before_retry

logger = logging.getLogger(__name__)

#: How often a provider that is only busy is asked again, beyond the attempts a wrong answer gets.
MAX_WAITS = 4


@dataclass(slots=True)
class StructuredAnswer[T: BaseModel]:
    value: T | None = None
    failure: str | None = None
    attempts: int = 0
    endpoint_id: str | None = None
    usage: dict[str, int] = field(default_factory=dict)


async def complete_when_available(
    model: ArtifactModelPort,
    prompt: str,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_wait: Callable[[float, str], Awaitable[None]] | None = None,
    **options: Any,
) -> ModelCompletion:
    """One completion, repeated only while the provider says it is temporarily unable to answer."""
    redacted = create_redacted_prompt(prompt)
    for turn in range(1, MAX_WAITS + 2):
        result = await model.complete(prompt=redacted, **options)
        if result.ok and result.content:
            return result
        wait = wait_before_retry(result.failure_reasons, turn)
        if wait is None or turn > MAX_WAITS:
            break
        if on_wait is not None:
            await on_wait(wait, "; ".join(result.failure_reasons))
        await sleep(wait)
    return result


#: A string, or the two mistakes a model makes outside of one: a key without quotes, and a comma before the end.
_LOOSE = re.compile(r'"(?:[^"\\]|\\.)*"|(?P<key>[A-Za-z_]\w*)(?=\s*:)|,(?=\s*[}\]])', re.S)


def _tightened(content: str) -> str:
    """The same text with those two mistakes put right. What stands inside a string is not looked at."""

    def right(match: re.Match[str]) -> str:
        if match["key"]:
            return f'"{match["key"]}"'
        return "" if match[0] == "," else match[0]

    return _LOOSE.sub(right, content)


def _documents(content: str) -> list[Any]:
    """Every JSON object in `content`, whatever surrounds it."""
    found = _decoded(content)
    outermost = content.find("{")
    if outermost != -1 and not _begins_with_object(content[outermost:]):
        # The whole is not JSON although parts of it are. Taking a part for the answer would lose the rest.
        found += _decoded(_tightened(content))
    return found


def _begins_with_object(text: str) -> bool:
    try:
        json.JSONDecoder().raw_decode(text)
    except ValueError:
        return False
    return True


def _decoded(content: str) -> list[Any]:
    decoder = json.JSONDecoder()
    found: list[Any] = []
    at = content.find("{")
    while at != -1:
        try:
            document, end = decoder.raw_decode(content, at)
        except ValueError:
            at = content.find("{", at + 1)
            continue
        found.append(document)
        at = content.find("{", end)
    return found


def shape_of(schema: Mapping[str, Any]) -> str:
    """A JSON Schema as a person would sketch it. Models read this without effort, and it is a fraction of the length."""
    named = [f"type {_name(key)} = {_kind(node)}" for key, node in schema.get("$defs", {}).items()]
    return "\n\n".join([*named, _kind(schema)])


def _name(key: str) -> str:
    return key.rsplit("/", 1)[-1].lstrip("_")


def _kind(node: Mapping[str, Any]) -> str:
    if "$ref" in node:
        return _name(node["$ref"])
    if "enum" in node or "const" in node:
        return " | ".join(json.dumps(value) for value in node.get("enum") or [node["const"]])
    if options := node.get("anyOf") or node.get("allOf"):
        return " | ".join(dict.fromkeys(_kind(option) for option in options))
    if node.get("type") == "array":
        item = _kind(node.get("items") or {})
        return f"({item})[]" if " | " in item else f"{item}[]"
    if fields := node.get("properties"):
        required = set(node.get("required") or ())
        lines = [
            f'  "{key}"{"" if key in required else "?"}: {_kind(value)}{_remark(value)}'
            for key, value in fields.items()
        ]
        return "{\n" + "\n".join(lines) + "\n}"
    if isinstance(values := node.get("additionalProperties"), Mapping):
        return f"{{[name: string]: {_kind(values)}}}"
    return str(node.get("type") or "any")


def _remark(node: Mapping[str, Any]) -> str:
    """What a type cannot say: what the field is for, and its limits."""
    inner = next((n for n in node.get("anyOf") or () if n.get("type") != "null"), node)
    least, most = inner.get("minItems"), inner.get("maxItems")
    low, high = inner.get("minimum"), inner.get("maximum")
    said = [
        str(node.get("description") or "").strip(),
        f"At most {inner['maxLength']} characters." if "maxLength" in inner else "",
        f"{least} to {most} of them." if least and most else f"At most {most} of them." if most else "",
        f"from {low} to {high}" if low is not None and high is not None else "",
        "Only letters, digits, '.', '_' and '-'." if "pattern" in inner else "",
    ]
    text = " ".join(part for part in said if part)
    return f"  // {text}" if text else ""


def _complaints(error: ValidationError) -> list[str]:
    return [
        f"{'.'.join(str(part) for part in item['loc']) or 'the document'}: {item['msg']} (you wrote {json.dumps(item.get('input'), default=str)[:160]})"
        for item in error.errors()[:20]
    ]


async def ask_structured[T: BaseModel](
    model: ArtifactModelPort,
    *,
    instruction: str,
    schema: type[T],
    check: Callable[[T], Sequence[str]] | None = None,
    attempts: int = 3,
    on_token: TokenSink | None = None,
    on_thought: TokenSink | None = None,
    on_wait: Callable[[float, str], Awaitable[None]] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> StructuredAnswer[T]:
    """Ask for one `schema` document. `check` states the rules a schema cannot, and its words go back verbatim."""
    json_schema = schema.model_json_schema()
    base = (
        f"{instruction}\n\n## HOW TO ANSWER\n\nAnswer with ONE JSON object of the shape at the end, and nothing else: no "
        "prose, no Markdown fence. `?` marks what may be left out. Whether your answer has this shape is checked afterwards, "
        f"so do not go over it again and again.\n\n{shape_of(json_schema)}\n"
    )
    answer: StructuredAnswer[T] = StructuredAnswer()
    prompt = base
    options: dict[str, Any] = {"on_thought": on_thought} if on_thought is not None else {}
    if on_token is not None or on_thought is not None:
        # Thoughts only travel on a streamed call, so a watcher of either makes the call a streamed one.
        options["on_token"] = on_token or _discard
    for attempt in range(1, attempts + 1):
        answer.attempts = attempt
        result = await complete_when_available(
            model,
            prompt,
            sleep=sleep,
            on_wait=on_wait,
            json_output=True,
            json_schema=json_schema,
            may_serve_from_cache=False,
            store_in_cache=False,
            **options,
        )
        answer.endpoint_id = result.endpoint_id or answer.endpoint_id
        for name, count in (result.usage or {}).items():
            answer.usage[name] = answer.usage.get(name, 0) + count
        if not result.ok or not result.content:
            answer.failure = "; ".join(result.failure_reasons) or "the model returned nothing"
            return answer

        problems: list[str]
        #: Whether there was an answer at all, however wrong in its details.
        usable = False
        if result.truncated:
            problems = ["your answer was cut off by the output limit before it ended; answer more briefly"]
        else:
            documents = _documents(result.content)
            if not documents:
                problems = ["your answer contained no JSON object"]
            else:
                document = max(documents, key=lambda d: len(json.dumps(d, default=str)))
                try:
                    value = schema.model_validate(document)
                except ValidationError as error:
                    problems = _complaints(error)
                else:
                    usable = True
                    problems = list(check(value)) if check is not None else []
                    if not problems:
                        answer.value, answer.failure = value, None
                        logger.info("structured answer from %s, attempt %d", result.endpoint_id, attempt)
                        return answer
        answer.failure = f"{UNUSABLE} after {attempt} attempt(s): " + "; ".join(problems)
        logger.info("structured answer refused (%s, attempt %d): %s", result.endpoint_id, attempt, problems[:6])
        # Whoever got it nearly right corrects it best. One that cannot answer in the form asked for will not learn it now.
        if not usable and (put_last := getattr(model, "put_last", None)) is not None:
            put_last()
        prompt = (
            f"{base}\n## YOUR PREVIOUS ANSWER WAS NOT ACCEPTED\n\nIt was:\n\n{result.content[:12_000]}\n\n"
            "What was wrong with it:\n"
            + "\n".join(f"- {p}" for p in problems)
            + "\n\nAnswer again, in full, with those corrected.\n"
        )
    return answer


async def _discard(_text: str) -> None:
    return None
