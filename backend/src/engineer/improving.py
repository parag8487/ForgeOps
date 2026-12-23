# SPDX-License-Identifier: Apache-2.0
"""Changing what already runs: what the user wants different, or what an engineer would do about it after looking at how busy
it is and what it costs.

It ends in the same place as a repair. The user picks the ideas, the files they concern are written again, and the
deployment is worked out, priced and agreed to like any other.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from pydantic import BaseModel, Field

from ..core.plan_contract import Slug, path_problem
from ..core.plan_store import PlanState
from ..core.project_dossier import ProjectDossier
from ..core.running_port import Running
from ..secrets.redaction import redact_source
from .diagnosis import Change
from .thinking import Abilities, context_of, delivery_text

#: How a figure the agent measured is said. Everything is about the last two weeks.
_FIGURES: Final = {
    "cpu_average": "processor {:.0f} % on average",
    "cpu_most": "{:.0f} % at most",
    "memory_average": "memory {:.0f} % on average",
    "memory_most": "{:.0f} % at most",
    "calls": "{:,.0f} calls",
    "errors": "{:,.0f} errors",
    "milliseconds_average": "{:.0f} ms each",
    "connections_most": "{:.0f} connections at most",
    "unhealthy_most": "{:.0f} targets out of order at most",
    "cpu_percent": "processor {:.1f} % now",
}


class Idea(BaseModel):
    id: Slug
    title: str = Field(min_length=4, max_length=160, description="What would be done, in a few words.")
    why: str = Field(
        max_length=900,
        description="What it brings here, with the figures that show it. What it takes away, if anything.",
    )
    saves_monthly: float | None = Field(
        default=None, description="US dollars a month. Negative when it costs more. Null when nobody can say."
    )
    while_it_changes: str = Field(
        default="",
        max_length=400,
        description="What users of the application notice while it is done. Empty when nothing.",
    )
    recommended: bool
    changes: list[Change] = Field(default_factory=list, max_length=8)
    new_plan: bool = Field(
        default=False,
        description="True when it needs another image, another kind of delivery or another platform. It is then planned anew, "
        "and `changes` stays empty.",
    )


class Improvement(BaseModel):
    summary: str = Field(max_length=900, description="Your answer in two or three sentences, for the owner.")
    ideas: list[Idea] = Field(default_factory=list, max_length=8)


def running_text(running: Running) -> str:
    """How it is now, in the words a person would use for it."""
    lines = [
        "# WHAT RUNS NOW",
        "",
        f"'{running.title}' in the environment {running.environment}, deployed {running.since[:16]}, {running.status}.",
        f"Its files: {', '.join(running.files) or 'not known'}.",
    ]
    if address := running.now.get("address") or running.report.get("address"):
        silent = running.now.get("silent")
        lines.append(f"Address: {address}{f', which does not answer now: {silent}' if silent else ''}")
    for part in running.now.get("parts") or []:
        figures = [
            said.format(float(value))
            for name, said in _FIGURES.items()
            if (value := (part.get("figures") or {}).get(name)) is not None
        ]
        busy = f". In two weeks: {', '.join(figures)}" if figures else ""
        lines.append(f"- {part.get('address') or part.get('name')} ({part.get('type')}): {part.get('state')}{busy}")
    if running.unseen:
        lines.append(f"How it is doing at this moment could not be seen: {running.unseen}")
    estimate = running.report.get("estimate") or {}
    if estimate.get("monthly") is not None:
        lines += ["", f"By AWS's price list it costs ${float(estimate['monthly']):.2f} a month before traffic:"]
        lines += [
            f"- {c.get('address')}: {c.get('what')}, ${float(c.get('dollars') or 0):.2f}"
            for c in estimate.get("costs") or []
        ]
        lines += [
            f"- by use, {c.get('address')}: {c.get('what')}, ${float(c.get('dollars') or 0):g} a {c.get('unit')}"
            for c in estimate.get("by_use") or []
        ]
        if left := estimate.get("not_priced"):
            lines.append(f"Not in the price: {', '.join(map(str, left))}.")
    bill = running.now.get("bill") or {}
    for month in bill.get("months") or []:
        services = ", ".join(
            f"{s.get('name')} ${float(s.get('dollars') or 0):.2f}" for s in month.get("services") or []
        )
        lines.append(
            f"Really billed from {month.get('from')}: ${float(month.get('dollars') or 0):.2f} ({services or 'nothing'})"
        )
    if bill.get("waiting"):
        lines.append(str(bill["waiting"]))
    return redact_source("\n".join(lines))[0]


def improve_instruction(
    dossier: ProjectDossier, plan: PlanState, running: Running, wish: str, abilities: Abilities, *, budget: int
) -> str:
    asked = (
        f'The owner says what should be different: "{wish.strip()}"\n\nThe first idea does exactly that. Others are there only '
        "when there is a better way to the same end, or when something has to be known before."
        if wish.strip()
        else "The owner asks what you would do about it. Look for what costs more than it has to, what will fail one day, and what "
        "is not safe, in this order of worth to them. Say nothing about what is good enough: no idea at all is a good answer."
    )
    parts = [
        context_of(plan, abilities),
        delivery_text(plan.delivery) if plan.delivery else "",
        running_text(running),
        f"""## YOUR TASK

{asked}

- This deployment works. Every idea is worth the trouble of touching it, and says what users notice while it is done.
- Argue with what was measured and with the prices above. Two weeks of 4 % are a reason for a smaller size, and one day of them is not. Leave room for the most that was measured, not for the average.
- `saves_monthly` is worked out from those prices. Leave it null rather than guess.
- `changes` names the files that are written again and says precisely what is different in each, for somebody who was not here. Everything else in them stays.
- Never save on what protects data or users: backups, encryption, a health check, a user without privileges.
- What was decided by the owner stays decided. Where an idea goes against it, say so.
""",
    ]
    head = "\n\n".join(p for p in parts if p)
    focus = [*running.files, *dossier.deployment_files]
    return f"{head}\n\n{dossier.render(budget_chars=max(budget - len(head), 20_000), focus=focus)}"


def improvement_problems(value: Improvement, dossier: ProjectDossier, *, wish: str) -> list[str]:
    problems = []
    if wish.strip() and not value.ideas:
        problems.append("the owner asked for something, and there is no idea that does it")
    ids = [idea.id for idea in value.ideas]
    problems += [f"the id '{i}' is used twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
    for idea in value.ideas:
        if idea.new_plan == bool(idea.changes):
            problems.append(
                f"'{idea.id}' needs either `changes` that say which file becomes how, or `new_plan`, and not both"
            )
        for change in idea.changes:
            if (reason := path_problem(change.path)) is not None:
                problems.append(f"'{change.path}' cannot be written: {reason}")
            current = dossier.by_path.get(change.path)
            if current is not None and current.redacted:
                problems.append(
                    f"'{change.path}' cannot be rewritten: it holds a secret that was removed before you saw it"
                )
    return problems


def changes_of(ideas: Sequence[Mapping[str, Any]], chosen: Sequence[str]) -> list[dict[str, str]]:
    """What the chosen ideas change, with one entry for each file."""
    merged: dict[str, list[str]] = {}
    for idea in ideas:
        if idea.get("id") in chosen:
            for change in idea.get("changes") or []:
                merged.setdefault(str(change["path"]), []).append(re.sub(r"\s+", " ", str(change["why"])).strip())
    return [{"path": path, "why": " ".join(whys)} for path, whys in merged.items()]
