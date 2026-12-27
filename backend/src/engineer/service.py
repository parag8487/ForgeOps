# SPDX-License-Identifier: Apache-2.0
"""The engineer's three pieces of thinking before anything is written: ask, choose the files, write the prompt.

Each takes the whole project and everything decided so far, and returns an answer that has been checked against the
project. There is no default answer behind any of them. When the model cannot give a usable one, the caller is told why.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

from ..core.model_port import ArtifactModelPort, plain_reason, waiting_in_words
from ..core.plan_contract import (
    MAX_BRIEF_CHARS,
    Consultation,
    ConsultationAnswer,
    FileProposal,
    files_in_brief,
    included_files,
)
from ..core.plan_store import PlanState
from ..core.project_dossier import ProjectDossier
from ..core.running_port import Running
from ..core.structured_output import ask_structured, complete_when_available
from .aws import speaks_of_aws
from .checks import (
    chosen_places,
    consultation_problems,
    ground_consultation,
    in_the_right_order,
    is_at_home,
    normalise_proposal,
    proposal_problems,
    to_carry_out,
)
from .diagnosis import (
    Diagnosis,
    Failure,
    diagnosis_problems,
    known_cause,
    only_the_quote_is_wrong,
    with_a_real_quote,
    without_own_work,
)
from .improving import Improvement, improve_instruction, improvement_problems
from .thinking import (
    Abilities,
    brief_instruction,
    consult_instruction,
    diagnose_instruction,
    propose_instruction,
)

#: How much of the project one call carries. About 60,000 tokens, well inside what the hosted models read.
DEFAULT_BUDGET_CHARS: Final = 240_000


class EngineerError(Exception):
    """The engineer could not answer, in words the user can act on."""


class Watcher(Protocol):
    """Who is shown the work: `thought` is the model's own reasoning, `note` is what is happening."""

    async def thought(self, text: str) -> None: ...

    async def note(self, text: str) -> None: ...


@dataclass(slots=True)
class Outcome[T]:
    value: T
    usage: dict[str, int] = field(default_factory=dict)
    endpoint_id: str | None = None


class Engineer:
    def __init__(
        self,
        model: ArtifactModelPort,
        *,
        budget_chars: int = DEFAULT_BUDGET_CHARS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._model = model
        self._budget = budget_chars
        self._sleep = sleep

    async def consult(
        self,
        *,
        dossier: ProjectDossier,
        readiness: Mapping[str, Any],
        abilities: Abilities,
        watcher: Watcher,
        wish: str = "",
        earlier: PlanState | None = None,
    ) -> Outcome[Consultation]:
        """What this project is, what worries the engineer about it, and what the user has to decide."""
        answer = await ask_structured(
            self._model,
            instruction=consult_instruction(
                dossier, readiness, abilities, budget=self._budget, wish=wish, earlier=earlier
            ),
            schema=ConsultationAnswer,
            check=lambda value: consultation_problems(value.consultation(), dossier, closed=abilities.aws_closed),
            on_thought=watcher.thought,
            on_wait=self._waiting(watcher),
            sleep=self._sleep,
        )
        if answer.value is None:
            raise EngineerError(plain_reason(answer.failure))
        connected = {
            name
            for name, there in (
                ("github", abilities.github_connected),
                ("vercel", abilities.vercel_connected),
                ("cloudflare", abilities.cloudflare_connected),
            )
            if there
        }
        grounded = ground_consultation(answer.value.consultation(), dossier, wish=wish, connected=connected)
        return Outcome(grounded, answer.usage, answer.endpoint_id)

    async def propose(
        self, *, dossier: ProjectDossier, plan: PlanState, abilities: Abilities, watcher: Watcher
    ) -> Outcome[FileProposal]:
        """Which files are needed for what was decided, what can be switched in each, and how they are delivered."""
        findings = {
            str(c.get("id"))
            for c in plan.readiness.get("checks") or []
            if isinstance(c, Mapping) and not c.get("passed")
        }

        decided = to_carry_out(plan.questions, plan.answers)

        def settle(value: FileProposal) -> FileProposal:
            settled = normalise_proposal(value, dossier, finding_ids=findings, for_aws=speaks_of_aws(plan))
            return in_the_right_order(settled)

        answer = await ask_structured(
            self._model,
            instruction=propose_instruction(dossier, plan, abilities, budget=self._budget),
            schema=FileProposal,
            check=lambda value: proposal_problems(
                settle(value),
                dossier,
                decided=decided,
                parts=plan.understanding.services if plan.understanding else (),
                at_home=is_at_home(plan.questions, plan.answers),
                places=chosen_places(plan.questions, plan.answers),
            ),
            on_thought=watcher.thought,
            on_wait=self._waiting(watcher),
            sleep=self._sleep,
        )
        if answer.value is None:
            raise EngineerError(plain_reason(answer.failure))
        return Outcome(settle(answer.value), answer.usage, answer.endpoint_id)

    async def write_brief(
        self, *, dossier: ProjectDossier, plan: PlanState, abilities: Abilities, watcher: Watcher, attempts: int = 3
    ) -> Outcome[str]:
        """The prompt for exactly the approved files. The user reads it, and may edit it, before anything is written."""
        approved = {f.path for f in included_files(plan.files)}
        base = brief_instruction(dossier, plan, abilities, budget=self._budget)
        prompt, usage, problems = base, {}, ["no answer"]
        for _ in range(attempts):
            result = await complete_when_available(
                self._model,
                prompt,
                sleep=self._sleep,
                on_wait=self._waiting(watcher),
                on_token=_ignore,
                on_thought=watcher.thought,
                may_serve_from_cache=False,
                store_in_cache=False,
            )
            for name, count in (result.usage or {}).items():
                usage[name] = usage.get(name, 0) + count
            if not result.ok or not result.content:
                raise EngineerError(plain_reason("; ".join(result.failure_reasons)))
            brief = _unfenced(result.content)
            named = set(files_in_brief(brief))
            problems = [f"`### {p}` is missing from the Files section" for p in sorted(approved - named)]
            problems += [
                f"`### {p}` is in the Files section, and the user did not approve that file"
                for p in sorted(named - approved)
            ]
            if result.truncated or len(brief) > MAX_BRIEF_CHARS:
                problems.append("your answer was cut off by the output limit; write it shorter")
            if not problems:
                return Outcome(brief, usage, result.endpoint_id)
            prompt = (
                f"{base}\n\n## YOUR PREVIOUS PROMPT WAS NOT ACCEPTED\n\n{brief[:30_000]}\n\nWhat was wrong with it:\n"
                + "\n".join(f"- {p}" for p in problems)
                + "\n\nWrite the whole prompt again with those corrected.\n"
            )
        raise EngineerError("The prompt did not match the files you approved: " + "; ".join(problems))

    async def diagnose(
        self,
        *,
        dossier: ProjectDossier,
        plan: PlanState,
        failure: Failure,
        abilities: Abilities,
        watcher: Watcher,
        others: str = "",
    ) -> Outcome[Diagnosis]:
        """Why a deployment failed and which files have to change, or what only the user can do about it. `others` is what was
        found about this error elsewhere."""
        if (known := known_cause(failure)) is not None:
            return Outcome(known)
        good_enough: list[Diagnosis] = []

        def check(value: Diagnosis) -> list[str]:
            if only_the_quote_is_wrong(value, failure, dossier):
                good_enough.append(value)
            return diagnosis_problems(value, failure, dossier)

        answer = await ask_structured(
            self._model,
            instruction=diagnose_instruction(dossier, plan, failure, abilities, budget=self._budget, others=others),
            schema=Diagnosis,
            check=check,
            on_thought=watcher.thought,
            on_wait=self._waiting(watcher),
            sleep=self._sleep,
        )
        if answer.value is None:
            if not good_enough:
                raise EngineerError(plain_reason(answer.failure))
            # The cause and the changes were right, and only the line it was read from was not copied well. A deployment is
            # not given up for that.
            answer.value = good_enough[-1]
        settled = with_a_real_quote(without_own_work(answer.value), failure)
        return Outcome(settled, answer.usage, answer.endpoint_id)

    async def improve(
        self,
        *,
        dossier: ProjectDossier,
        plan: PlanState,
        running: Running,
        wish: str,
        abilities: Abilities,
        watcher: Watcher,
    ) -> Outcome[Improvement]:
        """What to do about something that runs: what the user wants different, or what the engineer would do."""
        answer = await ask_structured(
            self._model,
            instruction=improve_instruction(dossier, plan, running, wish, abilities, budget=self._budget),
            schema=Improvement,
            check=lambda value: improvement_problems(value, dossier, wish=wish),
            on_thought=watcher.thought,
            on_wait=self._waiting(watcher),
            sleep=self._sleep,
        )
        if answer.value is None:
            raise EngineerError(plain_reason(answer.failure))
        return Outcome(answer.value, answer.usage, answer.endpoint_id)

    @staticmethod
    def _waiting(watcher: Watcher) -> Callable[[float, str], Awaitable[None]]:
        async def say(seconds: float, reasons: str) -> None:
            await watcher.note(waiting_in_words(seconds, reasons))

        return say


async def _ignore(_text: str) -> None:
    return None


def _unfenced(text: str) -> str:
    """The Markdown itself, when the model wrapped the whole answer in a code fence."""
    body = text.strip()
    if body.startswith("```") and body.endswith("```") and body.count("\n## ") >= 1:
        body = body[body.find("\n") + 1 : -3].rstrip()
    return body
