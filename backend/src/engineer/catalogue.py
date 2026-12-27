# SPDX-License-Identifier: Apache-2.0
"""Everything the engineer can do, what it is told about it, and how its words become the steps of a job."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from .abilities import accounts, deploying, keeping, projects, values
from .acting import FENCE
from .doing import Ability, Care

CATALOGUE: Final[Mapping[str, Ability]] = {
    one.name: one
    for one in (
        *projects.ABILITIES,
        *values.ABILITIES,
        *accounts.ABILITIES,
        *deploying.ABILITIES,
        *keeping.ABILITIES,
    )
}
#: The most steps of one job. Whoever wants more says so in two sentences.
MOST_STEPS: Final = 20
_LONGEST: Final = 1000

#: What changes something and is not in the catalogue, with the reason. A new endpoint stands here or gets an ability.
NOT_DONE: Final[Mapping[str, str]] = {
    "/api/v1/auth/": "Signing in and out is the user's.",
    "/api/v1/engineer/": "The engineer's own.",
    "/api/v1/agents/pair/exchange": "The agent calls it.",
    "/api/v1/agents/self/abandon": "The agent calls it.",
    "/api/v1/agents/pairing-codes": "The code is shown once, on the page where the user needs it.",
    "/api/v1/agents/uninstall": "Removing the program from a computer is done at that computer.",
    "/api/v1/analysis/": "The agent and the checks call it.",
    "/api/v1/argocd/webhook": "The cluster calls it.",
    "/api/v1/projects/{project_id}/argocd/sync": "Argo CD brings its own applications up to date.",
    "/api/v1/mcp": "Another program's way in.",
    "/api/v1/ai/": "Keys and model servers are entered by the user.",
    "/api/v1/integrations/github/token": "A token is entered by the user.",
    "/api/v1/integrations/github/connect": "Signing in is the user's.",
    "/api/v1/integrations/vercel/token": "A token is entered by the user.",
    "/api/v1/integrations/vercel/test": "Looking whether it works; the page does it.",
    "/api/v1/integrations/cloudflare/token": "A token is entered by the user.",
    "/api/v1/approvals/": "A decision of a person, which is the point of it.",
    "/api/v1/projects/{project_id}/deployments/{deployment_id}/apply": "Saying yes to costs is the user's.",
    "/api/v1/projects/{project_id}/deployments/{deployment_id}/turn-down": "Saying no to costs is the user's.",
    "/api/v1/projects/{project_id}/deployments": "`deploy` goes through a run, which looks after it.",
    "/api/v1/projects/{project_id}/autonomous-deploy/{run_id}/reconcile": "A run does it by itself.",
    "/api/v1/projects/{project_id}/cloud/accounts": "Signing in to AWS is the user's.",
    "/api/v1/projects/{project_id}/cloud/sign-in": "Signing in to AWS is the user's.",
    "/api/v1/projects/{project_id}/cloud/accounts/{account_id}/prepare": "A deployment does it by itself.",
    "/api/v1/cloud/accounts/{account_id}": "Accounts are kept on their own page.",
    "/api/v1/commands/": "Another way of saying things to ForgeOps.",
    "/api/v1/generation/runs": "`deploy` has the files written.",
    "/api/v1/incidents/{incident_id}/heal/propose": "`heal_incident` does what it proposes.",
    "/api/v1/learning/preferences/{preference_id}": "`remember` and `forget`.",
    "/api/v1/lessons/{lesson_id}/rule": "Agreeing to a rule is the user's.",
    "/api/v1/monitoring/query": "It only reads.",
    "/api/v1/plans/{plan_id}/files": "`deploy` takes the files as proposed; adjusting them is what 'Step by step' is for.",
    "/api/v1/plans/{plan_id}/ideas": "The user picks among ideas.",
    "/api/v1/plans/{plan_id}/prompt": "`deploy` uses the prompt as written.",
    "/api/v1/plans/{plan_id}/values": "`deploy` asks about missing values itself.",
    "/api/v1/policies/try": "The page tries a rule; `write_rule` does it as well.",
    "/api/v1/projects/import/github": "`add_project` uses the account that is connected.",
    "/api/v1/projects/{project_id}/clone": "`read_project` fetches what is missing.",
    "/api/v1/projects/{project_id}/scan": "`read_project`.",
    "/api/v1/projects/{project_id}/docker/images/actions": "Images are made and removed by deployments.",
    "/api/v1/projects/{project_id}/fix": "A run looks for the cause by itself.",
    "/api/v1/projects/{project_id}/improve": "`deploy` with a wish.",
    "/api/v1/projects/{project_id}/knowledge/ask": "The chat answers questions.",
    "/api/v1/projects/{project_id}/learning/": "Pages report what was changed by hand.",
    "/api/v1/secrets/{secret_id}": "A new value is entered by the user; `delete_value` deletes.",
    "/projects/{project_id}/pipelines/": "The older way to deploy, without a plan.",
}


def how_to_act(around: str = "") -> str:
    """What the engineer is told about it."""
    listed = []
    for one in CATALOGUE.values():
        words = "; ".join(
            f"`{name}`{' (needed)' if name in one.must else ''}: {what}" for name, what in one.takes.items()
        )
        listed.append(f"- {one.name}: {one.about}.{f' With {words}.' if words else ''}")
    return f"""## WHAT YOU CAN DO FOR THEM

You carry things out in ForgeOps yourself, and they watch you do it. When the user tells you to do something, do it: never send them to a page for something on this list, and never explain how they could do it.
{chr(10).join(listed)}
{around}
To do something, end your answer with this block and nothing after it:
{FENCE}
{{"goal": "what is to be reached, in a few words", "asked": true, "steps": [{{"do": "name", "with": {{"word": "value"}}}}]}}
```
- Put all of it into one block: every step that is needed to reach what they want, in order, and nothing they did not ask for. You are asked again only when something goes wrong.
- `asked` is true only when the user told you to do this in THIS message. When it is your own idea, it is false, and they get a button for it.
- What a step needs before it, such as a connected computer or account, is put before it by ForgeOps. A step waits until it is really finished. Do not add steps that only look or open a page, unless the page is what they want.
- Names of projects, environments and deployments are copied exactly as they stand above.
- A value never stands in the block when it is secret: for those there is `enter_values`.
- In the text, say in one or two sentences what you are doing now, as something that begins and not as something done. ForgeOps shows each step and what came of it. If something they want is not possible, say so first, and what works instead. Never say that you did something that has no block, and never write a block for something that is not on the list."""


# ─── from words to steps ──────────────────────────────────────────────────────


@dataclass(slots=True)
class Draft:
    """What a job is made from."""

    goal: str
    asked: bool
    steps: list[dict[str, Any]] = field(default_factory=list)
    #: What was wrong with it, for the model to put right.
    wrong: list[str] = field(default_factory=list)


def step(name: str, args: Mapping[str, str] | None = None, *, because: str = "") -> dict[str, Any]:
    ability, given = CATALOGUE[name], dict(args or {})
    return {
        "id": uuid.uuid4().hex[:8],
        "do": name,
        "args": given,
        "label": ability.called(given),
        "care": ability.care_for(given),
        "state": "todo",
        "say": "",
        "kept": {},
        "tries": [],
        **({"because": because} if because else {}),
    }


def draft_of(wanted: Mapping[str, Any]) -> Draft:
    """The steps as far as they are in the catalogue. What is not is named, and nothing is guessed."""
    steps: list[dict[str, Any]] = []
    wrong: list[str] = []
    items = wanted.get("steps")
    for item in items[:MOST_STEPS] if isinstance(items, list) else []:
        name = str(item.get("do")) if isinstance(item, Mapping) else str(item)
        ability = CATALOGUE.get(name)
        if ability is None:
            wrong.append(f"there is nothing called '{name}'")
            continue
        given = item.get("with") if isinstance(item, Mapping) else None
        args = {
            key: _plain(value)
            for key, value in (given.items() if isinstance(given, Mapping) else ())
            if key in ability.takes and _plain(value)
        }
        if absent := [key for key in ability.must if key not in args]:
            wrong.append(f"'{name}' needs {', '.join(absent)}")
            continue
        steps.append(step(name, args))
    draft = Draft(
        str(wanted.get("goal") or "").strip()[:200], wanted.get("asked") is True, _filled_in_later(steps), wrong
    )
    if not draft.goal and draft.steps:
        draft.goal = draft.steps[-1]["label"]
    return draft


def _filled_in_later(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """'With dummy values' said together with 'deploy it' is about what the plan will ask for, which nobody knows before."""
    later = next((at for at, one in enumerate(steps) if one["do"] == "deploy"), None)
    early = [one for one in steps[:later] if one["do"] == "store_placeholders" and not one["args"].get("names")]
    if later is None or not early:
        return steps
    steps[later] = step("deploy", steps[later]["args"] | {"missing_values": "test values"})
    return [one for one in steps if one not in early]


def _plain(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, list):
        return ", ".join(str(one) for one in value)[:_LONGEST]
    return str(value).strip()[:_LONGEST] if isinstance(value, str | int | float) else ""


_ACCOUNTS: Final = {"github": "GitHub", "vercel": "Vercel", "cloudflare": "Cloudflare", "aws": "AWS"}


def with_what_it_needs(steps: Sequence[dict[str, Any]], there: Collection[str]) -> list[dict[str, Any]]:
    """The steps with what has to come before them. `there` is what exists: `project`, `agent`, and accounts by name."""
    have = set(there)
    result: list[dict[str, Any]] = []
    for one in steps:
        ability = CATALOGUE[one["do"]]
        for need in sorted(ability.needs(one["args"]) - have, key=lambda n: (n not in _ACCOUNTS, n)):
            if need == "agent":
                result.append(step("connect_agent", because="It is what reads, builds and delivers."))
            elif need in _ACCOUNTS:
                result.append(
                    step("connect_account", {"account": _ACCOUNTS[need]}, because="It is needed for a later step.")
                )
            have.add(need)
        result.append(one)
        if one["do"] in {"add_project", "use_project"}:
            # Another project has an agent of its own, or none yet.
            have = (have | {"project"}) - {"agent"}
        elif one["do"] == "connect_agent":
            have.add("agent")
        elif one["do"] == "connect_account":
            have |= {key for key, name in _ACCOUNTS.items() if name.lower() == one["args"].get("account", "").lower()}
    return result


_MORE: Final[Mapping[Care, int]] = {"free": 0, "yes": 1, "alone": 2}


def goes_further(new: Sequence[Mapping[str, Any]], agreed: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The steps that need a yes and were not part of what somebody said yes to: another thing, or another place."""
    known = {(one["do"], one["args"].get("where", ""), one["args"].get("environment", "")) for one in agreed}
    return [
        one
        for one in new
        if _MORE[one["care"]] == 1
        and (one["do"], one["args"].get("where", ""), one["args"].get("environment", "")) not in known
    ]
