# SPDX-License-Identifier: Apache-2.0
"""What the engineer can do when it is told to, and how an answer says so.

Each thing is one call of an endpoint that a page of ForgeOps uses too, made by the user's own browser with the user's own
rights. So the rules, the approvals and the audit trail are the same as for a click, and the engineer can do nothing the
user could not. The list is closed. What is on it depends on how things stand, so nothing impossible is offered.

Three kinds of thing go at once when the user asked for them: opening a page, reading the project, and filling in values
that are missing. They cost nothing and overwrite nothing. Everything else is put to the user as a button.
"""

from __future__ import annotations

import json
import re
import secrets
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.deployed import LEFT_SOMETHING
from ..core.plan_contract import steps_that_can_run
from ..core.plan_store import PlanState

#: How the vault names each kind of environment.
_VAULT: Final = {"development": "dev", "test": "test", "staging": "staging", "production": "prod"}
#: The end of an answer that does something: a fence of its own, so it can be told from text.
FENCE: Final = "```do"
_BLOCK: Final = re.compile(r"```do\s*\n(.*?)(?:```|\Z)", re.S)
_MOST: Final = 6


@dataclass(frozen=True, slots=True)
class Ability:
    """One thing that can be done now."""

    name: str
    #: For the engineer: when it is the right thing, and what it does.
    about: str
    #: Names the engineer may choose from, and what they are called. Empty when there is nothing to choose.
    choices: tuple[str, ...] = ()
    #: What is needed to carry it out. The engineer never sees it.
    facts: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Action:
    """One thing the page does or offers. `calls` are made one after another, each to an endpoint the pages use."""

    label: str
    calls: tuple[Mapping[str, Any], ...] = ()
    #: Where the user is taken, now or after the calls.
    go: str = ""
    #: The user presses a button first.
    ask: bool = True
    #: What is said when it is done.
    done: str = ""

    def as_json(self) -> dict[str, Any]:
        return {
            "id": secrets.token_hex(6),
            "label": self.label,
            "calls": [dict(one) for one in self.calls],
            "go": self.go,
            "ask": self.ask,
            "done": self.done,
        }


def missing_values(plan: PlanState | None, stored: set[str]) -> list[str]:
    """The values this plan needs from the user that are not in ForgeOps."""
    if plan is None:
        return []
    steps = steps_that_can_run(plan.delivery, plan.files)
    return [n for n in dict.fromkeys(name for step in steps for name in step.settings.environment) if n not in stored]


async def abilities_now(
    session: AsyncSession, *, project_id: uuid.UUID | None, plan: PlanState | None, pages: Mapping[str, str]
) -> list[Ability]:
    found = [Ability("open_page", "take the user to a page, when they want to go there", tuple(pages))]
    if project_id is None:
        return found
    environment = (
        await session.execute(
            text("SELECT id, name, kind FROM environments WHERE project_id = :p ORDER BY position LIMIT 1"),
            {"p": project_id},
        )
    ).first()
    kind = str(environment.kind) if environment else "development"
    vault = _VAULT.get(kind, "dev")
    stored = {
        str(key)
        for key in (
            await session.execute(
                text(
                    "SELECT key FROM secrets WHERE project_id = :p AND environment = :v UNION SELECT v.key FROM "
                    "environment_variables v WHERE v.environment_id = CAST(:e AS uuid)"
                ),
                {"p": project_id, "v": vault, "e": environment.id if environment else None},
            )
        ).scalars()
    }
    if absent := missing_values(plan, stored):
        found.append(
            Ability(
                "store_placeholders",
                "write made-up test values into the vault for values that are missing, when the user asks for dummy, test or "
                f"placeholder values. `names` are the ones to fill in; leave it out for all of them. They go to '{vault}'. The "
                "application starts with them, and what really needs the service behind a key does not work until the real one is there",
                tuple(absent),
                {"vault": vault, "project_id": str(project_id)},
            )
        )
    found.append(
        Ability("read_project", "have the agent read the project's files again", (), {"project_id": str(project_id)})
    )
    run = (
        await session.execute(
            text(
                "SELECT id, status FROM autonomous_deployments WHERE project_id = :p ORDER BY created_at DESC LIMIT 1"
            ),
            {"p": project_id},
        )
    ).first()
    if run is not None and run.status == "running":
        found.append(
            Ability(
                "stop_deployment",
                "stop the deployment that is running",
                (),
                {"project_id": str(project_id), "run": str(run.id)},
            )
        )
    elif run is not None and run.status in {"failed", "rolled_back"}:
        found.append(
            Ability(
                "deploy_again",
                "start the deployment that failed once more, with the files and values as they are now",
                (),
                {"project_id": str(project_id), "run": str(run.id)},
            )
        )
    rows = await session.execute(
        text(
            "SELECT * FROM (SELECT DISTINCT ON (d.environment_id, d.delivery ->> 'kind', d.manifests ->> 0) d.id, e.name, "  # noqa: S608
            f"d.delivery ->> 'kind' AS kind, d.delivery ->> 'title' AS title, {LEFT_SOMETHING} AS there FROM deployments d "
            "JOIN environments e ON e.id = d.environment_id WHERE d.project_id = :p AND d.status <> 'discarded' "
            "ORDER BY d.environment_id, d.delivery ->> 'kind', d.manifests ->> 0, d.created_at DESC) one WHERE there"
        ),
        {"p": project_id},
    )
    if running := {f"{row.title or row.kind} in {row.name}": row for row in rows.all()}:
        facts = {
            "project_id": str(project_id),
            "rows": {
                name: {"id": str(row.id), "environment": row.name, "kind": row.kind} for name, row in running.items()
            },
        }
        found += [
            Ability("take_down", "remove everything a deployment has made, for good", tuple(running), facts),
            Ability("restart", "start a deployment's containers or services again", tuple(running), facts),
            Ability("pause", "stop a deployment for now, and keep what is stored", tuple(running), facts),
        ]
    return found


def how_to_act(abilities: Sequence[Ability]) -> str:
    """What the engineer is told about it."""
    listed = []
    for one in abilities:
        choice = f" `names`: {json.dumps(list(one.choices))}" if one.choices and one.name != "open_page" else ""
        path = " `names`: one of the paths listed above" if one.name == "open_page" else ""
        listed.append(f"- {one.name}: {one.about}.{choice}{path}")
    return f"""## WHAT YOU CAN DO FOR THEM

You can do these things yourself. When the user tells you to do one, do it: never send them to a page for something on this list.
{chr(10).join(listed)}

To do something, end your answer with this block and nothing after it:
{FENCE}
{{"actions": [{{"do": "name", "names": ["..."], "asked": true}}]}}
```
`asked` is true only when the user told you to do exactly that in THIS message. When it is your own idea, `asked` is false and they get a button for it. Never write the block for something that is not on the list, and never say that you have done something that has no block. In the text say in a few words what happens now, such as "I am filling them in"; ForgeOps itself reports when it is done. Names of values are fine in the text, and a value itself never is."""


def visible_part(answer: str) -> str:
    """The answer without the block."""
    return answer.split(FENCE, 1)[0].rstrip()


class AsItIsWritten:
    """Passes an answer on while it is being written, and holds back what may be the beginning of the block."""

    def __init__(self) -> None:
        self._all = ""
        self._shown = 0

    def feed(self, more: str) -> str:
        self._all += more
        end = self._all.find(FENCE)
        if end < 0:
            end = len(self._all)
            tail = self._all[-len(FENCE) :]
            for size in range(min(len(FENCE), len(tail)), 0, -1):
                if FENCE.startswith(tail[-size:]):
                    end -= size
                    break
        new = self._all[self._shown : end]
        self._shown = max(self._shown, end)
        return new


def actions_of(answer: str, abilities: Sequence[Ability]) -> list[Action]:
    """What an answer wants done, as far as it is on the list. Anything else in it is left out."""
    match = _BLOCK.search(answer)
    if match is None:
        return []
    try:
        wanted = json.loads(match.group(1).strip())
    except ValueError:
        return []
    items = wanted.get("actions") if isinstance(wanted, Mapping) else wanted
    if not isinstance(items, list):
        return []
    by_name, found = {one.name: one for one in abilities}, []
    for item in items[:_MOST]:
        if not isinstance(item, Mapping) or (ability := by_name.get(str(item.get("do")))) is None:
            continue
        given = item.get("names")
        names = [str(n) for n in given] if isinstance(given, list) else [str(given)] if isinstance(given, str) else []
        found += _action(ability, names, asked=item.get("asked") is True)
    return found


def _action(ability: Ability, names: Sequence[str], *, asked: bool) -> list[Action]:
    facts = ability.facts
    chosen = [n for n in names if n in ability.choices]
    project = f"/projects/{facts.get('project_id')}"
    if ability.name == "open_page":
        return [Action("Open the page", go=chosen[0], ask=not asked)] if chosen else []
    if ability.name == "store_placeholders":
        chosen = chosen or list(ability.choices)
        calls = tuple(
            {
                "method": "POST",
                "path": "/secrets",
                "body": {
                    "project_id": facts["project_id"],
                    "environment": facts["vault"],
                    "key": name,
                    "value": placeholder(name),
                },
            }
            for name in chosen
        )
        told = f"Test values for {', '.join(chosen)} are in the vault ({facts['vault']}). Replace them there when you have the real ones."
        return [Action(f"Fill in test values for {', '.join(chosen)}", calls, ask=not asked, done=told)]
    if ability.name == "read_project":
        call = {"method": "POST", "path": f"{project}/scan", "body": None}
        return [Action("Read the project again", (call,), ask=not asked, done="The project was read again.")]
    if ability.name == "stop_deployment":
        run = f"{project}/autonomous-deploy/{facts['run']}"
        return [
            Action(
                "Stop the deployment",
                ({"method": "POST", "path": f"{run}/cancel", "body": None},),
                done="It is being stopped.",
            )
        ]
    if ability.name == "deploy_again":
        run = f"{project}/autonomous-deploy"
        calls = (
            {"method": "POST", "path": f"{run}/{facts['run']}/retry", "body": None, "keep": "id"},
            {"method": "POST", "path": f"{run}/{{id}}/start", "body": None},
        )
        return [Action("Deploy it again", calls, go=f"{run}/{{id}}", done="It has started.")]
    if ability.name in {"take_down", "restart", "pause"}:
        return [_on_a_deployment(ability.name, name, facts["rows"][name], project) for name in chosen[:3]]
    return []


def _on_a_deployment(what: str, name: str, row: Mapping[str, str], project: str) -> Action:
    page = f"{project}/deployments/{row['id']}"
    if what == "take_down":
        call = {"method": "POST", "path": f"{page}/take-down", "body": {"confirm": row["environment"]}}
        return Action(f"Take down '{name}'", (call,), go="/deployments", done="It is being taken down.")
    label = "Restart" if what == "restart" else "Pause"
    call = {"method": "POST", "path": f"{page}/actions", "body": {"action": what}}
    return Action(f"{label} '{name}'", (call,), done=f"Asked for: {label.lower()}.")


_ONLY_RANDOM: Final = re.compile(
    r"SECRET|PASSW(?:OR)?D|SALT|PEPPER|SIGNING|ENCRYPTION|SESSION|JWT|(?:^|_)APP_KEY$", re.I
)


def placeholder(name: str) -> str:
    """A made-up value an application accepts: an address where one is expected, and enough random letters for a secret."""
    upper = name.upper()
    if re.search(r"(?:DATABASE|POSTGRES|PG).*(?:URL|URI|DSN)", upper):
        return "postgresql://localhost:5432/placeholder"
    if re.search(r"MONGO.*(?:URL|URI|DSN)", upper):
        return "mongodb://localhost:27017/placeholder"
    if re.search(r"REDIS.*(?:URL|URI)", upper):
        return "redis://localhost:6379"
    if re.search(r"(?:URL|URI|ORIGIN|ENDPOINT)$", upper):
        return "http://localhost:3000"
    if re.search(r"(?:EMAIL|MAIL_FROM|_USER|USERNAME)$", upper):
        return "placeholder@example.com"
    if upper.endswith("PORT"):
        return "3000"
    if re.search(r"(?:_ID|REGION|BUCKET|NAME|HOST)$", upper):
        return f"placeholder-{upper.lower().replace('_', '-')}"
    if _ONLY_RANDOM.search(upper) and not re.search(r"API|CLIENT|TOKEN|GMAIL|SMTP", upper):
        return secrets.token_urlsafe(32)
    if upper.startswith("ABLY"):  # its library refuses a key that is not made of these three parts
        return "placeholder.placeholder:placeholder"
    return f"placeholder-{upper.lower().replace('_', '-')}"
