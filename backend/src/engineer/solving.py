# SPDX-License-Identifier: Apache-2.0
"""What to do when a step of a job does not work.

First what is known, without asking a model: it costs nothing and is right each time. Only an error that nobody has a
ready answer to goes to the model, with everything that was tried.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from pydantic import BaseModel, Field

from .catalogue import draft_of, how_to_act, step

#: How long to wait each time a service is only busy.
_WAITS: Final = (4, 12, 30)
_BUSY: Final = frozenset(
    {
        "transport-error",
        "dependency-unavailable",
        "generation-unavailable",
        "secret-store-unavailable",
        "authorization-unavailable",
        "governance-policy-undefined",
        "policy-bundle-stale",
        "github-rate-limited",
        "github-upstream-unreachable",
        "github-upstream-invalid",
        "agent-timeout",
        "scan-in-progress",
        "change-set-conflict",
        "index-version-conflict",
        "autonomous-run-conflict",
        "plan-not-ready",
    }
)
_NO_AGENT: Final = frozenset({"no-agent", "device-not-connected", "agent-disconnected"})
_NO_ACCOUNT: Final[Mapping[str, str]] = {
    "no-github": "GitHub",
    "github-link-absent": "GitHub",
    "no-vercel": "Vercel",
    "no-cloudflare": "Cloudflare",
    "no-aws": "AWS",
    "cloud-needed": "AWS",
}
#: Somebody or some rule has said no. Looking for a way around that is not solving an error.
_REFUSED: Final = frozenset(
    {"policy-denied", "forbidden", "approval-forbidden", "healing-refused", "command-refused", "said-no"}
)
_USED_UP: Final = re.compile(r"\bquota\b|RESOURCE_EXHAUSTED|requests? (?:per|a) day|daily limit|used up", re.I)


@dataclass(frozen=True, slots=True)
class Remedy:
    name: Literal["wait", "again", "before", "ask", "stop"]
    say: str = ""
    seconds: int = 0
    steps: tuple[Mapping[str, Any], ...] = ()
    page: str = ""


def known_remedy(failed: Mapping[str, Any], code: str, detail: str, status: int = 0) -> Remedy | None:
    """The remedy for an error that is known. None when it has to be thought about."""
    before = [t for t in failed["tries"] if t["code"] == code]
    if code in _REFUSED:
        return Remedy("stop", f"This is not allowed, and I do not look for a way around a no: {detail}")
    if code in _NO_AGENT and not any(t["remedy"] == "before" for t in before[-1:]):
        return Remedy("before", steps=(step("connect_agent", because="It is not connected at the moment."),))
    if (account := _NO_ACCOUNT.get(code)) and not before:
        return Remedy(
            "before", steps=(step("connect_account", {"account": account}, because=f"{account} is needed for this."),)
        )
    if code == "approval-required":
        return Remedy(
            "ask", f"A rule asks for somebody's yes first. It waits on the approvals page. {detail}", page="/approvals"
        )
    if code in {"old-agent", "agent-elsewhere", "aws-sign-in", "change-set-already-applied"} and len(before) < 2:
        page = {"old-agent": "/pairing", "agent-elsewhere": "/pairing", "aws-sign-in": "/settings/integrations"}.get(
            code, ""
        )
        return Remedy("ask", detail, page=page)
    if _USED_UP.search(detail):
        return Remedy(
            "stop",
            "The AI model has no more requests for today, so I cannot think any further. It has new ones tomorrow, or at once with "
            "another key on the Models page. What was done until now stays, and I go on from there when you say so.",
        )
    waited = sum(t["remedy"] == "wait" for t in before)
    if (code in _BUSY or status in {429, 502, 503, 504}) and waited < len(_WAITS):
        return Remedy(
            "wait", f"Something did not answer. I try it again in {_WAITS[waited]} seconds.", seconds=_WAITS[waited]
        )
    if status == 409 and not before:
        # Somebody was quicker, or it exists already. Looking again shows which.
        return Remedy("again")
    return None


# ─── thinking about it ────────────────────────────────────────────────────────


class Word(BaseModel):
    name: str = Field(max_length=40)
    value: str = Field(max_length=1000)


class NewStep(BaseModel):
    do: str = Field(max_length=40, description="A name from the list.")
    words: list[Word] = Field(default_factory=list, max_length=8, description="The words it takes.")

    def named(self) -> dict[str, str]:
        return {one.name: one.value for one in self.words}


class Rescue(BaseModel):
    """What the cause is and how it goes on."""

    cause: str = Field(min_length=5, max_length=800, description="Why it failed, from the error and the facts.")
    say: str = Field(
        min_length=5,
        max_length=400,
        description="To the user, in one or two plain sentences: what was wrong and what you do about it.",
    )
    solvable: bool = Field(description="False when nothing on your list can put it right.")
    steps: list[NewStep] = Field(
        default_factory=list,
        max_length=12,
        description="Every step from here to the goal, with what puts it right first. Empty when it is not solvable.",
    )
    left_for_the_user: str = Field(
        default="", max_length=600, description="When it is not solvable: the one thing they have to do, exactly."
    )


def as_steps(rescue: Rescue) -> tuple[list[dict[str, Any]], list[str]]:
    draft = draft_of({"goal": "", "steps": [{"do": one.do, "with": one.named()} for one in rescue.steps]})
    return draft.steps, draft.wrong


def rescue_problems(rescue: Rescue, failed: Mapping[str, Any], agreed: Sequence[Mapping[str, Any]]) -> list[str]:
    if not rescue.solvable:
        return [] if rescue.left_for_the_user.strip() else ["`left_for_the_user` is empty although it is not solvable"]
    steps, wrong = as_steps(rescue)
    problems = [f"in `steps`: {one}" for one in wrong]
    if not steps and not wrong:
        return ["`steps` is empty although it is solvable"]
    allowed = {one["do"] for one in agreed}
    problems += [
        f"'{one['do']}' deletes something or takes a protection away, which is never done to get rid of an error"
        for one in steps
        if one["care"] == "alone" and one["do"] not in allowed
    ]
    same = steps and steps[0]["do"] == failed["do"] and steps[0]["args"] == failed["args"]
    thought = sum(t["remedy"] == "thinking" for t in failed["tries"])
    last = failed["tries"][-1]["error"] if failed["tries"] else ""
    before = [t["error"] for one in agreed if one is not failed for t in one["tries"]]
    if last and last in before and steps and steps[0]["do"] in {failed["do"], "read_project", "deploy"}:
        problems.append(
            "an earlier step ended with exactly this error, so looking once more changes nothing; name what really puts it right, "
            "or say that it is not solvable"
        )
    if same and thought > 1:
        problems.append(
            "this is what failed already, in the same words, more than once; do something different or say that it is not solvable"
        )
    return problems


def rescue_instruction(
    *,
    persona: str,
    goal: str,
    question: str,
    steps: Sequence[Mapping[str, Any]],
    at: int,
    now: str,
    project: str = "",
) -> str:
    failed = steps[at]
    listed = []
    for number, one in enumerate(steps, 1):
        words = f" {json.dumps(one['args'], ensure_ascii=False)}" if one["args"] else ""
        mark = "FAILED, this is the one" if number - 1 == at else one["state"]
        listed.append(f"{number}. [{mark}] {one['do']}{words}: {str(one['say'])[:400]}")
    tried = "\n".join(f"- {t['error'][:2500]}" for t in failed["tries"])
    return f"""{persona}

{how_to_act()}

{project}

## THE JOB YOU ARE DOING

The user said: {question}
The goal: {goal}
{chr(10).join(listed)}

{now}

## WHAT WENT WRONG

Step {at + 1}, `{failed["do"]}`, failed. Everything it said, oldest first:
{tried}

## YOUR TASK

Find out why, the way somebody does who has done this a hundred times: read the exact words of the error, compare them with the files of the project and with how things stand, and decide. "Something was guessed wrong" is no cause: name the file, the line, the folder or the setting. Then name every step that is still needed from here to the goal, with the ones that put it right first. The steps after the failed one are not kept unless you name them.

- `{failed["do"]}` with the same words is right when the steps before it change what it stumbled over, or when it was only bad luck. A `deploy` keeps its plan then. When the plan itself is wrong, use `deploy` with a `wish` that says exactly what has to be different.
- A build that failed is no reason to plan the project anew. The run has read the whole output of the build and has repaired what a file can repair, so go on from there: `deploy_again` keeps what works, and delivers only to the places that did not. Name a step before it only when something outside the project's files stands in the way.
- When the place the user chose cannot be used, the next best place is a new step, and ForgeOps asks them before it goes there.
- What was tried and failed is not tried again in the same way.
- Nothing is deleted, no protection is switched off and no rule is changed to get rid of an error.
- When only the user can put it right, such as a payment or an account that is closed, it is not solvable for you: say exactly what they have to do.
- `say` is for a person who may not know the words of the trade."""


__all__ = ["NewStep", "Remedy", "Rescue", "as_steps", "known_remedy", "rescue_instruction", "rescue_problems"]
