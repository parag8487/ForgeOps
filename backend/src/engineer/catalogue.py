# SPDX-License-Identifier: Apache-2.0
"""Everything the engineer can do, what it is told about it, and how its words become the steps of a job."""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import Any, Final

from ..core.folders import folder_in, look
from ..core.places import in_order, places_named, places_said, speaks_of_this_computer
from ..core.repository_names import (
    Meant,
    address_said,
    comes_from_github,
    goes_to_github,
    new_repository_said,
    repositories_said,
    repository_meant,
    repository_slug,
    says_repository,
    speaks_of_github,
)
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
- Ask instead of guessing, when two things they could mean lead to different results and nothing above tells you which: then end your answer with this block instead, and ForgeOps shows your options as buttons. At most one question at a time, two to five options, the likeliest first, each written as they would say it. Never ask about what you can look up, about what a step asks itself (which repository, where it goes, missing values), or whether you may begin.
{FENCE}
{{"question": "what you have to know, in one short sentence", "options": ["the first", "the second"], "many": false}}
```
- First go through what they said, word by word, and list for yourself everything they want: which project and from where, into which folder, every place it goes to, the names they give, the values. Each of these has to be in a step. What they said counts more than what is usual, and more than what is there already.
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


#: A folder in a sentence, on Windows or elsewhere. Where it ends nobody can tell, because its name may have spaces.
_FOLDER: Final = re.compile(r"\b[A-Za-z]:[\\/][^\s\"']+|(?<![\w.:/])[~/](?:[\w.-]+/)+[\w.-]+")


def held_against(
    sentence: str, steps: list[dict[str, Any]], folders: Sequence[str] = (), *, before: str = ""
) -> list[str]:
    """What somebody said and no step does. Places are added at once; for the rest the model is told what is missing.

    `folders` are the ones of their projects. A sentence that names one of those means the project in it. `before` is what they
    had said earlier: a place named there still counts.
    """
    deploys = [one for one in steps if one["do"] == "deploy"]
    said = places_said(sentence)
    if new_repository_said(sentence) and "github" not in said:
        said.append("github")
    if deploys:
        _one_deploy_for_all(steps, deploys, said, f"{before}\n{sentence}")
    for one in (one for one in steps if one["do"] == "deploy"):
        if words := _said_beside(sentence, one["args"]):
            one.update(step("deploy", one["args"] | words, because=one.get("because", "")) | {"id": one["id"]})
    _made_by_the_deployment(steps)
    missed = []
    given = [str(value) for one in steps for value in one["args"].values()]
    for match in _FOLDER.finditer(sentence):
        rest = _plain_path(sentence[match.start() :].split("\n")[0])
        used = any(
            _begins_with(rest, one) or _begins_with(rest, one.rpartition("/")[0]) for one in map(_plain_path, given)
        )
        if used or any(_begins_with(rest, one) for one in map(_plain_path, folders)):
            continue
        if any(one["do"] in {"add_project", "use_project", "deploy"} for one in steps):
            missed.append(
                f"the user named the folder that begins with '{match.group(0)}', and no step uses it. Put the project there with "
                "`add_project` and its `folder`, written as they wrote it"
            )
            break
    return missed


def _made_by_the_deployment(steps: list[dict[str, Any]]) -> None:
    """A repository that is made first and deployed to next is refused, because it is there already. The deployment makes it."""
    deploy = next((one for one in steps if one["do"] == "deploy" and "github" in one["args"].get("where", "")), None)
    for one in [one for one in steps if one["do"] == "make_repository"]:
        if deploy is None:
            return
        name = repository_slug(one["args"].get("name", ""))
        if name.lower() == repository_slug(deploy["args"].get("repository") or name).lower():
            steps.remove(one)


_PUBLIC: Final = re.compile(r"\bpublic\s+(?:git\s?hub\s+)?repo", re.I)
_MADE_UP: Final = re.compile(
    r"\b(?:dummy|fake|placeholder|made[- ]up|test)\s+(?:secr\w+|values?|keys?|variables?|env\w*|credentials?)|"
    r"\b(?:secr\w+|values?|keys?|variables?|env\w*)\s+(?:as|with|to be)\s+(?:a\s+)?(?:dummy|fake|placeholder|made[- ]up|test)\b",
    re.I,
)


def _said_beside(sentence: str, args: Mapping[str, str]) -> dict[str, str]:
    """The names and values that go with a deployment, where the step does not have them."""
    found = {}
    if "github" in places_named(args.get("where", ""))[0]:
        given = repository_slug(args.get("repository", "")).lower()
        # A name of several words was cut off after the first one, or the repository the project comes from was taken for it.
        if (name := new_repository_said(sentence)) and (not given or given in name.lower()):
            found["repository"] = name
        if not args.get("visibility") and _PUBLIC.search(sentence):
            found["visibility"] = "public"
    if not args.get("missing_values") and _MADE_UP.search(sentence):
        found["missing_values"] = "test values"
    if (way := way_said(sentence)) and args.get("mode") != way:
        found["mode"] = way
    return found


_BY_STEPS: Final = re.compile(r"\bstep[\s-]*(?:by|wise)[\s-]*(?:step)?\b|\bone step at a time\b|\beach step\b", re.I)
_BY_ITSELF: Final = re.compile(r"\bautomatic(?:al|ally)?\b|\bauto(?:pilot)?\b|\b(?:all )?by (?:it|your)self\b", re.I)
_REFUSED_BEFORE: Final = re.compile(
    r"(?:\bnot?\b|\b(?:do|does|did|is|are|ca|wo)n['’]?t\b|\bwithout\b|\binstead of\b|\brather than\b)[^.,;\n]{0,24}$",
    re.I,
)


def way_said(sentence: str) -> str:
    """ "step by step" or "automatic", when they named one of the two and not both."""

    def wanted(way: re.Pattern[str], line: str) -> bool:
        return any(not _REFUSED_BEFORE.search(line[: one.start()]) for one in way.finditer(line))

    for line in reversed(sentence.split("\n")):
        steps, itself = wanted(_BY_STEPS, line), wanted(_BY_ITSELF, line)
        if steps != itself:
            return "step by step" if steps else "automatic"
    return ""


# ─── where the project is ─────────────────────────────────────────────────────


def is_on_github(sentence: str, projects: Sequence[str]) -> bool:
    """Whether GitHub is the place to look. "My repo shop" may as well be the project Shop that is here already, and then it
    is that one. `projects` are the names in ForgeOps."""
    if comes_from_github(sentence) or address_said(sentence):
        return True
    return speaks_of_github(sentence) and not repositories_said(sentence, [f"/{name}" for name in projects]).one


def taken_from_github(
    sentence: str,
    steps: list[dict[str, Any]],
    names: Sequence[str],
    *,
    here: str = "",
    empty_folder: str = "",
    projects: Sequence[str] = (),
) -> bool:
    """Puts the repository somebody speaks of into the steps, when they said that their project is on GitHub.

    The engineer once made an empty project out of a folder's name, although the sentence said "from my GitHub". Which
    repository it is stands in the list on GitHub, so no model has to guess it. `names` is that list, `here` the repository of
    the project that is open, `empty_folder` the folder of that project when nothing was found in it. True when it changed something.
    """
    if names and comes_from_github(sentence):
        # "From GitHub" was said, and a project in ForgeOps that was not: a model takes the one whose folder was named.
        for one in [one for one in steps if one["do"] == "use_project" and one["args"].get("project")]:
            name = one["args"]["project"]
            if not repositories_said(sentence, [f"/{name}"]).possible:
                steps.remove(one)
    if not names or not is_on_github(sentence, projects) or any(one["do"] == "use_project" for one in steps):
        return False
    if (
        not comes_from_github(sentence)
        and not address_said(sentence)
        and not repositories_said(sentence, names).possible
    ):
        return False  # "the repo" alone may just as well be the project that is open
    if not any(one["do"] in {"add_project", "read_project", "deploy"} for one in steps):
        return False
    newest = repositories_said(sentence.rstrip().split("\n")[-1], names)
    meant = newest if newest.one else repositories_said(sentence, names)
    if not meant.one and (address := address_said(sentence)):
        meant = Meant(address)  # somebody else's, and they gave its whole address
    added = next((one for one in steps if one["do"] == "add_project"), None)
    if added is not None and (words := added["args"].get("repository")):
        # It has the words for it. When they fit one, or several, the step finds that out itself when it looks for it.
        taken = repository_meant(words, names)
        # Two fit what was said, and the model took one of them. That is a guess, and they are asked.
        whole = [word for word in re.split(r"[^a-z0-9]+", taken.one.rpartition("/")[2].lower()) if word]
        guessed = (
            not meant.one
            and len(meant.possible) > 1
            and taken.one in meant.possible
            and not all(word in sentence.lower() for word in whole)
        )
        if not guessed and (taken.possible or not meant.one):
            return False
    if added is None and meant.one and meant.one.lower() == here.lower():
        return False
    folder = (added["args"].get("folder") if added else "") or _folder_said(sentence) or empty_folder
    args = {"repository": meant.one, "folder": folder}
    new = step("add_project", {key: value for key, value in args.items() if value})
    if not meant.one:
        # Nobody guesses. They choose from what there is, the likely ones first.
        new["kept"] = {
            "looked": True,
            "repositories": list(meant.possible) or list(names[:6]),
            "some_fit": bool(meant.possible),
        }
        new["label"] = "Get your project from GitHub"
    if added is not None:
        steps[steps.index(added)] = new
    else:
        steps.insert(0, new)
    return True


def meant_by_name(
    sentence: str,
    steps: list[dict[str, Any]],
    projects: Sequence[str],
    open_one: str,
    names: Sequence[str],
    empty_folder: str = "",
) -> bool:
    """ "Deploy my portfolio" is about the portfolio, whatever project is open. It is a project of theirs in ForgeOps. Only when
    they speak of a repository it may be one on GitHub. `projects` are the names in ForgeOps, `open_one` is the open one's."""
    if any(one["do"] in {"add_project", "use_project"} for one in steps) or not any(
        one["do"] == "deploy" for one in steps
    ):
        return False
    if open_one and not empty_folder and repositories_said(sentence, [f"/{open_one}"]).possible:
        return False
    if known := repositories_said(sentence, [f"/{name}" for name in dict.fromkeys(projects) if name != open_one]).one:
        steps.insert(0, step("use_project", {"project": known.removeprefix("/")}))
        return True
    if says_repository(sentence) and (meant := repositories_said(sentence, names).one):
        folder = _folder_said(sentence) or empty_folder
        steps.insert(0, step("add_project", {"repository": meant} | ({"folder": folder} if folder else {})))
        return True
    return False


def stays_with_their_projects(
    steps: list[dict[str, Any]], projects: Sequence[str], open_one: str, sentence: str = ""
) -> None:
    """Nobody spoke of GitHub, so nothing is fetched from there, whatever the model made of it. What it named is a project in
    ForgeOps, or the step asks which one is meant."""
    for one in [one for one in steps if one["do"] == "add_project"]:
        at = steps.index(one)
        words = (one["args"].get("repository") or one["args"].get("name") or "").rstrip("/").rpartition("/")[2]
        folder = one["args"].get("folder", "")
        # A folder counts when it was said. One that a model made up would become an empty project.
        if folder and (not sentence or _plain_path(folder) in _plain_path(sentence)):
            if not one["args"].get("repository"):
                continue
            steps[at] = step("add_project", {"folder": folder, "name": words})
            continue
        known = repository_meant(words, [f"/{name}" for name in dict.fromkeys(projects)]).one
        name = known.removeprefix("/") if known else words
        if name == open_one:
            steps.remove(one)
        else:
            steps[at] = step("use_project", {"project": name})


def without_made_up_folders(steps: list[dict[str, Any]], said: str, known: Sequence[str]) -> None:
    """A repository goes into a folder somebody named, or into the one that is there for it. Otherwise ForgeOps has its own
    place for it. A model likes to write a folder that looks like the others."""
    for at, one in enumerate(steps):
        folder = one["args"].get("folder", "")
        if one["do"] != "add_project" or not folder or not one["args"].get("repository"):
            continue
        if _plain_path(folder) in _plain_path(said) or _plain_path(folder) in map(_plain_path, known):
            continue
        # The folder that was said, with the name of the repository behind it, is the folder that was said.
        if (parent := _plain_path(folder).rpartition("/")[0]) and len(parent) > 3 and parent in _plain_path(said):
            continue
        args = {key: value for key, value in one["args"].items() if key != "folder"}
        steps[at] = step("add_project", args, because=one.get("because", "")) | {"id": one["id"], "kept": one["kept"]}


def asks_instead_of_guessing(steps: list[dict[str, Any]], said: str) -> None:
    """ "Deploy it" with no project open: a model takes any of them. One that nobody spoke of is asked for."""
    for at, one in enumerate(steps):
        if one["do"] != "use_project" or not (name := one["args"].get("project")):
            continue
        if not repositories_said(said, [f"/{name}"]).possible and name.casefold() not in said.casefold():
            steps[at] = which_project()


def which_project() -> dict[str, Any]:
    """A step that asks. Nobody said which project is meant, and a wrong one is worse than a question."""
    return step("use_project") | {"label": "Choose the project"}


def _folder_said(sentence: str) -> str:
    """The folder in a sentence. Where it ends is looked up on the disk, because its name may have spaces."""
    found = folder_in(sentence)
    return re.sub(r"\\{2,}", r"\\", found.path) if found else ""


def settle_folder(steps: list[dict[str, Any]], said: str, known: Sequence[str]) -> None:
    """The folder that was said is the folder, and not what a model made of the sentence. One that is not on the computer is
    asked for, because a project in a folder nobody has is of no use to anybody."""
    found = folder_in(said, known)
    if found is None:
        return
    meant = re.sub(r"\\{2,}", r"\\", found.path)
    for at, one in enumerate(steps):
        if one["do"] != "add_project" or not one["args"].get("folder"):
            continue
        wanted = one["args"]["folder"]
        # A folder in it may be meant as well, as long as it is there.
        inside = _plain_path(wanted).startswith(_plain_path(meant) + "/") and look(wanted)[0] is True
        if not inside and wanted != meant:
            args = one["args"] | {"folder": meant}
            if args.get("name") and _plain_path(wanted).endswith(_plain_path(str(args["name"]))):
                args["name"] = re.split(r"[\\/]", meant.rstrip("\\/"))[-1]
            steps[at] = one = step("add_project", args, because=one.get("because", "")) | {
                "id": one["id"],
                "kept": one["kept"],
            }
        if found.there is False:
            one["kept"]["missing_folder"] = {"path": meant, "alike": list(found.alike)}


#: Copied out of a program, a folder often has every backslash twice. It is the same folder.
_SLASHES: Final = re.compile(r"[\\/]+")


def _plain_path(path: str) -> str:
    return _SLASHES.sub("/", path.strip()).rstrip("/").casefold()


def _begins_with(said: str, folder: str) -> bool:
    """Whether what was said begins with this folder, and not with another one whose name only begins alike."""
    return (
        len(folder) > 3
        and "/" in folder
        and said.startswith(folder)
        and not said[len(folder) : len(folder) + 1].isalnum()
    )


#: Places that nobody means without naming them. GitHub is spoken of in many other ways.
_CALLED: Final[Mapping[str, tuple[str, ...]]] = {
    "vercel": ("vercel",),
    "cloudflare": ("cloudflare", "pages"),
    "aws": ("aws", "amazon", "cloud"),
    "kubernetes": ("kubernetes", "k8s", "cluster"),
}


def _spoken_of(place: str, sentence: str) -> bool:
    """Whether a word of the sentence is this place, also when it is misspelled. A model adds places nobody asked for."""
    if place == "computer":
        return speaks_of_this_computer(sentence)
    if place == "github":
        return goes_to_github(sentence)  # "from GitHub" says where it is, and not where it goes
    if place not in _CALLED:
        return True
    words = re.findall(r"[a-z0-9]+", sentence.lower())
    return any(get_close_matches(name, words, n=1, cutoff=0.75) for name in _CALLED[place])


def _one_deploy_for_all(
    steps: list[dict[str, Any]], deploys: Sequence[dict[str, Any]], said: Sequence[str], sentence: str
) -> None:
    """Every place they named, in one step: it is one project, one plan and one page to watch."""
    first = deploys[0]
    if len({one["args"].get("environment", "") for one in deploys}) > 1:
        return  # different environments are different deployments
    named = {p for one in deploys for p in places_named(one["args"].get("where", ""))[0]}
    wanted = in_order({*said, *(p for p in named if _spoken_of(p, sentence))})
    merged: dict[str, str] = {}
    for one in deploys:
        merged |= {key: value for key, value in one["args"].items() if key not in merged}
    args = merged | {"where": ", ".join("this computer" if p == "computer" else p for p in wanted)}
    if not wanted:
        del args["where"]  # nobody said where, so the step asks
    steps[steps.index(first)] = step("deploy", args)
    for other in deploys[1:]:
        steps.remove(other)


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
