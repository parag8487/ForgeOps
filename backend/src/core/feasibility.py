# SPDX-License-Identifier: Apache-2.0
"""Whether a deployment can work at all, asked before anything is built.

Every failure that can be known beforehand is one the user should never see. What is compared here is what the plan wants
with what is connected and what AWS allows, so it takes milliseconds. The page, a run, the button and the engineer all ask
this one place, and it always says what to do instead.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .aws_limits import closed_names, refused_by, refused_for, what_works_instead
from .aws_module import blocks, files_of
from .plan_contract import Answer, DeliveryStep, Question
from .plan_store import PlanState
from .project_source import CONNECTED_SECONDS

#: Platforms people name, and the kinds of step that can really reach each of them.
_PLATFORMS: Final[tuple[tuple[str, re.Pattern[str], frozenset[str]], ...]] = (
    ("Cloudflare", re.compile(r"\bcloudflare\b", re.I), frozenset({"cloudflare"})),
    ("Vercel", re.compile(r"\bvercel\b", re.I), frozenset({"vercel"})),
    ("Netlify", re.compile(r"\bnetlify\b", re.I), frozenset()),
    ("Render", re.compile(r"\b(?:on|to) render\b|\brender\.com\b", re.I), frozenset()),
    ("Railway", re.compile(r"\brailway\b", re.I), frozenset()),
    ("Fly.io", re.compile(r"\bfly\.io\b", re.I), frozenset()),
    ("Heroku", re.compile(r"\bheroku\b", re.I), frozenset()),
    ("Firebase", re.compile(r"\bfirebase hosting\b", re.I), frozenset()),
    ("GitHub Pages", re.compile(r"\bgithub pages\b", re.I), frozenset()),
)
#: A pipeline and a module can reach anything, and what is written down for the user as well.
_REACHES_ANYTHING: Final = frozenset({"github", "opentofu", "manual"})
_BY_AGENT: Final = frozenset({"docker", "compose", "kubernetes", "helm", "opentofu", "cloudflare"})
#: How long what AWS refused is believed. AWS opens a new account at some moment, and does not say so.
LOOK_AGAIN_AFTER: Final = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class Obstacle:
    """One reason why it cannot work, and what to do about it."""

    code: str
    what: str
    instead: str
    #: The page where that is done.
    path: str = ""
    label: str = ""

    def text(self) -> str:
        return f"{self.what} {self.instead}".strip()

    def as_json(self) -> dict[str, Any]:
        page = {"path": self.path, "label": self.label} if self.path else None
        return {"code": self.code, "what": self.what, "instead": self.instead, "open": page}


@dataclass(frozen=True, slots=True)
class Verdict:
    obstacles: tuple[Obstacle, ...] = ()
    #: An account whose refusal is old enough to be asked about once more before it is believed.
    look_again: uuid.UUID | None = None

    def text(self) -> str:
        return "\n".join(one.text() for one in self.obstacles)


def another_platform(step: DeliveryStep) -> str | None:
    """The platform a step is named after, when its kind goes somewhere else. Nobody should be told Cloudflare and get Vercel."""
    if step.kind in _REACHES_ANYTHING:
        return None
    # Only the title says where it goes. The description may compare it with another place.
    named = [(name, kinds) for name, words, kinds in _PLATFORMS if words.search(step.title)]
    if not named or any(step.kind in kinds for _, kinds in named):
        return None
    return named[0][0]


def closed_choices(
    questions: Iterable[Question], answers: Mapping[str, Answer], closed: Collection[str]
) -> Iterator[tuple[Question, str, list[str]]]:
    """Answers the user gave that need something AWS refuses: the question, what was chosen, and what is refused."""
    for question in questions:
        answer = answers.get(question.id)
        if answer is None or question.topic not in {"target", "data", "exposure"}:
            continue
        for option in question.options:
            if option.id in answer.choice:
                names = [name for name in closed if re.search(rf"\b{re.escape(name)}\b", option.label)]
                if names:
                    yield question, option.label, names


async def check_plan(
    session: AsyncSession,
    *,
    plan: PlanState,
    environment_id: uuid.UUID | None = None,
    steps: Sequence[DeliveryStep] | None = None,
    user_id: uuid.UUID | None = None,
) -> Verdict:
    """Everything that would stop this plan, as far as it can be known without starting it."""
    steps = plan.delivery if steps is None else steps
    found: list[Obstacle] = []
    look_again = None
    deploy = f"/projects/{plan.project_id}/deploy"
    for step in steps:
        if (named := another_platform(step)) is not None:
            found.append(
                Obstacle(
                    "another-platform",
                    f"'{step.title}' would not go to {named}: the step is of the kind '{step.kind}'.",
                    "Let the engineer choose the files again, and it plans the step for the right place.",
                    deploy,
                    "Back to the plan",
                )
            )
    kinds = {step.kind for step in steps}
    if kinds & _BY_AGENT and not await _agent_there(session, plan.project_id):
        found.append(
            Obstacle(
                "no-agent",
                "The ForgeOps agent on your computer is not connected, and it is what builds and delivers this.",
                "Start it with `forgeops-agent run`, or connect the computer.",
                f"/pairing?project={plan.project_id}",
                "Connect the computer",
            )
        )
    if "cloudflare" in kinds and (old := await _agent_before(session, plan.project_id, (0, 2, 3))):
        found.append(
            Obstacle(
                "old-agent",
                f"The agent on your computer is version {old}, and it cannot publish on Cloudflare Pages yet.",
                "The page Pairing has the newer one: download it there, run the install command beside it, start the agent again, and go on.",
                f"/pairing?project={plan.project_id}",
                "Pairing",
            )
        )
    if user_id is not None:
        found += [one async for one in _missing_logins(session, kinds, user_id)]
    to_aws = [step for step in steps if step.settings.cloud == "aws"]
    account = await _account(session, plan=plan, environment_id=environment_id)
    if account is not None and (to_aws or plan.stage in {"consulted", "answered"}):
        refused = refused_by(account["seen"])
        if to_aws:
            bodies = await _module_files(session, plan)
            types = {
                b.type
                for step in to_aws
                for path, body in files_of(step, bodies).items()
                for b in blocks(path, body)
                if b.kind == "resource"
            }
            needs = refused_for(types, refused)
            if not types:  # nothing is written yet, so the words of the plan have to do
                said = " ".join(f"{s.title} {s.what_happens}" for s in to_aws)
                needs = [n for n in sorted(closed_names(refused)) if re.search(rf"\b{re.escape(n)}\b", said)]
        else:
            needs = sorted(
                {
                    n
                    for _, _, names in closed_choices(plan.questions, plan.answers, closed_names(refused))
                    for n in names
                }
            )
        if needs:
            found.append(
                Obstacle(
                    "closed-in-aws",
                    f"AWS does not let '{account['name']}' use {', '.join(needs)} yet, and this plan needs that. AWS opens it for a "
                    "new account by itself, usually within a day, or after you have answered an e-mail from AWS.",
                    f"{what_works_instead(refused)}.",
                    deploy,
                    "Choose another place",
                )
            )
            if account["seen_at"] is None or datetime.now(UTC) - account["seen_at"] > LOOK_AGAIN_AFTER:
                look_again = account["id"]
        if to_aws and account["problem"]:
            found.append(
                Obstacle(
                    "aws-sign-in",
                    f"AWS did not let us in with '{account['name']}': {str(account['problem'])[:300]}",
                    "Sign in again.",
                    "/settings/integrations",
                    "Open the account",
                )
            )
            look_again = account["id"]
    return Verdict(tuple(found), look_again)


async def _agent_there(session: AsyncSession, project_id: uuid.UUID) -> bool:
    return bool(
        await session.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM agent_devices WHERE project_id = :p AND status = 'active' "
                "AND last_seen > now() - make_interval(secs => :s))"
            ),
            {"p": project_id, "s": CONNECTED_SECONDS},
        )
    )


async def _agent_before(session: AsyncSession, project_id: uuid.UUID, wanted: tuple[int, ...]) -> str:
    """The version of the project's agent when it is older than `wanted`. One that does not say so is not judged."""
    version = str(
        await session.scalar(
            text(
                "SELECT agent_version FROM agent_devices WHERE project_id = :p AND status = 'active' "
                "ORDER BY last_seen DESC NULLS LAST LIMIT 1"
            ),
            {"p": project_id},
        )
        or ""
    )
    numbers = re.match(r"v?(\d+)\.(\d+)\.(\d+)", version)
    return version if numbers and tuple(map(int, numbers.groups())) < wanted else ""


async def _missing_logins(session: AsyncSession, kinds: Collection[str], user_id: uuid.UUID) -> Any:
    looked = {
        "github": ("GitHub", "SELECT 1 FROM github_account_links WHERE user_id = CAST(:u AS uuid)"),
        "vercel": ("Vercel", "SELECT 1 FROM provider_credentials WHERE key_ref = 'vercel:' || CAST(:u AS text)"),
        "cloudflare": (
            "Cloudflare",
            "SELECT 1 FROM provider_credentials WHERE key_ref = 'cloudflare:' || CAST(:u AS text)",
        ),
    }
    for kind, (name, query) in looked.items():
        if kind in kinds and (await session.execute(text(query), {"u": str(user_id)})).first() is None:
            yield Obstacle(
                f"no-{kind}",
                f"The plan goes to {name}, and no {name} account is connected.",
                f"Connect {name} first.",
                "/settings/integrations",
                f"Connect {name}",
            )


async def _account(
    session: AsyncSession, *, plan: PlanState, environment_id: uuid.UUID | None
) -> Mapping[str, Any] | None:
    """The AWS account of the environment, or the only one that could be meant."""
    rows = (
        (
            await session.execute(
                text(
                    "SELECT a.id, a.name, a.seen, a.seen_at, a.problem, e.id IS NOT NULL AS chosen FROM cloud_accounts a "
                    "JOIN projects p ON p.id = :p AND p.tenant_id IS NOT DISTINCT FROM a.tenant_id "
                    "LEFT JOIN environments e ON e.cloud_account_id = a.id AND e.project_id = p.id "
                    "AND e.id = coalesce(CAST(:e AS uuid), e.id) WHERE a.account IS NOT NULL ORDER BY chosen DESC"
                ),
                {"p": plan.project_id, "e": environment_id},
            )
        )
        .mappings()
        .all()
    )
    chosen = [row for row in rows if row["chosen"]]
    return chosen[0] if chosen else rows[0] if len(rows) == 1 else None


async def _module_files(session: AsyncSession, plan: PlanState) -> dict[str, str]:
    """The module as it is in the project, with what was written for this plan and is not there yet."""
    rows = await session.execute(
        text(
            "SELECT t.path, c.content FROM file_tree t JOIN file_contents c ON c.file_id = t.id "
            "WHERE t.project_id = :p AND t.path LIKE '%.tf'"
        ),
        {"p": plan.project_id},
    )
    return {str(row.path): str(row.content) for row in rows} | {
        k: v for k, v in plan.drafts.items() if k.endswith(".tf")
    }
