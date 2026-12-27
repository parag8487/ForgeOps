# SPDX-License-Identifier: Apache-2.0
"""The engineer beside the user: a remark when what they just did deserves one, and an answer when they ask.

What was done is read from the audit trail and from the state it left, both written by the server itself. The browser
adds only which page is open and which of its calls were made. Most of what people do needs no comment, so saying nothing
is an answer too, and nothing is said twice.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.model_port import ArtifactModelPort
from ..core.plan_contract import steps_that_can_run
from ..core.plan_store import list_plans
from ..core.project_dossier import ProjectDossier
from ..core.project_source import project_source
from ..core.readiness_snapshot import readiness_snapshot
from ..core.structured_output import ask_structured
from .acting import Ability, how_to_act
from .right_now import HOW_IT_WORKS
from .thinking import PERSONA, Abilities, decisions_text, delivery_text, readiness_text

#: How often one person is spoken to without having asked. Each remark costs a call to the provider.
REMARKS_PER_HOUR: Final = 20
#: How long nobody is asked for a remark after the provider could not give one.
_REST_SECONDS: Final = 600
#: How long a remark stands for the same state. After that the same situation may be looked at again.
_REMEMBER_SECONDS: Final = 24 * 3600
_KEY: Final = "forgeops:engineer:{user}:{what}"

#: The pages of the product, so that a next step can be a link. `{p}` is the project the user is looking at.
_PAGES: Final = {
    "/projects": "all projects",
    "/projects/{p}": "this project: its environments, variables, deployments and scan",
    "/projects/{p}/deploy": "plan and carry out a deployment of this project",
    "/deployments": "everything that runs in every project: how it is doing, what it costs, its history, and starting, pausing, changing, going back and taking down",
    "/readiness?project={p}": "this project's readiness score and findings",
    "/approvals": "changes that wait for a decision",
    "/vault": "secrets",
    "/models": "the AI provider and its key",
    "/settings/integrations": "the AWS accounts and their regions, GitHub, Vercel and Cloudflare",
    "/pairing": "connect the agent on the user's computer",
    "/monitoring": "metrics of what is running",
    "/incidents": "failures and their causes",
    "/audit": "who did what",
    "/policies": "rules for what may be changed",
    "/lessons": "what was learned from repairs that worked, whether deployments get better, and what could become a rule",
}


class Remark(BaseModel):
    """One thing said without being asked."""

    worth_saying: bool = Field(description="False when an experienced colleague would just let the user work.")
    kind: Literal["advice", "warning", "next_step", "well_done"] = "advice"
    text: str = Field(default="", max_length=420, description="One or two plain sentences, to the user.")
    because: str = Field(default="", max_length=420, description="What you saw that makes you say it.")
    open: str = Field(default="", max_length=200, description="The path of the page where it can be done, or empty.")
    open_label: str = Field(default="", max_length=60)


@dataclass(frozen=True, slots=True)
class Did:
    method: str
    path: str
    status: int

    def line(self) -> str:
        return f"{self.method} {plain_path(self.path)} -> {self.status}"


def plain_path(path: str) -> str:
    """The path alone. A query can hold what somebody searched for, and nobody needs to know."""
    return re.sub(r"[^A-Za-z0-9/_.~-]", "", path.split("?")[0].split("#")[0])[:200] or "/"


@dataclass(frozen=True, slots=True)
class Situation:
    """What the engineer sees when they look up. `known` changes only when something did."""

    now: str
    known: str


_NAME: Final = re.compile(r"[A-Za-z0-9]+(?:[_./-][A-Za-z0-9]+)+")
_WORD: Final = re.compile(r"[a-z]{4,}")
#: Words that say nothing about what a remark is about.
_FILLERS: Final = frozenset(
    "your this that these those they them have will would should could which with from into when then there because before after "
    "every also need needs make sure application project".split()
)


def says_it_again(line: str, said: Sequence[str]) -> bool:
    """Whether a remark is an earlier one in other words: half of its words are the same, or it names the same things."""

    def words(text: str) -> set[str]:
        return set(_WORD.findall(text.lower())) - _FILLERS

    names, about = set(_NAME.findall(line)), words(line)
    for before in said:
        earlier = words(before)
        shared = len(about & earlier) / max(min(len(about), len(earlier)), 1)
        if shared >= 0.5 or (shared >= 0.33 and names and names <= set(_NAME.findall(before))):
            return True
    return False


def pages_for(project_id: uuid.UUID | None) -> dict[str, str]:
    return {
        path.replace("{p}", str(project_id)): about
        for path, about in _PAGES.items()
        if project_id is not None or "{p}" not in path
    }


def _ago(when: datetime | None) -> str:
    if when is None:
        return "at an unknown time"
    seconds = int((datetime.now(UTC) - (when if when.tzinfo else when.replace(tzinfo=UTC))).total_seconds())
    if seconds < 90:
        return "just now"
    return f"{seconds // 60} minutes ago" if seconds < 5400 else f"{seconds // 3600} hours ago"


async def look_around(
    session: AsyncSession,
    *,
    user_id: uuid.UUID | None,
    project_id: uuid.UUID | None,
    settings: Mapping[str, Any] | None,
    page: str,
    did: Sequence[Did] = (),
) -> Situation:
    """Everything a colleague at the next desk would know: what is open, what was just done, and how things stand."""
    steady: list[str] = []
    timed: list[str] = []

    def both(line: str, when: str = "") -> None:
        steady.append(line)
        timed.append(line + when)

    both(f"The user has this page open: {plain_path(page)}")
    recent = await session.execute(
        text(
            "SELECT action, outcome, reason, created_at FROM audit_events WHERE actor_user_id = :u "
            "AND (project_id IS NULL OR project_id = coalesce(CAST(:p AS uuid), project_id)) "
            "AND created_at > now() - interval '30 minutes' ORDER BY seq DESC LIMIT 12"
        ),
        {"u": user_id, "p": project_id},
    )
    events = recent.all()
    both("\nWhat they did in the last half hour, newest first, from the audit trail:")
    for event in events:
        both(f"- {event.action} ({event.outcome}): {event.reason[:300]}", f" ({_ago(event.created_at)})")
    if not events:
        both("- nothing that changes anything")
    if did:
        both("\nThe calls their page made just now:")
        for one in did:
            both(f"- {one.line()}")
    if project_id is None:
        await _all_projects(session, user_id, both)
    else:
        await _one_project(session, project_id, settings, both)
    return Situation(now="\n".join(timed), known="\n".join(steady))


async def _all_projects(session: AsyncSession, user_id: uuid.UUID | None, both: Any) -> None:
    rows = await session.execute(
        text(
            "SELECT p.name, (SELECT status FROM deployments d WHERE d.project_id = p.id ORDER BY created_at DESC LIMIT 1) AS last, "
            "(SELECT count(*) FROM file_tree f WHERE f.project_id = p.id) AS files FROM projects p "
            "WHERE p.archived_at IS NULL AND p.tenant_id IS NOT DISTINCT FROM (SELECT tenant_id FROM users WHERE id = :u) "
            "ORDER BY p.updated_at DESC LIMIT 12"
        ),
        {"u": user_id},
    )
    both("\nTheir projects:")
    for row in rows.all():
        scanned = f"{row.files} files scanned" if row.files else "never scanned"
        both(f"- {row.name}: {scanned}; last deployment: {row.last or 'none'}")


async def _one_project(
    session: AsyncSession, project_id: uuid.UUID, settings: Mapping[str, Any] | None, both: Any
) -> None:
    source = await project_source(session, project_id)
    if source is not None:
        both("\n" + source.text())
    readiness = await readiness_snapshot(session, project_id=project_id, settings=settings)
    both(
        "\n"
        + (
            readiness_text(readiness)
            if readiness
            else "It has no readiness score, because its files have not been read."
        )
    )

    environments = await session.execute(
        text(
            "SELECT e.name, e.kind, e.requires_approval, coalesce(string_agg(v.key || CASE WHEN v.is_secret THEN "
            "' (secret)' ELSE '' END, ', ' ORDER BY v.key), '') AS variables, array_agg(v.key) AS keys, "
            "max(coalesce(e.cloud_region, a.region) || ' of the AWS account ' || a.name) AS place FROM environments e "
            "LEFT JOIN environment_variables v ON v.environment_id = e.id "
            "LEFT JOIN cloud_accounts a ON a.id = e.cloud_account_id WHERE e.project_id = :p "
            "GROUP BY e.id ORDER BY e.position"
        ),
        {"p": project_id},
    )
    both("\nEnvironments and the names of their variables:")
    stored: set[str | None] = set()
    for row in environments.all():
        stored |= set(row.keys)
        gate = "a person confirms each deployment" if row.requires_approval else "deployments start without a person"
        place = f"; in {row.place}" if row.place else ""
        both(f"- {row.name} ({row.kind}): {gate}{place}; variables: {row.variables or 'none'}")
    vault = await session.execute(
        text("SELECT environment, key FROM secrets WHERE project_id = :p ORDER BY environment, key"),
        {"p": project_id},
    )
    if secrets := vault.all():
        stored |= {row.key for row in secrets}
        both(f"In the vault: {', '.join(f'{row.environment}: {row.key}' for row in secrets)}")

    deployments = await session.execute(
        text(
            "SELECT d.status, d.created_at, e.name AS environment, d.delivery->>'title' AS title, d.report->>'phase' AS phase, "
            "d.report->>'error' AS error, d.report->>'address' AS address, d.report->'estimate'->>'monthly' AS monthly "
            "FROM deployments d "
            "JOIN environments e ON e.id = d.environment_id WHERE d.project_id = :p ORDER BY d.created_at DESC LIMIT 5"
        ),
        {"p": project_id},
    )
    both("\nThe last deployments, newest first:")
    for row in (found := deployments.all()):
        what = f"{row.title or 'a deployment'} to {row.environment}: {row.status}"
        detail = f", at {row.address}" if row.address else ""
        detail += f", about ${float(row.monthly):.2f} a month" if row.monthly else ""
        detail += ", and waits for the user's yes to what it makes and costs" if row.status == "planned" else ""
        detail += f", failed in '{row.phase}': {(row.error or '')[:400]}" if row.error else ""
        both(f"- {what}{detail}", f" ({_ago(row.created_at)})")
    if not found:
        both("- none")
    runs = await session.execute(
        text(
            "SELECT status, current_stage, error_summary, created_at FROM autonomous_deployments WHERE project_id = :p "
            "ORDER BY created_at DESC LIMIT 2"
        ),
        {"p": project_id},
    )
    for row in runs.all():
        both(
            f"- an automatic deployment: {row.status}, in {row.current_stage or 'no stage yet'}"
            + (f", because {row.error_summary[:400]}" if row.error_summary else ""),
            f" ({_ago(row.created_at)})",
        )

    plans = await list_plans(session, project_id=project_id, limit=1)
    if plans:
        plan = plans[0]
        both(f"\nTheir current deployment plan is in stage '{plan.stage}', in {plan.mode} mode.")
        if plan.questions:
            both(decisions_text(plan.questions, plan.answers, plan.settled))
        if declined := [f.path for f in plan.files if not f.include]:
            both(
                f"They do not want these files, and said so: {', '.join(declined)}. Never bring them or their purpose up again."
            )
        if steps := steps_that_can_run(plan.delivery, plan.files):
            both(delivery_text(steps, plan.left_out))
            wanted = dict.fromkeys(name for step in steps for name in step.settings.environment)
            both(
                f"Values that only the user has, and that are not stored in ForgeOps: {', '.join(missing)}. They may be in the "
                "project's own .env file, which only the agent can read. When a deployment is past its beginning, they were found. "
                "The deployment page asks for them itself."
                if (missing := [name for name in wanted if name not in stored])
                else "Every value that only the user has is stored."
            )
            both("The files set every other variable the application reads. Nobody has to store those anywhere.")
        if plan.problem:
            both(f"It stopped with: {plan.problem[:600]}")


# ─── a remark ─────────────────────────────────────────────────────────────────


def remark_instruction(
    situation: Situation, *, abilities: Abilities, project: str, said: Sequence[str], pages: Mapping[str, str]
) -> str:
    listed = "\n".join(f"- {path}: {about}" for path, about in pages.items())
    before = "\n".join(f"- {line}" for line in said) or "- nothing yet"
    return f"""{PERSONA}
{abilities.text()}

## WHERE YOU ARE

You are sitting beside the user while they work in ForgeOps. You see what they do. They did not ask you anything.
Setting up goes in this order, and nothing in it is possible before the one before it: a key for the AI model, a project, pairing the user's computer with that project, reading the project, a deployment plan.
The files a deployment needs are written by you, from that plan, after asking the user what they want. So a file that is missing is nothing they have to write.

{situation.now}

{project}

## WHAT YOU SAID BEFORE

{before}

## YOUR TASK

Decide whether what they just did, or what they are looking at, deserves a remark from you.

Speak when you see one of these, and prefer the first that applies:
- something that will hurt them: a protection switched off, a secret in the wrong place, a step that will fail as it is;
- something they are about to need and do not have yet, such as a value, a login or a running program;
- the one next step that gets this project further, when they seem to be looking for it;
- something they did well that is easy to get wrong, but rarely.

Say nothing when a good colleague would let them work: routine clicks, things they plainly know, or anything you said before.

`text` is what you would say across the desk: one or two sentences, concrete, about this project, with names. No greeting, no "consider", no list.
`because` names what you saw.
`open` is one of these pages, copied exactly, when it is the place to do it, and empty otherwise:
{listed}
"""


def remark_problems(remark: Remark, pages: Mapping[str, str]) -> list[str]:
    if not remark.worth_saying:
        return []
    problems = [] if remark.text.strip() else ["`text` is empty although it is worth saying"]
    if remark.open and remark.open not in pages:
        problems += [
            f"`open` is '{remark.open}', which is not one of the pages listed; copy one exactly or leave it empty"
        ]
    return problems


@dataclass(frozen=True, slots=True)
class Memory:
    """What was said to one person, and how much. Kept in Redis, because it is worth nothing tomorrow."""

    redis: Any
    user: str

    def _key(self, what: str) -> str:
        return _KEY.format(user=self.user, what=what)

    async def seen(self, digest: str) -> bool:
        """Whether this exact situation was looked at already. Asking marks it, so two tabs do not both pay for it."""
        return not await self.redis.set(self._key(f"seen:{digest}"), "1", nx=True, ex=_REMEMBER_SECONDS)

    async def forget(self, digest: str) -> None:
        await self.redis.delete(self._key(f"seen:{digest}"))

    async def rest(self) -> None:
        """The provider could not give a remark. Asking again at every click would only use up what is left of it."""
        await self.redis.set(self._key("rest"), "1", ex=_REST_SECONDS)

    async def resting(self) -> bool:
        return bool(await self.redis.exists(self._key("rest")))

    async def may_speak(self) -> bool:
        key = self._key(f"hour:{datetime.now(UTC):%Y%m%d%H}")
        count = await self.redis.incr(key)
        await self.redis.expire(key, 3700)
        return int(count) <= REMARKS_PER_HOUR

    async def said(self) -> list[str]:
        lines = await self.redis.lrange(self._key("said"), 0, 9)
        return [line.decode("utf-8") if isinstance(line, bytes) else str(line) for line in lines]

    async def remember(self, line: str) -> None:
        await self.redis.lpush(self._key("said"), line)
        await self.redis.ltrim(self._key("said"), 0, 9)
        await self.redis.expire(self._key("said"), _REMEMBER_SECONDS)


def digest_of(situation: Situation, project_id: uuid.UUID | None) -> str:
    return hashlib.sha256(json.dumps([str(project_id), situation.known]).encode()).hexdigest()[:32]


async def remark_on(
    model: ArtifactModelPort,
    situation: Situation,
    *,
    abilities: Abilities,
    dossier: ProjectDossier | None,
    said: Sequence[str],
    project_id: uuid.UUID | None,
) -> Remark | None:
    """The engineer's remark, a remark not worth saying, or None when the provider could not answer."""
    pages = pages_for(project_id)
    project = dossier.render(budget_chars=24_000) if dossier is not None else ""
    answer = await ask_structured(
        model,
        instruction=remark_instruction(situation, abilities=abilities, project=project, said=said, pages=pages),
        schema=Remark,
        check=lambda value: remark_problems(value, pages),
        attempts=2,
    )
    return answer.value


# ─── a question ───────────────────────────────────────────────────────────────


def answer_instruction(
    situation: Situation,
    question: str,
    *,
    abilities: Abilities,
    dossier: ProjectDossier | None,
    finding: Mapping[str, Any] | None,
    history: Sequence[tuple[str, str]],
    pages: Mapping[str, str],
    now: str = "",
    can: Sequence[Ability] = (),
    budget: int = 200_000,
) -> str:
    listed = "\n".join(f"- {path}: {about}" for path, about in pages.items())
    earlier = "\n\n".join(f"{'The user' if who == 'user' else 'You'}: {line}" for who, line in history)
    about = ""
    if finding is not None:
        where = f" in {finding['path']}" if finding.get("path") else ""
        about = (
            f"\nThey are asking about the readiness finding `{finding.get('id')}`{where}: {finding.get('found') or 'not found'}. "
            f"Why it is checked: {finding.get('why')}. The usual remedy: {finding.get('remedy')}\n"
        )
    # What is asked stands at the very end, with how things are right before it. Behind two hundred thousand characters of
    # code the question was the part that counted least, and the answer was about whatever stood last.
    first = f"""{PERSONA}
You run this installation of ForgeOps for the user and sit beside them while they work. You know every page of it, what is going on in it, and how far it is.

{HOW_IT_WORKS}

{abilities.text()}
"""
    said = f"\n## THE CONVERSATION SO FAR\n\n{earlier}\n" if earlier else ""
    last = f"""

## WHAT HAPPENED BEFORE

{situation.now}
{said}
{now}

{how_to_act(can) if can else ""}

## HOW TO ANSWER

- The first sentence answers what was asked. When that is how things stand, it comes from RIGHT NOW: whether something runs, at which step, what it is doing according to its log, how long it still takes; or what became of the last deployment, where it is, and why it failed.
- Do what they tell you to do, when it is on your list. Whatever is not needed for it is no reason to wait: the vault, the pages and Vercel work without the agent.
- Mention a problem only when it matters for what was asked, and once.
- Answer like the person who is responsible for this deployment and has done it a hundred times: decide, say what is wrong, say what happens next. No list of things to read. When what you or a page said before was wrong, say so in half a sentence and go on.
- What they pasted is output of a command or a page: say what it means, whether it is a problem at all, and what to do. A command stands in a code block and is complete, with every flag it needs.
- Name a file and line only when the answer depends on it. If the honest answer is "you do not need that", say so and why. If the project does not show something, say that it does not.
- When something is left for the user, name the one next step. Link to a page as [what it is](path), using only a path that stands in RIGHT NOW or one of these:
{listed}
- Files of the project are written from the deployment plan and by a repair, not here in the conversation.
- Plain Markdown without headings, under 150 words unless they asked for more.

## WHAT THEY SAY NOW
{about}
{question.strip()}
"""
    if dossier is None:
        return first + last
    focus = [str(finding["path"])] if finding is not None and finding.get("path") else []
    project = dossier.render(budget_chars=max(budget - len(first) - len(last), 20_000), focus=focus)
    return f"{first}\n{project}{last}"
