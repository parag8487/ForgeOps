# SPDX-License-Identifier: Apache-2.0
"""A rule for changes, written from what somebody says it should do, and tried before anybody sees it.

The examples are the engineer's own, and their answers are not: they are asked of the OPA that will decide. A rule that does
something else than its author promised goes back with exactly what it did.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

from pydantic import BaseModel, Field

from ..core.model_port import ArtifactModelPort, plain_reason
from ..core.rule_port import ANSWERS, CHANGES, InvalidRuleError, RuleAnswer, RuleBookPort, Situation
from ..core.structured_output import ask_structured
from .service import EngineerError, Outcome, Watcher

#: How often a rule that does not do what was promised is written again.
ATTEMPTS: Final = 3

IN_WORDS: Final = {
    "allow": "nothing against it",
    "deny": "refused",
    "require_approval": "somebody has to agree first",
    "require_second_person": "somebody else than the one who asks has to agree first",
}


class ExampleFile(BaseModel):
    path: str = Field(max_length=300)
    action: Literal["create", "update", "delete"]


class RuleExample(BaseModel):
    says: str = Field(max_length=200, description="The situation, the way a person would tell it.")
    operation: str = Field(max_length=64, description="One of the changes listed above.")
    environment: str = Field(default="", max_length=64, description="Empty when it is not about one.")
    now: str = Field(max_length=40, description="The moment, as 2026-01-31T17:30:00+01:00.")
    files: list[ExampleFile] = Field(default_factory=list, max_length=10)
    role: Literal["admin", "developer", "viewer"] = "developer"
    expected: Literal["allow", "deny", "require_approval", "require_second_person"]

    def situation(self) -> Situation:
        moment = datetime.fromisoformat(self.now)
        moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
        return Situation(
            operation=self.operation,
            environment=self.environment or None,
            now=moment.isoformat().replace("+00:00", "Z"),
            files=tuple((one.path, one.action) for one in self.files),
            role=self.role,
        )


class Ruling(BaseModel):
    possible: bool = Field(description="False when no rule about these facts can do what was asked.")
    cannot: str = Field(
        default="",
        max_length=600,
        description="What of the wish the rule does not do, and why. Empty when it does all of it.",
    )
    name: str = Field(default="", max_length=80, description="What people will call it.")
    says: str = Field(
        default="", max_length=600, description="What it does, for somebody who has never seen Rego. No code."
    )
    rego: str = Field(default="", max_length=12_000, description="The rule itself, without a package line.")
    examples: list[RuleExample] = Field(default_factory=list, max_length=8)


@dataclass(frozen=True, slots=True)
class RuleFacts:
    """What the engineer knows about the organisation it writes for."""

    environments: tuple[str, ...]
    time_zone: str
    now: datetime
    #: The rule as it is, when it is to be changed.
    current: str = ""


def rule_instruction(wish: str, facts: RuleFacts) -> str:
    changes = "\n".join(f"- {name}: {what}" for name, what in CHANGES.items())
    answers = "\n".join(f'- "{answer}": {IN_WORDS[answer]}' for answer in ANSWERS)
    environments = ", ".join(facts.environments) or "none yet"
    current = (
        f"\n## THE RULE AS IT IS\n\nChange this one. What the wish does not mention stays.\n\n{facts.current.strip()}\n"
        if facts.current.strip()
        else ""
    )
    return f"""You are the senior DevOps engineer of this organisation. Somebody tells you in their own words what may be changed, by whom, and when. You write the rule, you say in plain words what it does, and you show it on examples.

## THE WISH

"{wish.strip()}"
{current}
## WHAT A RULE IS

ForgeOps asks every rule before it changes anything. The strictest answer counts, and ForgeOps has rules of its own that no rule can loosen. The answers:

{answers}

A rule is Rego for OPA 1.x. It gives `decision` one of these answers, always, so it starts with a default. `reason` is one short sentence for the person who is stopped: what to do or when to come back. Your file has no package line. `if` stands before every body, and `contains` makes a set.

It is asked about these changes, by their name in `input.operation`:

{changes}

What else it can look at, and nothing beyond this:

- `input.environment`: the name of the environment. It is missing when the change is not about one, such as writing files.
- `input.now_rfc3339`: the moment, in UTC. The people here live in {facts.time_zone}, and mean their own clock and their own weekdays: `time.weekday([time.parse_rfc3339_ns(input.now_rfc3339), "{facts.time_zone}"])` is the day's English name, and `time.clock([time.parse_rfc3339_ns(input.now_rfc3339), "{facts.time_zone}"])` is [hour, minute, second].
- `input.change_items`: the files, each with `file_path` and `action` ("create", "update" or "delete"). Only for changeset.apply and changeset.revert.
- `input.context.principal.role`: "admin", "developer" or "viewer".

The environments here are called: {environments}. It is {facts.now.astimezone(UTC).strftime("%A, %Y-%m-%d %H:%M")} UTC.

## HOW TO THINK

- Take the wish by its meaning. "Deployments" are everything that starts, changes or removes something that runs, in every way listed above; writing a file into the project is none.
- Name the changes a rule is about. A rule that forgets one leaves a way around it, and one that stops too much will be switched off.
- An environment somebody names loosely ("prod", "live") is the one here with that meaning. When there is none, use their word and say so in `cannot`.
- What the facts above cannot tell (who wrote the code, whether tests passed, what something costs) no rule can decide. Write what is possible and say in `cannot` what is not. `possible` is false only when nothing of it is.
- Three to six examples, all different: where it says no or asks somebody, where it has nothing against it, and the closest case that is still allowed. Each `expected` is what your rule really answers. ForgeOps asks it.
"""


def ruling_problems(value: Ruling) -> list[str]:
    if not value.possible:
        return [] if value.cannot.strip() else ["say in `cannot` why no rule can do this"]
    problems = [f"`{name}` is empty" for name in ("name", "says", "rego") if not getattr(value, name).strip()]
    expected = {example.expected for example in value.examples}
    if len(value.examples) < 3 or "allow" not in expected or len(expected) < 2:
        problems.append("show at least three examples, some where it allows something and some where it does not")
    for example in value.examples:
        if example.operation not in CHANGES:
            problems.append(f"'{example.operation}' is not one of the changes a rule is asked about")
        try:
            example.situation()
        except ValueError:
            problems.append(f"'{example.now}' is no moment like 2026-01-31T17:30:00+01:00")
    return problems


def _differences(examples: Sequence[RuleExample], answers: Sequence[RuleAnswer]) -> list[str]:
    return [
        f"In the example '{one.says}' you expected {one.expected}, and your rule answers {said.decision or 'nothing at all'}"
        f"{f' ({said.reason})' if said.reason else ''}."
        for one, said in zip(examples, answers, strict=True)
        if one.expected != said.decision
    ]


async def write_rule(
    model: ArtifactModelPort,
    book: RuleBookPort,
    *,
    wish: str,
    facts: RuleFacts,
    watcher: Watcher,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> Outcome[dict[str, Any]]:
    """The rule with the examples it was tried on. Raises `EngineerError` when none came out that does what it says."""
    base, instruction, usage, wrong = rule_instruction(wish, facts), "", {}, []
    waits = {} if sleep is None else {"sleep": sleep}
    for attempt in range(ATTEMPTS):
        instruction = instruction or base
        answer = await ask_structured(
            model, instruction=instruction, schema=Ruling, check=ruling_problems, on_thought=watcher.thought, **waits
        )
        for name, count in answer.usage.items():
            usage[name] = usage.get(name, 0) + count
        if (ruling := answer.value) is None:
            raise EngineerError(plain_reason(answer.failure))
        document = ruling.model_dump(mode="json")
        if not ruling.possible:
            return Outcome(document | {"examples": []}, usage, answer.endpoint_id)
        await watcher.note("Trying it on examples" if attempt == 0 else "Trying it again")
        try:
            await book.check(ruling.rego)
            said = await book.try_out(ruling.rego, [example.situation() for example in ruling.examples])
            wrong = _differences(ruling.examples, said)
        except InvalidRuleError as error:
            wrong = [str(error)]
        if not wrong:
            for shown, one in zip(document["examples"], said, strict=True):
                shown |= {"decision": one.decision, "reason": one.reason}
            return Outcome(document, usage, answer.endpoint_id)
        await watcher.note("It did something else than it should, so it is written again")
        told = "\n".join(f"- {line}" for line in wrong)
        instruction = (
            f"{base}\n## YOUR LAST RULE DID NOT WORK\n\n{ruling.rego.strip()}\n\nOPA was asked, and this is wrong:\n{told}\n\n"
            "Find out which of the two is wrong, the rule or what you expected of it, and answer with all of it again.\n"
        )
    raise EngineerError(f"The engineer did not manage to write a rule that does what it says. {' '.join(wrong)}"[:900])
